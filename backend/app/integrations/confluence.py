"""Confluence access for agents (real API calls, no simulation).

Agents use these through the confluence tools in app.agents.tools: search
pages with CQL, read a page's content as text, and (only when the app was
granted write scopes) create or update pages.

The classic Confluence REST content-by-id and space-list endpoints are
removed on current Cloud sites (HTTP 410), and the v2 API requires the newer
granular scopes, so search is done through /wiki/rest/api/content/search,
which works with the classic read/search scopes. Writing is advertised only
when the stored credential actually carries a write scope; otherwise the
caller gets an honest message telling them which scopes to grant.

Access comes from the workspace's connected Confluence integration; when none
is connected the caller gets an honest error telling the user to connect it.

Confluence Cloud REST reference: https://developer.atlassian.com/cloud/confluence/rest/v1/
"""
from __future__ import annotations

import html
import re
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.integration import Integration
from app.services import integration_service

ATLASSIAN_API = "https://api.atlassian.com"

WRITE_SCOPES = {
    "write:confluence-content",
    "write:confluence-space",
    "write:confluence-groups",
    "write:confluence-content.all",
}

# Test seam: tests inject an httpx transport so the real request-building and
# response-parsing code runs against realistic Confluence payloads, no network.
_confluence_transport: httpx.AsyncBaseTransport | None = None


def set_confluence_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _confluence_transport
    _confluence_transport = transport


class ConfluenceNotConnected(Exception):
    """No usable Confluence connection in this workspace."""


async def _integration(db: AsyncSession, workspace_id: uuid.UUID) -> Integration:
    result = await db.execute(
        select(Integration).where(
            Integration.workspace_id == workspace_id,
            Integration.provider == "confluence",
            Integration.status == "CONNECTED",
        )
    )
    integration = result.scalars().first()
    if integration is None:
        raise ConfluenceNotConnected(
            "No connected Confluence integration in this workspace. Connect Confluence in "
            "Integrations first (Manager permission)."
        )
    return integration


