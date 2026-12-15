"""Backend builders for diagram-shaped agent outputs.

Flowcharts, wireframes and database schema diagrams are NOT agent tools —
they are post-processing, exactly like Excel/PPT. The engine instructs the
model to reply with a short sentence + ONE fenced JSON spec; this module
validates the spec and renders a REAL .svg file (download) whose embedded
``<desc>`` carries the same JSON, so the in-app preview can re-read it and
the user sees a genuine visual diagram — not a text description of one.

- ``flowchart``: nodes (start/end/process/decision/input/output/document)
  with directed edges, rendered top-to-bottom with yes/no branch labels.
- ``wireframe``: a grey-box UI layout sketch (header/nav/hero/content/
  sidebar/footer blocks with a sidebar rail) — rectangles with labels.
- ``schema``: tables with columns + anchored FK->PK relationship lines,
  plus a generated real ``CREATE TABLE`` SQL statement set (returned as a
  second attachment so the user gets the usable schema, not just a picture).

Limits are enforced (node/column counts) and titles/labels are escaped —
the model cannot inject markup into the SVG.
"""
from __future__ import annotations

import html
import re
import uuid

from app.agents import outputs

SVG_MIME = "image/svg+xml"
SQL_MIME = "text/plain"

PALETTE = {
    "ink": "12233B",
    "muted": "5B6B82",
    "start": "1E7040",
    "end": "B03A2E",
    "decision": "F4A261",
    "process": "1B9AAA",
    "input": "9B5DE5",
    "output": "2E9E6B",
    "document": "8D99AE",
    "accent2": "F4D35E",
}

FLOW_NODE_TYPES = ("start", "end", "process", "decision", "input", "output", "document")


# ---------------------------------------------------------------------------
# SVG helpers
# ---------------------------------------------------------------------------

def _esc(value) -> str:
    return html.escape(str(value or ""), quote=True)


def _wrap(text: str, width_chars: int) -> list[str]:
    words = str(text or "").split()
    lines: list[str] = []
    cur = ""
    for w in words:
        if len(cur) + 1 + len(w) <= width_chars:
            cur = (cur + " " + w).strip()
        else:
            if cur:
                lines.append(cur)
            cur = w[:width_chars]
    if cur:
        lines.append(cur)
    return lines or [""]


def _text_block(x, y, text, size, fill, weight="400", anchor="middle",
                line_height=1.25, max_chars=26, max_lines=3):
    lines = _wrap(text, max_chars)[:max_lines]
    dy = size * line_height
    total_h = dy * len(lines)
    parts = [
        f'<text x="{x}" y="{y - total_h / 2 + dy * 0.8:.1f}" text-anchor="{anchor}" '
        f'font-family="Calibri, Arial, sans-serif" font-size="{size}" '
        f'font-weight="{weight}" fill="{fill}">'
    ]
    for i, ln in enumerate(lines):
        parts.append(f'<tspan x="{x}" dy="{0 if i == 0 else dy:.1f}">{_esc(ln)}</tspan>')
    parts.append("</text>")
    return "".join(parts)


def _svg_open(title: str, width: int, height: int, spec_json: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img">'
        f"<title>{_esc(title)}</title>"
        f"<desc>{_esc(spec_json)}</desc>"
        f'<rect width="{width}" height="{height}" fill="#FFFFFF"/>'
        f'<text x="36" y="44" font-family="Calibri, Arial, sans-serif" '
        f'font-size="22" font-weight="700" fill="#{PALETTE["ink"]}">{_esc(title)}</text>'
    )


def _arrow(x1, y1, x2, y2, label=""):
    color = PALETTE["ink"]
    mid_y = (y1 + y2) / 2
    parts = [
        f'<path d="M {x1} {y1} L {x1} {mid_y} L {x2} {mid_y} L {x2} {y2}" '
        f'fill="none" stroke="#{color}" stroke-width="1.8"/>',
        f'<polygon points="{x2 - 6},{y2 - 9} {x2 + 6},{y2 - 9} {x2},{y2}" fill="#{color}"/>',
    ]
    if label:
        lx, ly = x1 + 8, mid_y - 5
        parts.append(
            f'<text x="{lx}" y="{ly}" font-family="Calibri, Arial, sans-serif" '
            f'font-size="12" font-weight="700" fill="#{color}">{_esc(label)}</text>'
        )
    return "".join(parts)


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

