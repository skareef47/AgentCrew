"""Notion access for agents (real API calls, no simulation).

Agents use these through the notion tools in app.agents.tools: search pages
and databases, read a page's text, and create real Notion content from a
prompt (pages with headings, paragraphs, bullets, tables, nested sub-pages,
and databases with rows).

Access comes from the workspace's connected Notion integration; when none is
connected the caller gets an honest error telling the user to connect it. The
integration can only see pages the user shared with it in Notion, so a
permission failure is reported as exactly that.

Notion API reference: https://developers.notion.com/reference
"""
from __future__ import annotations

import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.services import integration_service

NOTION = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"

# Test seam: tests inject an httpx transport so the real request-building and
# response-parsing code runs against realistic Notion payloads, no network.
_notion_transport: httpx.AsyncBaseTransport | None = None


def set_notion_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _notion_transport
    _notion_transport = transport


class NotionNotConnected(Exception):
    """No usable Notion connection in this workspace."""


async def _token(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    try:
        token = await integration_service.usable_access_token(db, workspace_id, "notion")
    except Exception as exc:  # not_found etc. -> one clear message for the agent
        raise NotionNotConnected(
            "No connected Notion integration in this workspace. Connect Notion in "
            "Integrations first (Manager permission)."
        ) from exc
    if not token:
        raise NotionNotConnected("The stored Notion credential has no access token; reconnect Notion.")
    return token


async def _request(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    method: str,
    url: str,
    *,
    json: dict | None = None,
    params: dict | None = None,
):
    token = await _token(db, workspace_id)
    timeout = get_settings().integration_probe_timeout_seconds or 30
    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=timeout, transport=_notion_transport) as client:
        response = await client.request(method, url, headers=headers, json=json, params=params)
    if response.status_code == 401:
        raise NotionNotConnected(
            "Notion rejected the stored credential (revoked or invalid). Reconnect Notion in Integrations."
        )
    if response.status_code == 403:
        raise PermissionError(
            "The Notion integration cannot access this page. In Notion, share the page "
            "(or its parent) with the integration and try again."
        )
    if response.status_code == 404:
        raise PermissionError(
            "Notion could not find that page or database. Check the id, and share it with "
            "the integration in Notion."
        )
    if response.status_code >= 400:
        detail = response.text[:300]
        try:
            detail = response.json().get("message") or detail
        except ValueError:
            pass
        raise RuntimeError(f"Notion HTTP {response.status_code}: {detail}")
    return response.json()


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _title_of(item: dict) -> str:
    """A page/database title, whichever property holds it."""
    props = item.get("properties") or {}
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            return "".join(t.get("plain_text", "") for t in prop.get("title") or [])
    # Databases created through the API may expose a top-level title list.
    title = item.get("title") or []
    if isinstance(title, list):
        return "".join(t.get("plain_text", "") for t in title)
    return ""


def _summary(item: dict) -> dict:
    obj = item.get("object")
    out = {
        "id": item.get("id"),
        "type": obj,
        "title": _title_of(item) or "(untitled)",
        "url": item.get("url") or "",
        "last_edited": item.get("last_edited_time") or "",
    }
    parent = item.get("parent") or {}
    if parent.get("type"):
        out["parent"] = parent.get("type")
    return out


async def search(
    db: AsyncSession, workspace_id: uuid.UUID, query: str, *, limit: int = 10
) -> list[dict]:
    """Search pages/databases the integration can see; empty query lists recent ones."""
    limit = max(1, min(int(limit or 10), 25))
    payload: dict = {"page_size": limit, "sort": {"direction": "descending", "timestamp": "last_edited_time"}}
    if query.strip():
        payload["query"] = query.strip()
    data = await _request(db, workspace_id, "POST", f"{NOTION}/search", json=payload)
    return [_summary(item) for item in data.get("results") or []]


def _rich_text_to_plain(rich: list) -> str:
    return "".join(part.get("plain_text", "") for part in rich or [])


