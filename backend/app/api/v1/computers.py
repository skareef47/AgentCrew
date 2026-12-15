"""Phase 11 API: agent computers (one Browser Use cloud browser per agent).

Route shape:
  GET  /api/v1/computers/status
  GET  /api/v1/workspaces/{ws}/agents/{agent_id}/computer
  POST /api/v1/workspaces/{ws}/agents/{agent_id}/computer/start   (Manager)
  POST /api/v1/workspaces/{ws}/agents/{agent_id}/computer/stop    (Manager)
  GET  /api/v1/workspaces/{ws}/computer-autostart                 (members)
  PUT  /api/v1/workspaces/{ws}/computer-autostart                 (Manager)

The provider API key and the CDP URL never appear in any response.
"""
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.workspace import User
from app.security.identity import get_current_user
from app.services import computer_service as svc

router = APIRouter(tags=["agent-computers"])


class AutoStartUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    auto_start_computers: bool


@router.get("/computers/status")
async def computers_status(
    current_user: User = Depends(get_current_user),
):
    """Is Browser Use configured on this server? (Never returns the key.)"""
    return svc.computer_status()


@router.get("/workspaces/{workspace_id}/agents/{agent_id}/computer")
async def get_computer(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_agent_computer(db, workspace_id, current_user, agent_id)


@router.post("/workspaces/{workspace_id}/agents/{agent_id}/computer/start")
async def start_computer(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.start_agent_computer(db, workspace_id, current_user, agent_id)


@router.post("/workspaces/{workspace_id}/agents/{agent_id}/computer/stop")
async def stop_computer(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.stop_agent_computer(db, workspace_id, current_user, agent_id)


@router.get("/workspaces/{workspace_id}/computer-autostart")
async def get_computer_autostart(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Auto-start policy for this workspace (any member may read)."""
    return await svc.get_auto_start_setting(db, workspace_id, current_user)


@router.put("/workspaces/{workspace_id}/computer-autostart")
async def set_computer_autostart(
    workspace_id: uuid.UUID,
    payload: AutoStartUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager-only: allow/disallow agents starting their own computers."""
    return await svc.set_auto_start_setting(
        db, workspace_id, current_user, payload.auto_start_computers
    )