def _norm_flowchart(raw: dict) -> dict:
    nodes = []
    ids = set()
    for n in (raw.get("nodes") or [])[:20]:
        if not isinstance(n, dict):
            continue
        nid = outputs.clip(n.get("id") or "", 40)
        label = outputs.clip(n.get("label") or n.get("title") or "", 90)
        if not nid or not label or nid in ids:
            continue
        ids.add(nid)
        ntype = outputs.clip(n.get("type") or "process", 20).lower()
        if ntype not in FLOW_NODE_TYPES:
            ntype = "process"
        nodes.append({"id": nid, "label": label, "type": ntype,
                      "detail": outputs.clip(n.get("detail") or n.get("note"), 140)})
    edges = []
    for e in (raw.get("edges") or [])[:30]:
        if not isinstance(e, dict):
            continue
        frm = outputs.clip(e.get("from") or e.get("source"), 40)
        to = outputs.clip(e.get("to") or e.get("target"), 40)
        if frm in ids and to in ids and frm != to:
            edges.append({"from": frm, "to": to,
                          "label": outputs.clip(e.get("label"), 24)})
    if not nodes:
        raise ValueError("flowchart needs nodes")
    return {"title": outputs.clip(raw.get("title") or "Flowchart", 100),
            "subtitle": outputs.clip(raw.get("subtitle") or "", 160),
            "nodes": nodes, "edges": edges}


def _norm_wireframe(raw: dict) -> dict:
    blocks = []
    for b in (raw.get("blocks") or [])[:32]:
        if isinstance(b, list):
            # A list = one visual row of side-by-side blocks (e.g. stat cards).
            inner = _norm_wireframe({"blocks": b})["blocks"]
            inner = [c for c in inner if c.get("kind") != "footer"]
            if inner:
                blocks.append({"kind": "row", "label": "", "detail": "",
                               "children": inner})
            continue
        if not isinstance(b, dict):
            continue
        label = outputs.clip(b.get("label") or b.get("title") or "", 60)
        if not label:
            continue
        size = outputs.clip(b.get("size") or b.get("height") or "", 12).lower()
        if size not in ("small", "medium", "large", "fill"):
            size = ""
        blocks.append({
            "label": label,
            "kind": outputs.clip(b.get("kind") or "content", 20),
            "detail": outputs.clip(b.get("detail") or b.get("note"), 120),
            "size": size,
        })
    if not blocks:
        raise ValueError("wireframe needs blocks")
    if not any(b["kind"] == "footer" for b in blocks):
        blocks.append({"label": "Footer", "kind": "footer", "detail": "", "size": "small"})
    return {"title": outputs.clip(raw.get("title") or "Wireframe", 100),
            "subtitle": outputs.clip(raw.get("subtitle") or "", 160),
            "device": outputs.clip(raw.get("device") or "desktop", 20),
            "blocks": blocks}