def _block_to_text(block: dict) -> tuple[str, str]:
    """(line, child_id) for one block; child_id is a nested block container."""
    kind = block.get("type") or ""
    body = block.get(kind) or {}
    text = _rich_text_to_plain(body.get("rich_text") or [])
    if kind in ("heading_1", "heading_2", "heading_3"):
        return f"{'#' * int(kind[-1])} {text}", ""
    if kind == "bulleted_list_item":
        return f"- {text}", ""
    if kind == "numbered_list_item":
        return f"1. {text}", ""
    if kind == "to_do":
        mark = "x" if body.get("checked") else " "
        return f"[{mark}] {text}", ""
    if kind == "quote":
        return f"> {text}", ""
    if kind == "code":
        return f"```{body.get('language') or ''}\n{text}\n```", ""
    if kind == "divider":
        return "---", ""
    if kind == "child_page":
        return f"[sub-page] {body.get('title') or ''}", block.get("id", "")
    if kind == "child_database":
        return f"[database] {body.get('title') or ''}", block.get("id", "")
    if kind == "table_row":
        cells = [_rich_text_to_plain(c) for c in body.get("cells") or []]
        return " | ".join(cells), ""
    if kind == "paragraph":
        return text, ""
    return text, ""


async def read_page(
    db: AsyncSession, workspace_id: uuid.UUID, page_id: str, *, max_blocks: int = 120
) -> dict:
    page = await _request(db, workspace_id, "GET", f"{NOTION}/pages/{page_id}")
    info: dict = {"id": page.get("id"), "title": _title_of(page) or "(untitled)",
                  "url": page.get("url") or "", "properties": {}}
    for name, prop in (page.get("properties") or {}).items():
        ptype = prop.get("type")
        if ptype == "title":
            continue
        if ptype == "rich_text":
            info["properties"][name] = _rich_text_to_plain(prop.get("rich_text") or [])
        elif ptype in ("select", "status"):
            info["properties"][name] = (prop.get(ptype) or {}).get("name", "")
        elif ptype == "number":
            info["properties"][name] = prop.get("number")
        elif ptype == "date":
            info["properties"][name] = (prop.get("date") or {}).get("start", "")
        elif ptype == "checkbox":
            info["properties"][name] = prop.get("checkbox")
        elif ptype == "multi_select":
            info["properties"][name] = [o.get("name", "") for o in prop.get("multi_select") or []]

    lines: list[str] = []
    seen = 0
    cursor = ""
    while seen < max_blocks:
        params = {"page_size": min(100, max_blocks - seen)}
        if cursor:
            params["start_cursor"] = cursor
        data = await _request(
            db, workspace_id, "GET", f"{NOTION}/blocks/{page_id}/children", params=params
        )
        for block in data.get("results") or []:
            line, _child = _block_to_text(block)
            if line:
                lines.append(line)
            seen += 1
        cursor = data.get("next_cursor") or ""
        if not data.get("has_more") or not cursor:
            break
    info["text"] = "\n".join(lines)[:12000]
    return info


# ---------------------------------------------------------------------------
# Writing: create real Notion content from the model's spec
# ---------------------------------------------------------------------------

def _rich(text: str) -> list[dict]:
    """Split long text into Notion rich-text parts (2000 chars each)."""
    parts = []
    text = text or ""
    for i in range(0, max(len(text), 1), 2000):
        chunk = text[i:i + 2000]
        if not chunk:
            continue
        parts.append({"type": "text", "text": {"content": chunk}})
    return parts


def _block(kind: str, text: str = "", **extra) -> dict:
    body: dict = {"rich_text": _rich(text)}
    body.update(extra)
    return {"object": "block", "type": kind, kind: body}


