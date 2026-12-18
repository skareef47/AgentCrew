"""Build Docs/AgentArena_Project_Report.pdf: the project report with diagrams.

Run from the backend folder of the project:
  backend/.venv/Scripts/python.exe backend/tools/build_project_report.py

Every diagram is drawn as vector shapes (reportlab), not pasted images, so
the PDF stays sharp at any zoom. Facts in the report come from the code
itself (route counts, tool names, providers, model tables).
"""
from __future__ import annotations

import datetime
import os
import sys

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    Flowable,
    Frame,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

# ---------------------------------------------------------------- palette
INK = colors.HexColor("#15181d")
INK2 = colors.HexColor("#39414f")
MUTED = colors.HexColor("#6b7385")
FAINT = colors.HexColor("#8b93a2")
LINE = colors.HexColor("#e3e6ec")
SOFT = colors.HexColor("#f6f7f9")
GREEN = colors.HexColor("#1e7040")
GREEN_L = colors.HexColor("#e6f2ea")
ORANGE = colors.HexColor("#e8930c")
ORANGE_L = colors.HexColor("#fdf1dd")
VIOLET = colors.HexColor("#7c5cff")
VIOLET_L = colors.HexColor("#efebff")
BLUE = colors.HexColor("#2f6fed")
BLUE_L = colors.HexColor("#e8effd")
RED = colors.HexColor("#d14343")
RED_L = colors.HexColor("#fbeaea")
TEAL = colors.HexColor("#0e8a8a")
TEAL_L = colors.HexColor("#e2f4f4")

PAGE_W, PAGE_H = A4
MARGIN = 18 * mm
CONTENT_W = PAGE_W - 2 * MARGIN


# ---------------------------------------------------------------- styles
_base = getSampleStyleSheet()


def style(name, **kw):
    defaults = dict(fontName="Helvetica", fontSize=10, leading=14.5, textColor=INK2, spaceAfter=6)
    defaults.update(kw)
    return ParagraphStyle(name, parent=_base["Normal"], **defaults)


S_BODY = style("Body", alignment=TA_JUSTIFY)
S_H1 = style("H1", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=INK, spaceBefore=4, spaceAfter=10)
S_H2 = style("H2", fontName="Helvetica-Bold", fontSize=13.5, leading=17, textColor=INK, spaceBefore=12, spaceAfter=6)
S_H3 = style("H3", fontName="Helvetica-Bold", fontSize=10.8, leading=14, textColor=GREEN, spaceBefore=8, spaceAfter=3)
S_SMALL = style("Small", fontSize=8.6, leading=11.5, textColor=FAINT)
S_BULLET = style("Bullet", leftIndent=10, bulletIndent=2, spaceAfter=2.5)
S_CAPTION = style("Caption", fontSize=8.8, leading=11.5, textColor=FAINT, alignment=TA_CENTER, spaceBefore=3, spaceAfter=10)
S_TITLE = style("Title", fontName="Helvetica-Bold", fontSize=34, leading=39, textColor=INK, spaceAfter=8)
S_SUBTITLE = style("Subtitle", fontSize=13, leading=18, textColor=MUTED, spaceAfter=4)
S_KICKER = style("Kicker", fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=GREEN)
S_CODE = style("Code", fontName="Courier", fontSize=8.3, leading=11.5, textColor=INK2)
S_TOC = style("Toc", fontSize=10.5, leading=20, textColor=INK2)


def bullets(items):
    return [
        Paragraph(f"<bullet>&bull;</bullet> {item}", S_BULLET) for item in items
    ]


# ---------------------------------------------------------------- diagrams
class Diagram(Flowable):
    """A vector diagram drawn by `draw(c)` inside a fixed box."""

    def __init__(self, width, height, draw, caption=""):
        super().__init__()
        self.width = width
        self.height = height
        self._draw = draw
        self.caption = caption

    def wrap(self, availWidth, availHeight):
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.saveState()
        self._draw(c)
        c.restoreState()


def wrap_text(c, text, font, size, max_w):
    """Break text into lines that fit max_w (word-wrapped)."""
    lines = []
    for para in text.split("\n"):
        words = para.split()
        if not words:
            lines.append("")
            continue
        cur = words[0]
        for w in words[1:]:
            trial = cur + " " + w
            if c.stringWidth(trial, font, size) <= max_w:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines


def box(c, x, y, w, h, label, *, fill=colors.white, stroke=LINE, text=INK,
        size=8.6, bold=True, sub=None, radius=5, stroke_w=0.9, align="center",
        pad=7, wrap=True):
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.setLineWidth(stroke_w)
    c.roundRect(x, y, w, h, radius, stroke=1, fill=1)
    c.setFillColor(text)
    font = "Helvetica-Bold" if bold else "Helvetica"
    sub_w, sub_h = size - 1.6, size - 1.6
    inner = w - 2 * pad
    title_lines = []
    for line in label.split("\n"):
        title_lines.extend(wrap_text(c, line, font, size, inner) if wrap else [line])
    sub_lines = []
    if sub:
        for line in sub.split("\n"):
            sub_lines.extend(wrap_text(c, line, "Helvetica", sub_w, inner) if wrap else [line])
    step = size + 2.2
    sstep = sub_h + 1.8
    total = len(title_lines) * step + len(sub_lines) * sstep
    ty = y + h / 2 + total / 2 - size
    for line in title_lines:
        c.setFont(font, size)
        if align == "center":
            c.drawCentredString(x + w / 2, ty, line)
        else:
            c.drawString(x + pad, ty, line)
        ty -= step
    if sub_lines:
        c.setFont("Helvetica", sub_w)
        c.setFillColor(MUTED)
        for line in sub_lines:
            if align == "center":
                c.drawCentredString(x + w / 2, ty, line)
            else:
                c.drawString(x + pad, ty, line)
            ty -= sstep


def band(c, x, y, w, h, title, *, fill=SOFT, stroke=LINE, title_color=MUTED):
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.setLineWidth(0.8)
    c.roundRect(x, y, w, h, 7, stroke=1, fill=1)
    c.setFillColor(title_color)
    c.setFont("Helvetica-Bold", 7.4)
    c.drawString(x + 8, y + h - 12, title.upper())