def _norm_schema(raw: dict) -> dict:
    tables = []
    names = set()
    for t in (raw.get("tables") or [])[:16]:
        if not isinstance(t, dict):
            continue
        tname = outputs.clip(t.get("name") or "", 60)
        if not tname or tname.lower() in names:
            continue
        names.add(tname.lower())
        cols = []
        for c in (t.get("columns") or [])[:16]:
            if isinstance(c, str):
                cols.append({"name": outputs.clip(c, 50), "type": "TEXT",
                             "pk": False, "fk": ""})
                continue
            if not isinstance(c, dict):
                continue
            cname = outputs.clip(c.get("name"), 50)
            if not cname:
                continue
            cols.append({
                "name": cname,
                "type": outputs.clip(c.get("type") or "TEXT", 30).upper(),
                "pk": bool(c.get("pk") or c.get("primary_key")),
                "fk": outputs.clip(c.get("fk") or c.get("references") or "", 80),
            })
        if cols:
            tables.append({"name": tname, "columns": cols,
                           "note": outputs.clip(t.get("note") or t.get("description"), 140)})
    if not tables:
        raise ValueError("schema needs tables")

    def find_pk(tname: str) -> str:
        for t in tables:
            if t["name"].lower() == tname.lower():
                for c in t["columns"]:
                    if c["pk"]:
                        return f"{t['name']}.{c['name']}"
                return f"{t['name']}.id" if t["columns"] else ""
        return ""

    rels = []
    for t in tables:
        for c in t["columns"]:
            fk = c["fk"]
            if not fk:
                continue
            m = re.match(r"\(?([A-Za-z0-9_\-]+)(?:\.([A-Za-z0-9_\-]+))?\)?$", fk.strip())
            if not m:
                continue
            target_table = m.group(1)
            target_col = m.group(2)
            target = (f"{target_table}.{target_col}" if target_col
                      else find_pk(target_table))
            if target:
                rels.append({"from": f"{t['name']}.{c['name']}", "to": target})
    return {"title": outputs.clip(raw.get("title") or "Database Schema", 100),
            "subtitle": outputs.clip(raw.get("subtitle") or "", 160),
            "tables": tables, "relationships": rels}


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def build_flowchart_svg(spec: dict) -> str:
    import json as _json

    nodes, edges = spec["nodes"], spec["edges"]
    # Layered layout: depth = longest path from a root (edges into node).
    indeg = {n["id"]: 0 for n in nodes}
    succ: dict[str, list[str]] = {n["id"]: [] for n in nodes}
    for e in edges:
        if e["to"] in indeg:
            indeg[e["to"]] += 1
            succ[e["from"]].append(e["to"])
    depth = {n["id"]: 0 for n in nodes}
    queue = [n["id"] for n in nodes if indeg[n["id"]] == 0] or [nodes[0]["id"]]
    order = list(queue)
    seen = set(queue)
    qi = 0
    while qi < len(order):
        cur = order[qi]
        qi += 1
        for nxt in succ.get(cur, []):
            if nxt not in seen:
                seen.add(nxt)
                depth[nxt] = depth[cur] + 1
                order.append(nxt)
    for n in nodes:  # unreachable remainder still gets a layer
        if n["id"] not in seen:
            depth[n["id"]] = (max(depth.values()) + 1) if depth else 0
            seen.add(n["id"])

    layers: dict[int, list[dict]] = {}
    for n in nodes:
        layers.setdefault(depth[n["id"]], []).append(n)
    max_layer = max(layers.values(), key=len)
    col_w, row_h = 250, 118
    width = max(760, len(max_layer) * col_w + 72)
    height = 120 + len(layers) * row_h + 30

    pos: dict[str, tuple[float, float]] = {}
    for d in sorted(layers):
        row = layers[d]
        total_w = len(row) * col_w
        x0 = (width - total_w) / 2 + col_w / 2
        y = 110 + d * row_h + 34
        for i, n in enumerate(row):
            pos[n["id"]] = (x0 + i * col_w, y)

    parts = [_svg_open(spec["title"], width, height, _json.dumps(spec))]
    nw, nh = 196, 64
    bw, bh = 150, 84
    for e in edges:
        x1, y1 = pos[e["from"]]
        x2, y2 = pos[e["to"]]
        parts.append(_arrow(x1, y1 + nh / 2, x2, y2 - nh / 2, e.get("label", "")))
    for n in nodes:
        x, y = pos[n["id"]]
        fill = PALETTE.get(n["type"], PALETTE["process"])
        if n["type"] == "decision":
            pts = (f"{x},{y - bh / 2} {x + bw / 2 + 40},{y} {x},{y + bh / 2} "
                   f"{x - bw / 2 - 40},{y}")
            parts.append(f'<polygon points="{pts}" fill="#{fill}" fill-opacity="0.25" '
                         f'stroke="#{fill}" stroke-width="2"/>')
        elif n["type"] in ("start", "end"):
            parts.append(f'<rect x="{x - nw / 2}" y="{y - nh / 2}" width="{nw}" height="{nh}" '
                         f'rx="32" fill="#{fill}"/>')
        else:
            parts.append(f'<rect x="{x - nw / 2}" y="{y - nh / 2}" width="{nw}" height="{nh}" '
                         f'rx="10" fill="#FFFFFF" stroke="#{fill}" stroke-width="2.5"/>')
            parts.append(f'<rect x="{x - nw / 2}" y="{y - nh / 2}" width="{nw}" height="7" '
                         f'fill="#{fill}"/>')
        fg = "#FFFFFF" if n["type"] in ("start", "end") else PALETTE["ink"]
        parts.append(_text_block(x, y, n["label"], 15, fg, "700", max_chars=22, max_lines=3))
        if n.get("detail"):
            parts.append(_text_block(x, y + nh / 2 + 16, n["detail"], 11,
                                     PALETTE["muted"], max_chars=34, max_lines=2))
    parts.append("</svg>")
    return "".join(parts)


