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

# ---- Handoff: the agent itself decides to give the work to another agent ----
TOOL_SCHEMAS["handoff"] = {
    "type": "function",
    "function": {
        "name": "handoff",
        "description": (
            "Hand this work over to another agent in this workspace when it is better suited "
            "to continue. The other agent runs next with your summary and can finish the job "
            "or hand it to a third agent. Use it for a real transfer of responsibility, not to "
            "ask a question."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "agent": {
                    "type": "string",
                    "description": "Target agent slug or name, exactly as listed in your handoff targets.",
                },
                "reason": {
                    "type": "string",
                    "description": "Why this agent is the right one to continue (short).",
                },
                "summary": {
                    "type": "string",
                    "description": "Everything the next agent needs: what is done, what is left, and the user's goal.",
                },
            },
            "required": ["agent", "summary"],
        },
    },
}

# ---- Mail (Outlook via Microsoft Graph): the workspace's connected mailbox ----
TOOL_SCHEMAS["mail_search"] = {
    "type": "function",
    "function": {
        "name": "mail_search",
        "description": "Search the workspace's connected Outlook mailbox (or list the newest mail when query is empty). Returns subject, sender, date and a preview.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search text, e.g. an address, subject words or a name. Empty = newest messages."},
                "limit": {"type": "integer", "description": "Max messages (1-25, default 10)."},
            },
        },
    },
}
TOOL_SCHEMAS["mail_read"] = {
    "type": "function",
    "function": {
        "name": "mail_read",
        "description": "Read one mailbox message in full (body, recipients) by the id mail_search returned.",
        "parameters": {
            "type": "object",
            "properties": {"message_id": {"type": "string", "description": "Message id from mail_search."}},
            "required": ["message_id"],
        },
    },
}
TOOL_SCHEMAS["mail_draft"] = {
    "type": "function",
    "function": {
        "name": "mail_draft",
        "description": "Create a draft email in the connected Outlook mailbox (does not send it). Use this to prepare mail the user can review.",
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "array", "items": {"type": "string"}, "description": "Recipient email addresses."},
                "cc": {"type": "array", "items": {"type": "string"}, "description": "Optional cc addresses."},
                "subject": {"type": "string"},
                "body": {"type": "string", "description": "Plain-text body."},
            },
            "required": ["to", "subject", "body"],
        },
    },
}
TOOL_SCHEMAS["mail_send"] = {
    "type": "function",
    "function": {
        "name": "mail_send",
        "description": "Send an existing draft email. Only call this when the user explicitly asked to send, and only with a draft_id from mail_draft. Sending cannot be undone.",
        "parameters": {
            "type": "object",
            "properties": {"draft_id": {"type": "string", "description": "Draft id returned by mail_draft."}},
            "required": ["draft_id"],
        },
    },
}

# ---- Google Drive: the workspace's connected Drive ----
TOOL_SCHEMAS["drive_search"] = {
    "type": "function",
    "function": {
        "name": "drive_search",
        "description": "Search the workspace's connected Google Drive by file name or content (or list recent files when query is empty).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words to look for in names or content. Empty = recent files."},
                "limit": {"type": "integer", "description": "Max files (1-25, default 10)."},
            },
        },
    },
}
TOOL_SCHEMAS["drive_read"] = {
    "type": "function",
    "function": {
        "name": "drive_read",
        "description": "Read a Drive file's text (Docs/Sheets/Slides are exported as text; plain text/JSON/CSV are read directly).",
        "parameters": {
            "type": "object",
            "properties": {"file_id": {"type": "string", "description": "File id from drive_search."}},
            "required": ["file_id"],
        },
    },
}
TOOL_SCHEMAS["drive_create"] = {
    "type": "function",
    "function": {
        "name": "drive_create",
        "description": "Create a new text file in the connected Google Drive with the given name and content.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "File name, e.g. notes.md"},
                "content": {"type": "string", "description": "Full file content."},
                "mime_type": {"type": "string", "description": "Default text/plain; e.g. text/markdown, text/csv."},
                "folder_id": {"type": "string", "description": "Optional Drive folder id."},
            },
            "required": ["name", "content"],
        },
    },
}