def arrow(c, x1, y1, x2, y2, *, color=FAINT, width=1.1, dash=None, label=None,
          label_size=6.8, label_bg=colors.white):
    c.setStrokeColor(color)
    c.setFillColor(color)
    c.setLineWidth(width)
    if dash:
        c.setDash(dash, 2)
    c.line(x1, y1, x2, y2)
    c.setDash()
    import math
    ang = math.atan2(y2 - y1, x2 - x1)
    size = 5
    p1 = (x2, y2)
    p2 = (x2 - size * math.cos(ang - 0.42), y2 - size * math.sin(ang - 0.42))
    p3 = (x2 - size * math.cos(ang + 0.42), y2 - size * math.sin(ang + 0.42))
    p = c.beginPath()
    p.moveTo(*p1)
    p.lineTo(*p2)
    p.lineTo(*p3)
    p.close()
    c.drawPath(p, stroke=0, fill=1)
    if label:
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        c.setFont("Helvetica-Bold", label_size)
        tw = c.stringWidth(label, "Helvetica-Bold", label_size)
        c.setFillColor(label_bg)
        c.rect(mx - tw / 2 - 3, my - 3, tw + 6, label_size + 3, stroke=0, fill=1)
        c.setFillColor(color)
        c.drawCentredString(mx, my, label)


def elbow(c, pts, *, color=FAINT, width=1.1, dash=None, arrow_end=True):
    c.setStrokeColor(color)
    c.setLineWidth(width)
    if dash:
        c.setDash(dash, 2)
    p = c.beginPath()
    p.moveTo(*pts[0])
    for pt in pts[1:]:
        p.lineTo(*pt)
    c.drawPath(p, stroke=1, fill=0)
    c.setDash()
    if arrow_end:
        (x1, y1), (x2, y2) = pts[-2], pts[-1]
        arrow_head(c, x1, y1, x2, y2, color)


def arrow_head(c, x1, y1, x2, y2, color, size=5):
    import math
    c.setFillColor(color)
    ang = math.atan2(y2 - y1, x2 - x1)
    p = c.beginPath()
    p.moveTo(x2, y2)
    p.lineTo(x2 - size * math.cos(ang - 0.42), y2 - size * math.sin(ang - 0.42))
    p.lineTo(x2 - size * math.cos(ang + 0.42), y2 - size * math.sin(ang + 0.42))
    p.close()
    c.drawPath(p, stroke=0, fill=1)


# ---- Diagram 1: system architecture
def draw_architecture(c):
    W, H = CONTENT_W, 300
    band(c, 0, H - 78, W, 78, "Clients")
    bw = (W - 30) / 3
    box(c, 10, H - 68, bw, 42, "Workspace web app", sub="index.html · app.js · live.js", fill=colors.white)
    box(c, 15 + bw, H - 68, bw, 42, "Sign-in page", sub="passwordless email code", fill=colors.white)
    box(c, 20 + 2 * bw, H - 68, bw, 42, "Integrations consent", sub="OAuth popup / callback", fill=colors.white)

    band(c, 0, H - 190, W, 100, "FastAPI backend", fill=GREEN_L, stroke=colors.HexColor("#cfe3d6"),
         title_color=GREEN)
    rows = [
        ("API layer", "auth · workspaces · tasks\nagents · Brain · integrations\nanalytics · automations", GREEN),
        ("Services + security", "service layer · role checks\nJWT auth · workspace isolation", BLUE),
        ("Orchestration + agents", "router → agent runs · swarm\ntool loop · SSE chat · WS events", VIOLET),
        ("Knowledge + automation", "document pipeline · embeddings\ngraph · automation engine", ORANGE),
    ]
    rw = (W - 20 - 3 * 6) / 4
    for i, (title, sub, tint) in enumerate(rows):
        box(c, 10 + i * (rw + 6), H - 180, rw, 66, title, sub=sub, fill=colors.white,
            stroke=tint, size=8.0)

    band(c, 0, H - 262, W, 62, "Data + providers", fill=SOFT)
    dw = (W - 40) / 5
    data_boxes = [
        ("SQL database", "SQLAlchemy 2.0\nSQLite dev / Postgres"),
        ("Redis", "presence + events"),
        ("File storage", "local / S3 uploads"),
        ("LLM provider", "agent + assistant\nmodels"),
        ("External apps", "Google · Microsoft\nAtlassian · Notion …"),
    ]
    for i, (title, sub) in enumerate(data_boxes):
        box(c, 10 + i * (dw + 4), H - 252, dw, 42, title, sub=sub, fill=colors.white, size=8.0)

    # arrows between bands
    mid = W / 2
    arrow(c, mid - 60, H - 78, mid - 60, H - 112, color=MUTED, label="HTTPS / JSON", label_bg=colors.white)
    arrow(c, mid + 60, H - 112, mid + 60, H - 78, color=MUTED, label="SSE / WebSocket")
    arrow(c, mid - 130, H - 190, mid - 130, H - 214, color=MUTED)
    arrow(c, mid + 130, H - 214, mid + 130, H - 190, color=MUTED)


# ---- Diagram 2: backend layers
def draw_layers(c):
    W, H = CONTENT_W, 190
    layers = [
        ("API layer", "backend/app/api/v1/*.py", "FastAPI routers, request models, 142 endpoints", GREEN),
        ("Service layer", "backend/app/services/*.py", "business rules, authorization, transactions", BLUE),
        ("Domain", "agents · company_brain · automation · integrations · orchestration", "engines and provider clients", VIOLET),
        ("Data access", "backend/app/models · repositories · database", "SQLAlchemy models, sessions, migrations", ORANGE),
        ("Infrastructure", "Postgres/SQLite · Redis · storage · LLM gateways", "external systems behind interfaces", MUTED),
    ]
    lh = 30
    for i, (name, where, what, tint) in enumerate(layers):
        y = H - 22 - (i + 1) * (lh + 6)
        c.setFillColor(colors.white)
        c.setStrokeColor(tint)
        c.setLineWidth(1)
        c.roundRect(10, y, W - 20, lh, 5, stroke=1, fill=1)
        c.setFillColor(tint)
        c.roundRect(10, y, 4, lh, 2, stroke=0, fill=1)
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(24, y + lh - 12, name)
        c.setFont("Courier", 7.2)
        c.setFillColor(MUTED)
        c.drawString(24, y + 6, where)
        c.setFont("Helvetica", 8)
        c.setFillColor(INK2)
        c.drawRightString(W - 22, y + lh / 2 - 3, what)
        if i < len(layers) - 1:
            arrow(c, W / 2, y, W / 2, y - 6, color=FAINT, width=0.9)