_WIRE_KINDS = {
    "header": ("#0B2C4D", "#FFFFFF"), "nav": ("#1B9AAA", "#FFFFFF"),
    "hero": ("#F4D35E", "#12233B"), "sidebar": ("#E8EEF4", "#12233B"),
    "content": ("#F7F9FB", "#12233B"), "card": ("#FFFFFF", "#12233B"),
    "image": ("#D5DEE8", "#5B6B82"), "button": ("#1E7040", "#FFFFFF"),
    "footer": ("#12233B", "#FFFFFF"), "form": ("#FBF3EC", "#12233B"),
    "table": ("#FFFFFF", "#12233B"), "chart": ("#EEF5F0", "#12233B"),
    "stats": ("#FFFFFF", "#12233B"), "list": ("#F7F9FB", "#12233B"),
    "text": ("#F7F9FB", "#12233B"),
}


def _wf_weight(block: dict) -> float:
    kind = block.get("kind", "content")
    size = block.get("size", "")
    if kind == "row":
        return max((_wf_weight(c) for c in block.get("children", [])), default=1.0)
    base = {
        "header": 0.55, "nav": 0.45, "footer": 0.5, "hero": 1.7,
        "content": 1.6, "card": 0.9, "image": 1.1, "button": 0.6,
        "sidebar": 1.6, "form": 1.3, "table": 1.7, "chart": 1.4,
        "stats": 0.9, "list": 1.2, "text": 0.8,
    }.get(kind, 1.2)
    if size == "small":
        base *= 0.5
    elif size == "large":
        base *= 1.6
    elif size == "fill":
        base *= 2.0
    return base


def _wf_detail_lines(block: dict) -> list[str]:
    detail = (block.get("detail") or "").strip()
    if not detail:
        return []
    kind = block.get("kind", "")
    if kind in ("nav", "header", "footer"):
        parts = [p.strip() for p in re.split(r"[|·•]", detail) if p.strip()]
        if len(parts) >= 2:
            return parts[:6]
    if kind == "content" and "table" in detail.lower():
        m = re.search(r"table\s*:\s*(.+)", detail, re.IGNORECASE)
        cols = [c.strip() for c in (m.group(1) if m else detail).split(",") if c.strip()]
        if cols:
            return ["TABLE: " + " | ".join(cols[:5])]
    if kind == "form":
        fields = [f.strip() for f in re.split(r"[,+]", detail) if f.strip()]
        if fields:
            return fields[:4]
    compressible = re.sub(r"\s*\+\s*", " · ", detail)
    return [compressible]


