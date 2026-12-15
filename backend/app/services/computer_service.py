"""Agent computers (Phase 11): one Browser Use cloud browser per agent.

Provisioning is Manager-only (it spends real provider credits). Any workspace
member may view the computer status and the live preview URL. The encrypted
CDP URL is never returned by the API — it stays server-side for future agent
browser automation.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.agents.browser_use import (
    BrowserUseClient,
    ComputerError,
    ComputerNotConfigured,
    normalize_session,
)
from app.core.config import get_settings
from app.core.errors import AppError, bad_request, not_found
from app.models.computer import AgentComputer, AgentComputerStatus
from app.models.workspace import User, Workspace
from app.security import secrets as crypto
from app.security.permissions import require_manager, require_membership
from app.services.agent_service import _get_agent
from app.services.workspace_service import record_activity
from sqlalchemy.ext.asyncio import AsyncSession


def _client() -> BrowserUseClient:
    return BrowserUseClient()


def computer_status() -> dict:
    """Public configuration status (never includes the key itself)."""
    configured = _client().configured
    return {
        "configured": configured,
        "provider": "browser-use",
        "auto_start_default": get_settings().browser_use_auto_start,
        "detail": (
            "Browser Use cloud computers are configured."
            if configured
            else "Browser Use is not configured. Set BROWSER_USE_API_KEY in backend/.env "
                 "to give each agent its own cloud computer."
        ),
    }


# ---------------- auto-start (agent-initiated) ----------------
# When an agent calls a browser tool and has no running computer, the tools
# layer calls ensure_agent_computer_running() instead of failing. A Manager
# can turn this off per workspace ("auto_start_computers": false in
# workspace.settings, toggled from the Computer panel). Computers started
# this way are marked started_by="agent" and stop when the run ends.

AUTO_START_SETTING = "auto_start_computers"
RUNNING_STATUSES = (AgentComputerStatus.STARTING, AgentComputerStatus.ACTIVE)


def workspace_auto_start_enabled(workspace: Workspace | None) -> bool:
    """Effective auto-start policy: workspace setting wins, else env default."""
    if workspace is not None:
        settings = workspace.settings or {}
        if AUTO_START_SETTING in settings:
            return bool(settings[AUTO_START_SETTING])
    return get_settings().browser_use_auto_start


async def _get_workspace(db: AsyncSession, workspace_id) -> Workspace | None:
    result = await db.execute(select(Workspace).where(Workspace.id == workspace_id))
    return result.scalar_one_or_none()


async def get_auto_start_setting(db: AsyncSession, workspace_id, user: User) -> dict:
    """Current auto-start policy for a workspace (any member may read it)."""
    await require_membership(db, workspace_id, user)
    workspace = await _get_workspace(db, workspace_id)
    return {
        "auto_start_computers": workspace_auto_start_enabled(workspace),
        "configured": _client().configured,
    }


async def set_auto_start_setting(db: AsyncSession, workspace_id, user: User, enabled: bool) -> dict:
    """Manager-only: allow/disallow agents starting their own computers."""
    await require_manager(db, workspace_id, user)
    workspace = await _get_workspace(db, workspace_id)
    if workspace is None:
        raise not_found("Workspace not found")
    settings = dict(workspace.settings or {})
    settings[AUTO_START_SETTING] = bool(enabled)
    workspace.settings = settings
    await record_activity(
        db, workspace_id, user.id,
        "agent_computer.autostart_enabled" if enabled else "agent_computer.autostart_disabled",
        "workspace", str(workspace_id),
    )
    await db.commit()
    await db.refresh(workspace)
    return {
        "auto_start_computers": workspace_auto_start_enabled(workspace),
        "configured": _client().configured,
    }


async def _get_computer(db: AsyncSession, workspace_id, agent_id) -> AgentComputer | None:
    result = await db.execute(
        select(AgentComputer).where(
            AgentComputer.workspace_id == workspace_id,
            AgentComputer.agent_id == agent_id,
        )
    )
    return result.scalar_one_or_none()


def _apply_provider_state(comp: AgentComputer, state: dict) -> None:
    provider_status = (state.get("status") or "").lower()
    if provider_status in ("active", "running"):
        comp.status = AgentComputerStatus.ACTIVE
    elif provider_status in ("stopped", "finished", "completed"):
        comp.status = AgentComputerStatus.STOPPED
    elif provider_status in ("expired", "timeout", "timed_out"):
        comp.status = AgentComputerStatus.EXPIRED
    if state.get("timeout_at"):
        comp.timeout_at = state["timeout_at"]
    if state.get("started_at"):
        comp.started_at = state["started_at"]
    if state.get("finished_at"):
        comp.stopped_at = state["finished_at"]
    if state.get("live_url"):
        comp.live_url = state["live_url"]
    if state.get("cdp_url"):
        comp.cdp_url_encrypted = crypto.encrypt_credentials({"cdp_url": state["cdp_url"]})


async def _live_state(db: AsyncSession, comp: AgentComputer) -> dict:
    """Best-effort refresh from the provider; falls back to stored state."""
    try:
        raw = await _client().get_session(comp.session_id)
        state = normalize_session(raw)
        _apply_provider_state(comp, state)
        comp.last_error = ""
        await db.commit()
        await db.refresh(comp)
        return state
    except (ComputerError, ComputerNotConfigured, crypto.EncryptionNotConfigured):
        return {}


def serialize(comp: AgentComputer, agent_name: str = "") -> dict:
    """API view of a computer. Deliberately excludes the CDP URL."""
    return {
        "id": comp.id,
        "agent_id": comp.agent_id,
        "agent_name": agent_name,
        "workspace_id": comp.workspace_id,
        "session_id": comp.session_id,
        "status": comp.status.value,
        "live_url": comp.live_url or "",
        "timeout_at": comp.timeout_at.isoformat() if comp.timeout_at else None,
        "started_at": comp.started_at.isoformat() if comp.started_at else None,
        "stopped_at": comp.stopped_at.isoformat() if comp.stopped_at else None,
        "last_error": comp.last_error or "",
        "created_at": comp.created_at.isoformat() if comp.created_at else None,
        "updated_at": comp.updated_at.isoformat() if comp.updated_at else None,
    }


async def get_agent_computer(db: AsyncSession, workspace_id, user: User, agent_id) -> dict:
    await require_membership(db, workspace_id, user)
    agent = await _get_agent(db, workspace_id, agent_id)
    comp = await _get_computer(db, workspace_id, agent_id)
    if comp is None:
        return {"configured": _client().configured, "computer": None, "agent_name": agent.name}
    if comp.status in (AgentComputerStatus.STARTING, AgentComputerStatus.ACTIVE):
        await _live_state(db, comp)
    return {"configured": _client().configured, "computer": serialize(comp, agent.name)}


async def start_agent_computer(
    db: AsyncSession, workspace_id, user: User, agent_id, created_by_id=None
) -> dict:
    await require_manager(db, workspace_id, user)
    agent = await _get_agent(db, workspace_id, agent_id)
    client = _client()
    if not client.configured:
        raise bad_request(
            "Browser Use is not configured. Set BROWSER_USE_API_KEY in backend/.env first."
        )
    if not crypto.encryption_configured():
        raise bad_request(
            "INTEGRATIONS_ENCRYPTION_KEY is not configured; computer credentials "
            "cannot be stored securely. Set it in backend/.env first."
        )
    existing = await _get_computer(db, workspace_id, agent_id)
    if existing is not None and existing.status in RUNNING_STATUSES:
        await _live_state(db, existing)
        if existing.status in RUNNING_STATUSES:
            return serialize(existing, agent.name)
    try:
        raw = await client.create_session(
            metadata={
                "agentcrew_workspace": str(workspace_id),
                "agentcrew_agent": str(agent_id),
                "agentcrew_agent_name": agent.name[:80],
            }
        )
    except ComputerNotConfigured as exc:
        raise bad_request(str(exc)) from exc
    except ComputerError as exc:
        raise AppError(502, "provider_error", f"Could not start the computer: {exc}") from exc
    state = normalize_session(raw)
    if not state["session_id"]:
        raise AppError(502, "provider_error", "Browser Use did not return a session id")
    comp = existing or AgentComputer(
        workspace_id=workspace_id, agent_id=agent_id, created_by_id=user.id
    )
    comp.session_id = state["session_id"]
    comp.status = AgentComputerStatus.ACTIVE if state["status"] in ("active", "running") else AgentComputerStatus.STARTING
    comp.timeout_at = state["timeout_at"]
    comp.started_at = state["started_at"]
    comp.stopped_at = None
    comp.live_url = state["live_url"] or ""
    comp.cdp_url_encrypted = (
        crypto.encrypt_credentials({"cdp_url": state["cdp_url"]}) if state["cdp_url"] else ""
    )
    comp.last_error = ""
    comp.started_by = "manager" if created_by_id is not None else comp.started_by
    if existing is None:
        db.add(comp)
    await record_activity(db, workspace_id, user.id, "agent_computer.started", "agent", agent.id)
    await db.commit()
    await db.refresh(comp)
    return serialize(comp, agent.name)


async def stop_agent_computer(db: AsyncSession, workspace_id, user: User, agent_id) -> dict:
    await require_manager(db, workspace_id, user)
    agent = await _get_agent(db, workspace_id, agent_id)
    comp = await _get_computer(db, workspace_id, agent_id)
    if comp is None:
        raise not_found("This agent has no computer yet")
    if comp.status in (AgentComputerStatus.STOPPED, AgentComputerStatus.EXPIRED):
        return serialize(comp, agent.name)
    try:
        raw = await _client().stop_session(comp.session_id)
        state = normalize_session(raw)
        if state.get("status"):
            _apply_provider_state(comp, state)
    except ComputerNotConfigured as exc:
        raise bad_request(str(exc)) from exc
    except ComputerError:
        # Provider unreachable: mark stopped locally so the UI is honest about
        # local state, but keep the session id for a later retry/reconcile.
        comp.last_error = "Provider stop call failed; session may still bill until its timeout."
    if comp.status not in (AgentComputerStatus.STOPPED, AgentComputerStatus.EXPIRED, AgentComputerStatus.ERROR):
        comp.status = AgentComputerStatus.STOPPED
    if comp.stopped_at is None:
        comp.stopped_at = datetime.now(timezone.utc)
    comp.cdp_url_encrypted = ""
    await record_activity(db, workspace_id, user.id, "agent_computer.stopped", "agent", agent.id)
    await db.commit()
    await db.refresh(comp)
    return serialize(comp, agent.name)


async def start_agent_computer_internal(
    db: AsyncSession, workspace_id, agent_id, actor_id, *, started_by: str = "agent"
) -> AgentComputer:
    """Start (or reuse) an agent's computer WITHOUT a Manager request.

    Used by the agent tools (auto-start) and the engine. ``actor_id`` is the
    human who triggered the run (or the agent's system user) and is only used
    for the activity record. Raises AppError with a precise message when the
    provider is unconfigured or fails.
    """
    from app.models.agent import Agent as AgentModel  # local: agent module graph

    agent_result = await db.execute(
        select(AgentModel).where(
            AgentModel.id == agent_id,
            AgentModel.workspace_id == workspace_id,
            AgentModel.deleted_at.is_(None),
        )
    )
    agent = agent_result.scalar_one_or_none()
    if agent is None:
        raise not_found("Agent not found")
    client = _client()
    if not client.configured:
        raise bad_request(
            "Browser Use is not configured on the server "
            "(set BROWSER_USE_API_KEY in backend/.env)."
        )
    if not crypto.encryption_configured():
        raise bad_request(
            "INTEGRATIONS_ENCRYPTION_KEY is not configured on the server; "
            "computer credentials cannot be stored securely."
        )
    existing = await _get_computer(db, workspace_id, agent_id)
    if existing is not None and existing.status in RUNNING_STATUSES:
        await _live_state(db, existing)
        if existing.status in RUNNING_STATUSES:
            return existing
    try:
        raw = await client.create_session(
            metadata={
                "agentcrew_workspace": str(workspace_id),
                "agentcrew_agent": str(agent_id),
                "agentcrew_agent_name": (agent.name or "")[:80],
                "agentcrew_started_by": started_by,
            }
        )
    except ComputerNotConfigured as exc:
        raise bad_request(str(exc)) from exc
    except ComputerError as exc:
        raise AppError(502, "provider_error", f"Could not start the computer: {exc}") from exc
    state = normalize_session(raw)
    if not state["session_id"]:
        raise AppError(502, "provider_error", "Browser Use did not return a session id")
    comp = existing or AgentComputer(
        workspace_id=workspace_id, agent_id=agent_id, created_by_id=actor_id
    )
    comp.session_id = state["session_id"]
    comp.status = (
        AgentComputerStatus.ACTIVE
        if state["status"] in ("active", "running")
        else AgentComputerStatus.STARTING
    )
    comp.timeout_at = state["timeout_at"]
    comp.started_at = state["started_at"]
    comp.stopped_at = None
    comp.live_url = state["live_url"] or ""
    comp.cdp_url_encrypted = (
        crypto.encrypt_credentials({"cdp_url": state["cdp_url"]}) if state["cdp_url"] else ""
    )
    comp.last_error = ""
    comp.started_by = started_by
    if existing is None:
        db.add(comp)
    action = "agent_computer.autostarted" if started_by == "agent" else "agent_computer.started"
    await record_activity(db, workspace_id, actor_id, action, "agent", agent.id)
    await db.commit()
    await db.refresh(comp)
    return comp


async def ensure_agent_computer_running(db: AsyncSession, workspace_id, agent_id, actor_id):
    """Return the agent's running computer, auto-starting it if allowed.

    Returns ``(computer, None)`` on success or ``(None, error_dict)`` with a
    message the agent can relay to the user. Checks the workspace policy
    first: when a Manager turned auto-start off, no computer is started.
    """
    workspace = await _get_workspace(db, workspace_id)
    if not workspace_auto_start_enabled(workspace):
        return None, {
            "error": "your computer is not running and auto-start is off for this "
                     "workspace — ask a Manager to turn on “Let agents start their "
                     "own computers” in the Computer panel, or click Allow for you"
        }
    try:
        comp = await start_agent_computer_internal(
            db, workspace_id, agent_id, actor_id, started_by="agent"
        )
    except AppError as exc:
        return None, {"error": exc.message}
    except Exception as exc:  # provider blew up: report, never crash the tool
        return None, {"error": f"could not start your computer: {type(exc).__name__}: {exc}"}
    return comp, None


async def stop_agent_computer_internal(
    db: AsyncSession, workspace_id, agent_id, actor_id
) -> AgentComputer | None:
    """Stop an agent's computer without a Manager request (engine cleanup)."""
    comp = await _get_computer(db, workspace_id, agent_id)
    if comp is None:
        return None
    if comp.status not in (AgentComputerStatus.STOPPED, AgentComputerStatus.EXPIRED):
        try:
            raw = await _client().stop_session(comp.session_id)
            state = normalize_session(raw)
            if state.get("status"):
                _apply_provider_state(comp, state)
        except Exception:
            comp.last_error = (
                "Provider stop call failed; session may still bill until its timeout."
            )
        if comp.status not in (
            AgentComputerStatus.STOPPED,
            AgentComputerStatus.EXPIRED,
            AgentComputerStatus.ERROR,
        ):
            comp.status = AgentComputerStatus.STOPPED
        if comp.stopped_at is None:
            comp.stopped_at = datetime.now(timezone.utc)
        comp.cdp_url_encrypted = ""
    await record_activity(db, workspace_id, actor_id, "agent_computer.stopped", "agent", agent_id)
    await db.commit()
    await db.refresh(comp)
    return comp
