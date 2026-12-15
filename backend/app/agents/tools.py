"""Built-in agent tools (Phase 5).

Tools are plain async functions the engine offers to the LLM. An agent can
only call tools listed in Agent.tools — enforcement happens here, not in the
prompt. Tools operate on real workspace data (Phase 3 tasks). Phase 6 will
add knowledge-search tools backed by the Company Brain.
"""
from __future__ import annotations

import json
import uuid

from sqlalchemy import select

from app.database.base import utcnow
from app.models.project_task import Task, TaskPriority, TaskStatus

TOOL_SCHEMAS: dict[str, dict] = {
    "list_tasks": {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "List tasks in this workspace, optionally filtered by status.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["todo", "in_progress", "done", "cancelled"],
                        "description": "Only return tasks with this status.",
                    }
                },
            },
        },
    },
    "create_task": {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "Create a new task in this workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Task title."},
                    "description": {"type": "string", "description": "Optional longer description."},
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "urgent"],
                    },
                },
                "required": ["title"],
            },
        },
    },
    "update_task_status": {
        "type": "function",
        "function": {
            "name": "update_task_status",
            "description": "Change a task's status by id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Task UUID."},
                    "status": {
                        "type": "string",
                        "enum": ["todo", "in_progress", "done", "cancelled"],
                    },
                },
                "required": ["task_id", "status"],
            },
        },
    },
    # ---- Agent computer (Phase 12): drive this agent's own cloud browser ----
    "browser_navigate": {
        "type": "function",
        "function": {
            "name": "browser_navigate",
            "description": "Open a URL on your own cloud computer/browser and read the page (title, text, links, buttons, inputs). Use this first when a task needs the web. Only http/https public sites.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full URL or domain to open, e.g. https://example.com or example.com"},
                },
                "required": ["url"],
            },
        },
    },
    "browser_read": {
        "type": "function",
        "function": {
            "name": "browser_read",
            "description": "Read the current page on your computer: title, visible text, links, buttons and form inputs with hints for selectors.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    "browser_click": {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Click an element on your computer by CSS selector (e.g. a[href*='products'], button.submit, #id). Returns the page after the click.",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string", "description": "CSS selector of the element to click"},
                },
                "required": ["selector"],
            },
        },
    },
    "browser_type": {
        "type": "function",
        "function": {
            "name": "browser_type",
            "description": "Type text into an input/textarea on your computer by CSS selector. Set submit=true to submit its form (e.g. run a search).",
            "parameters": {
                "type": "object",
                "properties": {
                    "selector": {"type": "string", "description": "CSS selector of the input"},
                    "text": {"type": "string", "description": "Text to fill in"},
                    "submit": {"type": "boolean", "description": "Submit the form after typing"},
                },
                "required": ["selector", "text"],
            },
        },
    },
    "browser_screenshot": {
        "type": "function",
        "function": {
            "name": "browser_screenshot",
            "description": "Take a screenshot of your computer screen. The image is saved as a PNG file attached to your reply so the user can see it.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    "browser_wait": {
        "type": "function",
        "function": {
            "name": "browser_wait",
            "description": "Wait a few seconds on your computer for a page to finish loading, then keep going.",
            "parameters": {
                "type": "object",
                "properties": {
                    "seconds": {"type": "number", "description": "Seconds to wait (max 20)"},
                },
            },
        },
    },
}

COMPUTER_TOOL_NAMES = ["browser_navigate", "browser_read", "browser_click", "browser_type", "browser_screenshot", "browser_wait"]

ALL_TOOL_NAMES = sorted(TOOL_SCHEMAS)


def validate_tool_names(names: list[str]) -> list[str]:
    unknown = [n for n in names if n not in TOOL_SCHEMAS]
    if unknown:
        raise ValueError(f"Unknown tools: {', '.join(unknown)}. Known tools: {', '.join(ALL_TOOL_NAMES)}")
    # Dedupe, preserve order.
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def tool_schemas_for(names: list[str]) -> list[dict]:
    return [TOOL_SCHEMAS[n] for n in names if n in TOOL_SCHEMAS]