def _wf_draw_block(bx, by, bw, bh, block, parts):
    kind = block.get("kind", "content")
    fill, fg = _WIRE_KINDS.get(kind, _WIRE_KINDS["content"])
    label = block.get("label", "")
    lines = _wf_detail_lines(block)
    parts.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" rx="8" '
                 f'fill="{fill}" stroke="#C7D0DC"/>')
    if kind == "nav" and lines:
        n = len(lines)
        slot = bw / max(1, n)
        for i, ln in enumerate(lines):
            cx = bx + slot * i + slot / 2
            pill_w = min(slot - 14, max(46, len(ln) * 8))
            parts.append(f'<rect x="{cx - pill_w / 2:.0f}" y="{by + bh / 2 - 11:.0f}" '
                         f'width="{pill_w:.0f}" height="22" rx="11" fill="#FFFFFF" fill-opacity="0.25"/>')
            parts.append(_text_block(cx, by + bh / 2, ln, 12, fg, "700",
                                     max_chars=max(8, int(slot / 9)), max_lines=1))
        return
    if kind in ("hero",):
        parts.append(_text_block(bx + bw / 2, by + bh * 0.36, label, 22, fg, "800",
                                 max_chars=max(14, int(bw / 13)), max_lines=2))
        if lines:
            parts.append(_text_block(bx + bw / 2, by + bh * 0.36 + 30, lines[0], 13,
                                     fg, max_chars=max(16, int(bw / 10)), max_lines=2))
        cta_w = min(bw * 0.4, 220)
        parts.append(f'<rect x="{bx + bw / 2 - cta_w / 2:.0f}" y="{by + bh - 44:.0f}" '
                     f'width="{cta_w:.0f}" height="30" rx="15" fill="#12233B"/>')
        parts.append(_text_block(bx + bw / 2, by + bh - 29, "Call to action", 12,
                                 "#FFFFFF", "700", max_chars=18, max_lines=1))
        return
    if kind == "button" and lines:
        words = [ln.strip() for ln in re.split(r"\s+(?:\+|and)\s+", lines[0]) if ln.strip()][:2]
        if not words:
            words = [label]
        btn_w = min(bw * 0.8 / len(words), 240)
        total_w = btn_w * len(words) + 14 * (len(words) - 1)
        x0 = bx + bw / 2 - total_w / 2
        for i, w in enumerate(words):
            parts.append(f'<rect x="{x0 + i * (btn_w + 14):.0f}" y="{by + bh / 2 - 15:.0f}" '
                         f'width="{btn_w:.0f}" height="30" rx="15" fill="#1E7040"/>')
            parts.append(_text_block(x0 + i * (btn_w + 14) + btn_w / 2, by + bh / 2, w,
                                     12, "#FFFFFF", "700",
                                     max_chars=max(8, int(btn_w / 9)), max_lines=1))
        return
    if kind in ("card", "stats") and bh > 64:
        metrics = [ln.strip() for ln in re.split(r"[,+]", (block.get("detail") or ""))
                   if ln.strip()]
        if metrics:
            n = min(len(metrics), 4)
            slot = bw / n
            for i, m in enumerate(metrics[:n]):
                cx = bx + slot * i + slot / 2
                parts.append(_text_block(cx, by + bh * 0.34, "—", 26, PALETTE["ink"],
                                         "800", max_chars=6, max_lines=1))
                parts.append(_text_block(cx, by + bh * 0.34 + 24, m, 12, PALETTE["muted"],
                                         max_chars=max(8, int(slot / 9)), max_lines=2))
            parts.append(_text_block(bx + bw / 2, by + bh * 0.8, label, 12, fg, "700",
                                     max_chars=max(12, int(bw / 10)), max_lines=1))
            return
    title_y = by + (26 if bh > 70 else bh / 2 - 6)
    parts.append(_text_block(bx + bw / 2, title_y, label, 15, fg, "700",
                             max_chars=max(12, int(bw / 11)), max_lines=2))
    cy = title_y + 18
    for ln in lines[:3]:
        if ln.startswith("TABLE:"):
            cols = [c.strip() for c in ln[6:].split("|")]
            if cols and cy + 56 < by + bh:
                col_w = bw / len(cols)
                parts.append(f'<rect x="{bx + 12}" y="{cy - 10}" width="{bw - 24}" height="22" fill="#0B2C4D"/>')
                for ci, cname in enumerate(cols):
                    parts.append(_text_block(bx + 12 + col_w * ci + col_w / 2, cy + 1,
                                             cname, 11, "#FFFFFF", "700",
                                             max_chars=max(6, int(col_w / 8)), max_lines=1))
                for r in range(2):
                    ry = cy + 12 + r * 20
                    parts.append(f'<rect x="{bx + 12}" y="{ry}" width="{bw - 24}" height="18" fill="{"#F7F9FB" if r == 0 else "#FFFFFF"}" stroke="#E3E6EC"/>')
                cy += 66
            continue
        if kind == "form":
            fh = min(22, max(16, (by + bh - cy - 8) / max(1, len(lines))))
            parts.append(f'<rect x="{bx + 16}" y="{cy - 10}" width="{bw - 32}" height="{fh:.0f}" rx="5" fill="#FFFFFF" stroke="#C7D0DC"/>')
            parts.append(f'<text x="{bx + 24}" y="{cy + 4}" font-family="Calibri, Arial, sans-serif" '
                         f'font-size="11" fill="#5B6B82">{_esc(ln[:40])}</text>')
            cy += fh + 8
            continue
        parts.append(_text_block(bx + bw / 2, cy, ln, 11.5, fg,
                                 max_chars=max(14, int(bw / 10)), max_lines=2))
        cy += 20


