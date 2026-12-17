"""Jira access for agents (real API calls, no simulation).

Agents use these through the jira tools in app.agents.tools: list projects,
search issues with JQL, read one issue, create issues and change their status.

Atlassian Cloud tokens are scoped to a site ("cloud"), so every call goes to
https://api.atlassian.com/ex/jira/{cloud_id}/rest/api/3/... The cloud id was
discovered at connect time and stored in the integration's config; when it is
missing it is looked up once from accessible-resources.

Access comes from the workspace's connected Jira integration; when none is
connected the caller gets an honest error telling the user to connect it.

Jira Cloud REST reference: https://developer.atlassian.com/cloud/jira/platform/rest/v3/
"""
from __future__ import annotations

import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.integration import Integration
from app.services import integration_service

ATLASSIAN_API = "https://api.atlassian.com"

# Jira Cloud documents ADF for rich fields but accepts plain text (or wiki
# markup with the right field config); paragraphs of plain text are the most
# portable for a summary/description the user will read.
MAX_RESULTS = 50

# Test seam: tests inject an httpx transport so the real request-building and
# response-parsing code runs against realistic Jira payloads, no network.
_jira_transport: httpx.AsyncBaseTransport | None = None


def set_jira_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _jira_transport
    _jira_transport = transport


class JiraNotConnected(Exception):
    """No usable Jira connection in this workspace."""


async def _token(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    try:
        token = await integration_service.usable_access_token(db, workspace_id, "jira")
    except Exception as exc:  # not_found etc. -> one clear message for the agent
        raise JiraNotConnected(
            "No connected Jira integration in this workspace. Connect Jira in "
            "Integrations first (Manager permission)."
        ) from exc
    if not token:
        raise JiraNotConnected("The stored Jira credential has no access token; reconnect Jira.")
    return token


async def _cloud_id(db: AsyncSession, workspace_id: uuid.UUID, token: str) -> str:
    result = await db.execute(
        select(Integration).where(
            Integration.workspace_id == workspace_id,
            Integration.provider == "jira",
            Integration.status == "CONNECTED",
        )
    )
    integration = result.scalars().first()
    cloud_id = str(((integration.config or {}) if integration else {}).get("cloud_id") or "")
    if cloud_id:
        return cloud_id
    # Older connections may predate cloud_id being stored: discover it once.
    timeout = get_settings().integration_probe_timeout_seconds or 30
    async with httpx.AsyncClient(timeout=timeout, transport=_jira_transport) as client:
        response = await client.get(
            f"{ATLASSIAN_API}/oauth/token/accessible-resources",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
    if response.status_code < 400:
        resources = response.json() or []
        if resources:
            return str(resources[0].get("id") or "")
    raise JiraNotConnected(
        "Jira is connected but no Jira site was found for it; reconnect Jira in Integrations."
    )


async def _request(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    method: str,
    path: str,
    *,
    json: dict | None = None,
    params: dict | None = None,
):
    token = await _token(db, workspace_id)
    cloud_id = await _cloud_id(db, workspace_id, token)
    timeout = get_settings().integration_probe_timeout_seconds or 30
    url = f"{ATLASSIAN_API}/ex/jira/{cloud_id}/rest/api/3{path}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=timeout, transport=_jira_transport) as client:
        response = await client.request(method, url, headers=headers, json=json, params=params)
    if response.status_code == 401:
        raise JiraNotConnected(
            "Jira rejected the stored credential (revoked or invalid). Reconnect Jira in Integrations."
        )
    if response.status_code == 403:
        raise PermissionError(
            "The Jira connection lacks permission for this action. Check the app's Jira "
            "scopes and that the account can see the project."
        )
    if response.status_code == 404:
        raise PermissionError("Jira could not find that project, issue or user. Check the key/id.")
    if response.status_code >= 400:
        detail = response.text[:300]
        try:
            data = response.json()
            messages = data.get("errorMessages") or []
            errors = data.get("errors") or {}
            parts = [str(m) for m in messages] + [f"{k}: {v}" for k, v in errors.items()]
            if parts:
                detail = "; ".join(parts)[:300]
        except ValueError:
            pass
        raise RuntimeError(f"Jira HTTP {response.status_code}: {detail}")
    if response.status_code == 204 or not response.content:
        return {}
    return response.json()


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _user_name(person: dict | None) -> str:
    if not person:
        return ""
    return person.get("displayName") or person.get("accountId") or ""


def _browse_url(issue: dict, site_url: str) -> str:
    key = issue.get("key")
    if not key:
        return ""
    base = site_url.rstrip("/") or issue.get("self", "").split("/rest/")[0]
    return f"{base}/browse/{key}"


def _issue_summary(issue: dict, site_url: str = "") -> dict:
    fields = issue.get("fields") or {}
    status = fields.get("status") or {}
    issue_type = fields.get("issuetype") or {}
    return {
        "key": issue.get("key"),
        "id": issue.get("id"),
        "summary": fields.get("summary") or "",
        "type": issue_type.get("name") or "",
        "status": status.get("name") or "",
        "assignee": _user_name(fields.get("assignee")),
        "priority": (fields.get("priority") or {}).get("name") or "",
        "updated": fields.get("updated") or "",
        "url": _browse_url(issue, site_url),
    }


async def _site_url(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    result = await db.execute(
        select(Integration.config).where(
            Integration.workspace_id == workspace_id,
            Integration.provider == "jira",
            Integration.status == "CONNECTED",
        )
    )
    config = result.scalars().first() or {}
    return str(config.get("site_url") or "")


def _description_text(value) -> str:
    """ADF document (or plain string) -> readable text."""
    if not value:
        return ""
    if isinstance(value, str):
        return value
    lines: list[str] = []

    def walk(node) -> None:
        if not isinstance(node, dict):
            return
        ntype = node.get("type")
        if ntype == "text":
            lines.append(node.get("text") or "")
        for child in node.get("content") or []:
            walk(child)
        if ntype in ("paragraph", "heading", "listItem", "codeBlock", "blockquote"):
            lines.append("\n")

    walk(value)
    return "".join(lines).strip()


async def list_projects(db: AsyncSession, workspace_id: uuid.UUID) -> list[dict]:
    data = await _request(db, workspace_id, "GET", "/project", params={"maxResults": MAX_RESULTS})
    site = (await _site_url(db, workspace_id)).rstrip("/")
    return [
        {
            "key": p.get("key"),
            "id": p.get("id"),
            "name": p.get("name") or "",
            "type": p.get("projectTypeKey") or "",
            "url": f"{site}/jira/software/projects/{p.get('key')}/summary" if site and p.get("key") else "",
        }
        for p in data or []
    ]


async def search_issues(
    db: AsyncSession, workspace_id: uuid.UUID, jql: str, *, limit: int = 20
) -> dict:
    """Run a JQL query with the newer /search/jql endpoint (the old one is removed)."""
    limit = max(1, min(int(limit or 20), MAX_RESULTS))
    jql = (jql or "").strip() or "ORDER BY updated DESC"
    site = await _site_url(db, workspace_id)
    data = await _request(
        db,
        workspace_id,
        "GET",
        "/search/jql",
        params={
            "jql": jql,
            "maxResults": limit,
            "fields": "summary,status,assignee,priority,issuetype,updated",
        },
    )
    issues = [_issue_summary(i, site) for i in data.get("issues") or []]
    return {"jql": jql, "count": len(issues), "issues": issues, "next_page_token": data.get("nextPageToken") or ""}


async def get_issue(db: AsyncSession, workspace_id: uuid.UUID, key_or_id: str) -> dict:
    issue = await _request(db, workspace_id, "GET", f"/issue/{key_or_id}")
    fields = issue.get("fields") or {}
    out = _issue_summary(issue, await _site_url(db, workspace_id))
    out["description"] = _description_text(fields.get("description"))
    out["reporter"] = _user_name(fields.get("reporter"))
    out["created"] = fields.get("created") or ""
    out["labels"] = fields.get("labels") or []
    comments = ((fields.get("comment") or {}).get("comments") or [])[:20]
    out["comments"] = [
        {"author": _user_name(c.get("author")), "body": _description_text(c.get("body"))[:1500],
         "created": c.get("created") or ""}
        for c in comments
    ]
    out["transitions"] = [t.get("name") for t in await _transitions(db, workspace_id, issue.get("id"))]
    return out


async def _transitions(db: AsyncSession, workspace_id: uuid.UUID, issue_id: str) -> list[dict]:
    data = await _request(db, workspace_id, "GET", f"/issue/{issue_id}/transitions")
    return data.get("transitions") or []


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

async def create_issue(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    project_key: str,
    summary: str,
    issue_type: str = "Task",
    description: str = "",
    priority: str = "",
    assignee: str = "",
    labels: list[str] | None = None,
) -> dict:
    fields: dict = {
        "project": {"key": project_key},
        "summary": summary,
        "issuetype": {"name": issue_type or "Task"},
    }
    if description:
        # Jira accepts a plain string for description on many projects; send
        # ADF paragraphs so it renders on every Cloud site.
        fields["description"] = {
            "type": "doc", "version": 1,
            "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": para}]}
                for para in (description.split("\n") or [description])
                if para.strip()
            ],
        }
    if priority:
        fields["priority"] = {"name": priority}
    if assignee:
        fields["assignee"] = {"accountId": assignee}
    if labels:
        fields["labels"] = labels
    issue = await _request(db, workspace_id, "POST", "/issue", json={"fields": fields})
    return {
        "key": issue.get("key"),
        "id": issue.get("id"),
        "summary": summary,
        "url": _browse_url(issue, await _site_url(db, workspace_id)),
    }