class ToolContext:
    def __init__(self, db, workspace_id: uuid.UUID, actor_id: uuid.UUID, agent_id: uuid.UUID | None = None):
        self.db = db
        self.workspace_id = workspace_id
        self.actor_id = actor_id  # the human who triggered the run
        self.agent_id = agent_id  # the agent executing (for its own computer)


async def execute_tool(ctx: ToolContext, name: str, arguments_json: str) -> str:
    """Run one tool call and return its result as a JSON string for the LLM."""
    try:
        args = json.loads(arguments_json or "{}")
    except json.JSONDecodeError:
        return json.dumps({"error": "tool arguments were not valid JSON"})
    if not isinstance(args, dict):
        return json.dumps({"error": "tool arguments must be a JSON object"})
    handler = _HANDLERS.get(name)
    if handler is None:
        return json.dumps({"error": f"unknown tool: {name}"})
    try:
        result = await handler(ctx, args)
    except Exception as exc:  # tool errors go back to the model, not a crash
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})
    return json.dumps(result, default=str)


async def _list_tasks(ctx: ToolContext, args: dict) -> dict:
    stmt = (
        select(Task)
        .where(Task.workspace_id == ctx.workspace_id, Task.deleted_at.is_(None))
        .order_by(Task.created_at.desc())
        .limit(50)
    )
    status = args.get("status")
    if status:
        try:
            stmt = stmt.where(Task.status == TaskStatus(str(status)))
        except ValueError:
            return {"error": f"invalid status: {status}"}
    result = await ctx.db.execute(stmt)
    tasks = result.scalars().all()
    return {
        "tasks": [
            {
                "id": str(t.id),
                "title": t.title,
                "status": t.status.value if hasattr(t.status, "value") else str(t.status),
                "priority": t.priority.value if hasattr(t.priority, "value") else str(t.priority),
            }
            for t in tasks
        ]
    }


async def _create_task(ctx: ToolContext, args: dict) -> dict:
    title = str(args.get("title") or "").strip()
    if not title:
        return {"error": "title is required"}
    priority = TaskPriority.MEDIUM
    if args.get("priority"):
        try:
            priority = TaskPriority(str(args["priority"]))
        except ValueError:
            return {"error": f"invalid priority: {args['priority']}"}
    task = Task(
        workspace_id=ctx.workspace_id,
        title=title[:300],
        description=str(args.get("description") or ""),
        priority=priority,
        created_by_id=ctx.actor_id,
    )
    ctx.db.add(task)
    await ctx.db.flush()
    return {"id": str(task.id), "title": task.title, "status": task.status.value}


async def _update_task_status(ctx: ToolContext, args: dict) -> dict:
    try:
        task_id = uuid.UUID(str(args.get("task_id") or ""))
        new_status = TaskStatus(str(args.get("status") or ""))
    except (ValueError, TypeError):
        return {"error": "task_id must be a UUID and status a valid TaskStatus"}
    result = await ctx.db.execute(
        select(Task).where(
            Task.id == task_id,
            Task.workspace_id == ctx.workspace_id,
            Task.deleted_at.is_(None),
        )
    )
    task = result.scalar_one_or_none()
    if task is None:
        return {"error": "task not found in this workspace"}
    task.status = new_status
    task.completed_at = utcnow() if new_status == TaskStatus.DONE else None
    await ctx.db.flush()
    return {"id": str(task.id), "title": task.title, "status": new_status.value}


_HANDLERS = {
    "list_tasks": _list_tasks,
    "create_task": _create_task,
    "update_task_status": _update_task_status,
}


# ---------------- agent computer tools (Phase 12) ----------------
# Each agent drives its OWN Browser Use cloud browser (provisioned in Phase
# 11, CDP URL stored Fernet-encrypted). Tools fail honestly with an error
# string when the agent has no running computer — never fake a result.