COMPUTER_TOOL_NAMES = ["browser_navigate", "browser_read", "browser_click", "browser_type", "browser_screenshot", "browser_wait"]
MAIL_TOOL_NAMES = ["mail_search", "mail_read", "mail_draft", "mail_send"]
DRIVE_TOOL_NAMES = ["drive_search", "drive_read", "drive_create"]

# ---- Google Calendar: the workspace's connected calendar ----
# Times are written the way a person says them ("2026-12-18 15:00") and read in
# the workspace's CALENDAR_TIMEZONE; a plain date makes an all-day event.
TOOL_SCHEMAS["calendar_list"] = {
    "type": "function",
    "function": {
        "name": "calendar_list",
        "description": "List the connected Google account's calendars (id, name, primary, access role). Call this first when you need a calendar id other than 'primary'.",
        "parameters": {"type": "object", "properties": {}},
    },
}
TOOL_SCHEMAS["calendar_events"] = {
    "type": "function",
    "function": {
        "name": "calendar_events",
        "description": "List events in a time window (default: now to 7 days ahead), optionally filtered by words. Returns id, title, start, end, location and link for each.",
        "parameters": {
            "type": "object",
            "properties": {
                "time_min": {"type": "string", "description": "Window start, e.g. 2026-12-18 or 2026-12-18 09:00. Empty = now."},
                "time_max": {"type": "string", "description": "Window end. Empty = 7 days after the start."},
                "query": {"type": "string", "description": "Optional words to match in the event title/description."},
                "calendar_id": {"type": "string", "description": "Calendar id from calendar_list; default 'primary'."},
                "limit": {"type": "integer", "description": "Max events (1-50, default 20)."},
            },
        },
    },
}
TOOL_SCHEMAS["calendar_read"] = {
    "type": "function",
    "function": {
        "name": "calendar_read",
        "description": "Read one calendar event in full: description, attendees, location, conference link and recurrence.",
        "parameters": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "Event id from calendar_events."},
                "calendar_id": {"type": "string", "description": "Calendar id; default 'primary'."},
            },
            "required": ["event_id"],
        },
    },
}
TOOL_SCHEMAS["calendar_create_event"] = {
    "type": "function",
    "function": {
        "name": "calendar_create_event",
        "description": "Create a real event in the connected Google Calendar. Use it whenever the user asks to schedule, book or add a meeting/reminder. A plain date (2026-12-18) makes an all-day event; a time (2026-12-18 15:00) makes a timed one.",
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "Event title."},
                "start": {"type": "string", "description": "Start: 2026-12-18 15:00 or 2026-12-18 (all day)."},
                "end": {"type": "string", "description": "End. Empty = one hour later (or the next day for all-day events)."},
                "description": {"type": "string", "description": "Optional details/agenda."},
                "location": {"type": "string", "description": "Optional place or meeting link."},
                "attendees": {"type": "array", "items": {"type": "string"}, "description": "Optional guest email addresses."},
                "calendar_id": {"type": "string", "description": "Calendar id; default 'primary'."},
            },
            "required": ["summary", "start"],
        },
    },
}
TOOL_SCHEMAS["calendar_update_event"] = {
    "type": "function",
    "function": {
        "name": "calendar_update_event",
        "description": "Change an existing event (title, start, end, description or location). Only the fields you pass are changed.",
        "parameters": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "Event id from calendar_events."},
                "summary": {"type": "string", "description": "New title."},
                "start": {"type": "string", "description": "New start, e.g. 2026-12-18 16:00."},
                "end": {"type": "string", "description": "New end."},
                "description": {"type": "string", "description": "New description."},
                "location": {"type": "string", "description": "New location."},
                "calendar_id": {"type": "string", "description": "Calendar id; default 'primary'."},
            },
            "required": ["event_id"],
        },
    },
}
TOOL_SCHEMAS["calendar_delete_event"] = {
    "type": "function",
    "function": {
        "name": "calendar_delete_event",
        "description": "Delete an event. This cannot be undone: the first call only asks for confirmation; repeat it with confirmed=true after the user agrees.",
        "parameters": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "Event id from calendar_events."},
                "calendar_id": {"type": "string", "description": "Calendar id; default 'primary'."},
                "confirmed": {"type": "boolean", "description": "Set true only after the user explicitly agreed to delete."},
            },
            "required": ["event_id"],
        },
    },
}
CALENDAR_TOOL_NAMES = [
    "calendar_list", "calendar_events", "calendar_read",
    "calendar_create_event", "calendar_update_event", "calendar_delete_event",
]