async def _token(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    try:
        token = await integration_service.usable_access_token(db, workspace_id, "confluence")
    except Exception as exc:  # not_found etc. -> one clear message for the agent
        raise ConfluenceNotConnected(
            "No connected Confluence integration in this workspace. Connect Confluence in "
            "Integrations first (Manager permission)."
        ) from exc
    if not token:
        raise ConfluenceNotConnected(
            "The stored Confluence credential has no access token; reconnect Confluence."
        )
    return token


async def can_write(db: AsyncSession, workspace_id: uuid.UUID) -> bool:
    """Whether the stored credential carries a Confluence write scope."""
    integration = await _integration(db, workspace_id)
    return any(str(scope) in WRITE_SCOPES for scope in (integration.scopes or []))


async def _cloud_id(db: AsyncSession, workspace_id: uuid.UUID, token: str) -> str:
    integration = await _integration(db, workspace_id)
    cloud_id = str((integration.config or {}).get("cloud_id") or "")
    if cloud_id:
        return cloud_id
    timeout = get_settings().integration_probe_timeout_seconds or 30
    async with httpx.AsyncClient(timeout=timeout, transport=_confluence_transport) as client:
        response = await client.get(
            f"{ATLASSIAN_API}/oauth/token/accessible-resources",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
    if response.status_code < 400:
        resources = response.json() or []
        for site in resources:
            for scope in site.get("scopes") or []:
                if "confluence" in scope:
                    return str(site.get("id") or "")
        if resources:
            return str(resources[0].get("id") or "")
    raise ConfluenceNotConnected(
        "Confluence is connected but no site was found for it; reconnect Confluence in Integrations."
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
    url = f"{ATLASSIAN_API}/ex/confluence/{cloud_id}/wiki/rest/api{path}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=timeout, transport=_confluence_transport) as client:
        response = await client.request(method, url, headers=headers, json=json, params=params)
    if response.status_code == 401:
        detail = response.text[:200]
        if "scope does not match" in detail.lower():
            raise PermissionError(
                "The Confluence connection's scopes do not allow this. Reading and searching "
                "need read:confluence-content.all and search:confluence; writing needs "
                "write:confluence-content."
            )
        raise ConfluenceNotConnected(
            "Confluence rejected the stored credential (revoked or invalid). "
            "Reconnect Confluence in Integrations."
        )
    if response.status_code == 403:
        raise PermissionError(
            "The Confluence connection lacks permission for this page or space."
        )
    if response.status_code == 404:
        raise PermissionError("Confluence could not find that page or space.")
    if response.status_code == 410:
        raise RuntimeError(
            "Confluence has removed that endpoint on this site. Use confluence_search instead; "
            "pages are read through search."
        )
    if response.status_code >= 400:
        detail = response.text[:300]
        try:
            data = response.json()
            detail = data.get("message") or str((data.get("errors") or [{}])[0].get("title") or detail)
        except (ValueError, IndexError, AttributeError):
            pass
        raise RuntimeError(f"Confluence HTTP {response.status_code}: {detail}")
    if response.status_code == 204 or not response.content:
        return {}
    return response.json()


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

_TAG = re.compile(r"<[^>]+>")


def storage_to_text(value: str) -> str:
    """Confluence storage HTML -> readable text (headings, bullets, tables)."""
    text = value or ""
    text = re.sub(r"<ac:macro[^>]*>", "\n", text)
    text = re.sub(r"</ac:macro>", "\n", text)
    text = re.sub(r"<h([1-6])[^>]*>", lambda m: "\n" + "#" * int(m.group(1)) + " ", text)
    text = re.sub(r"</h[1-6]>", "\n", text)
    text = re.sub(r"<li[^>]*>", "\n- ", text)
    text = re.sub(r"</li>", "", text)
    text = re.sub(r"<tr[^>]*>", "\n", text)
    text = re.sub(r"<t[hd][^>]*>", "", text)
    text = re.sub(r"</t[hd]>", " | ", text)
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"</p>", "\n", text)
    text = re.sub(r"</table>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    out: list[str] = []
    for line in text.splitlines():
        stripped = re.sub(r"\s+", " ", line).strip()
        # collapse runs of empty table cells like " |  |  | "
        stripped = re.sub(r"^(\|\s*)+", "", stripped)
        stripped = re.sub(r"(\s*\|)+$", "", stripped)
        stripped = stripped.strip()
        if stripped and (not out or stripped != out[-1]):
            out.append(stripped)
    return "\n".join(out)


def _page_link(page: dict, site_url: str) -> str:
    webui = ((page.get("_links") or {}).get("webui") or "")
    site = site_url.rstrip("/")
    if webui and site:
        return f"{site}/wiki{webui}"
    return webui


def _page_summary(page: dict, site_url: str) -> dict:
    space = page.get("space") or {}
    return {
        "id": page.get("id"),
        "title": page.get("title") or "",
        "type": page.get("type") or "",
        "status": page.get("status") or "",
        "space": space.get("key") or space.get("name") or "",
        "version": ((page.get("version") or {}).get("number")),
        "url": _page_link(page, site_url),
    }


async def search_pages(
    db: AsyncSession, workspace_id: uuid.UUID, cql: str, *, limit: int = 10
) -> dict:
    """Search content with CQL through /content/search (works with classic scopes)."""
    limit = max(1, min(int(limit or 10), 25))
    query = (cql or "").strip() or "type=page ORDER BY lastmodified DESC"
    data = await _request(
        db,
        workspace_id,
        "GET",
        "/content/search",
        params={"cql": query, "limit": limit, "expand": "space,version"},
    )
    site = await _site_url(db, workspace_id)
    results = [_page_summary(p, site) for p in data.get("results") or []]
    return {"cql": query, "count": len(results), "pages": results}


async def _site_url(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    integration = await _integration(db, workspace_id)
    return str((integration.config or {}).get("site_url") or "")


async def read_page(db: AsyncSession, workspace_id: uuid.UUID, page_id: str) -> dict:
    """Read one page's body. Fetching by id directly is gone, so search does it."""
    data = await _request(
        db,
        workspace_id,
        "GET",
        "/content/search",
        params={"cql": f"id = {page_id}", "limit": 1, "expand": "body.storage,version,space"},
    )
    results = data.get("results") or []
    if not results:
        raise PermissionError(
            "Confluence could not find a page with that id that this connection can read."
        )
    page = results[0]
    if str(page.get("id")) != str(page_id):
        raise PermissionError("Confluence returned a different page; check the page id.")
    body = ((page.get("body") or {}).get("storage") or {}).get("value") or ""
    info = _page_summary(page, await _site_url(db, workspace_id))
    info["text"] = storage_to_text(body)[:12000]
    return info


# ---------------------------------------------------------------------------
# Writing (only offered when the connection carries a write scope)
# ---------------------------------------------------------------------------

async def _require_write(db: AsyncSession, workspace_id: uuid.UUID) -> None:
    if not await can_write(db, workspace_id):
        raise PermissionError(
            "This Confluence connection is read-only: it was granted read and search scopes "
            "only, so pages cannot be created or updated. To let agents write, add "
            "write:confluence-content to the Confluence app's scopes and reconnect Confluence."
        )


def _storage_from_markdown(markdown: str) -> str:
    """A small markdown -> Confluence storage converter for page bodies."""
    blocks: list[str] = []
    list_open = False
    for raw in (markdown or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            if list_open:
                blocks.append("</ul>")
                list_open = False
            continue
        if stripped.startswith("#"):
            level = min(max(len(stripped) - len(stripped.lstrip("#")), 1), 6)
            blocks.append(f"<h{level}>{html.escape(stripped[level:].strip())}</h{level}>")
            continue
        if stripped.startswith(("- ", "* ")):
            if not list_open:
                blocks.append("<ul>")
                list_open = True
            blocks.append(f"<li>{html.escape(stripped[2:].strip())}</li>")
            continue
        if list_open:
            blocks.append("</ul>")
            list_open = False
        blocks.append(f"<p>{html.escape(stripped)}</p>")
    if list_open:
        blocks.append("</ul>")
    return "".join(blocks)


async def create_page(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    space_key: str,
    title: str,
    markdown: str = "",
    parent_id: str = "",
) -> dict:
    await _require_write(db, workspace_id)
    payload: dict = {
        "type": "page",
        "title": title,
        "space": {"key": space_key},
        "body": {"storage": {"value": _storage_from_markdown(markdown), "representation": "storage"}},
    }
    if parent_id:
        payload["ancestors"] = [{"id": parent_id}]
    page = await _request(db, workspace_id, "POST", "/content", json=payload)
    return {
        "id": page.get("id"),
        "title": page.get("title") or title,
        "space": space_key,
        "url": _page_link(page, await _site_url(db, workspace_id)),
    }


async def update_page(
    db: AsyncSession, workspace_id: uuid.UUID, page_id: str, markdown: str
) -> dict:
    await _require_write(db, workspace_id)
    current = await _request(
        db, workspace_id, "GET", f"/content/{page_id}", params={"expand": "version,space"}
    )
    version = int(((current.get("version") or {}).get("number")) or 0) + 1
    payload = {
        "id": page_id,
        "type": current.get("type") or "page",
        "title": current.get("title") or "Untitled",
        "space": {"key": ((current.get("space") or {}).get("key"))},
        "version": {"number": version},
        "body": {"storage": {"value": _storage_from_markdown(markdown), "representation": "storage"}},
    }
    page = await _request(db, workspace_id, "PUT", f"/content/{page_id}", json=payload)
    return {
        "id": page.get("id") or page_id,
        "title": page.get("title") or "",
        "version": version,
        "url": _page_link(page, await _site_url(db, workspace_id)),
    }
