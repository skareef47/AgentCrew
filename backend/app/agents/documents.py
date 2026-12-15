"""Convert LLM document-spec JSON into a real .docx (agent replies).

Used for *project briefs* and *generic documents* (memos, reports,
proposals, write-ups). The engine instructs the model to reply with a short
sentence + ONE fenced JSON spec; this module validates it and builds a
styled Word document with python-docx — title, subtitle, sections with
paragraphs, bullet lists, and tables — stored via Phase 6 storage and
attached to the reply. ``preview_docx`` reads a generated document back
into structured JSON for the in-app preview panel.

Nothing is invented here: the document text is exactly the model's.
"""
from __future__ import annotations

import io
import json
import uuid

from app.agents import outputs

DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

def _norm_sections(raw_sections) -> list[dict]:
    out = []
    for s in (raw_sections or [])[:16]:
        if not isinstance(s, dict):
            continue
        heading = outputs.clip(s.get("heading") or s.get("title"), 120)
        paras = [outputs.clip(p, 1200) for p in (s.get("paragraphs") or [])[:8]
                 if outputs.clip(p, 1200)]
        bullets = [outputs.clip(b, 300) for b in (s.get("bullets") or [])[:12]
                   if outputs.clip(b, 300)]
        headers = [outputs.clip(h, 60) for h in (s.get("table_headers") or s.get("headers") or [])][:6]
        rows = [[outputs.clip(c, 120) for c in (r or [])][:6]
                for r in (s.get("table_rows") or s.get("rows") or [])][:20]
        table = {"headers": headers, "rows": rows} if headers and rows else None
        if heading or paras or bullets or table:
            out.append({"heading": heading, "paragraphs": paras,
                        "bullets": bullets, "table": table})
    return out


def _norm_document(raw: dict) -> dict:
    title = outputs.clip(raw.get("title") or "Document", 140)
    sections = _norm_sections(raw.get("sections"))
    if not sections:
        body = outputs.clip(raw.get("body") or raw.get("text") or "", 4000)
        if body:
            sections = [{"heading": "", "paragraphs": [body], "bullets": [], "table": None}]
    if not sections:
        raise ValueError("document needs sections")
    return {
        "title": title,
        "subtitle": outputs.clip(raw.get("subtitle") or raw.get("description"), 200),
        "author": outputs.clip(raw.get("author"), 80),
        "sections": sections,
    }


# ---------------------------------------------------------------------------
# Building the .docx
# ---------------------------------------------------------------------------

def build_docx(doc: dict) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor

    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)

    title = document.add_heading(doc["title"], level=0)
    for run in title.runs:
        run.font.color.rgb = RGBColor(0x12, 0x23, 0x3B)
    if doc.get("subtitle"):
        sub = document.add_paragraph(doc["subtitle"])
        sub.runs[0].font.color.rgb = RGBColor(0x5B, 0x6B, 0x82)
    meta_bits = [b for b in [("Prepared with AgentCrew" if True else ""),
                              doc.get("author", "")] if b]
    if meta_bits:
        meta = document.add_paragraph(" · ".join(meta_bits))
        meta.runs[0].font.size = Pt(10)
        meta.runs[0].font.color.rgb = RGBColor(0x5B, 0x6B, 0x82)

    for section in doc["sections"]:
        if section["heading"]:
            document.add_heading(section["heading"], level=1)
        for para in section["paragraphs"]:
            document.add_paragraph(para)
        for bullet in section["bullets"]:
            document.add_paragraph(bullet, style="List Bullet")
        table = section.get("table")
        if table:
            tbl = document.add_table(rows=1, cols=len(table["headers"]))
            tbl.style = "Light Grid Accent 1"
            hdr = tbl.rows[0].cells
            for i, h in enumerate(table["headers"]):
                hdr[i].text = h
            for row in table["rows"]:
                cells = tbl.add_row().cells
                for i, val in enumerate(row):
                    cells[i].text = val if i < len(cells) else ""

    cp = document.core_properties
    cp.title = doc["title"]
    cp.subject = doc.get("subtitle", "")
    cp.author = doc.get("author") or "AgentCrew"
    cp.keywords = "agentcrew-document"
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def maybe_attach_document(workspace_id, prompt, text, kind: str = "document"):
    parsed = outputs.parse_json_spec(text, "sections")
    if not parsed:
        return text, []
    raw, span = parsed
    try:
        doc = _norm_document(raw)
    except Exception:
        return text, []
    data = build_docx(doc)
    filename = outputs.extract_filename(prompt, text, ("docx",), doc["title"], kind)
    att = outputs.store_attachment(
        workspace_id, filename, DOCX_MIME, kind, data,
        title=doc["title"], sections=len(doc["sections"]),
    )
    return outputs.clean_reply_text(
        text, span,
        f"Here's your {kind.replace('_', ' ')} — download the .docx attached to this message.",
    ), [att]