# ---- Notion: the workspace's connected Notion workspace ----
# Reading finds the pages an agent should update; the two create tools put a
# whole document or database into Notion from the model's own spec, so one
# prompt ("make a project plan page in Notion") produces real nested content.
TOOL_SCHEMAS["notion_search"] = {
    "type": "function",
    "function": {
        "name": "notion_search",
        "description": "Search the workspace's connected Notion for pages and databases by title (or list recently edited ones when query is empty). Returns id, title, type and url.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words to match in page or database titles. Empty = recently edited."},
                "limit": {"type": "integer", "description": "Max results (1-25, default 10)."},
            },
        },
    },
}
TOOL_SCHEMAS["notion_read"] = {
    "type": "function",
    "function": {
        "name": "notion_read",
        "description": "Read a Notion page: its properties and full text (headings, paragraphs, bullets, tables) with headings marked as markdown.",
        "parameters": {
            "type": "object",
            "properties": {"page_id": {"type": "string", "description": "Page id from notion_search."}},
            "required": ["page_id"],
        },
    },
}
TOOL_SCHEMAS["notion_create_page"] = {
    "type": "function",
    "function": {
        "name": "notion_create_page",
        "description": (
            "Create a real page in the connected Notion workspace with markdown content: "
            "headings (# / ## / ###), bullets (-), numbered lists, quotes (>), dividers (---), "
            "fenced code blocks and table rows (| a | b |). Indent bullets by two spaces to nest "
            "them. Use this whenever the user asks you to make, write, build or add something "
            "in Notion — write the full content, not a summary."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Page title."},
                "markdown": {"type": "string", "description": "Full page body as markdown."},
                "parent_page_id": {"type": "string", "description": "Optional page id to create the page under. Omit to create it at the workspace root."},
                "database_id": {"type": "string", "description": "Optional database id to add the page as a row in."},
                "icon": {"type": "string", "description": "Optional single emoji icon, e.g. 📊"},
            },
            "required": ["title"],
        },
    },
}
TOOL_SCHEMAS["notion_append"] = {
    "type": "function",
    "function": {
        "name": "notion_append",
        "description": "Append markdown content (same syntax as notion_create_page) to the end of an existing Notion page.",
        "parameters": {
            "type": "object",
            "properties": {
                "page_id": {"type": "string", "description": "Page id from notion_search."},
                "markdown": {"type": "string", "description": "Content to add."},
            },
            "required": ["page_id", "markdown"],
        },
    },
}
TOOL_SCHEMAS["notion_create_database"] = {
    "type": "function",
    "function": {
        "name": "notion_create_database",
        "description": (
            "Create a real Notion database under a page, with typed columns and its rows. "
            "Use this for trackers, logs, inventories or any table the user wants in Notion."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Database title."},
                "parent_page_id": {"type": "string", "description": "Page id the database lives under (from notion_search)."},
                "properties": {
                    "type": "array",
                    "description": "Columns. Each: {name, type, options}. type is select, multi_select, number, date, checkbox, url, email or rich_text.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "type": {"type": "string"},
                            "options": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["name"],
                    },
                },
                "rows": {
                    "type": "array",
                    "description": "Rows as objects keyed by column name. The title column is Name.",
                    "items": {"type": "object"},
                },
            },
            "required": ["title", "parent_page_id"],
        },
    },
}
NOTION_TOOL_NAMES = [
    "notion_search", "notion_read", "notion_create_page", "notion_append", "notion_create_database",
]