async def _agent_computer_cdp(ctx: ToolContext):
    """Return (cdp_url, error_dict).

    Auto-start: when the agent has no running computer, one is started for
    it (workspace policy permitting) instead of failing — the agent never
    has to ask a Manager to click Allow first.
    """
    from app.agents import computer_drive
    from app.models.computer import AgentComputer, AgentComputerStatus
    if ctx.agent_id is None:
        return "", {"error": "this run has no agent computer context"}
    result = await ctx.db.execute(
        select(AgentComputer).where(
            AgentComputer.workspace_id == ctx.workspace_id,
            AgentComputer.agent_id == ctx.agent_id,
        )
    )
    comp = result.scalar_one_or_none()
    needs_start = (
        comp is None
        or comp.status not in (AgentComputerStatus.ACTIVE, AgentComputerStatus.STARTING)
    )
    # A stopped/expired session has no usable CDP (cleared/expired server-side).
    if comp is not None and comp.status == AgentComputerStatus.ACTIVE and not (comp.cdp_url_encrypted or ""):
        needs_start = True
    if needs_start:
        from app.services import computer_service as svc

        comp, err = await svc.ensure_agent_computer_running(
            ctx.db, ctx.workspace_id, ctx.agent_id, ctx.actor_id
        )
        if err:
            return "", err
    if comp is None:
        return "", {"error": "your computer could not be started — try again"}
    cdp = await computer_drive.get_cdp_url(ctx.db, comp)
    if not cdp:
        return "", {"error": "your computer connection could not be read — restart it from the Computer panel"}
    return cdp, None


async def _record(ctx: ToolContext, action: str) -> None:
    try:
        from app.services.workspace_service import record_activity
        await record_activity(ctx.db, ctx.workspace_id, ctx.actor_id, action, "agent", str(ctx.agent_id or ""))
    except Exception:
        pass  # activity logging must never break the tool call


async def _browser_navigate(ctx: ToolContext, args: dict) -> dict:
    from app.agents import computer_drive
    cdp, err = await _agent_computer_cdp(ctx)
    if err:
        return err
    result = await computer_drive.browser_navigate(ctx, cdp, args)
    await _record(ctx, "agent_computer.navigate")
    return result


async def _browser_read(ctx: ToolContext, args: dict) -> dict:
    from app.agents import computer_drive
    cdp, err = await _agent_computer_cdp(ctx)
    if err:
        return err
    return await computer_drive.browser_read(ctx, cdp, args)


async def _browser_click(ctx: ToolContext, args: dict) -> dict:
    from app.agents import computer_drive
    cdp, err = await _agent_computer_cdp(ctx)
    if err:
        return err
    result = await computer_drive.browser_click(ctx, cdp, args)
    await _record(ctx, "agent_computer.click")
    return result


async def _browser_type(ctx: ToolContext, args: dict) -> dict:
    from app.agents import computer_drive
    cdp, err = await _agent_computer_cdp(ctx)
    if err:
        return err
    result = await computer_drive.browser_type(ctx, cdp, args)
    await _record(ctx, "agent_computer.type")
    return result


async def _browser_screenshot(ctx: ToolContext, args: dict) -> dict:
    from app.agents import computer_drive
    cdp, err = await _agent_computer_cdp(ctx)
    if err:
        return err
    png, page_url = await computer_drive.browser_screenshot(ctx, cdp, args)
    # Stash on ctx; the engine attaches it after the run succeeds.
    stash = getattr(ctx, "pending_screenshots", None)
    if stash is None:
        stash = []
        ctx.pending_screenshots = stash  # type: ignore[attr-defined]
    stash.append((png, page_url))
    await _record(ctx, "agent_computer.screenshot")
    n = len(stash)
    name = f"screenshot-{n}.png" if n > 1 else "screenshot.png"
    return {"ok": True, "screenshot_saved": name, "page_url": page_url[:300]}


async def _browser_wait(ctx: ToolContext, args: dict) -> dict:
    from app.agents import computer_drive
    return await computer_drive.browser_wait(ctx, "", args)


_HANDLERS.update({
    "browser_navigate": _browser_navigate,
    "browser_read": _browser_read,
    "browser_click": _browser_click,
    "browser_type": _browser_type,
    "browser_screenshot": _browser_screenshot,
    "browser_wait": _browser_wait,
})