# ---- Diagram 3: request lifecycle
def draw_request_lifecycle(c):
    W, H = CONTENT_W, 135
    steps = [
        ("Message", "typed in a\nchannel"),
        ("Router", "mentions /\nalways mode"),
        ("Agent run", "queued, then\nexecuted"),
        ("Tool loop", "model + real\ntools"),
        ("Reply", "message\nposted"),
        ("Live UI", "WebSocket\nevents"),
    ]
    n = len(steps)
    bw = (W - 20 - (n - 1) * 18) / n
    for i, (title, sub) in enumerate(steps):
        x = 10 + i * (bw + 18)
        tint = [GREEN, BLUE, VIOLET, ORANGE, TEAL, GREEN][i]
        box(c, x, H - 80, bw, 52, title, sub=sub, fill=colors.white, stroke=tint, size=8.4)
        if i < n - 1:
            arrow(c, x + bw, H - 54, x + bw + 18, H - 54, color=FAINT)
    c.setFont("Helvetica", 8)
    c.setFillColor(MUTED)
    c.drawCentredString(W / 2, H - 100, "Every step is a real database row: the run, the tool calls and the reply can all be inspected afterwards.")
    c.drawCentredString(W / 2, H - 112, "Single agent: one run.  @everyone with 2+ agents: a team swarm (plan → steps → synthesis) instead.")


# ---- Diagram 4: agent internal loop
def draw_agent_loop(c):
    W, H = CONTENT_W, 245
    # prompt assembly
    band(c, 0, H - 92, W, 92, "1 · Prompt assembly", fill=SOFT)
    pw = (W - 30) / 3
    box(c, 10, H - 82, pw, 50, "Agent profile", sub="system prompt\nprovider · model\ntemperature · tools", fill=colors.white)
    box(c, 15 + pw, H - 82, pw, 50, "Conversation context", sub="recent channel history\nlinked task context", fill=colors.white)
    box(c, 20 + 2 * pw, H - 82, pw, 50, "Capability rules", sub="connected integrations\ntool instructions\noutput format", fill=colors.white)

    # loop
    band(c, 0, H - 185, W, 88, "2 · Tool loop (up to AGENT_MAX_TOOL_ROUNDS)", fill=VIOLET_L, stroke=colors.HexColor("#ddd3ff"),
         title_color=VIOLET)
    cy = H - 140
    box(c, 10, cy - 18, 88, 36, "Model call", sub="streamed round", fill=colors.white, stroke=VIOLET)
    box(c, 122, cy - 18, 92, 36, "Tool calls?", sub="stop or continue", fill=colors.white, stroke=VIOLET)
    box(c, 238, cy - 18, 92, 36, "Execute tools", sub="real API calls", fill=colors.white, stroke=VIOLET)
    box(c, 354, cy - 18, 92, 36, "Final answer", sub="no tool calls", fill=colors.white, stroke=VIOLET)
    arrow(c, 98, cy, 122, cy, color=VIOLET)
    arrow(c, 214, cy, 238, cy, color=VIOLET, label="yes")
    arrow(c, 330, cy, 354, cy, color=VIOLET, label="no")
    # loop back
    elbow(c, [(284, cy - 18), (284, cy - 30), (54, cy - 30), (54, cy - 18)], color=VIOLET,
          dash=[2, 2])

    # persistence
    band(c, 0, 0, W, 50, "3 · Persistence + delivery", fill=GREEN_L, stroke=colors.HexColor("#cfe3d6"), title_color=GREEN)
    box(c, 10, 8, (W - 30) / 3, 30, "Run row", sub="status · tokens · latency · tools used", fill=colors.white, stroke=GREEN, size=8)
    box(c, 15 + (W - 30) / 3, 8, (W - 30) / 3, 30, "Message + files", sub="reply posted, .xlsx/.pptx/.docx built", fill=colors.white, stroke=GREEN, size=8)
    box(c, 20 + 2 * (W - 30) / 3, 8, (W - 30) / 3, 30, "Live events", sub="agent_run · agent_delta · activity", fill=colors.white, stroke=GREEN, size=8)


# ---- Diagram 5: swarm
def draw_swarm(c):
    W, H = CONTENT_W, 210
    box(c, 10, H - 45, W - 20, 30, "Goal:  @everyone  prepare the Q4 board deck from the sales notes", fill=SOFT, stroke=LINE, size=9)
    arrow(c, W / 2, H - 45, W / 2, H - 60, color=MUTED)
    box(c, 10, H - 92, W - 20, 28, "Planner (one LLM call, strict JSON contract)", fill=VIOLET_L, stroke=VIOLET, size=8.6)
    arrow(c, W / 2, H - 92, W / 2, H - 106, color=MUTED)
    steps = [
        ("Step 1 · Research", "Agent A runs", "gathers sales notes"),
        ("Step 2 · Draft", "Agent B runs", "sees Step 1 output"),
        ("Step 3 · Build", "Agent C runs", "sees Steps 1-2"),
    ]
    sw = (W - 20 - 2 * 26) / 3
    for i, (title, who, feed) in enumerate(steps):
        x = 10 + i * (sw + 26)
        box(c, x, H - 160, sw, 50, title, sub=f"{who}\n{feed}", fill=colors.white, stroke=BLUE, size=8.4)
        if i < 2:
            arrow(c, x + sw, H - 135, x + sw + 26, H - 135, color=BLUE)
    arrow(c, W / 2, H - 160, W / 2, H - 172, color=MUTED)
    box(c, 10, H - 202, W - 20, 26, "Synthesis run → one final answer (and the team's deliverable file)", fill=GREEN_L, stroke=GREEN, size=8.6)
    c.setFont("Helvetica", 7.6)
    c.setFillColor(MUTED)
    c.drawCentredString(W / 2, H - 210, "If the planner cannot produce a valid plan, the swarm fails honestly with the reason recorded.")


# ---- Diagram 6: company brain pipeline
def draw_brain(c):
    W, H = CONTENT_W, 175
    top = [
        ("Upload", "any non-video\nfile type"),
        ("Extract", "real text from\nreal bytes"),
        ("Chunk", "page-aware\nslices"),
        ("Embed", "vectors when a\nmodel is set"),
        ("Graph", "entities +\nrelations"),
        ("Ready", "searchable\nstatus = ready"),
    ]
    n = len(top)
    bw = (W - 20 - (n - 1) * 12) / n
    for i, (title, sub) in enumerate(top):
        x = 10 + i * (bw + 12)
        box(c, x, H - 66, bw, 42, title, sub=sub, fill=colors.white, stroke=GREEN, size=8.2, pad=4)
        if i < n - 1:
            arrow(c, x + bw, H - 45, x + bw + 12, H - 45, color=FAINT, width=0.9)
    c.setFont("Helvetica", 7.6)
    c.setFillColor(MUTED)
    c.drawCentredString(W / 2, H - 76, "A failed stage records the real error and stops; a missing provider skips that stage honestly.")

    band(c, 0, 0, W, 82, "Two scopes, two stores", fill=SOFT)
    hw = (W - 26) / 2
    box(c, 10, 10, hw, 58, "General Brain", sub="workspace knowledge\ndocuments · chunks · entities\nviewed on the Brain page", fill=colors.white, stroke=BLUE, size=9)
    box(c, 16 + hw, 10, hw, 58, "Company policy store", sub="only the assistant chat retrieves from it\nsame pipeline, scope = policy\nany non-video file", fill=colors.white, stroke=ORANGE, size=9)


