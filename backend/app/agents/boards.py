"""Board-style agent outputs as REAL .xlsx workbooks.

Brainstorm, project plan and retro follow the same rule as Excel/PPT: the
engine instructs the model to answer with a short sentence + ONE fenced JSON
spec, and the backend builds the actual file. No new agent/tool is created.

- *Brainstorm*: ideas grouped into colour-coded categories (each category a
  styled section in the workbook + its own colour in the preview).
- *Project plan*: phases with tasks, owners and **only dates the user/model
  actually specified** — the builder never invents deadlines. Durations are
  computed from given start/end dates only.
- *Retro*: went-well / to-improve / action-items columns with owners.

The normalised spec is stored in a hidden ``_spec`` sheet inside the same
workbook, so ``preview_board`` can read it back without a second format.
"""
from __future__ import annotations

import datetime as _dt
import io
import json
import uuid

from app.agents import outputs
from app.agents.spreadsheet import XLSX_MIME, _coerce

# Category colours (hex without '#') cycled in order.
CATEGORY_COLORS = (
    "1B9AAA", "F4D35E", "9B5DE5", "FF8C42", "2E9E6B",
    "E63946", "F15BB5", "C9A227", "0B2C4D",
)


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

def _norm_brainstorm(raw: dict) -> dict:
    groups = []
    seen_group = {}
    raw_groups = raw.get("groups") or raw.get("categories") or []
    for g in raw_groups[:10]:
        if not isinstance(g, dict):
            continue
        name = outputs.clip(g.get("name") or g.get("title") or g.get("category"), 60)
        ideas = []
        for it in (g.get("ideas") or g.get("items") or [])[:20]:
            if isinstance(it, str):
                txt = outputs.clip(it, 200)
                note = ""
            elif isinstance(it, dict):
                txt = outputs.clip(it.get("title") or it.get("idea") or it.get("text"), 200)
                note = outputs.clip(it.get("note") or it.get("detail"), 200)
            else:
                continue
            if txt:
                ideas.append({"title": txt, "note": note})
        if name and ideas:
            key = name.lower()
            if key in seen_group:
                groups[seen_group[key]]["ideas"].extend(ideas)
            else:
                seen_group[key] = len(groups)
                groups.append({"name": name, "ideas": ideas})
    # Flat ideas list fallback (ungrouped) -> single "Ideas" group.
    if not groups and raw.get("ideas"):
        ideas = []
        for it in (raw.get("ideas") or [])[:30]:
            if isinstance(it, str) and outputs.clip(it, 200):
                ideas.append({"title": outputs.clip(it, 200), "note": ""})
            elif isinstance(it, dict):
                t = outputs.clip(it.get("title") or it.get("idea") or it.get("text"), 200)
                if t:
                    ideas.append({"title": t, "note": outputs.clip(it.get("note") or it.get("detail"), 200)})
        if ideas:
            groups.append({"name": "Ideas", "ideas": ideas})
    if not groups:
        raise ValueError("brainstorm needs ideas")
    for i, g in enumerate(groups):
        g["color"] = CATEGORY_COLORS[i % len(CATEGORY_COLORS)]
    return {"title": outputs.clip(raw.get("title") or "Brainstorm", 100),
            "question": outputs.clip(raw.get("question") or raw.get("prompt") or "", 220),
            "groups": groups}


def _norm_retro(raw: dict) -> dict:
    def items(key_alt, key="items"):
        out = []
        src = raw.get(key) if False else None
        return out

    def col(*keys):
        src = None
        for k in keys:
            if isinstance(raw.get(k), list):
                src = raw.get(k)
                break
        out = []
        for it in (src or [])[:20]:
            if isinstance(it, str):
                t = outputs.clip(it, 240)
                if t:
                    out.append({"text": t, "owner": "", "detail": ""})
            elif isinstance(it, dict):
                t = outputs.clip(it.get("text") or it.get("title") or it.get("item"), 240)
                if t:
                    out.append({
                        "text": t,
                        "owner": outputs.clip(it.get("owner") or it.get("assignee"), 60),
                        "detail": outputs.clip(it.get("detail") or it.get("note"), 200),
                    })
        return out

    went = col("went_well", "wentWell", "wins", "positives")
    improve = col("to_improve", "improve", "went_wrong", "negatives", "challenges")
    actions = col("actions", "action_items", "actionItems", "next_steps")
    if not (went or improve or actions):
        raise ValueError("retro needs at least one column")
    return {
        "title": outputs.clip(raw.get("title") or "Retrospective", 100),
        "went_well": went,
        "to_improve": improve,
        "actions": actions,
    }


