"""The real agent execution engine (Phase 5).

run_agent_once executes one AgentRun end-to-end: builds the prompt (agent
system prompt + conversation history + task context), calls the LLM provider
through the tool loop (only tools listed on the agent), persists the result,
and optionally posts it to the conversation as the agent's system user.

This is also exactly what the ARQ worker calls — durable execution, no
faking: if no provider is configured, the run is marked FAILED with the real
reason, never silently "succeeded".
"""
from __future__ import annotations

import re
import time
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.llm import ChatMessage, LLMError, LLMNotConfigured, get_llm_client
from app.agents import boards, diagrams, documents, outputs, presentation, spreadsheet
from app.agents.tools import ALL_TOOL_NAMES, ToolContext, execute_tool, tool_schemas_for
from app.core.config import get_settings
from app.database.base import utcnow
from app.database.session import get_session_factory
from app.models.agent import Agent, AgentRun, AgentRunStatus
from app.models.communication import Message
from app.models.project_task import Task
from app.models.workspace import User
from app.websockets import presence
from app.websockets.manager import manager as ws_manager

# Kept in one place: swarm.py builds the synthesis prompt with it and the
# file-intent check below reads only what comes BEFORE it (the user's real
# request), so a stray word like "spreadsheet" in an agent's notes can never
# decide which file type the team delivers.
SWARM_SYNTHESIS_MARKER = "\n\nCombine the following agent results into one clear final answer:\n\n"

# A finished task run should say what happened, not explain it. The prompt asks
# for one line; this catches a model that still answers at length. Applied
# only to task runs (team synthesis, team steps, handoffs), never to ordinary
# chat, and only to a success whose text is long.
TERSE_REPLY_MAX_CHARS = 240
TERSE_RUN_KINDS = ("swarm_synthesis", "swarm_step", "handoff")


def _terse_completion(text: str, succeeded: bool) -> str:
    """Cut a long success reply down to its first sentence(s)."""
    if not succeeded:
        return text
    t = (text or "").strip()
    if len(t) <= TERSE_REPLY_MAX_CHARS:
        return text
    first = t.split("\n", 1)[0].strip()
    if len(first) <= TERSE_REPLY_MAX_CHARS:
        return first
    cut = first[:TERSE_REPLY_MAX_CHARS]
    period = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if period > 40:
        return cut[: period + 1]
    return cut.rsplit(" ", 1)[0] + "…"


_SINGLE_AGENT_FILE_RE = re.compile(
    r"\b(open|create|make|build|generate|give|send)\b.{0,30}?"
    r"\b(excel|ecel|exel|excell|spreadsheet|spredsheet|xlsx|csv|pptx|powerpoint|deck|docx|word doc)\b"
    r"|\b(blank|empty)\s+(excel|sheet|spreadsheet|workbook)\b",
    re.I,
)


def is_single_agent_file_request(body: str) -> bool:
    """"@everyone open the excel" is a file request, not teamwork.

    Opening/making one file is one agent's job (the backend builds the file
    from its reply). A request that also asks for real content or research
    ("fill with synthetic data", "search ... then ...") still goes to the
    team, so only a bare file request matches.
    """
    t = (body or "").strip()
    if not t or not _SINGLE_AGENT_FILE_RE.search(t):
        return False
    rest = re.sub(r"@[\w.-]+", " ", t)
    rest = _SINGLE_AGENT_FILE_RE.sub(" ", rest)
    rest = re.sub(
        r"\b(please|pls|can|could|you|all|everyone|team|agents|now|just|the|a|an|"
        r"me|it|that|this|file|sheet|in|to|for|of|and|with|open|create|make)\b",
        " ",
        rest,
        flags=re.I,
    )
    # A few leftover words are still "open it"; a whole request is not.
    return len([w for w in rest.split() if re.search(r"[a-z0-9]", w, re.I)]) <= 3


