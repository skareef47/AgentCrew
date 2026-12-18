"""Phase 5 API: agents, conversation agents, agent runs, swarm runs, LLM status.

Route shape:
  /api/v1/workspaces/{workspace_id}/agents[...]
  /api/v1/workspaces/{workspace_id}/conversations/{id}/agents[...]
  /api/v1/workspaces/{workspace_id}/agent-runs[...]
  /api/v1/workspaces/{workspace_id}/swarms[...]
  /api/v1/workspaces/{workspace_id}/llm/status

Agent management (create/update/delete agent, link/unlink) is Manager-only
(or conversation admin for link changes). Members may invoke agents and
start swarms. Execution is async: create returns a QUEUED run; poll
GET .../agent-runs/{id} (or .../swarms/{id}) for status/result.
"""
import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.agent import AgentRunStatus, SwarmRunStatus
from app.models.workspace import User
from app.schemas.agent import (
    AgentCreate,
    AgentInvoke,
    AgentOut,
    AgentRunOut,
    AgentScheduleCreate,
    AgentScheduleOut,
    AgentScheduleUpdate,
    AgentUpdate,
    ConversationAgentCreate,
    ConversationAgentOut,
    ConversationAgentUpdate,
    SwarmCreate,
    SwarmRunOut,
)
from app.security.identity import get_current_user
from app.services import agent_service as svc

router = APIRouter(tags=["agents"])


# ---------------- Agents ----------------