async def add_comment(
    db: AsyncSession, workspace_id: uuid.UUID, key_or_id: str, body: str
) -> dict:
    adf = {
        "type": "doc", "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": para}]}
            for para in (body.split("\n") or [body])
            if para.strip()
        ],
    }
    data = await _request(db, workspace_id, "POST", f"/issue/{key_or_id}/comment", json={"body": adf})
    return {"id": data.get("id"), "issue": key_or_id}


async def transition_issue(
    db: AsyncSession, workspace_id: uuid.UUID, key_or_id: str, status_name: str
) -> dict:
    issue = await _request(db, workspace_id, "GET", f"/issue/{key_or_id}", params={"fields": "status"})
    issue_id = issue.get("id") or key_or_id
    wanted = (status_name or "").strip().lower()
    transitions = await _transitions(db, workspace_id, issue_id)
    match = next(
        (t for t in transitions
         if wanted in (str(t.get("name") or "").lower(), str((t.get("to") or {}).get("name") or "").lower())),
        None,
    )
    if match is None:
        available = [t.get("name") for t in transitions]
        raise ValueError(
            f"No transition to '{status_name}' from the issue's current status. "
            f"Available: {', '.join(str(a) for a in available) or 'none'}"
        )
    await _request(
        db, workspace_id, "POST", f"/issue/{issue_id}/transitions",
        json={"transition": {"id": match.get("id")}},
    )
    return {"issue": key_or_id, "status": (match.get("to") or {}).get("name") or match.get("name")}