def _parse_date(value) -> str:
    """Return ISO YYYY-MM-DD only when the model gave a real parseable date."""
    v = outputs.clip(value, 30)
    if not v:
        return ""
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d %b %Y", "%b %d %Y", "%d %B %Y", "%B %d %Y"):
        try:
            return _dt.datetime.strptime(v, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _norm_project_plan(raw: dict) -> dict:
    phases = []
    for p in (raw.get("phases") or [])[:12]:
        if not isinstance(p, dict):
            continue
        pname = outputs.clip(p.get("name") or p.get("title") or p.get("phase"), 80)
        tasks = []
        for t in (p.get("tasks") or p.get("items") or [])[:24]:
            if isinstance(t, str):
                title = outputs.clip(t, 160)
                if title:
                    tasks.append({"title": title, "owner": "", "start": "", "end": "", "status": ""})
            elif isinstance(t, dict):
                title = outputs.clip(t.get("title") or t.get("name") or t.get("task"), 160)
                if title:
                    tasks.append({
                        "title": title,
                        "owner": outputs.clip(t.get("owner") or t.get("assignee"), 60),
                        "start": _parse_date(t.get("start") or t.get("start_date") or t.get("from")),
                        "end": _parse_date(t.get("end") or t.get("end_date") or t.get("to") or t.get("due")),
                        "status": outputs.clip(t.get("status") or t.get("state"), 40),
                    })
        if pname or tasks:
            phases.append({
                "name": pname or f"Phase {len(phases) + 1}",
                "goal": outputs.clip(p.get("goal") or p.get("objective") or p.get("description"), 220),
                "start": _parse_date(p.get("start") or p.get("start_date")),
                "end": _parse_date(p.get("end") or p.get("end_date")),
                "tasks": tasks,
            })
    if not phases:
        raise ValueError("project plan needs phases")
    # Honesty rule: durations ONLY from explicit dates.
    for p in phases:
        for t in p["tasks"]:
            days = ""
            if t["start"] and t["end"]:
                try:
                    d1 = _dt.date.fromisoformat(t["start"])
                    d2 = _dt.date.fromisoformat(t["end"])
                    days = str(max(0, (d2 - d1).days + 1))
                except ValueError:
                    days = ""
            t["days"] = days
    return {"title": outputs.clip(raw.get("title") or "Project Plan", 100),
            "subtitle": outputs.clip(raw.get("subtitle") or raw.get("goal") or "", 200),
            "phases": phases}


# ---------------------------------------------------------------------------
# Workbook builders
# ---------------------------------------------------------------------------

def _style_sheet(ws, title_font_size=14):
    from openpyxl.styles import Font, PatternFill

    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return Font, PatternFill


def _build_brainstorm_xlsx(spec: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Brainstorm"
    ws.sheet_properties.tabColor = "1B9AAA"
    ws["A1"] = spec["title"]
    ws["A1"].font = Font(size=16, bold=True, color="12233B")
    if spec.get("question"):
        ws["A2"] = spec["question"]
        ws["A2"].font = Font(size=12, italic=True, color="5B6B82")
    row = 4
    ws.cell(row=row, column=1, value="Category")
    ws.cell(row=row, column=2, value="Idea")
    ws.cell(row=row, column=3, value="Note")
    for c in ws[row]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0B2C4D")
    row += 1
    for g in spec["groups"]:
        fill = PatternFill("solid", fgColor=g["color"])
        for idea in g["ideas"]:
            ws.cell(row=row, column=1, value=g["name"]).fill = fill
            ws.cell(row=row, column=2, value=idea["title"])
            ws.cell(row=row, column=3, value=idea["note"])
            row += 1
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 46
    ws.column_dimensions["C"].width = 40
    ws.freeze_panes = "A5"
    _store_spec_sheet(wb, "brainstorm", spec)
    return _save(wb)


def _build_retro_xlsx(spec: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Retro"
    ws.sheet_properties.tabColor = "9B5DE5"
    ws["A1"] = spec["title"]
    ws["A1"].font = Font(size=16, bold=True, color="12233B")
    columns = [
        ("Went well", "2E9E6B", spec["went_well"]),
        ("To improve", "F4A261", spec["to_improve"]),
        ("Action items", "1B9AAA", spec["actions"]),
    ]
    headers = ["Went well", "Owner / note", "To improve", "Owner / note",
               "Action item", "Owner"]
    for idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=idx, value=h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="12233B")
    row = 4
    maxlen = max((len(c[2]) for c in columns), default=0)
    fills = [PatternFill("solid", fgColor=c[1]) for c in columns]
    for i in range(maxlen):
        for ci, (_label, _color, items) in enumerate(columns):
            base_col = ci * 2 + 1
            if i < len(items):
                ws.cell(row=row, column=base_col, value=items[i]["text"]).fill = fills[ci]
                second = items[i].get("owner") or items[i].get("detail") or ""
                ws.cell(row=row, column=base_col + 1, value=second)
        row += 1
    for col_letter, w in zip("ABCDEF", (36, 20, 36, 20, 36, 20)):
        ws.column_dimensions[col_letter].width = w
    ws.freeze_panes = "A4"
    _store_spec_sheet(wb, "retro", spec)
    return _save(wb)


def _build_project_plan_xlsx(spec: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Project Plan"
    ws.sheet_properties.tabColor = "FF8C42"
    ws["A1"] = spec["title"]
    ws["A1"].font = Font(size=16, bold=True, color="12233B")
    if spec.get("subtitle"):
        ws["A2"] = spec["subtitle"]
        ws["A2"].font = Font(size=12, italic=True, color="5B6B82")
    row = 4
    for idx, h in enumerate(["Phase", "Task", "Owner", "Start", "End", "Days", "Status"], start=1):
        cell = ws.cell(row=row, column=idx, value=h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0B2C4D")
    row += 1
    phase_fill = PatternFill("solid", fgColor="F0F4F8")
    for p in spec["phases"]:
        start_row = row
        for t in p["tasks"]:
            ws.cell(row=row, column=1, value=p["name"])
            ws.cell(row=row, column=2, value=t["title"])
            ws.cell(row=row, column=3, value=t["owner"])
            ws.cell(row=row, column=4, value=_coerce(t["start"]) if t["start"] else "")
            ws.cell(row=row, column=5, value=_coerce(t["end"]) if t["end"] else "")
            ws.cell(row=row, column=6, value=_coerce(t["days"]) if t.get("days") else "")
            ws.cell(row=row, column=7, value=t["status"])
            row += 1
        if not p["tasks"]:
            ws.cell(row=row, column=1, value=p["name"])
            ws.cell(row=row, column=2, value=p.get("goal", ""))
            row += 1
        for r in range(start_row, row):
            for c in ws[r]:
                c.fill = phase_fill
    for col_letter, w in zip("ABCDEFG", (20, 44, 18, 13, 13, 9, 14)):
        ws.column_dimensions[col_letter].width = w
    ws.freeze_panes = "A5"
    _store_spec_sheet(wb, "project_plan", spec)
    return _save(wb)


def _store_spec_sheet(wb, kind: str, spec: dict) -> None:
    ws = wb.create_sheet("_spec")
    ws.sheet_state = "hidden"
    ws["A1"] = json.dumps({"kind": kind, "spec": spec})


def _save(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Attach entry points
# ---------------------------------------------------------------------------

def _attach_board(workspace_id, prompt, text, kind, norm_fn, build_fn, default_stem, label):
    parsed = outputs.parse_json_spec(text, "phases" if kind == "project_plan"
                                      else ("groups" if kind == "brainstorm" else "went_well"))
    if not parsed:
        # Retro may legitimately omit went_well key name variants — try actions key.
        if kind == "retro":
            parsed = outputs.parse_json_spec(text, "to_improve") or outputs.parse_json_spec(text, "actions")
    if not parsed:
        return text, []
    raw, span = parsed
    try:
        spec = norm_fn(raw)
    except Exception:
        return text, []
    data = build_fn(spec)
    filename = outputs.extract_filename(prompt, text, ("xlsx",), spec["title"], default_stem)
    att = outputs.store_attachment(
        workspace_id, filename, XLSX_MIME, kind, data, title=spec["title"],
    )
    return outputs.clean_reply_text(
        text, span, f"Here's your {label} — download the workbook attached to this message."
    ), [att]


def maybe_attach_brainstorm(workspace_id, prompt, text):
    return _attach_board(workspace_id, prompt, text, "brainstorm",
                         _norm_brainstorm, _build_brainstorm_xlsx, "brainstorm", "brainstorm")


def maybe_attach_retro(workspace_id, prompt, text):
    return _attach_board(workspace_id, prompt, text, "retro",
                         _norm_retro, _build_retro_xlsx, "retro", "retro")


def maybe_attach_project_plan(workspace_id, prompt, text):
    return _attach_board(workspace_id, prompt, text, "project_plan",
                         _norm_project_plan, _build_project_plan_xlsx, "project_plan", "project plan")


# ---------------------------------------------------------------------------
# Preview: read the hidden _spec sheet back.
# ---------------------------------------------------------------------------

def preview_board(data: bytes) -> dict | None:
    if not data or data[:2] != b"PK":
        return None
    try:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        return None
    try:
        if "_spec" not in wb.sheetnames:
            return None
        value = wb["_spec"]["A1"].value
        if not value:
            return None
        payload = json.loads(str(value))
        if isinstance(payload, dict) and "spec" in payload:
            return {"kind": payload.get("kind", ""), **payload["spec"]}
        return None
    except Exception:
        return None
    finally:
        try:
            wb.close()
        except Exception:
            pass