def blocks_from_markdown(markdown: str) -> list[dict]:
    """Turn plain markdown-ish text into Notion blocks.

    Headings, bullets, numbered items, quotes, dividers, fenced code, links
    and table rows are recognised; everything else is a paragraph. Indented
    bullets/paragraphs become children of the block above them, so a nested
    outline in the prompt arrives nested in Notion.
    """
    root: list[dict] = []
    # Open nesting path: each entry is (indent, block) for the block that
    # deeper, following blocks become children of.
    stack: list[tuple[int, dict]] = []

    def add(block: dict, indent: int) -> None:
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if stack:
            parent = stack[-1][1]
            ptype = parent["type"]
            parent.setdefault(ptype, {}).setdefault("children", []).append(block)
        else:
            root.append(block)
        stack.append((indent, block))

    lines = (markdown or "").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        indent = len(line) - len(line.lstrip(" "))
        indent = indent // 2 if indent else 0
        if stripped.startswith("```"):
            lang = stripped[3:].strip() or "plain text"
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1
            add(_block("code", "\n".join(body), language=lang), 0)
            continue
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            add(_block(f"heading_{min(max(level, 1), 3)}", stripped[level:].strip()), 0)
        elif stripped.startswith(("- ", "* ")):
            add(_block("bulleted_list_item", stripped[2:].strip()), indent)
        elif stripped[0].isdigit() and ". " in stripped:
            add(_block("numbered_list_item", stripped.split(". ", 1)[1].strip()), indent)
        elif stripped.startswith("> "):
            add(_block("quote", stripped[2:].strip()), 0)
        elif stripped in ("---", "***", "___"):
            add(_block("divider"), 0)
        elif stripped.startswith("|") and stripped.endswith("|"):
            rows: list[list[str]] = []
            while i < len(lines):
                row = lines[i].strip()
                if not (row.startswith("|") and row.endswith("|")):
                    break
                cells = [c.strip() for c in row.strip("|").split("|")]
                if not all(set(c) <= set("-: ") for c in cells):
                    rows.append(cells)
                i += 1
            # Notion tables are one block with table_row children whose cells
            # are arrays of rich text, not plain strings.
            width = max(len(r) for r in rows)
            table_rows = [
                {
                    "object": "block",
                    "type": "table_row",
                    "table_row": {
                        "cells": [_rich(cell) for cell in row + [""] * (width - len(row))]
                    },
                }
                for row in rows
            ]
            add({
                "object": "block",
                "type": "table",
                "table": {
                    "table_width": width,
                    "has_column_header": True,
                    "has_row_header": False,
                    "children": table_rows,
                },
            }, 0)
            continue
        elif stripped.startswith("[") and "](" in stripped:
            label = stripped[1:stripped.index("]")]
            url = stripped[stripped.index("](") + 2:].rstrip(")")
            add({"object": "block", "type": "paragraph", "paragraph": {"rich_text": [
                {"type": "text", "text": {"content": label, "link": {"url": url}}}]}}, 0)
        else:
            add(_block("paragraph", stripped), indent)
        i += 1
    return root


async def _append_children(
    db: AsyncSession, workspace_id: uuid.UUID, block_id: str, children: list[dict]
) -> int:
    """Append blocks in API-sized batches; returns how many were created."""
    created = 0
    for start in range(0, len(children), 90):
        batch = children[start:start + 90]
        await _request(
            db, workspace_id, "PATCH", f"{NOTION}/blocks/{block_id}/children",
            json={"children": batch},
        )
        created += sum(1 for _ in _walk_blocks(batch))
    return created


def _walk_blocks(blocks: list[dict]):
    """Yield every block including its nested children (for exact counts)."""
    for block in blocks:
        yield block
        body = block.get(block.get("type") or "") or {}
        for child in body.get("children") or []:
            yield from _walk_blocks([child])


async def create_page(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    title: str,
    markdown: str = "",
    parent_page_id: str = "",
    database_id: str = "",
    properties: dict | None = None,
    icon: str = "",
) -> dict:
    """Create a real Notion page (under a page or in a database) with its content.

    The integration's own parent is used when neither id is given (Notion
    picks the workspace page the integration was shared with).
    """
    title = (title or "").strip()[:200] or "Untitled"
    if database_id:
        parent = {"database_id": database_id}
        props: dict = dict(properties or {})
        if not props:
            props = {"title": {"title": [{"type": "text", "text": {"content": title}}]}}
    else:
        parent = {"page_id": parent_page_id} if parent_page_id else {"workspace": True}
        props = {"title": {"title": [{"type": "text", "text": {"content": title}}]}}
    payload: dict = {"parent": parent, "properties": props}
    if icon:
        payload["icon"] = {"type": "emoji", "emoji": icon}
    all_blocks = blocks_from_markdown(markdown)
    children = all_blocks[:90]
    if children:
        payload["children"] = children
    page = await _request(db, workspace_id, "POST", f"{NOTION}/pages", json=payload)
    extra = all_blocks[90:]
    appended = await _append_children(db, workspace_id, page.get("id", ""), extra) if extra else 0
    return {
        "id": page.get("id"),
        "title": title,
        "url": page.get("url") or "",
        "blocks_added": sum(1 for _ in _walk_blocks(children)) + appended,
    }


