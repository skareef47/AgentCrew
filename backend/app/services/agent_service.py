"""Phase 5 business logic: agents, conversation agents, runs, swarms.

Every function verifies workspace membership (Manager-only for agent
management: create/update/delete agents, link agents to conversations).
Members may invoke agents and start swarms. Agent creation also provisions
a system User so agent messages have a real, distinguishable author.
Execution is durable: run rows are committed in QUEUED state, then handed
to the dispatcher (inline asyncio task in dev/tests, ARQ job in prod).
"""
from __future__ import annotations

import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.llm import llm_configured
from app.agents.tools import validate_tool_names
from app.core.errors import bad_request, forbidden, not_found
from app.database.base import utcnow
from app.models.agent import (
    Agent,
    AgentRun,
    AgentRunStatus,
    ConversationAgent,
    SwarmRun,
    SwarmRunStatus,
)
from app.models.workspace import User, WorkspaceRole
from app.orchestration.router import route_message
from app.schemas.agent import (
    AgentCreate,
    AgentInvoke,
    AgentUpdate,
    ConversationAgentCreate,
    ConversationAgentUpdate,
    SwarmCreate,
)
from app.schemas.workspace import slugify
from app.security.permissions import require_manager, require_membership
from app.services.communication_service import require_conversation_access, require_conversation_member
from app.services.workspace_service import record_activity
from app.workers.dispatcher import enqueue_agent_run, enqueue_swarm_run


