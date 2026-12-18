"""Push device API for the mobile approval app.

Route shape:
  /api/v1/workspaces/{id}/push/devices          GET (own devices), POST (register)
  /api/v1/workspaces/{id}/push/devices/{id}     DELETE (unregister)
  /api/v1/workspaces/{id}/push/test             POST (Manager: send a test push)

Registering is per user: a caller can only register, list and remove their
own devices. Tokens are never returned - only a masked suffix - because a
push token alone is enough to push to that phone.
"""
import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import not_found
from app.database.session import get_db
from app.models.notification import PushDevice, PushProvider
from app.models.workspace import User
from app.schemas.notification import PushDeviceOut, PushDeviceRegister
from app.security.identity import get_current_user
from app.security.permissions import require_manager, require_membership
from app.services import push_service

router = APIRouter(tags=["push"])


def _out(device: PushDevice) -> PushDeviceOut:
    return PushDeviceOut(
        id=device.id,
        provider=device.provider.value,
        token_suffix=push_service.masked_token(device.token),
        platform=device.platform,
        device_name=device.device_name,
        is_active=device.is_active,
        created_at=device.created_at,
    )


@router.get("/workspaces/{workspace_id}/push/devices", response_model=list[PushDeviceOut])
async def list_push_devices(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await require_membership(db, workspace_id, current_user)
    rows = (
        await db.execute(
            select(PushDevice)
            .where(PushDevice.workspace_id == workspace_id, PushDevice.user_id == current_user.id)
            .order_by(PushDevice.created_at.desc())
        )
    ).scalars().all()
    return [_out(d) for d in rows]


@router.post(
    "/workspaces/{workspace_id}/push/devices",
    response_model=PushDeviceOut,
    status_code=status.HTTP_201_CREATED,
)
async def register_push_device(
    workspace_id: uuid.UUID,
    payload: PushDeviceRegister,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Register (or refresh) this user's device. The same token re-registers."""
    await require_membership(db, workspace_id, current_user)
    provider = PushProvider(payload.provider)
    device = (
        await db.execute(select(PushDevice).where(PushDevice.token == payload.token))
    ).scalar_one_or_none()
    if device is not None:
        # A token belongs to one device; re-registering refreshes its owner,
        # so a shared phone stops receiving the previous user's approvals.
        device.workspace_id = workspace_id
        device.user_id = current_user.id
        device.provider = provider
        device.platform = payload.platform
        device.device_name = payload.device_name
        device.is_active = True
    else:
        device = PushDevice(
            workspace_id=workspace_id,
            user_id=current_user.id,
            provider=provider,
            token=payload.token,
            platform=payload.platform,
            device_name=payload.device_name,
        )
        db.add(device)
    await db.commit()
    await db.refresh(device)
    return _out(device)


@router.delete(
    "/workspaces/{workspace_id}/push/devices/{device_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_push_device(
    workspace_id: uuid.UUID,
    device_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await require_membership(db, workspace_id, current_user)
    device = (
        await db.execute(
            select(PushDevice).where(
                PushDevice.id == device_id,
                PushDevice.workspace_id == workspace_id,
                PushDevice.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if device is None:
        raise not_found("Push device not found")
    await db.delete(device)
    await db.commit()


@router.post("/workspaces/{workspace_id}/push/test")
async def send_test_push(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager-only: send a test notice to the caller's own devices."""
    await require_manager(db, workspace_id, current_user)
    return await push_service.send_push(
        db,
        workspace_id,
        current_user.id,
        title="AgentArena test",
        body="Push notifications reach this device.",
        data={"kind": "test", "workspace_id": str(workspace_id)},
    )
