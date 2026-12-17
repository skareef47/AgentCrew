"""Swarm orchestration (Phase 5): real multi-agent execution.

A SwarmRun decomposes a goal into AgentTasks. Planning is itself an LLM call
with a strict JSON contract; every planned step then becomes its own real
AgentRun executed by the named agent (engine.py) — agents genuinely run,
their outputs feed the next steps and a final synthesis run. If the planner
cannot produce a valid plan (or no provider is configured), the swarm fails
honestly with the reason recorded. Nothing is faked or simulated.
"""
from __future__ import annotations

import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.engine import SWARM_SYNTHESIS_MARKER, execute_agent_run
from app.agents.llm import ChatMessage, LLMError, LLMNotConfigured, get_llm_client
from app.core.config import get_settings
from app.database.base import utcnow
from app.database.session import get_session_factory
from app.models.agent import (
    Agent,
    AgentRun,
    AgentRunStatus,
    AgentTask,
    AgentTaskStatus,
    SwarmRun,
    SwarmRunStatus,
)
from app.models.communication import Message
from app.websockets import presence
from app.websockets.manager import manager as ws_manager

PLANNER_SYSTEM_PROMPT = """You are the planner of a multi-agent team. Decompose the user's goal into
ordered steps. Each step is executed by exactly one agent from the available
agents list. Reply with ONLY a JSON object, no prose, in this shape:
{{"steps": [{{"agent_slug": "<slug from the list>", "title": "<short title>", "instructions": "<what this agent must do>"}}]}}
Rules: use only slugs from the available list; at most {max_steps} steps; each
step should build on previous results; keep titles short. Use the FEWEST steps
that get the job done (2 or 3 is typical) and give each agent a different
responsibility; merge anything trivial into a neighbouring step.
The steps run in order and each agent sees the previous steps' outputs, so plan
them as one team working on ONE shared artifact: early steps outline/structure,
middle steps write the real content, the last step completes and checks it.
Do not repeat the same work in two steps."""


async def _broadcast_swarm(db: AsyncSession, swarm: SwarmRun) -> None:
    event = {
        "type": "swarm_run",
        "action": swarm.status.value,
        "swarm_run_id": str(swarm.id),
        "workspace_id": str(swarm.workspace_id),
        "conversation_id": str(swarm.conversation_id) if swarm.conversation_id else None,
        "goal": swarm.goal[:500],
        "agent_ids": list(swarm.agent_ids or []),
        "result": swarm.result,
        "error": swarm.error,
    }
    if swarm.conversation_id is not None:
        await ws_manager.broadcast_conversation(swarm.workspace_id, swarm.conversation_id, event)
    await presence.publish_event(str(swarm.workspace_id), event)


async def _broadcast_swarm_step(
    swarm: SwarmRun,
    agent: Agent,
    *,
    title: str,
    instructions: str,
    order_index: int,
    status: str,
    run_id: uuid.UUID | None,
    task_id: uuid.UUID | None = None,
) -> None:
    """Live board update: agent A is now doing step N (its own name/colour)."""
    if swarm.conversation_id is None:
        return
    event = {
        "type": "swarm_step",
        "swarm_run_id": str(swarm.id),
        "conversation_id": str(swarm.conversation_id),
        "task_id": str(task_id) if task_id else None,
        "run_id": str(run_id) if run_id else None,
        "agent_id": str(agent.id),
        "agent_name": agent.name,
        "agent_color": agent.profile_color or "#7c5cff",
        "title": title,
        "instructions": instructions[:500],
        "order_index": order_index,
        "status": status,
        "at": utcnow().isoformat(),
    }
    await ws_manager.broadcast_conversation(swarm.workspace_id, swarm.conversation_id, event)
    await presence.publish_event(str(swarm.workspace_id), event)


def _user_request(goal: str) -> str:
    """The user's words from a swarm goal (the whole goal is the message body)."""
    import re

    t = re.sub(r"@[\w.-]+", " ", goal or "")
    t = re.sub(r"\s+", " ", t).strip()
    return t or (goal or "").strip()


