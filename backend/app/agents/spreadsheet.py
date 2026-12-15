"""Convert LLM table output into a real .xlsx file (agent replies).

When a user asks an agent for an Excel/spreadsheet, humans expect a
downloadable .xlsx — not a markdown table to copy-paste. The engine calls
``build_xlsx_from_text`` on the final reply text: if the reply contains a
markdown table or a CSV block, the data is parsed and written with openpyxl
into a real workbook, stored via the Phase 6 storage backend, and attached
to the reply message (the markdown/CSV block is removed from the chat body
so the chat stays clean).

Nothing is faked: the rows in the file are exactly the rows the LLM produced.
If no table/CSV block is found, nothing happens (plain text reply).
"""
from __future__ import annotations

import csv
import io
import re
import uuid

from app.company_brain.storage import get_storage
from app.core.errors import not_found

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_EXCEL_WORDS = (
    "excel", ".xlsx", "xlsx", "spreadsheet", "sheet", "csv", "table",
    "workbook", "worksheet",
)


def user_wants_excel(text: str) -> bool:
    """Heuristic: did the triggering user message ask for a spreadsheet/table?

    Typo-tolerant: 'ecel'/'exel'/'spredsheet' still count — a missed match
    means no .xlsx is built and the agent dumps a raw markdown table instead.
    """
    low = (text or "").lower()
    if any(w in low for w in _EXCEL_WORDS):
        return True
    from app.agents.outputs import _fuzzy_any

    return _fuzzy_any(text, ("excel", "spreadsheet", "workbook", "worksheet"), max_dist=2)


def _clean_cell(value: str) -> str:
    v = (value or "").strip()
    # Strip markdown bold/code decorations common in LLM tables.
    v = v.strip("*_`")
    return v.strip()


def _split_md_row(line: str) -> list[str]:
    parts = [p.strip() for p in line.strip().strip("|").split("|")]
    return [_clean_cell(p) for p in parts]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells)


def extract_table(text: str) -> tuple[list[str], list[list[str]], tuple[int, int]] | None:
    """Find a markdown table or CSV block in `text`.

    Returns (headers, rows, (start, end)) with char offsets of the block, or
    None. Markdown tables are preferred; fenced code blocks containing CSV
    (commas on most lines) are the fallback.
    """
    lines = text.split("\n")
    offsets: list[int] = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln) + 1

    # --- Markdown table: header row, separator row, then data rows ---
    for i in range(len(lines) - 1):
        if "|" not in lines[i]:
            continue
        header = _split_md_row(lines[i])
        sep = _split_md_row(lines[i + 1])
        if not _is_separator_row(sep):
            continue
        rows: list[list[str]] = []
        j = i + 2
        while j < len(lines) and "|" in lines[j] and lines[j].strip():
            cells = _split_md_row(lines[j])
            if _is_separator_row(cells):
                break
            rows.append(cells)
            j += 1
        if header and rows:
            start = offsets[i]
            end = offsets[j - 1] + len(lines[j - 1]) if j > i + 2 else offsets[i] + len(lines[i])
            return header, rows, (start, end)

    # --- CSV inside a fenced code block (```csv ... ``` or any fence) ---
    for m in re.finditer(r"```[a-zA-Z0-9_-]*\n(.*?)```", text, re.DOTALL):
        block = m.group(1).strip("\n")
        raw_lines = [ln for ln in block.split("\n") if ln.strip()]
        if len(raw_lines) < 2:
            continue
        comma_lines = sum(1 for ln in raw_lines if "," in ln)
        if comma_lines < len(raw_lines) * 0.6:
            continue
        try:
            parsed = list(csv.reader(io.StringIO(block)))
        except csv.Error:
            continue
        parsed = [[_clean_cell(c) for c in row] for row in parsed if any(c.strip() for c in row)]
        if len(parsed) < 2:
            continue
        return parsed[0], parsed[1:], (m.start(), m.end())

    return None


def _coerce(value):
    """Numbers become numbers in Excel; everything else stays text."""
    if isinstance(value, (int, float)):
        return value
    v = str(value or "").strip()
    if not v:
        return v
    try:
        return int(v.replace(",", ""))
    except ValueError:
        pass
    try:
        return float(v.replace(",", "").rstrip("%"))
    except ValueError:
        return v