async def append_content(
    db: AsyncSession, workspace_id: uuid.UUID, page_id: str, markdown: str
) -> dict:
    blocks = blocks_from_markdown(markdown)
    if not blocks:
        raise ValueError("nothing to append: markdown is empty")
    created = await _append_children(db, workspace_id, page_id, blocks)
    return {"page_id": page_id, "blocks_added": created}


def _property_definition(name: str, hint: dict | str) -> dict:
    """Map a simple hint ({type, options}) to a Notion database property."""
    if isinstance(hint, str):
        hint = {"type": hint}
    ptype = str(hint.get("type") or "rich_text")
    if ptype == "select":
        options = [{"name": str(o)[:100]} for o in (hint.get("options") or [])][:50]
        return {name: {"select": {"options": options}}}
    if ptype == "multi_select":
        options = [{"name": str(o)[:100]} for o in (hint.get("options") or [])][:50]
        return {name: {"multi_select": {"options": options}}}
    if ptype == "status":
        return {name: {"rich_text": {}}}
    if ptype in ("number", "date", "checkbox", "url", "email", "phone_number"):
        return {name: {ptype: {}}}
    return {name: {"rich_text": {}}}


async def create_database(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    title: str,
    parent_page_id: str,
    properties: dict | None = None,
    rows: list[dict] | None = None,
) -> dict:
    """Create a real Notion database under a page, then add its rows."""
    title = (title or "").strip()[:200] or "Untitled database"
    parent = {"type": "page_id", "page_id": parent_page_id} if parent_page_id else {"type": "workspace", "workspace": True}
    props: dict = {"Name": {"title": {}}}
    for name, hint in (properties or {}).items():
        clean = name.strip()[:100]
        if clean and clean != "Name":
            props[clean] = _property_definition(clean, hint)[clean]
    payload = {
        "parent": parent,
        "title": [{"type": "text", "text": {"content": title}}],
        "properties": props,
    }
    database = await _request(db, workspace_id, "POST", f"{NOTION}/databases", json=payload)
    db_id = database.get("id", "")
    added = 0
    for row in (rows or [])[:50]:
        if not isinstance(row, dict):
            continue
        row_props: dict = {}
        for key, value in row.items():
            if key not in props:
                continue
            if key == "Name":
                row_props[key] = {"title": [{"type": "text", "text": {"content": str(value)[:2000]}}]}
            elif "select" in props[key]:
                row_props[key] = {"select": {"name": str(value)[:100]}}
            elif "multi_select" in props[key]:
                vals = value if isinstance(value, list) else [value]
                row_props[key] = {"multi_select": [{"name": str(v)[:100]} for v in vals]}
            elif "number" in props[key]:
                try:
                    row_props[key] = {"number": float(value)}
                except (TypeError, ValueError):
                    continue
            elif "date" in props[key]:
                row_props[key] = {"date": {"start": str(value)[:10]}}
            elif "checkbox" in props[key]:
                row_props[key] = {"checkbox": bool(value)}
            else:
                row_props[key] = {"rich_text": [{"type": "text", "text": {"content": str(value)[:2000]}}]}
        await _request(
            db, workspace_id, "POST", f"{NOTION}/pages",
            json={"parent": {"database_id": db_id}, "properties": row_props},
        )
        added += 1
    return {
        "id": db_id,
        "title": title,
        "url": database.get("url") or "",
        "properties": list(props),
        "rows_added": added,
    }