def build_wireframe_svg(spec: dict) -> str:
    import json as _json

    blocks = spec["blocks"]
    width, height = 920, 660
    parts = [_svg_open(spec["title"], width, height, _json.dumps(spec))]
    mx, my = 36, 84
    fw, fh = width - 2 * mx, height - my - 36
    # Browser-chrome frame
    parts.append(f'<rect x="{mx}" y="{my}" width="{fw}" height="{fh}" rx="12" '
                 f'fill="#FFFFFF" stroke="#C7D0DC" stroke-width="2"/>')
    parts.append(f'<rect x="{mx}" y="{my}" width="{fw}" height="34" rx="12" '
                 f'fill="#E8EEF4"/>')
    parts.append(f'<rect x="{mx}" y="{my + 18}" width="{fw}" height="16" fill="#E8EEF4"/>')
    for i in range(3):
        parts.append(f'<circle cx="{mx + 20 + i * 22}" cy="{my + 17}" r="6" '
                     f'fill="#F4A261"/>')
    parts.append(f'<rect x="{mx + 90}" y="{my + 8}" width="340" height="18" rx="9" '
                 f'fill="#FFFFFF" stroke="#C7D0DC"/>')
    parts.append(_text_block(mx + 260, my + 17, "URL / route", 10, PALETTE["muted"]))

    x = mx + 20
    y = my + 54
    content_w = fw - 40
    inner_h = fh - 74
    front = [b for b in blocks if b.get("kind") not in ("sidebar", "footer")]
    side_blocks = [b for b in blocks if b.get("kind") == "sidebar"]
    footers = [b for b in blocks if b.get("kind") == "footer"]
    main_w = int(content_w * 0.66) if side_blocks else content_w
    side_w = content_w - main_w - 16
    gap = 12

    # Main column: weighted rows, always ending with the footer strip.
    weights = [_wf_weight(b) for b in front]
    footer_w = _wf_weight(footers[0]) if footers else 0.5
    avail = inner_h - gap * len(front)  # gaps between rows + footer
    total_w = sum(weights) + footer_w
    unit = avail / total_w if total_w else 1
    cy = y
    for b, wgt in zip(front, weights):
        bh = max(34, wgt * unit)
        if b.get("kind") == "row":
            children = b.get("children", [])
            cw_unit = (main_w - gap * (len(children) - 1)) / max(1, len(children))
            for ci, child in enumerate(children):
                _wf_draw_block(x + ci * (cw_unit + gap), cy, cw_unit, bh, child, parts)
        else:
            _wf_draw_block(x, cy, main_w, bh, b, parts)
        cy += bh + gap
    if footers:
        _wf_draw_block(x, cy, content_w, max(30, footer_w * unit), footers[0], parts)

    # Sidebar: real right rail spanning the main column (not the footer).
    if side_blocks:
        sx = x + main_w + 16
        side_total = sum(_wf_weight(b) for b in side_blocks) or 1
        side_avail = (cy - gap - y) if footers else inner_h
        sunit = side_avail / side_total
        sy = y
        for b in side_blocks:
            bh = max(40, _wf_weight(b) * sunit)
            _wf_draw_block(sx, sy, side_w, bh, b, parts)
            sy += bh + gap
    parts.append("</svg>")
    return "".join(parts)