async def _recent_history(db: AsyncSession, conversation_id: uuid.UUID, limit: int = 10) -> list[ChatMessage]:
    result = await db.execute(
        select(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.parent_id.is_(None),
            Message.deleted_at.is_(None),
        )
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    messages = list(reversed(result.scalars().all()))
    history: list[ChatMessage] = []
    author_cache: dict[uuid.UUID, str] = {}
    for message in messages:
        author_id = message.author_id
        if author_id not in author_cache:
            from app.models.workspace import User

            user_result = await db.execute(select(User).where(User.id == author_id))
            author = user_result.scalar_one_or_none()
            name = (author.display_name or author.email or "unknown") if author else "unknown"
            author_cache[author_id] = name
        history.append(ChatMessage(role="user", content=f"[{author_cache[author_id]}] {message.body}"))
    return history


async def _linked_task_context(db: AsyncSession, linked_task_id: uuid.UUID | None) -> str:
    if linked_task_id is None:
        return ""
    result = await db.execute(select(Task).where(Task.id == linked_task_id, Task.deleted_at.is_(None)))
    task = result.scalar_one_or_none()
    if task is None:
        return ""
    status = task.status.value if hasattr(task.status, "value") else str(task.status)
    return f"Context — workspace task #{task.id}: \"{task.title}\" (status: {status}). {task.description}".strip()


async def _integration_connected(db: AsyncSession, workspace_id: uuid.UUID, provider_slug: str) -> bool:
    from app.models.integration import Integration, IntegrationStatus

    found = (
        await db.execute(
            select(Integration.id).where(
                Integration.workspace_id == workspace_id,
                Integration.provider == provider_slug,
                Integration.status == IntegrationStatus.CONNECTED,
            )
        )
    ).first()
    return found is not None


async def _post_reply(
    db: AsyncSession, run: AgentRun, agent: Agent, text: str,
    attachments: list | None = None,
) -> Message | None:
    if not run.post_reply or run.conversation_id is None or agent.system_user_id is None or not text.strip():
        return None
    # Answers always live in a thread under the message that triggered them:
    # a thread reply answers in that same thread, and a top-level mention
    # gets its answer threaded under the original message, so the channel
    # stays a list of topics instead of being flooded by agent replies.
    parent_id = None
    if run.trigger_message_id is not None:
        trigger = (
            await db.execute(select(Message).where(Message.id == run.trigger_message_id))
        ).scalar_one_or_none()
        if trigger is not None and trigger.conversation_id == run.conversation_id:
            parent_id = trigger.parent_id or trigger.id
    message = Message(
        workspace_id=run.workspace_id,
        conversation_id=run.conversation_id,
        author_id=agent.system_user_id,
        body=text,
        mentions=[],
        parent_id=parent_id,
        attachments=attachments or [],
        # A team's final answer belongs to the team, not to the lead agent
        # whose system user posts it.
        swarm_run_id=run.swarm_run_id if run.kind == "swarm_synthesis" else None,
    )
    db.add(message)
    await db.flush()
    return message


async def _start_handoff_run(
    db: AsyncSession, run: AgentRun, from_agent: Agent, handoff: dict
) -> AgentRun | None:
    """Create the next agent's REAL run for a requested handoff.

    One agent handing work to another is a transfer of responsibility, so the
    target agent executes itself (its own model, prompt and tools) on the
    summary the first agent wrote. Chain depth is capped by
    settings.handoff_max_depth so two agents cannot ping-pong forever.
    """
    settings = get_settings()
    # Chain depth = how many handoff runs already happened in this
    # conversation from the same trigger. Real handoff runs are counted, so
    # two agents cannot ping-pong forever.
    depth = 0
    if run.conversation_id is not None:
        depth = int(
            (
                await db.execute(
                    select(func.count(AgentRun.id)).where(
                        AgentRun.conversation_id == run.conversation_id,
                        AgentRun.kind == "handoff",
                        AgentRun.created_at >= (run.created_at or utcnow()),
                        AgentRun.id != run.id,
                    )
                )
            ).scalar()
            or 0
        )
    if depth >= settings.handoff_max_depth:
        return None

    target = (
        await db.execute(
            select(Agent).where(
                Agent.id == uuid.UUID(str(handoff["target_agent_id"])),
                Agent.workspace_id == run.workspace_id,
                Agent.deleted_at.is_(None),
                Agent.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if target is None:
        return None

    parts = []
    if handoff.get("reason"):
        parts.append(f"Handed off from {from_agent.name} because: {handoff['reason']}")
    else:
        parts.append(f"Handed off from {from_agent.name}.")
    parts.append("Summary from " + from_agent.name + ":\n" + handoff["summary"])
    next_run = AgentRun(
        workspace_id=run.workspace_id,
        agent_id=target.id,
        kind="handoff",
        conversation_id=run.conversation_id,
        post_reply=run.post_reply,
        created_by_id=run.created_by_id,
        prompt="\n\n".join(parts),
    )
    # The source run keeps the record of the transfer: the UI draws the
    # handoff card from it, live and after a reload.
    db.add(next_run)
    await db.flush()  # assigns the new run's id before it is recorded
    run.handoff = {
        "to_agent_id": str(target.id),
        "to_agent_name": target.name,
        "to_agent_slug": target.slug,
        "to_agent_color": target.profile_color or "#7c5cff",
        "reason": str(handoff.get("reason") or ""),
        "summary": str(handoff.get("summary") or "")[:500],
        "to_run_id": str(next_run.id),
        "at": utcnow().isoformat(),
    }
    await db.commit()
    await _broadcast_handoff(run, from_agent, target, handoff, next_run)
    from app.workers.dispatcher import enqueue_agent_run

    await enqueue_agent_run(next_run.id)
    return next_run


async def _broadcast_handoff(
    run: AgentRun,
    from_agent: Agent,
    target: Agent,
    handoff: dict,
    next_run: AgentRun | None = None,
) -> None:
    if run.conversation_id is None:
        return
    event = {
        "type": "agent_handoff",
        "from_run_id": str(run.id),
        "from_agent_id": str(from_agent.id),
        "from_agent_name": from_agent.name,
        "from_agent_color": from_agent.profile_color or "#7c5cff",
        "to_agent_id": str(target.id),
        "to_agent_name": target.name,
        "to_agent_color": target.profile_color or "#7c5cff",
        "to_run_id": str(next_run.id) if next_run is not None else None,
        "reason": handoff.get("reason") or "",
        "summary": (handoff.get("summary") or "")[:500],
        "conversation_id": str(run.conversation_id),
        "at": utcnow().isoformat(),
    }
    await ws_manager.broadcast_conversation(run.workspace_id, run.conversation_id, event)
    await presence.publish_event(str(run.workspace_id), event)


async def _broadcast_run(db: AsyncSession, run: AgentRun, message: Message | None) -> None:
    if run.conversation_id is None:
        return
    agent_row = (
        await db.execute(select(Agent).where(Agent.id == run.agent_id))
    ).scalar_one_or_none()
    event: dict = {
        "type": "agent_run",
        "action": run.status.value,
        "run_id": str(run.id),
        "agent_id": str(run.agent_id),
        "agent_name": agent_row.name if agent_row else None,
        "agent_color": (agent_row.profile_color if agent_row else None) or "#7c5cff",
        "kind": run.kind,
        "swarm_run_id": str(run.swarm_run_id) if run.swarm_run_id else None,
        "workspace_id": str(run.workspace_id),
        "conversation_id": str(run.conversation_id),
        "prompt": (run.prompt or "")[:500],
        "tools_used": list(run.tools_used or []),
    }
    if message is not None:
        event.update(
            {
                "type": "message",
                "action": "created",
                "id": str(message.id),
                "message_id": str(message.id),
                "conversation_id": str(message.conversation_id),
                "author_id": str(message.author_id),
                "parent_id": str(message.parent_id) if message.parent_id else None,
                "body": message.body,
                "attachments": message.attachments or [],
                "swarm_run_id": str(message.swarm_run_id) if message.swarm_run_id else None,
                "created_at": message.created_at.isoformat() if message.created_at else None,
            }
        )
    await ws_manager.broadcast_conversation(run.workspace_id, run.conversation_id, event)
    await presence.publish_event(str(run.workspace_id), event)


async def _broadcast_activity(run: AgentRun, tool_name: str) -> None:
    if run.conversation_id is None:
        return
    event = {
        "type": "agent_run_activity",
        "run_id": str(run.id),
        "agent_id": str(run.agent_id),
        "conversation_id": str(run.conversation_id),
        "tool": tool_name,
        "prompt": (run.prompt or "")[:500],
        "tools_used": list(run.tools_used or []),
        "at": utcnow().isoformat(),
    }
    await ws_manager.broadcast_conversation(run.workspace_id, run.conversation_id, event)
    await presence.publish_event(str(run.workspace_id), event)


async def _broadcast_delta(run: AgentRun, agent: Agent, text: str) -> None:
    """Live answer text for the thinking row / work board of this run."""
    if run.conversation_id is None or not text:
        return
    event = {
        "type": "agent_delta",
        "run_id": str(run.id),
        "agent_id": str(run.agent_id),
        "agent_name": agent.name,
        "conversation_id": str(run.conversation_id),
        "text": text,
    }
    await ws_manager.broadcast_conversation(run.workspace_id, run.conversation_id, event)
    await presence.publish_event(str(run.workspace_id), event)


async def execute_agent_run(db: AsyncSession, run_id: uuid.UUID) -> AgentRun:
    """Execute one queued AgentRun. Runs to completion (succeeded/failed/cancelled)."""
    result = await db.execute(select(AgentRun).where(AgentRun.id == run_id))
    run = result.scalar_one_or_none()
    if run is None:
        raise LookupError(f"agent run {run_id} not found")
    if run.status == AgentRunStatus.CANCELLED:
        return run

    agent_result = await db.execute(select(Agent).where(Agent.id == run.agent_id, Agent.deleted_at.is_(None)))
    agent = agent_result.scalar_one_or_none()
    if agent is None:
        run.status = AgentRunStatus.FAILED
        run.error = "Agent no longer exists"
        run.finished_at = utcnow()
        await db.commit()
        await _broadcast_run(db, run, None)
        return run

    run.status = AgentRunStatus.RUNNING
    run.started_at = utcnow()
    if run.provider and run.model:
        run.provider = run.provider
        run.model = run.model
    await db.commit()
    # Tell clients a run is now active so the UI can show a thinking row
    # immediately instead of only when the reply lands.
    await _broadcast_run(db, run, None)

    settings = get_settings()
    client = get_llm_client(agent.provider, agent.model)
    # Computer tools are offered to every agent (they are safe no-ops with an
    # honest error when the agent has no running computer), merged with the
    # agent's own enabled tools.
    agent_tool_names = [n for n in (agent.tools or []) if n in set(ALL_TOOL_NAMES)]
    from app.agents.tools import (
        COMPUTER_TOOL_NAMES as _COMPUTER_TOOLS,
        DRIVE_TOOL_NAMES,
        MAIL_TOOL_NAMES,
        NOTION_TOOL_NAMES,
        JIRA_TOOL_NAMES,
        CONFLUENCE_TOOL_NAMES,
        CALENDAR_TOOL_NAMES,
    )
    offered_tools = list(dict.fromkeys(agent_tool_names + _COMPUTER_TOOLS))
    # Handoff is available to every agent in a conversation: it can pass the
    # work to another agent in the same workspace, which then really runs.
    handoff_catalog = ""
    if run.conversation_id is not None:
        other_agents = [
            a
            for a in (
                await db.execute(
                    select(Agent).where(
                        Agent.workspace_id == run.workspace_id,
                        Agent.deleted_at.is_(None),
                        Agent.is_active.is_(True),
                        Agent.id != agent.id,
                    )
                )
            ).scalars().all()
        ]
        if other_agents:
            offered_tools.append("handoff")
            handoff_catalog = "\n".join(
                f"- @{a.slug} ({a.name}): {a.description}"
                for a in sorted(other_agents, key=lambda x: x.slug)
            )
    tools = tool_schemas_for(offered_tools)
    allowed_tools = set(offered_tools)
    tools_used: list[str] = []
    run_ctx = {"screenshots": []}

    system_prompt = agent.system_prompt or f"You are {agent.name}, a helpful AI agent in a workspace chat."
    # Mail tools appear only when the workspace really has a connected
    # Outlook account, so the agent never promises mail access it lacks.
    mail_connected = (
        await _integration_connected(db, run.workspace_id, "outlook")
        or await _integration_connected(db, run.workspace_id, "gmail")
    )
    if mail_connected:
        for name in MAIL_TOOL_NAMES:
            if name not in allowed_tools:
                offered_tools.append(name)
                allowed_tools.add(name)
        tools = tool_schemas_for(offered_tools)
        system_prompt += (
            "\n\nYou can use the workspace's connected mailbox: mail_search(query, limit), "
            "mail_read(message_id), mail_draft(to, subject, body, cc) and mail_send(draft_id). "
            "Search/read to gather context; create a draft for anything you want to send. "
            "NEVER send without the user's explicit request: mail_send first returns a "
            "confirmation request, so show the draft to the user and repeat the call with "
            "confirmed=true only after they agree.\n"
        )
    if await _integration_connected(db, run.workspace_id, "google_drive"):
        for name in DRIVE_TOOL_NAMES:
            if name not in allowed_tools:
                offered_tools.append(name)
                allowed_tools.add(name)
        tools = tool_schemas_for(offered_tools)
        system_prompt += (
            "\n\nYou can use the workspace's connected Google Drive: drive_search(query, limit), "
            "drive_read(file_id) and drive_create(name, content, mime_type, folder_id). "
            "Search/read to gather real document context; create a file when the user wants "
            "something saved in their Drive. Never claim a file exists unless a tool returned it.\n"
        )
    if await _integration_connected(db, run.workspace_id, "google_calendar"):
        from app.integrations import google_calendar as _calendar

        calendar_write = False
        try:
            calendar_write = await _calendar.can_write(db, run.workspace_id)
        except Exception:
            calendar_write = False
        # Read tools are always offered; writing is only offered when the
        # connected token actually carries an event-writing scope.
        calendar_tools = [
            n for n in CALENDAR_TOOL_NAMES
            if calendar_write or n not in ("calendar_create_event", "calendar_update_event", "calendar_delete_event")
        ]
        for name in calendar_tools:
            if name not in allowed_tools:
                offered_tools.append(name)
                allowed_tools.add(name)
        tools = tool_schemas_for(offered_tools)
        system_prompt += (
            "\n\nYou can use the workspace's connected Google Calendar: calendar_list(), "
            "calendar_events(time_min, time_max, query, calendar_id, limit), calendar_read(event_id) "
            + (
                "calendar_create_event(summary, start, end, description, location, attendees), "
                "calendar_update_event(event_id, summary, start, end, description, location) and "
                "calendar_delete_event(event_id, confirmed). "
                "When the user asks to schedule, book or add something, actually create it and report the "
                "returned event. Deleting is irreversible: calendar_delete_event first asks for confirmation, "
                "so show that to the user and repeat it with confirmed=true only after they agree. "
                if calendar_write else
                ". This connection is READ-ONLY (calendar.readonly): do not claim you created or changed an "
                "event. If the user wants one scheduled, say the Calendar connection needs write access "
                "(reconnect Google Calendar in Integrations). "
            )
            + "Times look like 2026-12-18 15:00 (or a plain date for an all-day event). "
            "Never claim an event exists unless a tool returned it.\n"
        )
    if await _integration_connected(db, run.workspace_id, "notion"):
        for name in NOTION_TOOL_NAMES:
            if name not in allowed_tools:
                offered_tools.append(name)
                allowed_tools.add(name)
        tools = tool_schemas_for(offered_tools)
        system_prompt += (
            "\n\nYou can use the workspace's connected Notion: notion_search(query, limit), "
            "notion_read(page_id), notion_create_page(title, markdown, parent_page_id, database_id, icon), "
            "notion_append(page_id, markdown) and notion_create_database(title, parent_page_id, properties, rows). "
            "When the user asks you to make, write, build or add something in Notion, actually create it with "
            "notion_create_page (or notion_create_database for a table) and write the full content as markdown, "
            "not a summary: headings, bullets, numbered steps, tables and code all become real Notion blocks. "
            "Search first when you need an existing page to update or a parent id. Never claim a page exists "
            "unless a tool returned its id and url.\n"
        )
    if await _integration_connected(db, run.workspace_id, "jira"):
        for name in JIRA_TOOL_NAMES:
            if name not in allowed_tools:
                offered_tools.append(name)
                allowed_tools.add(name)
        tools = tool_schemas_for(offered_tools)
        system_prompt += (
            "\n\nYou can use the workspace's connected Jira: jira_projects(), jira_search(jql, limit), "
            "jira_read(key), jira_create_issue(project_key, summary, description, issue_type, priority, "
            "assignee, labels), jira_comment(key, body) and jira_transition(key, status). "
            "When the user asks you to file, log, track or update something in Jira, actually do it with "
            "jira_create_issue / jira_comment / jira_transition instead of describing it. Call "
            "jira_projects first when you do not know the project key, and jira_read before changing an "
            "issue's status so you use one of the status names it lists. Never claim an issue exists or "
            "changed unless a tool returned it.\n"
        )
    if await _integration_connected(db, run.workspace_id, "confluence"):
        for name in CONFLUENCE_TOOL_NAMES:
            if name not in allowed_tools:
                offered_tools.append(name)
                allowed_tools.add(name)
        tools = tool_schemas_for(offered_tools)
        from app.integrations import confluence as _confluence

        try:
            can_write = await _confluence.can_write(db, run.workspace_id)
        except Exception:
            can_write = False
        system_prompt += (
            "\n\nYou can use the workspace's connected Confluence: confluence_search(cql, limit), "
            "confluence_read(page_id) and confluence_create_page(space_key, title, markdown, parent_id). "
            "Search and read to gather real document context. "
            + (
                "You may create pages when the user asks. "
                if can_write
                else "This connection is READ-ONLY (read and search scopes only): do not claim you "
                "created or edited a Confluence page. If the user wants a page written, say the "
                "connection needs the write:confluence-content scope, and offer to draft the content "
                "here or put it in Notion instead. "
            )
            + "Never claim a page exists unless a tool returned its id and url.\n"
        )
    if handoff_catalog:
        system_prompt += (
            "\n\nYou can HAND OFF the work to another agent with the handoff tool when "
            "they are better suited to continue. Your handoff targets:\n" + handoff_catalog +
            "\nHand off only for a real transfer of responsibility (include a full summary "
            "of what is done and what is left); otherwise just do the work yourself.\n"
        )
    # Computer capability: every agent may drive its own cloud browser; the
    # backend auto-starts it on first browser-tool use (workspace policy
    # permitting) and stops it when the run ends.
    system_prompt += (
        "\n\nYou have your own cloud computer (a real browser) you can drive with tools: "
        "browser_navigate(url), browser_read(), browser_click(selector), "
        "browser_type(selector, text, submit), browser_screenshot(), browser_wait(seconds). "
        "Your computer starts automatically the first time you use a browser tool — you do "
        "NOT need anyone to click Allow first; just use the tools. "
        "When the user asks you to open a website, search, check a page, click/read something "
        "online, or take a screenshot — actually use these tools on your computer and report "
        "what you really saw. Start with browser_navigate when you need to open a page; use "
        "browser_read to see links/buttons/inputs before clicking or typing (selectors are CSS). "
        "Take browser_screenshot when a picture would help ('screenshot.png' is attached to "
        "your reply automatically). Only if a tool returns an error saying auto-start is off "
        "or your computer could not be started, tell the user that honestly — never pretend "
        "you browsed.\n"
        "IMPORTANT — files are NOT made on your computer: when the user asks for a FILE "
        "(Excel/spreadsheet/.xlsx, PowerPoint/PPT/.pptx, flowchart, wireframe, database "
        "schema, document/Word .docx, brainstorm, project plan, retro, project brief, "
        "report), the backend builds that file automatically from your reply text — no "
        "website, no login, no Microsoft/Google account, and no browser tool is ever "
        "needed or allowed for it. NEVER open Excel for the Web, office.com, Google "
        "Sheets/Docs/Slides, or any other online office/app just to create a file, and "
        "never ask the user to sign in. Follow the file-format instructions below and "
        "reply directly. Use your browser only for genuine web tasks (open/search/read "
        "a page, screenshot a website)."
    )
    # File-format instructions follow the USER's request only: on a team
    # synthesis run the prompt also holds the agents' notes, and a stray
    # "spreadsheet" in them must not switch the deliverable's format.
    _request_text = (run.prompt or "").split(SWARM_SYNTHESIS_MARKER, 1)[0]
    # Spreadsheet requests: instruct the model to emit the data as a markdown
    # table (or fenced CSV) so the backend can convert it into a real .xlsx
    # attachment. Applied only when the user actually asked for one.
    if _request_text and spreadsheet.user_wants_excel(_request_text):
        if spreadsheet.wants_blank_sheet(_request_text):
            system_prompt += (
                "\n\nThe user just wants a BLANK Excel sheet opened for them — no data, "
                "no rows, no example/demo/sample content. Do NOT invent any products, "
                "names, numbers, or table rows. Reply with ONE short sentence only, e.g. "
                "'Here is your blank Excel sheet:' — and NO markdown table at all. The "
                "backend attaches a clean blank .xlsx workbook to your reply automatically."
            )
        else:
            system_prompt += (
                "\n\nThe user wants a spreadsheet/Excel file. Put ALL the data in ONE markdown "
                "table: first row = column headers, second row = |---|---| separator, then one "
                "pipe-separated row per record. Keep any explanation text OUTSIDE the table, "
                "short. The backend automatically converts that table into a downloadable .xlsx "
                "file attached to your reply — do not tell the user to copy-paste."
            )
    # Presentation requests: instruct the model to emit one slide-spec JSON
    # block so the backend can build a real, themed .pptx. The model picks
    # the theme that fits the topic; a user-named theme in the prompt wins.
    if _request_text and presentation.user_wants_presentation(_request_text):
        system_prompt += (
            "\n\nThe user wants a PowerPoint presentation. Reply with a SHORT sentence, then "
            "ONE fenced ```json block describing the deck, then nothing else. The backend "
            "turns that JSON into a real themed .pptx — do not write slide text outside it.\n"
            "Deck JSON shape: "
            '{"title": "...", "subtitle": "...", "theme": "ocean|sunset|forest|violet|crimson|midnight|mono", '
            '"slides": [...]}. '
            "Pick the theme that fits the topic (ocean=professional/blue, sunset=warm creative, "
            "forest=eco/green growth, violet=tech/purple, crimson=bold/urgent, midnight=premium dark+gold, "
            "mono=minimal black-and-white; if the user named a theme, use theirs). "
            "6-10 slides: slide 1 = {\"type\":\"title\", ...}. Slide types: "
            '"section" (divider, title+subtitle), '
            '"points" (4-8 key points, each {headline, detail, metric?} — headline max 90 chars, '
            "detail ONE short sentence; metric only for a real number/figure. Use 7-8 points on the "
            "main content slide when the topic has that much substance), "
            '"stats" (3-4 items {value, label} — only real numbers from the topic/data, never invented figures), '
            '"steps" (3-5 sequential steps {title, detail}), '
            '"compare" ({"left":{"title","items":[..up to 5 short]}, "right":{...}}), '
            '"table" ({"headers":[...], "rows":[[...]]} — only when tabular data genuinely fits), '
            '"quote" ({"text": "...", "attribution": "..."}). '
            "Every content slide needs a strong title that states its message. "
            "The deck must be substantive: at least "
            "one content slide carries 7-8 real points about the topic — never filler or invented figures. "
            "Vary the slide types (do not repeat the same layout back to back), keep one idea per slide, "
            "and put every detail that matters on the slide itself — no speaker notes. "
            "Short, punchy, professional English."
        )
    # Diagram / document / board outputs: the model answers with a short
    # sentence + ONE fenced JSON spec; the matching backend builder turns it
    # into a real downloadable file (svg/docx/xlsx workbook) attached to the
    # reply. Exactly one converter runs per prompt (most specific intent).
    _output_intent = outputs.detect_intent(_request_text) if _request_text else None
    # Completion replies stay short. The work itself is visible in the chat
    # (files, cursor over the sheet) and in the work board, so the reply must
    # not narrate the steps again. A failed or partial result is still said
    # plainly — this only trims success chatter.
    if run.kind == "swarm_synthesis":
        system_prompt += (
            "\n\nFINAL ANSWER RULE: if every step succeeded and the deliverable is "
            "attached, reply with ONE short line only ('I have completed the task.') "
            "plus the file if one is required. Do NOT summarize the steps, do NOT list "
            "which agent did what, do NOT repeat the content of the file. If a step "
            "failed or part of the task could not be done, say that in one line instead, "
            "naming what failed.\n"
        )
    elif run.kind in ("swarm_step", "handoff"):
        system_prompt += (
            "\n\nCOMPLETION RULE: when the task is done and the result is shown (a file "
            "attached, a page opened, an action taken), reply with ONE short line, e.g. "
            "'I have completed the task.' Do not narrate the steps you took, do not list "
            "each tool you used, do not repeat the delivered content in chat. If something "
            "failed or could not be done, say exactly that in one short line.\n"
        )
    if _output_intent == "flowchart":
        system_prompt += (
            "\n\nThe user wants a FLOWCHART. Reply with a SHORT sentence, then ONE fenced ```json "
            "block, then nothing else. The backend renders it into a real visual flowchart file.\n"
            'JSON shape: {"title":"...","subtitle":"...","nodes":[{"id":"start","label":"Start","type":"start"},'
            '{"id":"check","label":"Payment done?","type":"decision"},'
            '{"id":"ship","label":"Ship order","type":"process"}],'
            '"edges":[{"from":"start","to":"check"},{"from":"check","to":"ship","label":"yes"},'
            '{"from":"check","to":"pay","label":"no"}]}. '
            "Node types: start, end, process, decision (diamond), input, output, document. "
            "Keep labels short (max ~6 words). Every node except starts needs an incoming edge; "
            "label decision branches yes/no. No invented data — only the steps from the topic."
        )
    elif _output_intent == "wireframe":
        system_prompt += (
            "\n\nThe user wants a WIREFRAME (UI layout sketch). Reply with a SHORT sentence, then ONE "
            'fenced ```json block, then nothing else. The backend draws a real layout sketch file.\n'
            'JSON shape: {"title":"...","subtitle":"...","device":"desktop","blocks":['
            '{"label":"Header","kind":"header","detail":"logo | search | profile","size":"small"},'
            '{"label":"Nav bar","kind":"nav","detail":"Dashboard | Test Cases | Reports","size":"small"},'
            '{"label":"Stats","kind":"stats","detail":"total, passed, failed, blocked"},'
            '{"label":"Test Cases","kind":"table","detail":"table: ID, name, status, priority, owner"},'
            '{"label":"New Test","kind":"form","detail":"name, steps, expected result"},'
            '{"label":"Actions","kind":"button","detail":"Run All + Export"},'
            '{"label":"Sidebar","kind":"sidebar","detail":"filters: status, module, priority"},'
            '{"label":"Footer","kind":"footer","detail":"version | help | settings"}]}. '
            "CRITICAL ACCURACY RULES: (1) Order blocks exactly top-to-bottom as they appear on the page; "
            "header first, footer LAST. (2) Kinds: header, nav, hero, sidebar, content, card, stats, "
            "table, chart, form, list, image, button, footer. Use 'table' for data tables (detail "
            "'table: col1, col2'), 'stats' for KPI numbers (detail lists the metrics), 'form' for input "
            "forms (detail lists the fields), 'button' for CTA rows, 'nav' detail = link names separated "
            "by |. (3) Give header/nav/footer size 'small'. Give hero/table/content size 'large' when "
            "they are the main area. (4) To place cards side-by-side, group them as one blocks entry that "
            "is a JSON array: [[{card},{card},{card}]] becomes a row. (5) Labels = the real UI labels a "
            "visitor would see; details = short concrete contents, not descriptions of the box."
        )
    elif _output_intent == "schema":
        system_prompt += (
            "\n\nThe user wants a DATABASE SCHEMA. Reply with a SHORT sentence, then ONE fenced "
            "```json block, then nothing else. The backend builds a schema diagram AND a real .sql file.\n"
            'JSON shape: {"title":"...","tables":[{"name":"users","columns":['
            '{"name":"id","type":"UUID","pk":true},{"name":"email","type":"TEXT"},'
            '{"name":"workspace_id","type":"UUID","fk":"workspaces"}]},'
            '{"name":"workspaces","columns":[{"name":"id","type":"UUID","pk":true}]}]}. '
            "Exactly ONE primary key per table. fk = the table name (or table.column) the column "
            "references — must match a real table in your spec. Use safe types (UUID/TEXT/INT/"
            "TIMESTAMPTZ/BOOLEAN/NUMERIC/JSONB). Include created/updated timestamps where natural. "
            "Never invent relationships the topic does not need."
        )
    elif _output_intent == "project_brief":
        system_prompt += (
            "\n\nThe user wants a PROJECT BRIEF document. Reply with a SHORT sentence, then ONE fenced "
            "```json block, then nothing else. The backend builds a real Word document (.docx).\n"
            'JSON shape: {"title":"...","subtitle":"...","sections":[{"heading":"Objective",'
            '"paragraphs":["..."]},{"heading":"Scope","bullets":["...","..."]},'
            '{"heading":"Timeline","table_headers":["Phase","Duration"],"table_rows":[["Discovery","2 weeks"]]}]}. '
            "Sections: Objective, Background, Scope (in/out), Deliverables, Timeline, Risks, "
            "success criteria — adapt to the topic. Write real content, not placeholders. "
            "Do not invent specific dates or figures the user did not give; say 'to be confirmed' instead."
        )
    elif _output_intent == "document":
        system_prompt += (
            "\n\nThe user wants a DOCUMENT. Reply with a SHORT sentence, then ONE fenced ```json block, "
            "then nothing else. The backend builds a real Word document (.docx).\n"
            'JSON shape: {"title":"...","subtitle":"...","sections":[{"heading":"...",'
            '"paragraphs":["..."],"bullets":["..."],"table_headers":[...],"table_rows":[[...]]}]}. '
            "Write the full document content in the sections (real paragraphs, not summaries of what "
            "you will write). Use tables only for genuinely tabular info. Do not invent dates/figures "
            "the user did not provide."
        )
    elif _output_intent == "brainstorm":
        system_prompt += (
            "\n\nThe user wants a BRAINSTORM board. Reply with a SHORT sentence (one line max), then ONE "
            "fenced ```json block, then nothing else. The backend builds a colour-coded workbook file "
            "from that JSON — NEVER write the brainstorm as prose/tables in the chat text.\n"
            'JSON shape: {"title":"...","question":"...","groups":[{"name":"Growth",'
            '"ideas":[{"title":"Referral program","note":"give users credits for invites"},'
            '{"title":"SEO content"}]},{"name":"Product","ideas":[...]}]}. '
            "4-6 categories, 3-5 ideas each. Category names short and distinct. Ideas are concrete "
            "and actionable, notes one short line. Do not repeat ideas across categories. "
            "Base the ideas only on what the user/topic actually mentions — do not invent fake "
            "metrics, prices, or competitor names."
        )
    elif _output_intent == "retro":
        system_prompt += (
            "\n\nThe user wants a RETROSPECTIVE. Reply with a SHORT sentence, then ONE fenced ```json "
            "block, then nothing else. The backend builds the 3-column retro workbook.\n"
            'JSON shape: {"title":"Sprint 12 Retro","went_well":[{"text":"Shipped on time","owner":""}],'
            '"to_improve":[{"text":"PR reviews slow","owner":"Lead"}],"actions":['
            '{"text":"Daily 15-min review slot","owner":"Lead"}]}. '
            "Base it ONLY on what the user/topic actually mentioned — if they gave no incidents, keep "
            "items generic-but-honest (process observations, not fake events with fake numbers). "
            "3-5 items per column. Owners only when known, else blank."
        )
    elif _output_intent == "project_plan":
        system_prompt += (
            "\n\nThe user wants a PROJECT PLAN. Reply with a SHORT sentence, then ONE fenced ```json "
            "block, then nothing else. The backend builds a real plan workbook.\n"
            'JSON shape: {"title":"...","phases":[{"name":"Phase 1 — Discovery","goal":"...",'
            '"tasks":[{"title":"Kickoff meeting","owner":"","start":"2026-01-05","end":"2026-01-09",'
            '"status":"not started"}]}]}. '
            "CRITICAL: only include start/end dates if the user actually gave dates — otherwise leave "
            "them empty strings. Never invent deadlines. Owners only when known (else blank). "
            "3-5 phases, 3-6 tasks each, task titles are concrete deliverables."
        )
    # Terse rule last, so it wins over the format instructions above: what was
    # done goes in one line, not in an explanation of it.
    if run.kind in TERSE_RUN_KINDS:
        system_prompt += (
            "\n\nTERSE RULE (highest priority): do the task with your tools and then answer "
            "in at most two short sentences. Never explain your plan, never list the tools "
            "you used, never describe the steps or what you could do next. If it worked: "
            "one line with the outcome. If it failed: one line naming what failed."
        )
    # No unprompted recaps: earlier work is in the history, so answer only
    # what was asked. A recap or summary is given only when the user asks.
    system_prompt += (
        "\n\nNO UNPROMPTED RECAP: answer only what the user asked. Do not restate or "
        "summarise earlier work, and do not list what was done before, unless the user "
        "explicitly asks for a recap, summary or status. Keep replies as short as the "
        "request allows."
    )
    task_context = await _linked_task_context(db, run.linked_task_id)
    messages: list[ChatMessage] = [ChatMessage(role="system", content=system_prompt)]
    # Swarm runs already carry what they need in their prompt (the goal, the
    # step, earlier step results), so loading the conversation again would only
    # make each call slower. Ordinary runs still get the history.
    if run.conversation_id is not None and run.kind not in ("swarm_synthesis", "swarm_step"):
        messages.extend(await _recent_history(db, run.conversation_id))
    if task_context:
        messages.append(ChatMessage(role="system", content=task_context))
    messages.append(ChatMessage(role="user", content=run.prompt))

    started = time.monotonic()
    input_tokens: int | None = None
    output_tokens: int | None = None
    provider_name = ""
    model_name = ""

    try:
        final_text = ""
        for _round in range(max(1, settings.agent_max_tool_rounds) + 1):
            chat_result = None
            pending = ""
            last_flush = time.monotonic()
            async for item in client.stream_round(
                messages,
                tools=tools or None,
                temperature=agent.temperature,
                max_tokens=agent.max_tokens,
            ):
                if item["type"] == "final":
                    chat_result = item["result"]
                    break
                pending += item.get("text") or ""
                # Throttled so a fast provider does not flood the socket.
                if len(pending) >= 80 or time.monotonic() - last_flush >= 0.25:
                    await _broadcast_delta(run, agent, pending)
                    pending = ""
                    last_flush = time.monotonic()
            if pending:
                await _broadcast_delta(run, agent, pending)
            if chat_result is None:
                raise LLMError("The model stream ended without a reply")
            provider_name = chat_result.provider
            model_name = chat_result.model
            if chat_result.input_tokens is not None:
                input_tokens = (input_tokens or 0) + chat_result.input_tokens
            if chat_result.output_tokens is not None:
                output_tokens = (output_tokens or 0) + chat_result.output_tokens
            assistant_message = chat_result.message
            messages.append(assistant_message)
            if not assistant_message.tool_calls:
                final_text = assistant_message.content or ""
                break
            ctx = ToolContext(db, run.workspace_id, run.created_by_id, agent_id=agent.id)
            for tool_call in assistant_message.tool_calls:
                name = tool_call.get("name", "")
                if name not in allowed_tools:
                    messages.append(
                        ChatMessage(
                            role="tool",
                            content=f'{{"error": "tool {name} is not enabled for this agent"}}',
                            tool_call_id=tool_call.get("id"),
                        )
                    )
                    continue
                tools_used.append(name)
                run.tools_used = list(tools_used)
                await db.flush()
                await _broadcast_activity(run, name)
                tool_result = await execute_tool(ctx, name, tool_call.get("arguments", "{}"))
                for _png, _page_url in getattr(ctx, "pending_screenshots", []) or []:
                    run_ctx["screenshots"].append((_png, _page_url))
                if getattr(ctx, "handoff", None):
                    run_ctx["handoff"] = ctx.handoff
                messages.append(
                    ChatMessage(role="tool", content=tool_result, tool_call_id=tool_call.get("id"))
                )
        else:
            final_text = assistant_message.content or ""
    except LLMNotConfigured as exc:
        run.status = AgentRunStatus.FAILED
        run.error = str(exc)
    except LLMError as exc:
        run.status = AgentRunStatus.FAILED
        run.error = str(exc)
    except Exception as exc:  # provider blew up unexpectedly — record, don't crash the worker
        run.status = AgentRunStatus.FAILED
        run.error = f"{type(exc).__name__}: {exc}"
    else:
        # A cancelled run (user action while executing) wins over success.
        await db.refresh(run)
        if run.status != AgentRunStatus.CANCELLED:
            run.status = AgentRunStatus.SUCCEEDED
            run.result = final_text

    run.finished_at = utcnow()
    run.latency_ms = int((time.monotonic() - started) * 1000)
    run.provider = run.provider or provider_name
    run.model = run.model or model_name
    run.input_tokens = input_tokens
    run.output_tokens = output_tokens
    run.tools_used = tools_used
    if run.status == AgentRunStatus.FAILED and not run.error:
        run.error = "Agent run failed"

    # Auto-started computers stop at the end of the run so they don't keep
    # billing while idle. Manager-started ones (panel Allow) stay running.
    try:
        from app.services import computer_service as _svc

        _comp = await _svc._get_computer(db, run.workspace_id, agent.id)
        if _comp is not None and (_comp.started_by or "") == "agent":
            await _svc.stop_agent_computer_internal(
                db, run.workspace_id, agent.id, run.created_by_id
            )
    except Exception:
        pass  # cleanup must never crash the run; provider timeout still applies

    message = None
    attachments: list = []
    # Team steps are working notes fed to the next agent, not user-facing
    # replies — the synthesis run builds the one deliverable file, so a step
    # must not generate its own orphaned copy.
    _deliver_files = run.kind != "swarm_step"
    # For a synthesis run, only the user's original request (before the marker)
    # decides which file type the team delivers.
    _intent_text = (run.prompt or "").split(SWARM_SYNTHESIS_MARKER, 1)[0]
    if run.status == AgentRunStatus.SUCCEEDED and _deliver_files:
        reply_text = run.result or ""
        if _intent_text and spreadsheet.user_wants_excel(_intent_text):
            try:
                reply_text, excel_attachments = spreadsheet.maybe_attach_spreadsheet(
                    run.workspace_id, _intent_text, reply_text
                )
                attachments.extend(excel_attachments)
            except Exception:
                pass  # fall back to plain text reply, never crash the run
        if _intent_text and presentation.user_wants_presentation(_intent_text):
            try:
                reply_text, ppt_attachments = presentation.maybe_attach_presentation(
                    run.workspace_id, _intent_text, reply_text
                )
                attachments.extend(ppt_attachments)
            except Exception:
                pass  # fall back to plain text reply, never crash the run
        # Diagram / document / board outputs (flowchart, wireframe, schema,
        # project brief, document, brainstorm, retro, project plan). One
        # converter per prompt — the most specific detected intent.
        _intent = outputs.detect_intent(_intent_text) if _intent_text else None
        if _intent and not attachments:
            _converters = {
                "flowchart": diagrams.maybe_attach_flowchart,
                "wireframe": diagrams.maybe_attach_wireframe,
                "schema": diagrams.maybe_attach_schema,
                "project_brief": documents.maybe_attach_project_brief,
                "document": documents.maybe_attach_document,
                "brainstorm": boards.maybe_attach_brainstorm,
                "retro": boards.maybe_attach_retro,
                "project_plan": boards.maybe_attach_project_plan,
            }
            _fn = _converters.get(_intent)
            if _fn is not None:
                try:
                    reply_text, extra_attachments = _fn(
                        run.workspace_id, _intent_text, reply_text
                    )
                    attachments.extend(extra_attachments)
                except Exception:
                    pass  # fall back to plain text reply, never crash the run
        # Screenshots the agent took on its own computer during this run.
        for _idx, (_png, _page_url) in enumerate(run_ctx.get("screenshots") or [], start=1):
            try:
                from urllib.parse import urlparse as _up
                _host = (_up(_page_url).hostname or "page").replace(".", "-") if _page_url else "page"
                _fname = f"{_host}-screenshot.png" if _idx == 1 else f"{_host}-screenshot-{_idx}.png"
                attachments.append(outputs.store_attachment(
                    run.workspace_id, _fname, "image/png", "screenshot", _png,
                ))
            except Exception:
                pass  # a failed screenshot store must never crash the run
        # A task run says what happened, not why: cap a long success reply
        # (the prompt asks for one line; this keeps a verbose model in check).
        if run.kind in TERSE_RUN_KINDS:
            reply_text = _terse_completion(reply_text, True)
        message = await _post_reply(db, run, agent, reply_text, attachments)
    await db.commit()
    await db.refresh(run)
    await _broadcast_run(db, run, message)

    # A handoff the agent requested: start the next agent's real run now that
    # this one is finished. Depth is bounded so agents cannot hand off forever.
    handoff = run_ctx.get("handoff") if isinstance(run_ctx, dict) else None
    if handoff and run.status == AgentRunStatus.SUCCEEDED:
        await _start_handoff_run(db, run, agent, handoff)

    # Phase 9: publish the terminal run event. Created-by may be an automation
    # system user, in which case the chain depth is 1 so loops are countable.
    if run.status in (AgentRunStatus.SUCCEEDED, AgentRunStatus.FAILED):
        try:
            from app.automation import events as automation_events

            depth = automation_events.current_depth()
            trigger = (
                "agent.run.succeeded"
                if run.status == AgentRunStatus.SUCCEEDED
                else "agent.run.failed"
            )
            await automation_events.publish(
                db,
                run.workspace_id,
                trigger,
                {
                    "run": {
                        "id": str(run.id),
                        "agent_id": str(run.agent_id),
                        "kind": run.kind,
                        "status": run.status.value,
                        "model": run.model or "",
                        "provider": run.provider or "",
                    }
                },
                actor_id=run.created_by_id,
                depth=depth,
                caused_by_execution_id=automation_events.current_execution_id(),
            )
        except Exception:
            pass  # automation must never break run completion
    return run


async def dispatch_agent_run_async(run_id: uuid.UUID) -> None:
    """Run a queued run in a fresh session — used by ARQ and inline mode alike."""
    try:
        async with get_session_factory()() as db:
            await execute_agent_run(db, run_id)
    except Exception as exc:
        # Never leave a run stuck in "running": record the real failure.
        async with get_session_factory()() as db:
            result = await db.execute(select(AgentRun).where(AgentRun.id == run_id))
            run = result.scalar_one_or_none()
            if run is not None and run.status in (AgentRunStatus.QUEUED, AgentRunStatus.RUNNING):
                run.status = AgentRunStatus.FAILED
                run.error = f"{type(exc).__name__}: {exc}"
                run.finished_at = utcnow()
                await db.commit()