@router.post("/workspaces/{workspace_id}/agents", response_model=AgentOut, status_code=status.HTTP_201_CREATED)
async def create_agent(
    workspace_id: uuid.UUID,
    payload: AgentCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.create_agent(db, workspace_id, current_user, payload)


@router.get("/workspaces/{workspace_id}/agents")
async def list_agents(
    workspace_id: uuid.UUID,
    active_only: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    agents = await svc.list_agents(db, workspace_id, current_user, active_only=active_only)
    return [AgentOut.model_validate(a) for a in agents]


@router.get("/workspaces/{workspace_id}/agents/{agent_id}", response_model=AgentOut)
async def get_agent(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_agent(db, workspace_id, current_user, agent_id)


@router.patch("/workspaces/{workspace_id}/agents/{agent_id}", response_model=AgentOut)
async def update_agent(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    payload: AgentUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.update_agent(db, workspace_id, current_user, agent_id, payload)


@router.delete("/workspaces/{workspace_id}/agents/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.delete_agent(db, workspace_id, current_user, agent_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------- Conversation agents ----------------


@router.post(
    "/workspaces/{workspace_id}/conversations/{conversation_id}/agents",
    response_model=ConversationAgentOut,
    status_code=status.HTTP_201_CREATED,
)
async def link_agent(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ConversationAgentCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.link_agent_to_conversation(db, workspace_id, current_user, conversation_id, payload)


@router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/agents")
async def list_conversation_agents(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    links = await svc.list_conversation_agents(db, workspace_id, current_user, conversation_id)
    return [ConversationAgentOut.model_validate(link) for link in links]


@router.patch(
    "/workspaces/{workspace_id}/conversations/{conversation_id}/agents/{agent_id}",
    response_model=ConversationAgentOut,
)
async def update_conversation_agent(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    payload: ConversationAgentUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.update_conversation_agent(db, workspace_id, current_user, conversation_id, agent_id, payload)


@router.delete(
    "/workspaces/{workspace_id}/conversations/{conversation_id}/agents/{agent_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def unlink_agent(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.unlink_agent_from_conversation(db, workspace_id, current_user, conversation_id, agent_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------- Invocation / runs ----------------


@router.post(
    "/workspaces/{workspace_id}/agents/{agent_id}/invoke",
    response_model=AgentRunOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def invoke_agent(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    payload: AgentInvoke,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.invoke_agent(db, workspace_id, current_user, agent_id, payload)


@router.get("/workspaces/{workspace_id}/agent-runs")
async def list_agent_runs(
    workspace_id: uuid.UUID,
    response: Response,
    agent_id: uuid.UUID | None = Query(default=None),
    run_status: AgentRunStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    runs, total = await svc.list_runs(
        db, workspace_id, current_user, agent_id=agent_id, status=run_status, limit=limit, offset=offset
    )
    response.headers["X-Total-Count"] = str(total)
    return [AgentRunOut.model_validate(r) for r in runs]


@router.get("/workspaces/{workspace_id}/agent-runs/{run_id}", response_model=AgentRunOut)
async def get_agent_run(
    workspace_id: uuid.UUID,
    run_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_run(db, workspace_id, current_user, run_id)


@router.post("/workspaces/{workspace_id}/agent-runs/{run_id}/cancel", response_model=AgentRunOut)
async def cancel_agent_run(
    workspace_id: uuid.UUID,
    run_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.cancel_run(db, workspace_id, current_user, run_id)


# ---------------- Schedules (meeting notes and other recurring runs) ----------------


@router.post(
    "/workspaces/{workspace_id}/schedules",
    response_model=AgentScheduleOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_schedule(
    workspace_id: uuid.UUID,
    payload: AgentScheduleCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from app.services import schedule_service

    return await schedule_service.create_schedule(db, workspace_id, current_user, payload)


@router.get("/workspaces/{workspace_id}/schedules")
async def list_schedules(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from app.services import schedule_service

    rows = await schedule_service.list_schedules(db, workspace_id, current_user)
    return [
        AgentScheduleOut.model_validate(r).model_copy(
            update={"schedule_text": schedule_service.describe(r), "next_run_at": schedule_service.next_run_at(r)}
        )
        for r in rows
    ]


@router.patch("/workspaces/{workspace_id}/schedules/{schedule_id}", response_model=AgentScheduleOut)
async def update_schedule(
    workspace_id: uuid.UUID,
    schedule_id: uuid.UUID,
    payload: AgentScheduleUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from app.services import schedule_service

    return await schedule_service.update_schedule(db, workspace_id, current_user, schedule_id, payload)


@router.delete("/workspaces/{workspace_id}/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule(
    workspace_id: uuid.UUID,
    schedule_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from app.services import schedule_service

    await schedule_service.delete_schedule(db, workspace_id, current_user, schedule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/workspaces/{workspace_id}/schedules/{schedule_id}/run", status_code=status.HTTP_202_ACCEPTED)
async def run_schedule_now(
    workspace_id: uuid.UUID,
    schedule_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Fire the schedule once now. 409 when nothing could run (no calendar, agent off)."""
    from app.core.errors import conflict
    from app.services import schedule_service

    started = await schedule_service.run_schedule_now(db, workspace_id, current_user, schedule_id)
    if not started:
        raise conflict("The schedule could not run: check the agent and the calendar connection")
    return {"started": started}


# ---------------- Swarms ----------------


@router.post(
    "/workspaces/{workspace_id}/swarms",
    response_model=SwarmRunOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_swarm(
    workspace_id: uuid.UUID,
    payload: SwarmCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.create_swarm(db, workspace_id, current_user, payload)


@router.get("/workspaces/{workspace_id}/swarms")
async def list_swarms(
    workspace_id: uuid.UUID,
    response: Response,
    swarm_status: SwarmRunStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    swarms, total = await svc.list_swarms(
        db, workspace_id, current_user, status=swarm_status, limit=limit, offset=offset
    )
    response.headers["X-Total-Count"] = str(total)
    return [SwarmRunOut.model_validate(s) for s in swarms]


@router.get("/workspaces/{workspace_id}/swarms/{swarm_id}")
async def get_swarm(
    workspace_id: uuid.UUID,
    swarm_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    swarm = await svc.get_swarm(db, workspace_id, current_user, swarm_id)
    return SwarmRunOut.model_validate(swarm)


@router.post("/workspaces/{workspace_id}/swarms/{swarm_id}/cancel", response_model=SwarmRunOut)
async def cancel_swarm(
    workspace_id: uuid.UUID,
    swarm_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.cancel_swarm(db, workspace_id, current_user, swarm_id)


# ---------------- LLM status ----------------


@router.get("/workspaces/{workspace_id}/llm/status")
async def llm_status(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.llm_status(db, workspace_id, current_user)


@router.get("/workspaces/{workspace_id}/agent-files/{file_id}/download")
async def download_agent_file(
    workspace_id: uuid.UUID,
    file_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Download a file the backend generated for an agent reply (e.g. .xlsx).

    Workspace membership is enforced inside the helper; the file id is an
    attachment id stored on the message, never a raw storage path.
    """
    from app.agents.spreadsheet import load_agent_file

    filename, mime, data = await load_agent_file(db, workspace_id, current_user, file_id)
    safe_name = filename.replace('"', "")
    return Response(
        content=data,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )


@router.get("/workspaces/{workspace_id}/agent-files/{file_id}/preview")
async def preview_agent_file(
    workspace_id: uuid.UUID,
    file_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Sheet data for the in-app preview panel (headers + rows of the .xlsx)."""
    from app.agents.spreadsheet import find_agent_attachment, preview_xlsx
    from app.security.permissions import require_membership

    await require_membership(db, workspace_id, current_user)
    filename, _mime, data = await find_agent_attachment(db, workspace_id, file_id)
    kind = ""
    # Dispatch on the real file bytes, in order of specificity:
    # pptx deck -> board workbook spec -> docx -> diagram svg -> spreadsheet.
    try:
        from app.agents.presentation import preview_pptx

        deck = preview_pptx(data)
        if deck:
            return {"filename": filename, "kind": "pptx", **deck}
    except Exception:
        pass
    try:
        from app.agents.boards import preview_board

        board = preview_board(data)
        if board:
            return {"filename": filename, **board}
    except Exception:
        pass
    try:
        from app.agents.documents import preview_docx

        doc = preview_docx(data)
        if doc:
            return {"filename": filename, "kind": "document", **doc}
    except Exception:
        pass
    try:
        from app.agents.diagrams import preview_diagram

        diagram = preview_diagram(data)
        if diagram:
            dkind = ("flowchart" if "nodes" in diagram
                     else "wireframe" if "blocks" in diagram else "schema")
            return {"filename": filename, "kind": dkind, **diagram}
    except Exception:
        pass
    if filename.lower().endswith(".sql") or (_mime or "").startswith("text/"):
        try:
            return {"filename": filename, "kind": "sql",
                    "text": data.decode("utf-8", errors="replace")[:20000]}
        except Exception:
            pass
    if (_mime or "").startswith("image/") and data[:8] in (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"):
        import base64

        return {"filename": filename, "kind": "image",
                "data_url": "data:" + (_mime or "image/png") + ";base64," + base64.b64encode(data).decode("ascii")}
    try:
        sheet = preview_xlsx(data)
        return {"filename": filename, "kind": "xlsx", **sheet}
    except Exception:
        from app.core.errors import bad_request

        raise bad_request("Preview is only available for spreadsheet and presentation files")
