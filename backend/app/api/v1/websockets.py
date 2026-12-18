"""Authenticated WebSocket endpoint for realtime communication.

Connect:  ws://host/api/v1/workspaces/{workspace_id}/ws?conversation_id={id}
Auth:     same provider JWT validation as REST (in disabled auth mode the
          dev user is used, for local development only). The workspace gate
          is enforced: non-members are rejected before accept.

Client -> server events (JSON):
  {"type": "typing", "conversation_id": "...", "is_typing": true|false}
  {"type": "ping"}

Server -> client events:
  presence.online / presence.offline / presence.typing
  message.created|updated|deleted|pinned|unpinned
  reaction.added|removed, read_receipt.updated
  conversation.created|updated|archived|member_joined|member_left|members_added|member_removed
  notification.mention
  pong
"""
import uuid

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import unauthorized
from app.database.session import get_db
from app.security.identity import get_or_create_internal_user, _get_user_for_subject
from app.security.permissions import get_membership
from app.security.token import decode_and_validate_token
from app.websockets import presence
from app.websockets.manager import manager

router = APIRouter(tags=["websockets"])
settings = get_settings()


async def _authenticate_websocket(websocket: WebSocket, db: AsyncSession):
    """Resolve the user for a WebSocket handshake (mirrors REST identity)."""
    if settings.auth_mode == "disabled":
        return await get_or_create_internal_user(
            db, settings.dev_user_id, settings.dev_user_email, "Dev User"
        )
    auth_header = websocket.headers.get("Authorization", "")
    token = ""
    if auth_header.startswith("Bearer "):
        token = auth_header.removeprefix("Bearer ").strip()
    if not token:
        token = websocket.query_params.get("access_token", "")
    if not token:
        raise unauthorized("Missing access token")
    payload = decode_and_validate_token(token)
    external_id = payload.get("sub")
    if not external_id:
        raise unauthorized("Token has no subject (sub) claim")
    # Same resolution as REST: a subject may be an external id or an internal
    # user UUID (tokens this app mints), so the socket must not treat them
    # differently or a valid REST user is rejected here.
    return await _get_user_for_subject(db, str(external_id), payload.get("email"), payload.get("name", ""))


@router.websocket("/workspaces/{workspace_id}/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    try:
        user = await _authenticate_websocket(websocket, db)
        await db.commit()
    except Exception:
        await websocket.close(code=4401)
        return

    membership = await get_membership(db, workspace_id, user.id)
    if membership is None:
        await websocket.close(code=4403)
        return

    already_connected = manager.user_has_connection(workspace_id, user.id)
    await manager.connect(websocket, workspace_id, user.id, conversation_id)
    await presence.set_online(str(workspace_id), str(user.id))
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "workspace_id": str(workspace_id),
                "user_id": str(user.id),
                "conversation_id": str(conversation_id) if conversation_id else None,
                "online_user_ids": await presence.online_user_ids(str(workspace_id)),
            }
        )
    except Exception:
        pass
    if not already_connected:
        await manager.broadcast_workspace(
            workspace_id,
            {
                "type": "presence",
                "action": "online",
                "workspace_id": str(workspace_id),
                "user_id": str(user.id),
            },
        )

    try:
        while True:
            data = await websocket.receive_json()
            event_type = data.get("type")
            if event_type == "ping":
                await websocket.send_json({"type": "pong"})
            elif event_type == "typing":
                conv_raw = data.get("conversation_id") or (
                    str(conversation_id) if conversation_id else None
                )
                if not conv_raw:
                    continue
                try:
                    target_conversation = uuid.UUID(conv_raw)
                except (ValueError, AttributeError):
                    continue
                is_typing = bool(data.get("is_typing", True))
                if is_typing:
                    presence.set_typing(str(workspace_id), str(target_conversation), str(user.id))
                else:
                    presence.clear_typing(str(workspace_id), str(target_conversation), str(user.id))
                await manager.broadcast_conversation(
                    workspace_id,
                    target_conversation,
                    {
                        "type": "presence",
                        "action": "typing",
                        "conversation_id": str(target_conversation),
                        "user_id": str(user.id),
                        "is_typing": is_typing,
                        "typing_user_ids": presence.typing_user_ids(
                            str(workspace_id), str(target_conversation)
                        ),
                    },
                )
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        manager.disconnect(websocket, workspace_id, user.id, conversation_id)
        if not manager.user_has_connection(workspace_id, user.id):
            await presence.set_offline(str(workspace_id), str(user.id))
            await manager.broadcast_workspace(
                workspace_id,
                {
                    "type": "presence",
                    "action": "offline",
                    "workspace_id": str(workspace_id),
                    "user_id": str(user.id),
                },
            )