def build_xlsx(headers: list[str], rows: list[list[str]], filename: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    width = len(headers)
    for row in rows:
        cells = [(_coerce(row[k]) if k < len(row) else "") for k in range(width)]
        ws.append(cells)
    for idx, header in enumerate(headers, start=1):
        max_len = len(str(header))
        for r in range(2, min(len(rows), 50) + 2):
            val = ws.cell(row=r, column=idx).value
            if val is not None:
                max_len = max(max_len, min(len(str(val)), 60))
        ws.column_dimensions[get_column_letter(idx)].width = max(10, min(max_len + 2, 50))
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sanitize_filename(name: str, default: str = "data.xlsx") -> str:
    base = re.sub(r"[^A-Za-z0-9 _-]", " ", name or "").strip()
    base = re.sub(r"\s+", " ", base)[:60].strip()
    if not base:
        return default
    if not base.lower().endswith(".xlsx"):
        base += ".xlsx"
    return base


def extract_filename(prompt: str, text: str) -> str:
    """Prefer a short filename the user named ('sales.xlsx'); else 'data.xlsx'.

    The regex requires a word directly before .xlsx, so a long sentence
    ending in "sales.xlsx" does not become the filename — we take the last
    1-3 words before it, cleaned up.
    """
    for source in (prompt or "", text or ""):
        m = re.search(r"([A-Za-z0-9_][\w\-]{1,60}\.xlsx)\b", source, re.IGNORECASE)
        if m:
            stem = m.group(1)[:-5]
            # The token may be glued to a probe marker; keep only the last word
            # if the stem is long and has no separator near the end.
            if len(stem) > 24 and "_" not in stem and "-" not in stem:
                stem = stem[-24:]
            return _sanitize_filename(stem.replace("-", "_"))
    return "data.xlsx"


def clean_reply_text(text: str, span: tuple[int, int] | None) -> str:
    """Remove the consumed table/CSV block from the chat body."""
    if not span:
        return (text or "").strip()
    start, end = span
    cleaned = (text[:start].rstrip() + "\n" + text[end:].lstrip("\n")).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not cleaned:
        cleaned = "Here's your spreadsheet — download the .xlsx file attached to this message."
    return cleaned


def wants_blank_sheet(text: str) -> bool:
    """Bare 'open excel' = blank workbook, no invented rows.

    True when the prompt asks to open/create a sheet but names no data,
    topic, columns, or records for it. User-specified columns count as
    data intent (headers-only sheet). Explicit 'blank'/'empty' always wins.
    """
    low = (text or "").lower()
    if re.search(r"\b(blank|empty)\b", low):
        return True
    cleaned = re.sub(
        r"@[\w.-]+", " ", low  # strip @agent mention
    )
    cleaned = re.sub(
        r"\b(open|create|make|give|send|new|a|an|the|please|me|excel|ecel|exel|"
        r"excell|spreadsheet|spredsheet|sheet|workbook|worksheet|file|xlsx|csv)\b",
        " ",
        cleaned,
    )
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", cleaned)
    return not cleaned.strip()


def maybe_attach_spreadsheet(
    workspace_id: uuid.UUID,
    prompt: str,
    text: str,
) -> tuple[str, list[dict]]:
    """If the reply carries a table/CSV, build a real .xlsx and return
    (cleaned_body, attachments). Otherwise returns (text, []).

    Bare 'open excel' prompts build a truly blank workbook (no invented
    rows) even if the model still emitted a table.
    """
    if not text or not text.strip():
        return text, []
    filename = extract_filename(prompt, text)
    if wants_blank_sheet(prompt):
        data = build_xlsx([], [], filename)
        file_id = uuid.uuid4()
        key = "/".join([str(workspace_id), "attachments", f"{file_id}.xlsx"])
        get_storage().save(key, data)
        attachment = {
            "id": str(file_id),
            "name": filename,
            "filename": filename,
            "mime_type": XLSX_MIME,
            "kind": "xlsx",
            "size": len(data),
            "storage_key": key,
            "download_url": (
                f"/api/v1/workspaces/{workspace_id}/agent-files/{file_id}/download"
            ),
        }
        return (
            clean_reply_text(text, extract_table(text)[2] if extract_table(text) else None),
            [attachment],
        )
    found = extract_table(text)
    if not found:
        return text, []
    headers, rows, span = found
    filename = extract_filename(prompt, text)
    data = build_xlsx(headers, rows, filename)
    file_id = uuid.uuid4()
    key = "/".join([str(workspace_id), "attachments", f"{file_id}.xlsx"])
    get_storage().save(key, data)
    attachment = {
        "id": str(file_id),
        "name": filename,
        "filename": filename,
        "mime_type": XLSX_MIME,
        "kind": "xlsx",
        "size": len(data),
        "storage_key": key,
        "download_url": (
            f"/api/v1/workspaces/{workspace_id}/agent-files/{file_id}/download"
        ),
    }
    return clean_reply_text(text, span), [attachment]


async def load_agent_file(
    db, workspace_id: uuid.UUID, user, file_id: uuid.UUID
) -> tuple[str, str, bytes]:
    """Workspace-checked lookup of an agent-generated file by attachment id."""
    from app.security.permissions import require_membership

    await require_membership(db, workspace_id, user)
    return await find_agent_attachment(db, workspace_id, file_id)


async def find_agent_attachment(
    db, workspace_id: uuid.UUID, file_id: uuid.UUID
) -> tuple[str, str, bytes]:
    """Find attachment bytes by id within one workspace (caller checks membership)."""
    from sqlalchemy import select

    from app.models.communication import Message

    result = await db.execute(
        select(Message).where(
            Message.workspace_id == workspace_id,
            Message.deleted_at.is_(None),
        )
    )
    for message in result.scalars().all():
        for att in (message.attachments or []):
            if isinstance(att, dict) and att.get("id") == str(file_id):
                key = att.get("storage_key")
                if not key:
                    break
                data = get_storage().read(key)
                filename = att.get("filename") or att.get("name") or "file.xlsx"
                mime = att.get("mime_type") or XLSX_MIME
                return filename, mime, data
    raise not_found("File not found")


def preview_xlsx(data: bytes, max_rows: int = 500) -> dict:
    """Read a generated .xlsx back into JSON for the in-app preview panel.

    Returns filename-agnostic sheet data: sheet name, headers (first row),
    up to `max_rows` data rows (values as strings/numbers/null), and the
    true row count so the UI can say "showing X of Y".
    """
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows or all(v is None for row in rows for v in row):
        return {"sheet": ws.title, "headers": [], "rows": [], "total_rows": 0}
    headers = ["" if c is None else str(c) for c in rows[0]]
    body = []
    for row in rows[1:1 + max_rows]:
        body.append([None if c is None else c for c in row])
    return {
        "sheet": ws.title,
        "headers": headers,
        "rows": body,
        "total_rows": max(0, len(rows) - 1),
    }