# Jira: read the workspace's projects and issues, then act on them for real.
TOOL_SCHEMAS["jira_projects"] = {
    "type": "function",
    "function": {
        "name": "jira_projects",
        "description": "List the Jira projects this workspace's connection can see (key, name, type, url).",
        "parameters": {"type": "object", "properties": {}},
    },
}
TOOL_SCHEMAS["jira_search"] = {
    "type": "function",
    "function": {
        "name": "jira_search",
        "description": "Search Jira issues with a JQL query (e.g. 'project = SAM1 AND status != Done ORDER BY updated DESC'). Returns key, summary, status, assignee, priority and url.",
        "parameters": {
            "type": "object",
            "properties": {
                "jql": {"type": "string", "description": "JQL query. Empty = most recently updated issues."},
                "limit": {"type": "integer", "description": "Max issues (1-50, default 20)."},
            },
        },
    },
}
TOOL_SCHEMAS["jira_read"] = {
    "type": "function",
    "function": {
        "name": "jira_read",
        "description": "Read one Jira issue by key or id: summary, status, description, comments and the statuses it can move to.",
        "parameters": {
            "type": "object",
            "properties": {"key": {"type": "string", "description": "Issue key (e.g. KAN-3) or id."}},
            "required": ["key"],
        },
    },
}
TOOL_SCHEMAS["jira_create_issue"] = {
    "type": "function",
    "function": {
        "name": "jira_create_issue",
        "description": "Create a real Jira issue in a project. Use this whenever the user asks you to file, log or track something in Jira.",
        "parameters": {
            "type": "object",
            "properties": {
                "project_key": {"type": "string", "description": "Project key from jira_projects, e.g. SAM1."},
                "summary": {"type": "string", "description": "Issue title."},
                "description": {"type": "string", "description": "Full description (plain text; newlines become paragraphs)."},
                "issue_type": {"type": "string", "description": "Issue type name, e.g. Task, Bug, Story (default Task)."},
                "priority": {"type": "string", "description": "Priority name, e.g. High — optional."},
                "assignee": {"type": "string", "description": "Assignee accountId — optional."},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Labels — optional."},
            },
            "required": ["project_key", "summary"],
        },
    },
}
TOOL_SCHEMAS["jira_comment"] = {
    "type": "function",
    "function": {
        "name": "jira_comment",
        "description": "Add a comment to an existing Jira issue.",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Issue key or id."},
                "body": {"type": "string", "description": "Comment text."},
            },
            "required": ["key", "body"],
        },
    },
}
TOOL_SCHEMAS["jira_transition"] = {
    "type": "function",
    "function": {
        "name": "jira_transition",
        "description": "Move a Jira issue to another status (e.g. 'In Progress', 'Done'). jira_read lists the names available for that issue.",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Issue key or id."},
                "status": {"type": "string", "description": "Target status name, exactly as jira_read reports it."},
            },
            "required": ["key", "status"],
        },
    },
}
JIRA_TOOL_NAMES = [
    "jira_projects", "jira_search", "jira_read", "jira_create_issue", "jira_comment", "jira_transition",
]

# Confluence: search and read always; create/update report honestly when the
# connection was granted read-only scopes.
TOOL_SCHEMAS["confluence_search"] = {
    "type": "function",
    "function": {
        "name": "confluence_search",
        "description": "Search the workspace's connected Confluence pages with CQL (e.g. 'type=page AND title ~ \"plan\" ORDER BY lastmodified DESC'). Returns id, title, space, version and url.",
        "parameters": {
            "type": "object",
            "properties": {
                "cql": {"type": "string", "description": "CQL query. Empty = most recently modified pages."},
                "limit": {"type": "integer", "description": "Max pages (1-25, default 10)."},
            },
        },
    },
}
TOOL_SCHEMAS["confluence_read"] = {
    "type": "function",
    "function": {
        "name": "confluence_read",
        "description": "Read a Confluence page's full body as text (headings, bullets, tables).",
        "parameters": {
            "type": "object",
            "properties": {"page_id": {"type": "string", "description": "Page id from confluence_search."}},
            "required": ["page_id"],
        },
    },
}
TOOL_SCHEMAS["confluence_create_page"] = {
    "type": "function",
    "function": {
        "name": "confluence_create_page",
        "description": "Create a Confluence page from markdown (headings, bullets, paragraphs). Needs a connection granted write:confluence-content.",
        "parameters": {
            "type": "object",
            "properties": {
                "space_key": {"type": "string", "description": "Space key, e.g. SD."},
                "title": {"type": "string", "description": "Page title."},
                "markdown": {"type": "string", "description": "Page body as markdown."},
                "parent_id": {"type": "string", "description": "Optional parent page id."},
            },
            "required": ["space_key", "title"],
        },
    },
}
CONFLUENCE_TOOL_NAMES = [
    "confluence_search", "confluence_read", "confluence_create_page",
]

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
        # Filled by the handoff tool: the next agent to run, if this agent
        # handed the work over. The engine reads it after the tool loop.
        self.handoff: dict | None = None
        # Sending mail is irreversible: the first mail_send call only asks,
        # and the send happens when the model repeats it with confirmed=true.
        self.mail_send_pending: dict | None = None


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