def build_schema_svg(spec: dict) -> str:
    import json as _json

    tables = spec["tables"]
    n = len(tables)
    cols = 2 if n > 1 else 1
    rows = (n + cols - 1) // cols
    tw, th_head, th_row, gap = 290, 40, 26, 44
    width = cols * tw + (cols + 1) * gap + 40
    height = 120 + rows * (th_head + 90 + gap) + 60
    pos: dict[str, tuple[float, float, float, float]] = {}
    parts = [_svg_open(spec["title"], width, height, _json.dumps(spec))]
    for i, t in enumerate(tables):
        r, c = divmod(i, cols)
        x = 40 + gap + c * (tw + gap)
        y = 110 + r * (th_head + 90 + gap)
        h = th_head + len(t["columns"]) * th_row + 12
        pos[t["name"]] = (x, y, tw, h)
        parts.append(f'<rect x="{x}" y="{y}" width="{tw}" height="{h}" rx="10" '
                     f'fill="#FFFFFF" stroke="#1B9AAA" stroke-width="2"/>')
        parts.append(f'<rect x="{x}" y="{y}" width="{tw}" height="{th_head}" rx="10" '
                     f'fill="#0B2C4D"/>')
        parts.append(f'<rect x="{x}" y="{y + th_head - 8}" width="{tw}" height="8" fill="#0B2C4D"/>')
        parts.append(_text_block(x + tw / 2, y + th_head / 2, t["name"], 16,
                                 "#FFFFFF", "700", max_chars=26, max_lines=1))
        cy = y + th_head + 8
        for col in t["columns"]:
            badge = "PK" if col["pk"] else ("FK" if col["fk"] else "")
            cy += th_row / 2
            parts.append(f'<text x="{x + 14}" y="{cy + 5}" font-family="Calibri, Arial, sans-serif" '
                         f'font-size="13" font-weight="{"700" if col["pk"] else "400"}" '
                         f'fill="#12233B">{_esc(col["name"])}</text>')
            parts.append(f'<text x="{x + tw - 14 - (34 if badge else 0)}" y="{cy + 5}" '
                         f'text-anchor="end" font-family="Calibri, Arial, sans-serif" '
                         f'font-size="11" fill="#5B6B82">{_esc(col["type"])}</text>')
            if badge:
                bc = "#1E7040" if badge == "PK" else "#F4A261"
                parts.append(f'<rect x="{x + tw - 44}" y="{cy - 9}" width="30" height="18" rx="4" '
                             f'fill="{bc}"/>')
                parts.append(f'<text x="{x + tw - 29}" y="{cy + 4}" text-anchor="middle" '
                             f'font-family="Calibri, Arial, sans-serif" font-size="10" '
                             f'font-weight="700" fill="#FFFFFF">{badge}</text>')
            cy += th_row / 2
    # Relationship lines table -> table (centre to centre, behind boxes is fine visually with endpoints at edges)
    for rel in spec["relationships"]:
        frm = rel["from"].rsplit(".", 1)[0]
        to = rel["to"].rsplit(".", 1)[0]
        if frm not in pos or to not in pos or frm == to:
            continue
        x1, y1, w1, h1 = pos[frm]
        x2, y2, w2, h2 = pos[to]
        cx1, cy1 = x1 + w1 / 2, y1 + h1 / 2
        cx2, cy2 = x2 + w2 / 2, y2 + h2 / 2
        # edge midpoints: pick sides facing each other horizontally when possible
        if cx2 > cx1:
            sx, sy, ex, ey = x1 + w1, cy1, x2, cy2
        elif cx2 < cx1:
            sx, sy, ex, ey = x1, cy1, x2 + w2, cy2
        else:
            sx, sy, ex, ey = cx1, y1 + h1, cx2, y2
        parts.append(f'<line x1="{sx}" y1="{sy}" x2="{ex}" y2="{ey}" '
                     f'stroke="#B03A2E" stroke-width="1.8" stroke-dasharray="6 4"/>')
        parts.append(f'<circle cx="{ex}" cy="{ey}" r="4" fill="#B03A2E"/>')
    parts.append("</svg>")
    return "".join(parts)


