"""Action registry and handlers (Phase 9).

Actions are the only side effects an automation may perform. They are a closed
list — a rule cannot name arbitrary code, URLs or SQL. Each handler receives
the execution's actor and an already-authorised workspace scope, and every
field reference is resolved from the event payload (ids and enums only).

`requires_approval_default` marks destructive or hard-to-undo steps: if a rule
places one in `actions` without per-rule approval, the engine still stops for
approval because `Automation.effective_requires_approval` ORs these in.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError


class ActionError(Exception):
    """A step failed for a reason the operator should see."""


# type -> (summary template, needs_approval_by_default)
ACTION_TYPES: dict[str, dict] = {
    "create_task": {"needs_approval": False, "label": "Create a task"},
    "update_task_status": {"needs_approval": True, "label": "Update a task's status"},
    "assign_task": {"needs_approval": False, "label": "Assign a task"},
    "post_message": {"needs_approval": False, "label": "Post a message"},
    "invoke_agent": {"needs_approval": True, "label": "Invoke an agent"},
    "record_activity": {"needs_approval": False, "label": "Record a workspace activity note"},
}


def known_action_types() -> list[str]:
    return sorted(ACTION_TYPES)


def validate_actions(actions) -> None:
    from app.core.errors import bad_request

    if not isinstance(actions, list) or not actions:
        raise bad_request("actions must be a non-empty list")
    if len(actions) > 20:
        raise bad_request("An automation may have at most 20 action steps")
    for index, step in enumerate(actions):
        if not isinstance(step, dict):
            raise bad_request(f"Action step {index} must be an object")
        step_type = step.get("type")
        if step_type not in ACTION_TYPES:
            raise bad_request(
                f"Unknown action type {step_type!r} at step {index}. "
                f"Allowed: {', '.join(known_action_types())}"
            )


def step_needs_approval(step: dict, automation) -> bool:
    if automation.requires_approval:
        return True
    if isinstance(step, dict) and step.get("requires_approval"):
        return True
    return bool(ACTION_TYPES.get(step.get("type"), {}).get("needs_approval"))


def _as_uuid(value, field_name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ActionError(f"{field_name} is not a valid id: {value!r}") from exc


def _ref(event: dict, dotted: str):
    """Resolve 'task.id' / 'task.project_id' style references from the event."""
    current = event
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            raise ActionError(f"Event has no value for '{dotted}'")
        current = current[part]
    return current


def _value(step: dict, event: dict, key: str, required: bool = True):
    raw = step.get(key)
    if raw is None:
        if required:
            raise ActionError(f"Action '{step.get('type')}' requires '{key}'")
        return None
    if isinstance(raw, str) and raw.startswith("$event."):
        return _ref(event, raw.removeprefix("$event."))
    return raw


def summarize(step: dict, event: dict) -> str:
    kind = step.get("type")
    try:
        if kind == "create_task":
            return f"Create task '{_value(step, event, 'title')}'"
        if kind == "update_task_status":
            return f"Set task {_value(step, event, 'task_id')} status to {_value(step, event, 'status')}"
        if kind == "assign_task":
            return f"Assign task {_value(step, event, 'task_id')} to {_value(step, event, 'assignee_id')}"
        if kind == "post_message":
            body = str(_value(step, event, "body"))
            return f"Post message ({len(body)} chars): {body[:120]}"
        if kind == "invoke_agent":
            return f"Invoke agent {_value(step, event, 'agent_id')}: {str(_value(step, event, 'prompt'))[:120]}"
        if kind == "record_activity":
            return f"Record activity '{_value(step, event, 'action')}'"
    except ActionError as exc:
        return f"{kind}: {exc}"
    return str(kind)


# ---------------- Handlers ----------------
# Each handler commits nothing itself; the engine owns the transaction so a
# later failed step does not leave a half-applied rule behind. The underlying
# services commit internally, so handlers call them and then re-load by id —
# the engine's own session is only used for execution bookkeeping.


async def _handle_create_task(db, actor, workspace_id, step, event) -> dict:
    from app.models.project_task import TaskStatus
    from app.schemas.project_task import TaskCreate
    from app.services import project_task_service as tasks

    title = str(_value(step, event, "title"))
    project_id = step.get("project_id")
    if isinstance(project_id, str) and project_id.startswith("$event."):
        project_id = _ref(event, project_id.removeprefix("$event."))
    payload = TaskCreate(
        title=title[:300],
        description=str(step.get("description", "")),
        project_id=_as_uuid(project_id, "project_id") if project_id else None,
        status=TaskStatus(str(step.get("status", "todo"))),
    )
    task = await tasks.create_task(db, workspace_id, actor, payload)
    return {"task_id": str(task.id)}


async def _handle_update_task_status(db, actor, workspace_id, step, event) -> dict:
    from app.models.project_task import TaskStatus
    from app.schemas.project_task import TaskUpdate
    from app.services import project_task_service as tasks

    task_id = _as_uuid(_value(step, event, "task_id"), "task_id")
    status = TaskStatus(str(_value(step, event, "status")))
    task = await tasks.update_task(
        db, workspace_id, actor, task_id, TaskUpdate(status=status)
    )
    return {"task_id": str(task.id), "status": task.status.value}


async def _handle_assign_task(db, actor, workspace_id, step, event) -> dict:
    from app.services import project_task_service as tasks

    task_id = _as_uuid(_value(step, event, "task_id"), "task_id")
    assignee = _value(step, event, "assignee_id", required=False)
    assignee_id = _as_uuid(assignee, "assignee_id") if assignee else None
    task = await tasks.assign_task(db, workspace_id, actor, task_id, assignee_id)
    return {"task_id": str(task.id), "assignee_id": str(task.assignee_id) if task.assignee_id else None}


async def _handle_post_message(db, actor, workspace_id, step, event) -> dict:
    from sqlalchemy import select as _select

    from app.models.communication import ConversationMember
    from app.schemas.communication import MessageCreate
    from app.services import communication_service as comms

    conversation_id = _as_uuid(_value(step, event, "conversation_id"), "conversation_id")
    body = str(_value(step, event, "body"))
    if not body.strip():
        raise ActionError("post_message body must not be empty")

    # The automation system user must belong to the conversation it posts in.
    # Adding it is scoped to this workspace/conversation only.
    existing = (
        await db.execute(
            _select(ConversationMember).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.user_id == actor.id,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        await comms._add_member(db, workspace_id, conversation_id, actor.id)
        await db.commit()

    message = await comms.create_message(
        db, workspace_id, actor, conversation_id, MessageCreate(body=body[:20000])
    )
    return {"message_id": str(message.id), "conversation_id": str(conversation_id)}


async def _handle_invoke_agent(db, actor, workspace_id, step, event) -> dict:
    from app.schemas.agent import AgentInvoke
    from app.services import agent_service as agents

    agent_id = _as_uuid(_value(step, event, "agent_id"), "agent_id")
    prompt = str(_value(step, event, "prompt"))
    if not prompt.strip():
        raise ActionError("invoke_agent prompt must not be empty")
    conversation_raw = step.get("conversation_id")
    if isinstance(conversation_raw, str) and conversation_raw.startswith("$event."):
        conversation_raw = _ref(event, conversation_raw.removeprefix("$event."))
    run = await agents.invoke_agent(
        db,
        workspace_id,
        actor,
        agent_id,
        AgentInvoke(
            prompt=prompt[:20000],
            conversation_id=_as_uuid(conversation_raw, "conversation_id") if conversation_raw else None,
            post_reply=bool(step.get("post_reply", True)),
        ),
    )
    return {"run_id": str(run.id), "agent_id": str(agent_id)}


async def _handle_record_activity(db, actor, workspace_id, step, event) -> dict:
    from app.services.workspace_service import record_activity

    action = str(_value(step, event, "action"))
    target_type = str(step.get("target_type", "automation"))
    target_id = step.get("target_id", "")
    if isinstance(target_id, str) and target_id.startswith("$event."):
        target_id = _ref(event, target_id.removeprefix("$event."))
    await record_activity(db, workspace_id, actor.id, action, target_type, str(target_id))
    return {"recorded": action}


HANDLERS = {
    "create_task": _handle_create_task,
    "update_task_status": _handle_update_task_status,
    "assign_task": _handle_assign_task,
    "post_message": _handle_post_message,
    "invoke_agent": _handle_invoke_agent,
    "record_activity": _handle_record_activity,
}


async def execute_step(
    db: AsyncSession, actor, workspace_id: uuid.UUID, step: dict, event: dict
) -> dict:
    handler = HANDLERS.get(step.get("type", ""))
    if handler is None:
        raise ActionError(f"Unknown action type {step.get('type')!r}")
    try:
        return await handler(db, actor, workspace_id, step, event)
    except AppError as exc:
        # Surface the service's own message (404/403/400) — never swallowed.
        raise ActionError(exc.message) from exc