async def _handoff(ctx: ToolContext, args: dict) -> dict:
    """Record a real handoff to another workspace agent.

    The handler only validates and records the request; the engine starts the
    next agent's run after this one finishes (see engine.execute_agent_run).
    """
    wanted = str(args.get("agent") or "").strip()
    summary = str(args.get("summary") or "").strip()
    if not wanted:
        return {"error": "agent is required — use a slug or name from your handoff targets"}
    if not summary:
        return {"error": "summary is required — tell the next agent what is done and what is left"}

    from app.models.agent import Agent

    result = await ctx.db.execute(
        select(Agent).where(
            Agent.workspace_id == ctx.workspace_id,
            Agent.deleted_at.is_(None),
            Agent.is_active.is_(True),
        )
    )
    agents = list(result.scalars().all())
    needle = wanted.lower().lstrip("@")
    target = next(
        (a for a in agents if a.slug.lower() == needle or a.name.lower() == needle),
        None,
    )
    if target is None:
        options = ", ".join(sorted(f"{a.slug} ({a.name})" for a in agents)) or "(no other agents)"
        return {"error": f"no agent matches '{wanted}' in this workspace. Available: {options}"}
    if ctx.agent_id is not None and target.id == ctx.agent_id:
        return {"error": "you cannot hand off to yourself — finish the work or name another agent"}

    ctx.handoff = {
        "target_agent_id": str(target.id),
        "target_agent_name": target.name,
        "reason": str(args.get("reason") or "").strip(),
        "summary": summary,
    }
    return {
        "status": "handed_off",
        "to": f"{target.name} (@{target.slug})",
        "note": "The next agent will continue from your summary. End your reply with a short note that you handed this to them.",
    }