def build_schema_sql(spec: dict) -> str:
    """Real CREATE TABLE DDL for the schema spec — FKs become REFERENCES."""
    lines = [f"-- {spec['title']}", ""]
    pk_type = {}
    for t in spec["tables"]:
        for c in t["columns"]:
            if c["pk"]:
                pk_type[t["name"].lower()] = c["type"]
    for t in spec["tables"]:
        lines.append(f"CREATE TABLE {_sql_ident(t['name'])} (")
        col_lines = []
        for c in t["columns"]:
            line = f"  {_sql_ident(c['name'])} {c['type']}"
            if c["pk"]:
                line += " PRIMARY KEY"
            col_lines.append(line)
        for c in t["columns"]:
            if c["fk"]:
                m = re.match(r"\(?([A-Za-z0-9_\-]+)(?:\.([A-Za-z0-9_\-]+))?\)?$", c["fk"].strip())
                if m:
                    reft = m.group(1)
                    refc = m.group(2) or "id"
                    col_lines.append(
                        f"  FOREIGN KEY ({_sql_ident(c['name'])}) "
                        f"REFERENCES {_sql_ident(reft)} ({_sql_ident(refc)})"
                    )
        lines.append(",\n".join(col_lines))
        lines.append(");")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _sql_ident(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_]", "_", str(name or "")).strip("_") or "x"
    return clean


# ---------------------------------------------------------------------------
# Attach entry points (called by the engine)
# ---------------------------------------------------------------------------

def _attach_diagram(workspace_id, prompt, text, kind, norm_fn, build_fn, default_stem):
    parsed = outputs.parse_json_spec(text, "nodes" if kind == "flowchart"
                                      else ("blocks" if kind == "wireframe" else "tables"))
    if not parsed:
        return text, []
    raw, span = parsed
    try:
        spec = norm_fn(raw)  # type: ignore[arg-type]
    except Exception:
        return text, []
    svg = build_fn(spec)
    filename = outputs.extract_filename(prompt, text, ("svg",), spec["title"], default_stem)
    att = outputs.store_attachment(
        workspace_id, filename, SVG_MIME, kind, svg.encode("utf-8"),
        title=spec["title"],
    )
    return outputs.clean_reply_text(
        text, span, f"Here's your {kind} — download the file attached to this message."
    ), [att]


def maybe_attach_flowchart(workspace_id, prompt, text):
    return _attach_diagram(workspace_id, prompt, text, "flowchart",
                           _norm_flowchart, build_flowchart_svg, "flowchart")


def maybe_attach_wireframe(workspace_id, prompt, text):
    return _attach_diagram(workspace_id, prompt, text, "wireframe",
                           _norm_wireframe, build_wireframe_svg, "wireframe")


def maybe_attach_schema(workspace_id, prompt, text):
    parsed = outputs.parse_json_spec(text, "tables")
    if not parsed:
        return text, []
    raw, span = parsed
    try:
        spec = _norm_schema(raw)
    except Exception:
        return text, []
    svg = build_schema_svg(spec)
    filename = outputs.extract_filename(prompt, text, ("svg",), spec["title"], "schema")
    atts = [outputs.store_attachment(
        workspace_id, filename, SVG_MIME, "schema", svg.encode("utf-8"),
        title=spec["title"],
    )]
    sql_name = filename.rsplit(".", 1)[0] + ".sql"
    atts.append(outputs.store_attachment(
        workspace_id, sql_name, SQL_MIME, "sql", build_schema_sql(spec).encode("utf-8"),
        title=spec["title"],
    ))
    return outputs.clean_reply_text(
        text, span,
        "Here's your database schema — the diagram and the .sql file are attached.",
    ), atts


# ---------------------------------------------------------------------------
# Preview: the SVG <desc> JSON is the structured spec for the UI.
# ---------------------------------------------------------------------------

def preview_diagram(data: bytes) -> dict | None:
    """Re-read a generated diagram SVG's embedded spec for the preview panel."""
    if not data or b"<svg" not in data[:4096].lower():
        return None
    try:
        text = data.decode("utf-8", errors="strict")
    except Exception:
        return None
    m = re.search(r"<desc>(.*?)</desc>", text, re.DOTALL)
    if not m:
        return None
    try:
        import json as _json

        spec = _json.loads(html.unescape(m.group(1)))
    except Exception:
        return None
    if isinstance(spec, dict) and ("nodes" in spec or "blocks" in spec or "tables" in spec):
        return spec
    return None
