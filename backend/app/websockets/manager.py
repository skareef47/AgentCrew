"""WebSocket connection manager.

Tracks live sockets per workspace and per conversation. REST mutations call
broadcast_* helpers after commit so channel members receive message,
reaction, read-receipt, presence and typing events in real time.

A single-process in-memory registry is used; Redis pub/sub (see presence.py)
mirrors events across processes when configured.
"""
from __future__ import annotations

import uuid

from fastapi import WebSocket


class ConnectionManager:
    def __init__(self) -> None:
        # workspace_id -> {user_id: set[WebSocket]}
        self.by_user: dict[str, dict[str, set[WebSocket]]] = {}
        # (workspace_id, conversation_id) -> set[WebSocket]
        self.by_conversation: dict[tuple[str, str], set[WebSocket]] = {}

    async def connect(
        self,
        websocket: WebSocket,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None = None,
    ) -> None:
        await websocket.accept()
        ws_key = str(workspace_id)
        user_key = str(user_id)
        self.by_user.setdefault(ws_key, {}).setdefault(user_key, set()).add(websocket)
        if conversation_id is not None:
            key = (ws_key, str(conversation_id))
            self.by_conversation.setdefault(key, set()).add(websocket)

    def disconnect(
        self,
        websocket: WebSocket,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None = None,
    ) -> None:
        users = self.by_user.get(str(workspace_id), {})
        sockets = users.get(str(user_id))
        if sockets:
            sockets.discard(websocket)
            if not sockets:
                users.pop(str(user_id), None)
        if conversation_id is not None:
            key = (str(workspace_id), str(conversation_id))
            room = self.by_conversation.get(key)
            if room:
                room.discard(websocket)
                if not room:
                    self.by_conversation.pop(key, None)

    def user_has_connection(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        return bool(self.by_user.get(str(workspace_id), {}).get(str(user_id)))

    async def send_to_user(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, event: dict
    ) -> None:
        for websocket in list(self.by_user.get(str(workspace_id), {}).get(str(user_id), set())):
            try:
                await websocket.send_json(event)
            except Exception:
                pass

    async def broadcast_conversation(
        self, workspace_id: uuid.UUID, conversation_id: uuid.UUID, event: dict
    ) -> None:
        key = (str(workspace_id), str(conversation_id))
        for websocket in list(self.by_conversation.get(key, set())):
            try:
                await websocket.send_json(event)
            except Exception:
                pass

    async def broadcast_workspace_members(
        self,
        workspace_id: uuid.UUID,
        member_ids: list[uuid.UUID],
        event: dict,
    ) -> None:
        for member_id in member_ids:
            await self.send_to_user(workspace_id, member_id, event)

    async def broadcast_workspace(self, workspace_id: uuid.UUID, event: dict) -> None:
        for sockets in self.by_user.get(str(workspace_id), {}).values():
            for websocket in list(sockets):
                try:
                    await websocket.send_json(event)
                except Exception:
                    pass


manager = ConnectionManager()