async def _mail_search(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import mail

    try:
        messages = await mail.search_mail(
            ctx.db, ctx.workspace_id, str(args.get("query") or ""), limit=args.get("limit") or 10
        )
    except mail.MailNotConnected as exc:
        return {"error": str(exc)}
    return {"count": len(messages), "messages": messages}


async def _mail_read(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import mail

    message_id = str(args.get("message_id") or "").strip()
    if not message_id:
        return {"error": "message_id is required (get it from mail_search)"}
    try:
        return await mail.read_mail(ctx.db, ctx.workspace_id, message_id)
    except mail.MailNotConnected as exc:
        return {"error": str(exc)}


async def _mail_draft(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import mail

    to = [str(a).strip() for a in (args.get("to") or []) if str(a).strip()]
    subject = str(args.get("subject") or "").strip()
    body = str(args.get("body") or "")
    if not to or not subject or not body.strip():
        return {"error": "to, subject and body are required"}
    cc = [str(a).strip() for a in (args.get("cc") or []) if str(a).strip()]
    try:
        return await mail.create_draft(
            ctx.db, ctx.workspace_id, to=to, subject=subject, body=body, cc=cc
        )
    except mail.MailNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}


async def _mail_send(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import mail

    draft_id = str(args.get("draft_id") or "").strip()
    if not draft_id:
        return {"error": "draft_id is required (create the draft with mail_draft first)"}
    confirmed = bool(args.get("confirmed"))
    if not confirmed:
        # Ask once: the model shows this to the user and only repeats the
        # call with confirmed=true after they agree.
        ctx.mail_send_pending = {"draft_id": draft_id}
        return {
            "status": "confirmation_required",
            "draft_id": draft_id,
            "ask": "Sending this email cannot be undone. Ask the user to confirm, then call mail_send again with confirmed=true.",
        }
    try:
        result = await mail.send_draft(ctx.db, ctx.workspace_id, draft_id)
    except mail.MailNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    ctx.mail_send_pending = None
    return result


async def _drive_search(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import drive

    try:
        files = await drive.search_files(
            ctx.db, ctx.workspace_id, str(args.get("query") or ""), limit=args.get("limit") or 10
        )
    except drive.DriveNotConnected as exc:
        return {"error": str(exc)}
    return {"count": len(files), "files": files}


async def _drive_read(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import drive

    file_id = str(args.get("file_id") or "").strip()
    if not file_id:
        return {"error": "file_id is required (get it from drive_search)"}
    try:
        return await drive.read_file(ctx.db, ctx.workspace_id, file_id)
    except drive.DriveNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}


async def _drive_create(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import drive

    name = str(args.get("name") or "").strip()
    content = str(args.get("content") or "")
    if not name or not content.strip():
        return {"error": "name and content are required"}
    try:
        return await drive.create_file(
            ctx.db,
            ctx.workspace_id,
            name=name,
            content=content,
            mime_type=str(args.get("mime_type") or "text/plain"),
            folder_id=str(args.get("folder_id") or ""),
        )
    except drive.DriveNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}


async def _notion_search(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import notion

    try:
        results = await notion.search(
            ctx.db, ctx.workspace_id, str(args.get("query") or ""), limit=args.get("limit") or 10
        )
    except notion.NotionNotConnected as exc:
        return {"error": str(exc)}
    return {"count": len(results), "results": results}


async def _notion_read(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import notion

    page_id = str(args.get("page_id") or "").strip()
    if not page_id:
        return {"error": "page_id is required (get it from notion_search)"}
    try:
        return await notion.read_page(ctx.db, ctx.workspace_id, page_id)
    except notion.NotionNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}


async def _notion_create_page(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import notion

    title = str(args.get("title") or "").strip()
    if not title:
        return {"error": "title is required"}
    try:
        result = await notion.create_page(
            ctx.db,
            ctx.workspace_id,
            title=title,
            markdown=str(args.get("markdown") or ""),
            parent_page_id=str(args.get("parent_page_id") or "").strip(),
            database_id=str(args.get("database_id") or "").strip(),
            icon=str(args.get("icon") or "").strip(),
        )
    except notion.NotionNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    await _record(ctx, "notion.create_page")
    return result


async def _notion_append(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import notion

    page_id = str(args.get("page_id") or "").strip()
    markdown = str(args.get("markdown") or "")
    if not page_id or not markdown.strip():
        return {"error": "page_id and markdown are required"}
    try:
        result = await notion.append_content(ctx.db, ctx.workspace_id, page_id, markdown)
    except notion.NotionNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except ValueError as exc:
        return {"error": str(exc)}
    await _record(ctx, "notion.append")
    return result


async def _notion_create_database(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import notion

    title = str(args.get("title") or "").strip()
    parent_page_id = str(args.get("parent_page_id") or "").strip()
    if not title:
        return {"error": "title is required"}
    if not parent_page_id:
        return {"error": "parent_page_id is required — search Notion for the page the database belongs under"}
    columns = {}
    for col in args.get("properties") or []:
        if isinstance(col, dict) and str(col.get("name") or "").strip():
            columns[str(col["name"]).strip()] = {
                "type": str(col.get("type") or "rich_text"),
                "options": col.get("options") or [],
            }
    rows = [r for r in (args.get("rows") or []) if isinstance(r, dict)]
    try:
        result = await notion.create_database(
            ctx.db, ctx.workspace_id,
            title=title, parent_page_id=parent_page_id, properties=columns, rows=rows,
        )
    except notion.NotionNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    await _record(ctx, "notion.create_database")
    return result


async def _jira_projects(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import jira

    try:
        projects = await jira.list_projects(ctx.db, ctx.workspace_id)
    except jira.JiraNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    return {"count": len(projects), "projects": projects}


async def _jira_search(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import jira

    try:
        return await jira.search_issues(
            ctx.db, ctx.workspace_id, str(args.get("jql") or ""), limit=args.get("limit") or 20
        )
    except jira.JiraNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except RuntimeError as exc:
        return {"error": str(exc)}


async def _jira_read(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import jira

    key = str(args.get("key") or "").strip()
    if not key:
        return {"error": "key is required (e.g. KAN-3, from jira_search)"}
    try:
        return await jira.get_issue(ctx.db, ctx.workspace_id, key)
    except jira.JiraNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}


async def _jira_create_issue(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import jira

    project_key = str(args.get("project_key") or "").strip()
    summary = str(args.get("summary") or "").strip()
    if not project_key or not summary:
        return {"error": "project_key and summary are required"}
    labels = [str(x) for x in (args.get("labels") or []) if str(x).strip()]
    try:
        result = await jira.create_issue(
            ctx.db, ctx.workspace_id,
            project_key=project_key, summary=summary,
            issue_type=str(args.get("issue_type") or "Task"),
            description=str(args.get("description") or ""),
            priority=str(args.get("priority") or ""),
            assignee=str(args.get("assignee") or ""),
            labels=labels,
        )
    except jira.JiraNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except RuntimeError as exc:
        return {"error": str(exc)}
    await _record(ctx, "jira.create_issue")
    return result


async def _jira_comment(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import jira

    key = str(args.get("key") or "").strip()
    body = str(args.get("body") or "").strip()
    if not key or not body:
        return {"error": "key and body are required"}
    try:
        result = await jira.add_comment(ctx.db, ctx.workspace_id, key, body)
    except jira.JiraNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    await _record(ctx, "jira.comment")
    return result


async def _jira_transition(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import jira

    key = str(args.get("key") or "").strip()
    status = str(args.get("status") or "").strip()
    if not key or not status:
        return {"error": "key and status are required"}
    try:
        result = await jira.transition_issue(ctx.db, ctx.workspace_id, key, status)
    except jira.JiraNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except ValueError as exc:
        return {"error": str(exc)}
    await _record(ctx, "jira.transition")
    return result


async def _confluence_search(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import confluence

    try:
        return await confluence.search_pages(
            ctx.db, ctx.workspace_id, str(args.get("cql") or ""), limit=args.get("limit") or 10
        )
    except confluence.ConfluenceNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except RuntimeError as exc:
        return {"error": str(exc)}


async def _confluence_read(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import confluence

    page_id = str(args.get("page_id") or "").strip()
    if not page_id:
        return {"error": "page_id is required (get it from confluence_search)"}
    try:
        return await confluence.read_page(ctx.db, ctx.workspace_id, page_id)
    except confluence.ConfluenceNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except RuntimeError as exc:
        return {"error": str(exc)}


async def _confluence_create_page(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import confluence

    space_key = str(args.get("space_key") or "").strip()
    title = str(args.get("title") or "").strip()
    if not space_key or not title:
        return {"error": "space_key and title are required"}
    try:
        result = await confluence.create_page(
            ctx.db, ctx.workspace_id,
            space_key=space_key, title=title,
            markdown=str(args.get("markdown") or ""),
            parent_id=str(args.get("parent_id") or "").strip(),
        )
    except confluence.ConfluenceNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except RuntimeError as exc:
        return {"error": str(exc)}
    await _record(ctx, "confluence.create_page")
    return result


async def _calendar_list(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import google_calendar

    try:
        return await google_calendar.list_calendars(ctx.db, ctx.workspace_id)
    except google_calendar.CalendarNotConnected as exc:
        return {"error": str(exc)}


async def _calendar_events(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import google_calendar

    try:
        return await google_calendar.list_events(
            ctx.db, ctx.workspace_id,
            time_min=str(args.get("time_min") or ""),
            time_max=str(args.get("time_max") or ""),
            query=str(args.get("query") or ""),
            calendar_id=str(args.get("calendar_id") or "primary"),
            limit=args.get("limit") or 20,
        )
    except google_calendar.CalendarNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except (RuntimeError, ValueError) as exc:
        return {"error": str(exc)}


async def _calendar_read(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import google_calendar

    event_id = str(args.get("event_id") or "").strip()
    if not event_id:
        return {"error": "event_id is required (get it from calendar_events)"}
    try:
        return await google_calendar.read_event(
            ctx.db, ctx.workspace_id, event_id,
            calendar_id=str(args.get("calendar_id") or "primary"),
        )
    except google_calendar.CalendarNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except RuntimeError as exc:
        return {"error": str(exc)}


async def _calendar_create_event(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import google_calendar

    summary = str(args.get("summary") or "").strip()
    start = str(args.get("start") or "").strip()
    if not summary or not start:
        return {"error": "summary and start are required"}
    attendees = args.get("attendees") or []
    if not isinstance(attendees, list):
        attendees = [str(attendees)]
    try:
        result = await google_calendar.create_event(
            ctx.db, ctx.workspace_id,
            summary=summary, start=start, end=str(args.get("end") or ""),
            description=str(args.get("description") or ""),
            location=str(args.get("location") or ""),
            attendees=[str(a) for a in attendees],
            calendar_id=str(args.get("calendar_id") or "primary"),
        )
    except google_calendar.CalendarNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except (RuntimeError, ValueError) as exc:
        return {"error": str(exc)}
    await _record(ctx, "calendar.create_event")
    return result


async def _calendar_update_event(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import google_calendar

    event_id = str(args.get("event_id") or "").strip()
    if not event_id:
        return {"error": "event_id is required (get it from calendar_events)"}
    try:
        result = await google_calendar.update_event(
            ctx.db, ctx.workspace_id, event_id,
            calendar_id=str(args.get("calendar_id") or "primary"),
            summary=str(args.get("summary") or ""),
            start=str(args.get("start") or ""),
            end=str(args.get("end") or ""),
            description=str(args.get("description") or ""),
            location=str(args.get("location") or ""),
        )
    except google_calendar.CalendarNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except (RuntimeError, ValueError) as exc:
        return {"error": str(exc)}
    await _record(ctx, "calendar.update_event")
    return result


async def _calendar_delete_event(ctx: ToolContext, args: dict) -> dict:
    from app.integrations import google_calendar

    event_id = str(args.get("event_id") or "").strip()
    if not event_id:
        return {"error": "event_id is required (get it from calendar_events)"}
    calendar_id = str(args.get("calendar_id") or "primary")
    if not bool(args.get("confirmed")):
        # Deleting cannot be undone: ask once, delete only when repeated.
        return {
            "status": "confirmation_required",
            "event_id": event_id,
            "ask": "Deleting this event cannot be undone. Ask the user to confirm, then call calendar_delete_event again with confirmed=true.",
        }
    try:
        result = await google_calendar.delete_event(
            ctx.db, ctx.workspace_id, event_id, calendar_id=calendar_id
        )
    except google_calendar.CalendarNotConnected as exc:
        return {"error": str(exc)}
    except PermissionError as exc:
        return {"error": str(exc)}
    except RuntimeError as exc:
        return {"error": str(exc)}
    await _record(ctx, "calendar.delete_event")
    return result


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
    "handoff": _handoff,
    "mail_search": _mail_search,
    "mail_read": _mail_read,
    "mail_draft": _mail_draft,
    "mail_send": _mail_send,
    "drive_search": _drive_search,
    "drive_read": _drive_read,
    "drive_create": _drive_create,
    "calendar_list": _calendar_list,
    "calendar_events": _calendar_events,
    "calendar_read": _calendar_read,
    "calendar_create_event": _calendar_create_event,
    "calendar_update_event": _calendar_update_event,
    "calendar_delete_event": _calendar_delete_event,
    "notion_search": _notion_search,
    "notion_read": _notion_read,
    "notion_create_page": _notion_create_page,
    "notion_append": _notion_append,
    "notion_create_database": _notion_create_database,
    "jira_projects": _jira_projects,
    "jira_search": _jira_search,
    "jira_read": _jira_read,
    "jira_create_issue": _jira_create_issue,
    "jira_comment": _jira_comment,
    "jira_transition": _jira_transition,
    "confluence_search": _confluence_search,
    "confluence_read": _confluence_read,
    "confluence_create_page": _confluence_create_page,
    "browser_navigate": _browser_navigate,
    "browser_read": _browser_read,
    "browser_click": _browser_click,
    "browser_type": _browser_type,
    "browser_screenshot": _browser_screenshot,
    "browser_wait": _browser_wait,
})

# Codebase tool (agents reading and fixing this project's code). Registered
# like every other tool, so an agent gets it only by listing "codebase" in its
# tools. Its schema and sandboxing live in app.agents.codebase.
from app.agents import codebase as _codebase  # noqa: E402

TOOL_SCHEMAS["codebase"] = _codebase.SCHEMA
_HANDLERS["codebase"] = _codebase.codebase_tool
ALL_TOOL_NAMES = sorted(TOOL_SCHEMAS)

# Run-check tool (agents verifying a fix by running an operator-defined check).
# Registered like every other tool; the command lines live in settings, never
# in the model's arguments. See app.agents.run_check.
from app.agents import run_check as _run_check  # noqa: E402

TOOL_SCHEMAS["run_check"] = _run_check.SCHEMA
_HANDLERS["run_check"] = _run_check.run_check_tool
ALL_TOOL_NAMES = sorted(TOOL_SCHEMAS)