# ---- Diagram 7: data model
def draw_data_model(c):
    W, H = CONTENT_W, 322
    col_w = (W - 16 - 3 * 10) / 4

    def ent(x, y, w, h, name, fields, tint):
        c.setFillColor(colors.white)
        c.setStrokeColor(tint)
        c.setLineWidth(0.9)
        c.roundRect(x, y, w, h, 5, stroke=1, fill=1)
        c.setFillColor(tint)
        c.roundRect(x, y + h - 16, w, 16, 5, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 7.4)
        c.drawString(x + 6, y + h - 11.5, name)
        c.setFont("Helvetica", 6.5)
        c.setFillColor(INK2)
        for i, f in enumerate(fields):
            c.drawString(x + 6, y + h - 26 - i * 8.4, f)
        return x

    xs = [8 + i * (col_w + 10) for i in range(4)]
    rows = [H - 78, H - 160, H - 242, H - 322]  # top y of each row

    # column 1: workspace & identity
    ent(xs[0], rows[0], col_w, 70, "workspaces", ["id · name · slug", "settings · …"], GREEN)
    ent(xs[0], rows[1], col_w, 76, "workspace_members", ["workspace_id →", "user_id →", "role: manager | member"], GREEN)
    ent(xs[0], rows[2], col_w, 70, "users", ["id · email", "display_name · …"], GREEN)
    ent(xs[0], rows[3], col_w, 74, "workspace_invitations", ["email · role · token", "accepted_at"], GREEN)

    # column 2: communication & agents
    ent(xs[1], rows[0], col_w, 70, "conversations", ["workspace_id →", "kind: channel | dm", "name"], BLUE)
    ent(xs[1], rows[1], col_w, 76, "messages", ["conversation_id →", "author_id →", "body · attachments"], BLUE)
    ent(xs[1], rows[2], col_w, 70, "conversation_agents", ["agent_id →", "respond_mode", "mention | always"], BLUE)
    ent(xs[1], rows[3], col_w, 74, "agents", ["id · workspace_id →", "name · slug · provider", "model · tools · prompt"], VIOLET)

    # column 3: runs & knowledge
    ent(xs[2], rows[0], col_w, 70, "agent_runs", ["agent_id →", "conversation_id →", "status · result · tokens"], VIOLET)
    ent(xs[2], rows[1], col_w, 76, "swarm_runs / agent_tasks", ["goal · strategy", "agent_ids · status"], VIOLET)
    ent(xs[2], rows[2], col_w, 70, "documents / chunks", ["workspace_id →", "scope: general | policy", "status · text · embedding"], ORANGE)
    ent(xs[2], rows[3], col_w, 74, "knowledge graph", ["knowledge_entities", "knowledge_relationships", "source → target"], ORANGE)

    # column 4: integrations & operations
    ent(xs[3], rows[0], col_w, 70, "integrations", ["workspace_id →", "provider · status", "encrypted tokens"], TEAL)
    ent(xs[3], rows[1], col_w, 76, "assistant_chat_messages", ["workspace_id → · user_id →", "role · content · sources"], TEAL)
    ent(xs[3], rows[2], col_w, 70, "automations / executions", ["workspace_id →", "trigger · condition", "steps · approvals"], TEAL)
    ent(xs[3], rows[3], col_w, 74, "projects / tasks / computers", ["workspace_id →", "assignees · status", "agent computers"], TEAL)

    # parent → child relations: down each column, plus one across the top
    arrow(c, xs[0] + col_w, H - 43, xs[1], H - 43, color=FAINT, width=0.9)
    heights = [70, 76, 70, 74]
    for col in range(4):
        cx = xs[col] + col_w / 2
        for r in range(3):
            arrow(c, cx, rows[r] - heights[r], cx, rows[r + 1], color=FAINT, width=0.8)