def maybe_attach_project_brief(workspace_id, prompt, text):
    return maybe_attach_document(workspace_id, prompt, text, kind="project_brief")


# ---------------------------------------------------------------------------
# Preview: read a generated .docx back into structured JSON.
# ---------------------------------------------------------------------------

def preview_docx(data: bytes) -> dict | None:
    """Return title/subtitle/author + sections, or None if not a .docx."""
    if not data or data[:2] != b"PK":
        return None
    try:
        from docx import Document

        document = Document(io.BytesIO(data))
    except Exception:
        return None
    if (document.core_properties.keywords or "").strip() != "agentcrew-document":
        # Still previewable: fall back to raw paragraphs grouped by heading.
        sections: list[dict] = [{"heading": "", "paragraphs": [], "bullets": [], "table": None}]
        title = ""
        for p in document.paragraphs:
            txt = p.text.strip()
            if not txt:
                continue
            style = (p.style.name or "").lower()
            if style.startswith("title") and not title:
                title = txt
            elif style.startswith("heading"):
                sections.append({"heading": txt, "paragraphs": [], "bullets": [], "table": None})
            elif style.startswith("list"):
                sections[-1]["bullets"].append(txt)
            else:
                sections[-1]["paragraphs"].append(txt)
        sections = [s for s in sections if s["heading"] or s["paragraphs"] or s["bullets"]]
        return {"title": title or document.core_properties.title or "Document",
                "subtitle": "", "author": document.core_properties.author or "",
                "sections": sections}

    # Ordered body walk: paragraphs and tables interleaved, so each table
    # lands in the section that actually contains it.
    title = document.core_properties.title or ""
    subtitle = ""
    author = document.core_properties.author or ""
    seen_title = False

    W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    para_by_element = {id(p._element): p for p in document.paragraphs}
    doc_sections: list[dict] = []
    cur = {"heading": "", "paragraphs": [], "bullets": [], "table": None}
    doc_sections.append(cur)

    def ensure_section():
        if cur["heading"] or cur["paragraphs"] or cur["bullets"] or cur["table"]:
            new_sec = {"heading": "", "paragraphs": [], "bullets": [], "table": None}
            doc_sections.append(new_sec)
            return new_sec
        return cur

    for el in document.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "tbl":
            grid = []
            for tr in el.findall(f".//{W_NS}tr"):
                cells = []
                for tc in tr.findall(f"{W_NS}tc"):
                    txt = "".join(t.text or "" for t in tc.iter(f"{W_NS}t"))
                    cells.append(txt.strip())
                grid.append(cells)
            if grid:
                sec = cur if (cur["heading"] or cur["paragraphs"] or cur["bullets"]) else ensure_section()
                if not sec["table"]:
                    sec["table"] = {"headers": grid[0], "rows": grid[1:]}
            continue
        if tag != "p":
            continue
        p = para_by_element.get(id(el))
        if p is None:
            continue
        txt = p.text.strip()
        if not txt:
            continue
        style = (p.style.name or "").lower()
        if style == "title":
            title = title or txt
            seen_title = True
            continue
        if txt.startswith("Prepared with AgentCrew"):
            continue  # builder meta line, not document content
        if style.startswith("heading"):
            if cur["heading"] or cur["paragraphs"] or cur["bullets"] or cur["table"]:
                cur = {"heading": txt, "paragraphs": [], "bullets": [], "table": None}
                doc_sections.append(cur)
            else:
                cur["heading"] = txt
            continue
        if not seen_title and not subtitle and not cur["heading"] and not cur["paragraphs"]:
            # First plain paragraph after the title = subtitle in our builder.
            if p.style.name == "Normal" and len(txt) < 200:
                subtitle = txt
                continue
        if style.startswith("list"):
            cur["bullets"].append(txt)
        else:
            cur["paragraphs"].append(txt)
    doc_sections = [s for s in doc_sections
                    if s["heading"] or s["paragraphs"] or s["bullets"] or s["table"]]
    return {"title": title or "Document", "subtitle": subtitle,
            "author": author, "sections": doc_sections}