def _parse_plan(text: str, valid_slugs: set[str], max_steps: int) -> list[dict]:
    """Validate planner output. Raises ValueError with a human-readable reason."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"planner did not return JSON: {exc}") from exc
    steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, list) or not steps:
        raise ValueError("planner returned no steps")
    valid: list[dict] = []
    for step in steps[:max_steps]:
        if not isinstance(step, dict):
            continue
        slug = str(step.get("agent_slug") or "").strip()
        instructions = str(step.get("instructions") or "").strip()
        if slug not in valid_slugs or not instructions:
            continue
        title = str(step.get("title") or instructions[:80]).strip()[:300]
        valid.append({"agent_slug": slug, "title": title, "instructions": instructions})
    if not valid:
        raise ValueError("planner returned no steps using the available agents")
    return valid


async def execute_swarm_run(db: AsyncSession, swarm_run_id: uuid.UUID) -> SwarmRun:
    """Execute one queued SwarmRun end-to-end. Every step is a real AgentRun."""
    result = await db.execute(select(SwarmRun).where(SwarmRun.id == swarm_run_id))
    swarm = result.scalar_one_or_none()
    if swarm is None:
        raise LookupError(f"swarm run {swarm_run_id} not found")
    if swarm.status == SwarmRunStatus.CANCELLED:
        return swarm

    # Resolve candidate agents: explicitly requested ids, else all active.
    if swarm.agent_ids:
        ids = [uuid.UUID(str(a)) for a in swarm.agent_ids]
        agent_result = await db.execute(
            select(Agent).where(
                Agent.id.in_(ids),
                Agent.workspace_id == swarm.workspace_id,
                Agent.deleted_at.is_(None),
                Agent.is_active.is_(True),
            )
        )
    else:
        agent_result = await db.execute(
            select(Agent).where(
                Agent.workspace_id == swarm.workspace_id,
                Agent.deleted_at.is_(None),
                Agent.is_active.is_(True),
            )
        )
    agents = list(agent_result.scalars().all())
    agents_by_slug = {a.slug: a for a in agents}

    swarm.status = SwarmRunStatus.RUNNING
    swarm.started_at = utcnow()
    await db.commit()
    await _broadcast_swarm(db, swarm)

    settings = get_settings()
    system_prompt = PLANNER_SYSTEM_PROMPT.format(max_steps=settings.swarm_max_steps)
    agent_catalog = "\n".join(
        f"- {a.slug} ({a.name}): {a.description}" for a in sorted(agents, key=lambda x: x.slug)
    )
    planner_messages = [
        ChatMessage(role="system", content=system_prompt),
        ChatMessage(
            role="user",
            content=f"Goal:\n{swarm.goal}\n\nAvailable agents:\n{agent_catalog or '(none)'}",
        ),
    ]

    client = get_llm_client()
    try:
        planner_result = await client.chat(planner_messages, temperature=0.2, max_tokens=2048)
        steps = _parse_plan(planner_result.message.content or "", set(agents_by_slug), settings.swarm_max_steps)
    except LLMNotConfigured as exc:
        swarm.status = SwarmRunStatus.FAILED
        swarm.error = f"Planning failed: {exc}"
        swarm.finished_at = utcnow()
        await db.commit()
        await _broadcast_swarm(db, swarm)
        return swarm
    except (LLMError, ValueError) as exc:
        swarm.status = SwarmRunStatus.FAILED
        swarm.error = f"Planning failed: {exc}"
        swarm.finished_at = utcnow()
        await db.commit()
        await _broadcast_swarm(db, swarm)
        return swarm

    # Persist the plan as AgentTasks, one per step.
    task_rows: list[AgentTask] = []
    for index, step in enumerate(steps):
        task = AgentTask(
            workspace_id=swarm.workspace_id,
            swarm_run_id=swarm.id,
            agent_id=agents_by_slug[step["agent_slug"]].id,
            title=step["title"],
            instructions=step["instructions"],
            order_index=index,
        )
        db.add(task)
        task_rows.append(task)
    await db.flush()
    await db.commit()

    # Execute steps sequentially; each step's output feeds the next prompt.
    prior_outputs: list[str] = []
    any_failed = False
    for task in task_rows:
        agent = agents_by_slug[[s for s in agents if s.id == task.agent_id][0].slug]
        prompt_parts = [
            # The panel shows this first line: the user's request alone, not
            # the planner's step brief (that is only for the agent).
            f"Swarm goal: {_user_request(swarm.goal)}\n",
            f"Your step ({task.order_index + 1}): {task.title}",
            task.instructions,
        ]
        if prior_outputs:
            # Only the most recent results are passed on: the team works on one
            # artifact, so the latest step already contains the earlier work.
            # Full history would make every later prompt (and call) slower.
            recent = prior_outputs[-2:]
            prompt_parts.append("Results from previous steps:\n" + "\n\n".join(recent))
        run = AgentRun(
            workspace_id=swarm.workspace_id,
            agent_id=agent.id,
            kind="swarm_step",
            conversation_id=swarm.conversation_id,
            swarm_run_id=swarm.id,
            agent_task_id=task.id,
            prompt="\n\n".join(prompt_parts),
            post_reply=False,
            created_by_id=swarm.created_by_id,
        )
        db.add(run)
        await db.flush()
        await db.commit()

        task.status = AgentTaskStatus.RUNNING
        task.started_at = utcnow()
        task.run_id = run.id
        await db.commit()
        await _broadcast_swarm_step(
            swarm,
            agent,
            title=task.title,
            instructions=task.instructions,
            order_index=task.order_index,
            status=task.status.value,
            run_id=run.id,
            task_id=task.id,
        )

        executed = await execute_agent_run(db, run.id)
        # One retry for a transient provider failure (connection reset,
        # timeout) so one flaky step does not sink the team's artifact.
        if executed.status != AgentRunStatus.SUCCEEDED and "unreachable" in (executed.error or ""):
            retry_run = AgentRun(
                workspace_id=swarm.workspace_id,
                agent_id=agent.id,
                kind="swarm_step",
                conversation_id=swarm.conversation_id,
                swarm_run_id=swarm.id,
                agent_task_id=task.id,
                prompt="\n\n".join(prompt_parts),
                post_reply=False,
                created_by_id=swarm.created_by_id,
            )
            db.add(retry_run)
            await db.flush()
            task.run_id = retry_run.id
            await db.commit()
            executed = await execute_agent_run(db, retry_run.id)
        if executed.status == AgentRunStatus.SUCCEEDED:
            task.status = AgentTaskStatus.SUCCEEDED
            task.result = executed.result
            prior_outputs.append(f"[{agent.name}] {task.title}:\n{executed.result}")
        else:
            task.status = AgentTaskStatus.FAILED
            task.error = executed.error or "agent run failed"
            any_failed = True
        task.finished_at = utcnow()
        await db.commit()

    # Synthesis: one real run that combines step outputs into the final answer.
    successful = [t for t in task_rows if t.status == AgentTaskStatus.SUCCEEDED]
    lead_agent = agents_by_slug[steps[-1]["agent_slug"]]
    if successful:
        synthesis_prompt = swarm.goal + SWARM_SYNTHESIS_MARKER + "\n\n".join(prior_outputs)
        synthesis_run = AgentRun(
            workspace_id=swarm.workspace_id,
            agent_id=lead_agent.id,
            kind="swarm_synthesis",
            conversation_id=swarm.conversation_id,
            swarm_run_id=swarm.id,
            prompt=synthesis_prompt,
            post_reply=swarm.conversation_id is not None,
            created_by_id=swarm.created_by_id,
        )
        db.add(synthesis_run)
        await db.flush()
        await db.commit()
        await _broadcast_swarm_step(
            swarm,
            lead_agent,
            title="Final answer",
            instructions="Combine the team's results into one final answer.",
            order_index=len(task_rows),
            status="running",
            run_id=synthesis_run.id,
        )
        executed = await execute_agent_run(db, synthesis_run.id)
        # One retry for a transient provider failure (connection reset,
        # timeout) before giving up on the team's combined answer.
        if executed.status != AgentRunStatus.SUCCEEDED and "unreachable" in (executed.error or ""):
            retry_run = AgentRun(
                workspace_id=swarm.workspace_id,
                agent_id=lead_agent.id,
                kind="swarm_synthesis",
                conversation_id=swarm.conversation_id,
                swarm_run_id=swarm.id,
                prompt=synthesis_prompt,
                post_reply=swarm.conversation_id is not None,
                created_by_id=swarm.created_by_id,
            )
            db.add(retry_run)
            await db.flush()
            await db.commit()
            executed = await execute_agent_run(db, retry_run.id)
        if executed.status == AgentRunStatus.SUCCEEDED:
            swarm.result = executed.result
            swarm.status = SwarmRunStatus.FAILED if any_failed else SwarmRunStatus.SUCCEEDED
            if any_failed:
                swarm.error = "Some swarm steps failed; final answer is based on completed steps only."
        else:
            # The team still did real work: keep its combined output and say
            # exactly what failed instead of discarding everything. No fake
            # run record — the lead agent simply posts the combined results.
            swarm.result = "\n\n".join(prior_outputs)
            swarm.status = SwarmRunStatus.FAILED
            swarm.error = f"Synthesis failed: {executed.error or 'unknown error'}"
            if (
                swarm.conversation_id is not None
                and lead_agent.system_user_id is not None
                and prior_outputs
            ):
                db.add(
                    Message(
                        workspace_id=swarm.workspace_id,
                        conversation_id=swarm.conversation_id,
                        author_id=lead_agent.system_user_id,
                        body="Here is what the team produced:\n\n" + "\n\n".join(prior_outputs),
                        mentions=[],
                        attachments=[],
                    )
                )
    else:
        swarm.status = SwarmRunStatus.FAILED
        swarm.error = "All swarm steps failed"

    swarm.finished_at = utcnow()
    await db.commit()
    await db.refresh(swarm)
    await _broadcast_swarm(db, swarm)
    return swarm


async def dispatch_swarm_run_async(swarm_run_id: uuid.UUID) -> None:
    """Run a queued swarm in a fresh session — used by ARQ and inline mode alike."""
    try:
        async with get_session_factory()() as db:
            await execute_swarm_run(db, swarm_run_id)
    except Exception as exc:
        # Never leave a swarm stuck in "running": record the real failure.
        async with get_session_factory()() as db:
            result = await db.execute(select(SwarmRun).where(SwarmRun.id == swarm_run_id))
            swarm = result.scalar_one_or_none()
            if swarm is not None and swarm.status in (SwarmRunStatus.QUEUED, SwarmRunStatus.RUNNING):
                swarm.status = SwarmRunStatus.FAILED
                swarm.error = f"{type(exc).__name__}: {exc}"
                swarm.finished_at = utcnow()
                await db.commit()