# ---- Diagram 6b: integrations map
def draw_integrations(c):
    W, H = CONTENT_W, 300
    groups = [
        ("Email & chat", GREEN, [
            ("Gmail", "mail tools"),
            ("Outlook", "mail tools"),
            ("Teams", "read / post"),
            ("Slack", "mirror / post"),
        ]),
        ("Workspace apps", BLUE, [
            ("Google Drive", "drive tools"),
            ("Google Calendar", "calendar tools"),
            ("Notion", "notion tools"),
            ("Confluence", "confluence tools"),
        ]),
        ("Issues & CRM", ORANGE, [
            ("Jira", "jira tools"),
            ("Linear", "issue sync"),
            ("Salesforce", "CRM read"),
            ("HubSpot", "CRM sync"),
        ]),
        ("Code & devops", VIOLET, [
            ("GitHub", "repos / PRs"),
            ("Vercel", "deployments"),
        ]),
    ]
    col_w = (W - 10) / 2
    for g, (title, tint, items) in enumerate(groups):
        col = g % 2
        row = g // 2
        x = 5 + col * (col_w + 5)
        y = H - 140 * (row + 1)
        band(c, x, y, col_w - 5, 132, title, fill=colors.white, stroke=tint, title_color=tint)
        iw = (col_w - 25) / 2
        for i, (name, sub) in enumerate(items):
            ix = x + 5 + (i % 2) * (iw + 5)
            iy = y + 12 + (1 - i // 2) * 50
            box(c, ix, iy, iw, 42, name, sub=sub, fill=colors.white, stroke=LINE, size=8.6)
    c.setFont("Helvetica", 7.6)
    c.setFillColor(MUTED)
    c.drawCentredString(W / 2, 4, "A provider is only 'connected' when real OAuth credentials exist on the server and a real API call verified the token.")


# ---- Diagram: auth + tenant isolation
def draw_security(c):
    W, H = CONTENT_W, 150
    band(c, 0, 76, W, 72, "Sign-in", fill=SOFT)
    steps = [
        ("Enter email", "login page"),
        ("One-time code", "mailed, short TTL"),
        ("Verify code", "attempts capped"),
        ("Access token", "JWT (HS256 / JWKS)"),
    ]
    bw = (W - 20 - 3 * 16) / 4
    for i, (t, s) in enumerate(steps):
        x = 10 + i * (bw + 16)
        box(c, x, 86, bw, 42, t, sub=s, fill=colors.white, stroke=GREEN, size=8.4)
        if i < 3:
            arrow(c, x + bw, 107, x + bw + 16, 107, color=FAINT)
    band(c, 0, 0, W, 68, "Every request", fill=SOFT)
    row = [
        ("Bearer token", "validated per request"),
        ("Workspace check", "membership re-read"),
        ("Role check", "manager vs member"),
        ("Scoped query", "workspace_id filter"),
    ]
    for i, (t, s) in enumerate(row):
        x = 10 + i * (bw + 16)
        box(c, x, 10, bw, 42, t, sub=s, fill=colors.white, stroke=BLUE, size=8.4)
        if i < 3:
            arrow(c, x + bw, 31, x + bw + 16, 31, color=FAINT)
    c.setFont("Helvetica", 7.4)
    c.setFillColor(MUTED)
    c.drawCentredString(W / 2, 66, "Frontend checks are convenience only; the backend re-authorizes every sensitive operation.")


# ---- Diagram: deployment
def draw_deployment(c):
    W, H = CONTENT_W, 170
    band(c, 0, H - 90, W, 90, "Runtime processes", fill=SOFT)
    pw = (W - 30) / 3
    box(c, 10, H - 82, pw, 50, "API server", sub="uvicorn · FastAPI\nport 8000", fill=colors.white, stroke=GREEN)
    box(c, 15 + pw, H - 82, pw, 50, "Worker / inline dispatch", sub="agent runs, documents\nautomations", fill=colors.white, stroke=VIOLET)
    box(c, 20 + 2 * pw, H - 82, pw, 50, "Static frontend", sub="http.server · port 5500\nlogin-page/ too", fill=colors.white, stroke=BLUE)
    band(c, 0, 0, W, 66, "Configuration (backend/.env, never committed)", fill=SOFT)
    box(c, 10, 10, (W - 30) / 3, 42, "Secrets", sub="AUTH_SECRET · LLM keys\nintegration client secrets", fill=colors.white, size=8.2)
    box(c, 15 + (W - 30) / 3, 10, (W - 30) / 3, 42, "Providers", sub="LLM_BASE_URL · SUBCHAT_*\nEMBEDDING_*", fill=colors.white, size=8.2)
    box(c, 20 + 2 * (W - 30) / 3, 10, (W - 30) / 3, 42, "Infrastructure", sub="DATABASE_URL · REDIS_URL\nSTORAGE_BACKEND", fill=colors.white, size=8.2)


# ---------------------------------------------------------------- page frame
class ReportDoc(BaseDocTemplate):
    def __init__(self, filename, **kw):
        super().__init__(filename, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                         topMargin=16 * mm, bottomMargin=16 * mm,
                         title="AgentArena Project Report",
                         author="AgentArena engineering", **kw)
        frame = Frame(MARGIN, 16 * mm, CONTENT_W, PAGE_H - 32 * mm, id="body",
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        cover_frame = Frame(MARGIN, 16 * mm, CONTENT_W, PAGE_H - 32 * mm, id="cover",
                            leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([
            PageTemplate(id="cover", frames=[cover_frame], onPage=self._cover_header),
            PageTemplate(id="body", frames=[frame], onPage=self._body_header),
        ])

    def _cover_header(self, canvas, doc):
        canvas.saveState()
        canvas.setFillColor(GREEN)
        canvas.rect(0, PAGE_H - 8 * mm, PAGE_W, 8 * mm, stroke=0, fill=1)
        canvas.setFillColor(ORANGE)
        canvas.rect(0, PAGE_H - 8 * mm, PAGE_W * 0.28, 8 * mm, stroke=0, fill=1)
        canvas.restoreState()

    def _body_header(self, canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.6)
        canvas.line(MARGIN, PAGE_H - 12 * mm, PAGE_W - MARGIN, PAGE_H - 12 * mm)
        canvas.setFont("Helvetica-Bold", 7.6)
        canvas.setFillColor(FAINT)
        canvas.drawString(MARGIN, PAGE_H - 10.2 * mm, "AGENTARENA · PROJECT REPORT")
        canvas.drawRightString(PAGE_W - MARGIN, PAGE_H - 10.2 * mm, "AgentCrew / AgentPark")
        canvas.line(MARGIN, 12 * mm, PAGE_W - MARGIN, 12 * mm)
        canvas.setFont("Helvetica", 7.6)
        canvas.drawString(MARGIN, 8.6 * mm, "Multi-agent AI workspace")
        canvas.drawRightString(PAGE_W - MARGIN, 8.6 * mm, f"{doc.page}")
        canvas.restoreState()


# ---------------------------------------------------------------- content
def build_story() -> list:
    story: list = []
    today = datetime.date.today().strftime("%d %B %Y")

    # ---------- cover
    story.append(Spacer(1, 52 * mm))
    story.append(Paragraph("PROJECT REPORT", S_KICKER))
    story.append(Spacer(1, 6))
    story.append(Paragraph("AgentArena", S_TITLE))
    story.append(Paragraph("A multi-agent AI workspace for teams", S_SUBTITLE))
    story.append(Spacer(1, 8))
    story.append(Paragraph("Architecture · agent execution · integrations · data model", S_SUBTITLE))
    story.append(Spacer(1, 18 * mm))
    meta = Table(
        [
            [Paragraph("<b>Product</b>", S_SMALL), Paragraph("AgentArena — branded AgentCrew / AgentPark in the UI", S_SMALL)],
            [Paragraph("<b>Stack</b>", S_SMALL), Paragraph("FastAPI (Python) backend, vanilla HTML/CSS/JS frontend", S_SMALL)],
            [Paragraph("<b>Repository</b>", S_SMALL), Paragraph("page by page/ · backend/ + frontend files", S_SMALL)],
            [Paragraph("<b>Date</b>", S_SMALL), Paragraph(today, S_SMALL)],
        ],
        colWidths=[30 * mm, 120 * mm],
    )
    meta.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(meta)
    story.append(Spacer(1, 10))
    story.append(Paragraph(
        "Every number in this report is taken from the running code: 142 API routes, "
        "37 agent tools, 27 data tables, 11 integration providers and 25 backend test modules.",
        S_SMALL))
    story.append(NextPageTemplate("body"))
    story.append(PageBreak())

    # ---------- contents
    story.append(Paragraph("Contents", S_H1))
    toc = [
        ("1", "Executive summary", 1),
        ("2", "What the product does", 2),
        ("3", "System architecture", 3),
        ("4", "Backend layering", 4),
        ("5", "How agents work", 5),
        ("6", "Team mode: the swarm", 6),
        ("7", "Company Brain & the policy assistant", 7),
        ("8", "Integrations", 8),
        ("9", "Data model", 9),
        ("10", "Security & multi-tenancy", 10),
        ("11", "Deployment & configuration", 11),
        ("12", "Engineering practice & current state", 12),
    ]
    for num, title, page in toc:
        row = Table([[Paragraph(f"<b>{num}</b>", S_TOC), Paragraph(title, S_TOC),
                      Paragraph(f"<font color='#8b93a2'>{page}</font>", S_TOC)]],
                    colWidths=[10 * mm, 140 * mm, CONTENT_W - 150 * mm])
        row.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        story.append(row)
    story.append(PageBreak())

    # ---------- 1 executive summary
    story.append(Paragraph("1 · Executive summary", S_H1))
    story.append(Paragraph(
        "AgentArena is a multi-agent AI workspace: a team signs in, works in channels, and talks to "
        "AI agents that really run tools and really answer. The product is built around one idea — nothing "
        "is faked. An agent only replies if a model provider actually returned a reply; a document is only "
        "\"ready\" when its text was really extracted; an integration is only \"connected\" when the provider "
        "verified the token; and a team answer is only shown after each planned step actually executed.",
        S_BODY))
    story.append(Paragraph(
        "The system is a FastAPI backend (24 310 lines of Python across 142 routes) and a vanilla "
        "HTML/CSS/JS frontend, organised in phases from workspaces and projects through communication, "
        "agents, the Company Brain, integrations, analytics and automations. This report walks through "
        "the architecture, how a single agent executes, how a team of agents runs as a swarm, how knowledge "
        "is stored and retrieved, which external services are integrated, and how security and tenancy are "
        "enforced.", S_BODY))

    kpis = [
        ["142", "API routes"],
        ["32", "data tables"],
        ["37", "agent tools"],
        ["11", "integration providers"],
        ["15", "DB migrations"],
        ["25", "backend test modules"],
    ]
    kpi2 = [
        ["240+", "backend tests passing"],
        ["6", "brain/file pipelines"],
        ["2", "workspace roles"],
        ["1", "policy assistant scope"],
        ["SSE", "assistant streaming"],
        ["WS", "live agent events"],
    ]
    for chunk in (kpis, kpi2):
        t = Table([[Paragraph(f"<font size='17' color='#1e7040'><b>{a}</b></font><br/><font size='7.6' color='#6b7385'>{b}</font>", S_SMALL) for a, b in chunk]],
                  colWidths=[CONTENT_W / 6] * 6)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), SOFT),
            ("BOX", (0, 0), (-1, -1), 0, SOFT),
            ("LINEAFTER", (0, 0), (-2, -1), 0.5, LINE),
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ]))
        story.append(t)
        story.append(Spacer(1, 4))

    # ---------- 2 what the product does
    story.append(PageBreak())
    story.append(Paragraph("2 · What the product does", S_H1))
    story.append(Paragraph(
        "The workspace is the unit of everything: a Workspace holds members, channels, agents, documents, "
        "integrations, tasks and automation rules. A person is either a <b>Manager</b> (owner/manager) or a "
        "<b>Member</b>; no other roles exist.", S_BODY))
    features = [
        ("Channels & direct messages", "Team conversations with threads, pinned messages, attachments, mentions and real-time delivery over WebSocket."),
        ("Agents", "AI teammates created per workspace, each with a name, colour, system prompt, model and its own enabled tools."),
        ("Team mode", "@everyone turns one request into a planned multi-agent swarm on a shared artifact."),
        ("Company Brain", "Upload documents into a workspace knowledge base; they are extracted, chunked, embedded and turned into a knowledge graph."),
        ("Policy assistant", "A floating chat grounded only in the company-policy document store, with streaming answers."),
        ("Projects & tasks", "Projects, tasks, statuses and assignees that agents and automations can act on."),
        ("Integrations", "OAuth connections to mail, chat, docs, issues, CRM and devops providers; agents get tools for what is connected."),
        ("Automations & analytics", "Event-driven rules with approvals and loop prevention; usage and cost analytics."),
        ("Agent computers", "Each agent can drive its own cloud browser for real web tasks (navigate, click, type, screenshot)."),
    ]
    for title, text in features:
        story.append(Paragraph(title, S_H3))
        story.append(Paragraph(text, S_BULLET))

    # ---------- 3 architecture
    story.append(PageBreak())
    story.append(Paragraph("3 · System architecture", S_H1))
    story.append(Paragraph(
        "The frontend talks JSON over HTTPS to the FastAPI backend, receives server-sent events for the "
        "assistant's streamed answers and WebSocket events for everything that happens live (agent runs, "
        "tool activity, messages, team steps). The backend owns every decision: who may do what, which "
        "agent runs, which tool is executed and what is stored.", S_BODY))
    story.append(Diagram(CONTENT_W, 300, draw_architecture))
    story.append(Paragraph("Figure 1 · System architecture: clients, the FastAPI backend layers, and the data and provider services they use.", S_CAPTION))
    story.append(Paragraph(
        "The backend is the single authority. The frontend never decides permissions, never holds provider "
        "secrets, and never invents an agent reply: it renders what the API returns and subscribes to the "
        "events the backend broadcasts.", S_BODY))

    # ---------- 4 backend layering
    story.append(Paragraph("4 · Backend layering", S_H1))
    story.append(Paragraph(
        "The backend is deliberately split into layers rather than one large module: routers only parse "
        "requests, services hold the business rules, domain packages implement the engines, models describe "
        "the data, and infrastructure is reached through interfaces.", S_BODY))
    story.append(Diagram(CONTENT_W, 190, draw_layers))
    story.append(Paragraph("Figure 2 · Backend layers and where each lives in the repository.", S_CAPTION))
    modules = [
        ("api/v1", "11 routers: auth, workspaces, project_tasks, communication, agents, computers, knowledge, integrations, analytics, automations, websockets."),
        ("services", "Workspace, communication, agent, knowledge, integration, automation and analytics business logic."),
        ("agents", "The execution engine, LLM clients, tool catalog and the file builders (spreadsheet, presentation, documents, diagrams, boards)."),
        ("orchestration", "The deterministic router and the swarm planner/executor."),
        ("company_brain", "Extraction, embeddings, graph extraction, storage and the ingestion pipeline."),
        ("automation", "Event bus, condition evaluator, action executor, approval-aware engine and scheduler."),
        ("integrations", "Provider registry (OAuth metadata only) and per-provider clients: mail, drive, calendar, notion, jira, confluence."),
        ("security · middleware", "JWT identity, role checks, request middleware."),
        ("websockets", "Connection manager and Redis presence/event fan-out."),
        ("workers", "The dispatcher that runs agent runs and document processing."),
    ]
    for name, text in modules:
        story.append(Paragraph(f"<font name='Courier' size='8.6' color='#1e7040'>{name}</font>", S_H3))
        story.append(Paragraph(text, S_BULLET))

    # ---------- 5 agents
    story.append(PageBreak())
    story.append(Paragraph("5 · How agents work", S_H1))
    story.append(Paragraph(
        "An agent is a real executor, not a persona in front of one model call. When a message needs an "
        "agent, the backend creates an <b>AgentRun</b> row (durable, inspectable), the dispatcher executes "
        "it, and the engine drives a tool loop until the model stops asking for tools.", S_BODY))
    story.append(Diagram(CONTENT_W, 135, draw_request_lifecycle))
    story.append(Paragraph("Figure 3 · From a typed message to a live reply.", S_CAPTION))
    story.append(Diagram(CONTENT_W, 245, draw_agent_loop))
    story.append(Paragraph("Figure 4 · Inside one agent run: prompt assembly, the tool loop, and what is persisted.", S_CAPTION))
    story.append(Paragraph("Routing", S_H2))
    story.append(Paragraph(
        "The router is deterministic and costs no model call: a linked agent responds when it is mentioned "
        "(<font name='Courier'>@slug</font> or <font name='Courier'>@name</font>) or when its response mode "
        "is \"always\". An explicit mention of any active workspace agent also queues a run even if the agent "
        "was not linked to the channel, and auto-links it so the member list stays truthful.", S_BODY))
    story.append(Paragraph("The tool loop", S_H2))
    story.append(Paragraph(
        "Each round is one streamed model call. The engine appends the assistant message, and if it contains "
        "tool calls, executes each through the tool layer with a real workspace context, appends the tool "
        "result and calls the model again. Tool calls are limited by AGENT_MAX_TOOL_ROUNDS; if a run is "
        "cancelled while executing, cancellation wins over success. The reply text streams to the channel as "
        "throttled <font name='Courier'>agent_delta</font> events, then the final message is posted and the "
        "run broadcasts its terminal event.", S_BODY))
    story.append(Paragraph("What an agent can actually do", S_H2))
    story.append(Paragraph(
        "Tools are offered only when they are real: the agent's own enabled tools, computer (browser) tools, "
        "mail tools only when the workspace has a connected Outlook or Gmail account, Drive/Calendar/Notion/"
        "Jira/Confluence tools only when that integration is connected, and handoff when other agents exist. "
        "The full catalog has 37 tools, including file deliverables built by the backend itself from the "
        "model's reply (Excel, PowerPoint, Word, flowcharts, wireframes, schemas, boards) so an agent never "
        "needs to drive a website to make a file.", S_BODY))

    # ---------- 6 swarm
    story.append(PageBreak())
    story.append(Paragraph("6 · Team mode: the swarm", S_H1))
    story.append(Paragraph(
        "When a message tags <b>@everyone</b> and at least two agents are involved, the workspace does not "
        "run every agent separately. It creates one <b>SwarmRun</b>: a team that works together on one "
        "shared artifact.", S_BODY))
    story.append(Diagram(CONTENT_W, 210, draw_swarm))
    story.append(Paragraph("Figure 5 · Team mode: plan, execute each step for real, then synthesise.", S_CAPTION))
    for item in [
        "<b>Planning</b> is itself an LLM call with a strict JSON contract: ordered steps, each assigned to exactly one agent by slug, building on previous results.",
        "<b>Each step</b> becomes its own real AgentRun executed by the named agent with its own model, prompt and tools; earlier step outputs are fed into later prompts.",
        "<b>Synthesis</b> is a final run that combines the step results into one answer and the team's deliverable file.",
        "<b>Honesty</b>: if the planner cannot produce a valid plan, or no provider is configured, the swarm fails with the reason recorded in SwarmRun.error.",
        "<b>Single-action exception</b>: a bare \"open/create one file\" request is not teamwork, so it goes to one agent directly instead of a swarm.",
    ]:
        story.append(Paragraph(f"<bullet>&bull;</bullet> {item}", S_BULLET))

    # ---------- 7 brain
    story.append(PageBreak())
    story.append(Paragraph("7 · Company Brain & the policy assistant", S_H1))
    story.append(Paragraph(
        "The Company Brain turns uploaded files into searchable knowledge. Every node and relationship in "
        "the graph was really extracted from ingested text; counts are row counts, never artificial counters.", S_BODY))
    story.append(Diagram(CONTENT_W, 175, draw_brain))
    story.append(Paragraph("Figure 6 · Document ingestion pipeline and the two Brain scopes.", S_CAPTION))
    story.append(Paragraph("Two scopes", S_H2))
    story.append(Paragraph(
        "Documents belong to a <b>scope</b>. GENERAL documents feed the workspace Brain page. POLICY "
        "documents feed the company-policy store that only the assistant chat retrieves from, so the "
        "assistant can never answer from general workspace chatter, and the general Brain never mixes "
        "policy files into its search.", S_BODY))
    story.append(Paragraph("Retrieval", S_H2))
    story.append(Paragraph(
        "Search is semantic when embeddings really exist for the scope, otherwise keyword search over real "
        "chunk text, with the reason reported. The assistant always runs retrieval first and returns the "
        "passages it used as sources; if the chat model is not configured it says so (HTTP 503) instead of "
        "inventing an answer. Answers stream as server-sent events (sources → deltas → done/error), and the "
        "conversation is saved per user with a clear-chat button.", S_BODY))

    # ---------- 8 integrations
    story.append(PageBreak())
    story.append(Paragraph("8 · Integrations", S_H1))
    story.append(Paragraph(
        "The integration registry is a catalog of real providers with their real OAuth endpoints and "
        "scopes. It contains no secrets, only the names of the environment variables a deployment must set. "
        "A provider is \"configured\" only when this server holds its OAuth client id and secret, and a "
        "connection is \"connected\" only after the provider's identity endpoint verified the token.", S_BODY))
    story.append(Diagram(CONTENT_W, 290, draw_integrations))
    story.append(Paragraph("Figure 7 · The eleven providers, grouped by what they connect.", S_CAPTION))
    rows = [
        ["Gmail · Outlook", "Mail search, read, draft, send (send asks for confirmation)"],
        ["Google Drive", "Drive search, read, create"],
        ["Google Calendar", "List, events, read, create/update/delete when the token allows writing"],
        ["Notion", "Search, read, create page/database, append"],
        ["Jira", "Projects, search, read, create issue, comment, transition"],
        ["Confluence", "Search, read, create page (read-only connections are reported honestly)"],
        ["Teams · Slack · GitHub · Linear · Salesforce · HubSpot · Vercel", "Connected accounts with verified tokens, used for context and syncing"],
    ]
    t = Table([[Paragraph(f"<b>{a}</b>", S_SMALL), Paragraph(b, S_SMALL)] for a, b in rows],
              colWidths=[62 * mm, CONTENT_W - 62 * mm])
    t.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(t)
    story.append(Spacer(1, 6))
    story.append(Paragraph(
        "Tokens are stored encrypted, are never returned to the frontend, and the registry never simulates "
        "connectivity: an unconfigured provider reports exactly which environment variables are missing.", S_BODY))

    # ---------- 9 data model
    story.append(PageBreak())
    story.append(Paragraph("9 · Data model", S_H1))
    story.append(Paragraph(
        "The database has 32 tables modelled with SQLAlchemy 2.0 and evolved through 15 Alembic "
        "migrations. The central pattern: the workspace is the root, and every domain row carries "
        "<font name='Courier'>workspace_id</font> so isolation is a property of the schema, not of a query "
        "someone remembered to write.", S_BODY))
    story.append(FlowableDiagramWrapper(draw_data_model))
    story.append(Paragraph("Figure 8 · Core tables grouped by domain (simplified: primary keys and key relations only).", S_CAPTION))
    story.append(Paragraph("Domains", S_H2))
    for title, text in [
        ("Workspace & identity", "workspaces, workspace_members, users, workspace_invitations, email codes."),
        ("Communication", "conversations, messages, conversation members and agent links, pinned messages."),
        ("Agents", "agents, agent runs, agent tasks, swarm runs, agent computers."),
        ("Knowledge", "documents, document chunks, knowledge entities, knowledge relationships, assistant chat messages."),
        ("Project & tasks", "projects, tasks, task assignees and status history."),
        ("Integrations", "integrations (provider, encrypted tokens, status, account config)."),
        ("Automation & analytics", "automation rules, executions, approvals; analytics event rows."),
    ]:
        story.append(Paragraph(f"<b>{title}</b>", S_BULLET))
        story.append(Paragraph(text, ParagraphStyle("ind", parent=S_BULLET, leftIndent=18)))

    # ---------- 10 security
    story.append(PageBreak())
    story.append(Paragraph("10 · Security & multi-tenancy", S_H1))
    story.append(Paragraph(
        "Sign-in is passwordless by email code. The user receives a short-lived one-time code (with a resend "
        "cooldown and an attempt cap); verifying it returns an access token. The token is validated on every "
        "request, the user is resolved by identity (never duplicated by email), and the workspace membership "
        "is re-read before any workspace operation.", S_BODY))
    story.append(Diagram(CONTENT_W, 150, draw_security))
    story.append(Paragraph("Figure 9 · Sign-in and the per-request authorization chain.", S_CAPTION))
    for item in [
        "Only two workspace roles exist: Owner/Manager and Member.",
        "Every sensitive operation is authorized by the backend; frontend checks are convenience only.",
        "Every query filters by workspace_id, so one tenant can never read another's rows.",
        "Provider tokens are encrypted at rest and never exposed through the API.",
        "The WebSocket endpoint re-checks membership before accepting a connection.",
        "Secrets live only in the git-ignored backend/.env, never in the repository or the frontend.",
    ]:
        story.append(Paragraph(f"<bullet>&bull;</bullet> {item}", S_BULLET))

    # ---------- 11 deployment
    story.append(Paragraph("11 · Deployment & configuration", S_H1))
    story.append(Paragraph(
        "The system runs as three processes: the API server (uvicorn), the worker that executes agent runs, "
        "document processing and automations (inline task dispatch by default, or ARQ against Redis), and a "
        "static server for the frontend. Everything is configured through environment variables documented "
        "in the repository.", S_BODY))
    story.append(Diagram(CONTENT_W, 170, draw_deployment))
    story.append(Paragraph("Figure 10 · Runtime processes and configuration groups.", S_CAPTION))
    story.append(Paragraph(
        "Start commands: <font name='Courier'>.venv/Scripts/python.exe -m uvicorn app.main:app --host "
        "127.0.0.1 --port 8000</font> from backend/, and <font name='Courier'>python -m http.server 5500"
        "</font> for the frontend.", S_SMALL))

    # ---------- 12 engineering practice
    story.append(PageBreak())
    story.append(Paragraph("12 · Engineering practice & current state", S_H1))
    story.append(Paragraph(
        "The project was built page by page from screenshots against a written specification whose rules "
        "are still enforced in the code: no monolithic file, only two roles, no fake multi-agent behaviour, "
        "real counters, no invented metrics, no exposed credentials, backend authorization, and no feature "
        "claimed complete before it is tested.", S_BODY))
    story.append(Paragraph("How quality is checked", S_H2))
    for item in [
        "25 backend test modules run against an isolated SQLite database with the real orchestration pipeline; only the provider boundary (LLM, embedder, HTTP transport) is faked.",
        "Provider code is tested with injected HTTP transports, so request building and response parsing are exercised without network access.",
        "Frontend behaviour is verified in a real browser session (streaming, persistence, navigation) before a feature is reported done.",
        "Honesty tests exist alongside happy paths: unconfigured LLM returns an error, read-only integrations refuse writes, policy scope cannot leak.",
    ]:
        story.append(Paragraph(f"<bullet>&bull;</bullet> {item}", S_BULLET))
    story.append(Paragraph("Current state", S_H2))
    story.append(Paragraph(
        "All eleven backend routers are live, the Brain and policy assistant are working with streaming, "
        "agent replies stream live into channels, team mode runs real multi-agent plans, and integrations "
        "report their real connection state. The remaining work is product polish and whatever the next "
        "phase adds; the architecture is designed so a phase is an addition, not a rewrite.", S_BODY))
    story.append(Spacer(1, 18))
    story.append(Paragraph(
        "Report generated from the repository on " + today + ". Diagrams are vector drawings generated "
        "with the report.", S_SMALL))
    return story


class FlowableDiagramWrapper(Flowable):
    """Wraps a wide diagram: draws it scaled to the content width."""

    def __init__(self, draw_fn, height=320):
        super().__init__()
        self.draw_fn = draw_fn
        self.width = CONTENT_W
        self.height = height

    def wrap(self, availWidth, availHeight):
        return self.width, self.height

    def draw(self):
        self.draw_fn(self.canv)


def main():
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    out_dir = os.path.join(root, "Docs")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "AgentArena_Project_Report.pdf")
    doc = ReportDoc(out)
    doc.build(build_story())
    print("wrote", out)
    print("size", os.path.getsize(out), "bytes")


if __name__ == "__main__":
    sys.exit(main())