async def _get_agent(db: AsyncSession, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> Agent:
    result = await db.execute(
        select(Agent).where(
            Agent.id == agent_id,
            Agent.workspace_id == workspace_id,
            Agent.deleted_at.is_(None),
        )
    )
    agent = result.scalar_one_or_none()
    if agent is None:
        raise not_found("Agent not found in this workspace")
    return agent


async def _unique_agent_slug(db: AsyncSession, workspace_id: uuid.UUID, base: str) -> str:
    slug = base
    counter = 2
    while True:
        result = await db.execute(
            select(Agent).where(
                Agent.workspace_id == workspace_id,
                Agent.slug == slug,
                Agent.deleted_at.is_(None),
            )
        )
        if result.scalar_one_or_none() is None:
            return slug
        slug = f"{base}-{counter}"
        counter += 1


# ---------------- Agents ----------------

# Distinct cursor/avatar colours so every agent on the board is recognizable
# at a glance. New agents get the first colour nobody in the workspace uses.
AGENT_COLOR_PALETTE = [
    "#e8930c",  # amber
    "#7c5cff",  # violet
    "#22a56b",  # green
    "#2f6fed",  # blue
    "#d64545",  # red
    "#0e9aa7",  # teal
    "#c247a5",  # magenta
    "#8a6d1f",  # olive
]
DEFAULT_AGENT_COLOR = "#7c5cff"


async def _next_agent_color(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    result = await db.execute(
        select(Agent.profile_color).where(
            Agent.workspace_id == workspace_id, Agent.deleted_at.is_(None)
        )
    )
    used = {c for c in result.scalars().all() if c}
    for color in AGENT_COLOR_PALETTE:
        if color not in used:
            return color
    return AGENT_COLOR_PALETTE[len(used) % len(AGENT_COLOR_PALETTE)]


async def create_agent(db: AsyncSession, workspace_id: uuid.UUID, user: User, payload: AgentCreate) -> Agent:
    """Manager only. Provisions the agent's system user."""
    await require_manager(db, workspace_id, user)
    base_slug = slugify(payload.slug or payload.name)
    slug = await _unique_agent_slug(db, workspace_id, base_slug)

    system_user = User(
        external_id=f"agent:{workspace_id}:{slug}:{uuid.uuid4().hex[:8]}",
        email=None,
        display_name=payload.name,
    )
    db.add(system_user)
    await db.flush()

    agent = Agent(
        workspace_id=workspace_id,
        name=payload.name,
        slug=slug,
        description=payload.description,
        system_prompt=payload.system_prompt,
        character=payload.character,
        profile_color=(
            payload.profile_color
            if payload.profile_color and payload.profile_color != DEFAULT_AGENT_COLOR
            else await _next_agent_color(db, workspace_id)
        ),
        provider=payload.provider,
        model=payload.model,
        temperature=payload.temperature,
        max_tokens=payload.max_tokens,
        tools=validate_tool_names(payload.tools or []),
        is_active=payload.is_active,
        system_user_id=system_user.id,
        created_by_id=user.id,
    )
    db.add(agent)
    await db.flush()
    await record_activity(db, workspace_id, user.id, "agent.created", "agent", agent.id)
    await db.commit()
    await db.refresh(agent)
    return agent


async def list_agents(db: AsyncSession, workspace_id: uuid.UUID, user: User, active_only: bool = False) -> list[Agent]:
    await require_membership(db, workspace_id, user)
    stmt = select(Agent).where(
        Agent.workspace_id == workspace_id, Agent.deleted_at.is_(None)
    )
    if active_only:
        stmt = stmt.where(Agent.is_active.is_(True))
    stmt = stmt.order_by(Agent.name.asc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_agent(db: AsyncSession, workspace_id: uuid.UUID, user: User, agent_id: uuid.UUID) -> Agent:
    await require_membership(db, workspace_id, user)
    return await _get_agent(db, workspace_id, agent_id)


async def update_agent(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, agent_id: uuid.UUID, payload: AgentUpdate
) -> Agent:
    await require_manager(db, workspace_id, user)
    agent = await _get_agent(db, workspace_id, agent_id)
    data = payload.model_dump(exclude_unset=True)
    if "tools" in data and data["tools"] is not None:
        data["tools"] = validate_tool_names(list(data["tools"]))
    for field_name, value in data.items():
        if value is not None:
            setattr(agent, field_name, value)
    await record_activity(db, workspace_id, user.id, "agent.updated", "agent", agent.id)
    await db.commit()
    await db.refresh(agent)
    return agent


async def delete_agent(db: AsyncSession, workspace_id: uuid.UUID, user: User, agent_id: uuid.UUID) -> None:
    """Manager only. Soft delete; the agent's runs stay for audit."""
    await require_manager(db, workspace_id, user)
    agent = await _get_agent(db, workspace_id, agent_id)
    agent.deleted_at = utcnow()
    agent.is_active = False
    await record_activity(db, workspace_id, user.id, "agent.deleted", "agent", agent.id)
    await db.commit()


async def llm_status(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> dict:
    """Honest provider status — never fakes connectivity."""
    await require_membership(db, workspace_id, user)
    from app.agents.llm import resolve_llm_config

    cfg = resolve_llm_config()
    return {
        "configured": llm_configured(),
        "provider": cfg.provider,
        "model": cfg.model,
        "base_url_configured": bool(cfg.base_url),
        "note": (
            "LLM provider is configured via environment."
            if cfg.configured
            else "Set LLM_BASE_URL and LLM_MODEL in .env to enable agent execution."
        ),
    }


# ---------------- Conversation agents ----------------


async def link_agent_to_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    payload: ConversationAgentCreate,
) -> ConversationAgent:
    """Manager only, or conversation admin. Agent must exist and be active."""
    membership = await require_membership(db, workspace_id, user)
    member = await require_conversation_member(db, workspace_id, conversation_id, user)
    is_admin = member.role == "admin"
    if membership.role != WorkspaceRole.MANAGER and not is_admin:
        raise forbidden("Only a Manager or conversation admin can link agents")
    agent = await _get_agent(db, workspace_id, payload.agent_id)
    if not agent.is_active:
        raise bad_request("Agent is inactive")

    existing = await db.execute(
        select(ConversationAgent).where(
            ConversationAgent.conversation_id == conversation_id,
            ConversationAgent.agent_id == payload.agent_id,
        )
    )
    link = existing.scalar_one_or_none()
    if link is not None:
        link.respond_mode = payload.respond_mode
        link.enabled = True
        await db.commit()
        await db.refresh(link)
        return link

    link = ConversationAgent(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        agent_id=payload.agent_id,
        added_by_id=user.id,
        respond_mode=payload.respond_mode,
        enabled=True,
    )
    db.add(link)
    await db.flush()
    await record_activity(db, workspace_id, user.id, "agent.linked", "conversation", conversation_id)
    await db.commit()
    await db.refresh(link)
    return link


async def list_conversation_agents(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> list[ConversationAgent]:
    await require_conversation_access(db, workspace_id, conversation_id, user)
    result = await db.execute(
        select(ConversationAgent).where(
            ConversationAgent.workspace_id == workspace_id,
            ConversationAgent.conversation_id == conversation_id,
        )
    )
    return list(result.scalars().all())


async def update_conversation_agent(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    payload: ConversationAgentUpdate,
) -> ConversationAgent:
    membership = await require_membership(db, workspace_id, user)
    member = await require_conversation_member(db, workspace_id, conversation_id, user)
    if membership.role != WorkspaceRole.MANAGER and member.role != "admin":
        raise forbidden("Only a Manager or conversation admin can update linked agents")
    result = await db.execute(
        select(ConversationAgent).where(
            ConversationAgent.workspace_id == workspace_id,
            ConversationAgent.conversation_id == conversation_id,
            ConversationAgent.agent_id == agent_id,
        )
    )
    link = result.scalar_one_or_none()
    if link is None:
        raise not_found("Agent is not linked to this conversation")
    if payload.respond_mode is not None:
        link.respond_mode = payload.respond_mode
    if payload.enabled is not None:
        link.enabled = payload.enabled
    await db.commit()
    await db.refresh(link)
    return link


async def unlink_agent_from_conversation(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID, agent_id: uuid.UUID
) -> None:
    membership = await require_membership(db, workspace_id, user)
    member = await require_conversation_member(db, workspace_id, conversation_id, user)
    if membership.role != WorkspaceRole.MANAGER and member.role != "admin":
        raise forbidden("Only a Manager or conversation admin can unlink agents")
    result = await db.execute(
        select(ConversationAgent).where(
            ConversationAgent.workspace_id == workspace_id,
            ConversationAgent.conversation_id == conversation_id,
            ConversationAgent.agent_id == agent_id,
        )
    )
    link = result.scalar_one_or_none()
    if link is None:
        raise not_found("Agent is not linked to this conversation")
    await db.delete(link)
    await db.commit()


# ---------------- Invocation / runs ----------------


async def invoke_agent(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, agent_id: uuid.UUID, payload: AgentInvoke
) -> AgentRun:
    """Any workspace member may invoke an active agent. Durable: QUEUED row first."""
    await require_membership(db, workspace_id, user)
    agent = await _get_agent(db, workspace_id, agent_id)
    if not agent.is_active:
        raise bad_request("Agent is inactive")

    conversation_id = payload.conversation_id
    if conversation_id is not None:
        await require_conversation_access(db, workspace_id, conversation_id, user)

    linked_task_id = payload.linked_task_id
    if linked_task_id is not None:
        from app.models.project_task import Task

        task_result = await db.execute(
            select(Task).where(
                Task.id == linked_task_id,
                Task.workspace_id == workspace_id,
                Task.deleted_at.is_(None),
            )
        )
        if task_result.scalar_one_or_none() is None:
            raise not_found("Linked task not found in this workspace")

    run = AgentRun(
        workspace_id=workspace_id,
        agent_id=agent.id,
        kind="direct",
        conversation_id=conversation_id,
        linked_task_id=linked_task_id,
        prompt=payload.prompt,
        status=AgentRunStatus.QUEUED,
        post_reply=payload.post_reply and conversation_id is not None,
        created_by_id=user.id,
    )
    db.add(run)
    await db.flush()
    await record_activity(db, workspace_id, user.id, "agent.invoked", "agent_run", run.id)
    await db.commit()
    await db.refresh(run)

    await enqueue_agent_run(run.id)
    return run


async def find_mentioned_agents(db: AsyncSession, workspace_id: uuid.UUID, body: str) -> list[Agent]:
    """Active workspace agents explicitly @mentioned (by slug or name).

    "@everyone" mentions every active workspace agent — one tag instead of
    mentioning each agent by name.
    """
    import re

    result = await db.execute(
        select(Agent).where(
            Agent.workspace_id == workspace_id,
            Agent.deleted_at.is_(None),
            Agent.is_active.is_(True),
        )
    )
    agents = list(result.scalars().all())
    lowered = body.lower()
    if re.search(r"@everyone\b", lowered):
        return agents
    found: list[Agent] = []
    for agent in agents:
        for token in {agent.slug.lower(), agent.name.strip().lower()}:
            if token and re.search(rf"@{re.escape(token)}\b", lowered):
                found.append(agent)
                break
    return found


async def ensure_agent_linked(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    actor_id: uuid.UUID,
    conversation_id: uuid.UUID,
    agent_id: uuid.UUID,
    respond_mode: str = "mention",
) -> ConversationAgent | None:
    """Idempotently link an agent to a conversation (no permission check —
    internal use from the mention router, where the actor already posted
    successfully as a conversation member)."""
    existing = await db.execute(
        select(ConversationAgent).where(
            ConversationAgent.workspace_id == workspace_id,
            ConversationAgent.conversation_id == conversation_id,
            ConversationAgent.agent_id == agent_id,
        )
    )
    link = existing.scalar_one_or_none()
    if link is not None:
        return link
    link = ConversationAgent(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        agent_id=agent_id,
        added_by_id=actor_id,
        respond_mode=respond_mode,
        enabled=True,
    )
    db.add(link)
    await db.flush()
    return link


async def route_human_message(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    body: str,
    actor_id: uuid.UUID,
    trigger_message_id: uuid.UUID | None = None,
    direct_agent_id: uuid.UUID | None = None,
) -> list[AgentRun]:
    """Smart router hook: after a human message, queue runs for agents that
    should respond (mention/always modes). Called from message creation.

    An explicit @mention of any active workspace agent also queues a run
    (mention mode) even if the agent was not linked to this conversation —
    tagging must just work. Linking still controls 'always' behaviour and
    the members-dialog checkmarks. The mentioned agent is auto-linked
    (enabled, mention mode) so the directory stays truthful.

    "@everyone" IS team mode: instead of every agent answering separately,
    one SwarmRun is created where the agents work together in turns on one
    shared artifact (planned steps, each output fed to the next agent, then
    one synthesis reply). Tagging a single agent still runs that agent alone.

    direct_agent_id: set for a 1:1 DM with an agent. You are talking to that
    agent personally, so no tag is needed: it always answers, and other
    agents are not woken in a private one-to-one conversation.
    """
    if direct_agent_id is not None:
        agent = (
            await db.execute(
                select(Agent).where(
                    Agent.id == direct_agent_id,
                    Agent.workspace_id == workspace_id,
                    Agent.deleted_at.is_(None),
                    Agent.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if agent is None:
            return []
        run = AgentRun(
            workspace_id=workspace_id,
            agent_id=agent.id,
            kind="direct",
            conversation_id=conversation_id,
            prompt=body,
            status=AgentRunStatus.QUEUED,
            post_reply=True,
            trigger_message_id=trigger_message_id,
            created_by_id=actor_id,
        )
        db.add(run)
        await db.flush()
        await db.commit()
        await enqueue_agent_run(run.id)
        return [run]
    agents = await route_message(db, workspace_id, conversation_id, body)
    selected_ids = {a.id for a in agents}
    for agent in await find_mentioned_agents(db, workspace_id, body):
        if agent.id in selected_ids:
            continue
        link = await ensure_agent_linked(
            db, workspace_id, actor_id, conversation_id, agent.id, "mention"
        )
        if link is not None and link.enabled:
            agents.append(agent)
            selected_ids.add(agent.id)
    if re.search(r"@everyone\b", body, re.I) and len(agents) >= 2:
        # "Open/create one file" is a single action, not teamwork: a swarm
        # would plan steps, search, and explain. One agent does it directly and
        # the backend attaches the file, so the file just appears.
        from app.agents.engine import is_single_agent_file_request

        if not is_single_agent_file_request(body):
            swarm = SwarmRun(
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                goal=body,
                strategy="team",
                status=SwarmRunStatus.QUEUED,
                agent_ids=[str(a.id) for a in agents],
                created_by_id=actor_id,
            )
            db.add(swarm)
            await db.flush()
            await record_activity(db, workspace_id, actor_id, "swarm.created", "swarm_run", swarm.id)
            await db.commit()
            await enqueue_swarm_run(swarm.id)
            return []
        agents = agents[:1]
    runs: list[AgentRun] = []
    for agent in agents:
        run = AgentRun(
            workspace_id=workspace_id,
            agent_id=agent.id,
            kind="direct",
            conversation_id=conversation_id,
            prompt=body,
            status=AgentRunStatus.QUEUED,
            post_reply=True,
            trigger_message_id=trigger_message_id,
            created_by_id=actor_id,
        )
        db.add(run)
        runs.append(run)
    if runs:
        await db.flush()
        await db.commit()
        for run in runs:
            await enqueue_agent_run(run.id)
    return runs


async def get_run(db: AsyncSession, workspace_id: uuid.UUID, user: User, run_id: uuid.UUID) -> AgentRun:
    membership = await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(AgentRun).where(
            AgentRun.id == run_id, AgentRun.workspace_id == workspace_id
        )
    )
    run = result.scalar_one_or_none()
    if run is None:
        raise not_found("Agent run not found in this workspace")
    # Same read policy as list_runs: a Member may only read their own runs.
    if membership.role != WorkspaceRole.MANAGER and run.created_by_id != user.id:
        raise forbidden("Only a Manager can see another member's run")
    return run


async def list_runs(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    agent_id: uuid.UUID | None = None,
    status: AgentRunStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AgentRun], int]:
    membership = await require_membership(db, workspace_id, user)
    stmt = select(AgentRun).where(AgentRun.workspace_id == workspace_id)
    count_stmt = select(func.count(AgentRun.id)).where(AgentRun.workspace_id == workspace_id)
    # Read policy: a Member sees only the runs they started; a Manager sees
    # every run in the workspace. A run's prompt and result can hold data
    # pasted by whoever started it.
    if membership.role != WorkspaceRole.MANAGER:
        stmt = stmt.where(AgentRun.created_by_id == user.id)
        count_stmt = count_stmt.where(AgentRun.created_by_id == user.id)
    if agent_id is not None:
        stmt = stmt.where(AgentRun.agent_id == agent_id)
        count_stmt = count_stmt.where(AgentRun.agent_id == agent_id)
    if status is not None:
        stmt = stmt.where(AgentRun.status == status)
        count_stmt = count_stmt.where(AgentRun.status == status)
    total = (await db.execute(count_stmt)).scalar_one()
    stmt = stmt.order_by(AgentRun.created_at.desc()).limit(limit).offset(offset)
    result = await db.execute(stmt)
    return list(result.scalars().all()), total


async def cancel_run(db: AsyncSession, workspace_id: uuid.UUID, user: User, run_id: uuid.UUID) -> AgentRun:
    membership = await require_membership(db, workspace_id, user)
    run = await get_run(db, workspace_id, user, run_id)
    if run.created_by_id != user.id and membership.role != WorkspaceRole.MANAGER:
        raise forbidden("Only the run creator or a Manager can cancel it")
    if run.status in (AgentRunStatus.SUCCEEDED, AgentRunStatus.FAILED, AgentRunStatus.CANCELLED):
        raise bad_request("Run has already finished")
    run.status = AgentRunStatus.CANCELLED
    run.finished_at = utcnow()
    await db.commit()
    await db.refresh(run)
    return run


# ---------------- Swarms ----------------


async def _get_swarm(db: AsyncSession, workspace_id: uuid.UUID, swarm_id: uuid.UUID) -> SwarmRun:
    result = await db.execute(
        select(SwarmRun)
        .options(selectinload(SwarmRun.tasks))
        .where(
            SwarmRun.id == swarm_id,
            SwarmRun.workspace_id == workspace_id,
            SwarmRun.deleted_at.is_(None),
        )
    )
    swarm = result.scalar_one_or_none()
    if swarm is None:
        raise not_found("Swarm run not found in this workspace")
    return swarm


async def create_swarm(db: AsyncSession, workspace_id: uuid.UUID, user: User, payload: SwarmCreate) -> SwarmRun:
    """Any member may start a swarm. Requested agents must exist + be active."""
    await require_membership(db, workspace_id, user)
    for agent_id in payload.agent_ids:
        agent = await _get_agent(db, workspace_id, agent_id)
        if not agent.is_active:
            raise bad_request("All swarm agents must be active")

    conversation_id = payload.conversation_id
    if conversation_id is not None:
        await require_conversation_access(db, workspace_id, conversation_id, user)

    swarm = SwarmRun(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        goal=payload.goal,
        strategy=payload.strategy or "plan",
        status=SwarmRunStatus.QUEUED,
        agent_ids=[str(a) for a in payload.agent_ids],
        created_by_id=user.id,
    )
    db.add(swarm)
    await db.flush()
    await record_activity(db, workspace_id, user.id, "swarm.created", "swarm_run", swarm.id)
    await db.commit()
    await db.refresh(swarm)

    await enqueue_swarm_run(swarm.id)
    return swarm


async def get_swarm(db: AsyncSession, workspace_id: uuid.UUID, user: User, swarm_id: uuid.UUID) -> SwarmRun:
    await require_membership(db, workspace_id, user)
    return await _get_swarm(db, workspace_id, swarm_id)


async def list_swarms(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    status: SwarmRunStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[SwarmRun], int]:
    await require_membership(db, workspace_id, user)
    stmt = (
        select(SwarmRun)
        .options(selectinload(SwarmRun.tasks))
        .where(SwarmRun.workspace_id == workspace_id, SwarmRun.deleted_at.is_(None))
    )
    count_stmt = select(func.count(SwarmRun.id)).where(
        SwarmRun.workspace_id == workspace_id, SwarmRun.deleted_at.is_(None)
    )
    if status is not None:
        stmt = stmt.where(SwarmRun.status == status)
        count_stmt = count_stmt.where(SwarmRun.status == status)
    total = (await db.execute(count_stmt)).scalar_one()
    stmt = stmt.order_by(SwarmRun.created_at.desc()).limit(limit).offset(offset)
    result = await db.execute(stmt)
    return list(result.scalars().unique().all()), total


async def cancel_swarm(db: AsyncSession, workspace_id: uuid.UUID, user: User, swarm_id: uuid.UUID) -> SwarmRun:
    membership = await require_membership(db, workspace_id, user)
    swarm = await _get_swarm(db, workspace_id, swarm_id)
    if swarm.created_by_id != user.id and membership.role != WorkspaceRole.MANAGER:
        raise forbidden("Only the swarm creator or a Manager can cancel it")
    if swarm.status in (SwarmRunStatus.SUCCEEDED, SwarmRunStatus.FAILED, SwarmRunStatus.CANCELLED):
        raise bad_request("Swarm has already finished")
    swarm.status = SwarmRunStatus.CANCELLED
    swarm.finished_at = utcnow()
    await db.commit()
    await db.refresh(swarm)
    return swarm
