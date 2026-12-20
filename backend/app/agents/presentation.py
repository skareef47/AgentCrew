"""Convert LLM slide-spec JSON into a real, themed .pptx (agent replies).

When a user asks an agent for a presentation/PPT, the engine instructs the
model to answer with ONE fenced JSON block describing the deck (title,
theme, slides). This module parses that spec, validates/truncates it, and
builds a real .pptx with python-pptx: designed 16:9 slides, theme colours,
big readable points (never bullet walls), speaker notes, and a closing
summary. The file is stored via the Phase 6 storage backend and attached
to the reply message; the raw JSON is removed from the chat body.

Nothing is faked: slide text is exactly what the LLM produced. If no valid
deck spec is found, nothing happens (plain text reply).

Slide types: title, section, points, compare, stats, steps, table, quote.
Shapes are named (``point0_headline`` etc.) so ``preview_pptx`` can read a
generated deck back into structured JSON for the in-app preview panel.
"""
from __future__ import annotations

import io
import json
import re
import uuid

from app.company_brain.storage import get_storage

PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

_PPT_WORDS = (
    "pptx", " ppt", "powerpoint", "presentation", "slides", "slide deck",
    "pitch deck", " deck", "deck of",
)

# ---------------------------------------------------------------------------
# Themes. Each is a full palette so title slides (dark bg) and content slides
# (light surface) both look designed. The LLM picks one fitting the topic;
# the user can force one by naming it in the prompt ("dark theme", ...).
# ---------------------------------------------------------------------------
THEMES: dict[str, dict] = {
    "ocean": {
        "name": "Ocean", "bg": "0B2C4D", "surface": "FFFFFF", "ink": "12233B",
        "on_bg": "FFFFFF", "muted": "5B6B82", "accent": "1B9AAA", "accent2": "F4D35E",
        "card": "F0F4F8",
    },
    "sunset": {
        "name": "Sunset", "bg": "33272A", "surface": "FFFFFF", "ink": "2B211F",
        "on_bg": "FFE8D6", "muted": "7A6A66", "accent": "FF8C42", "accent2": "FF3E6C",
        "card": "FBF3EC",
    },
    "forest": {
        "name": "Forest", "bg": "14342B", "surface": "FFFFFF", "ink": "16302A",
        "on_bg": "EAF7EE", "muted": "5F7A6E", "accent": "2E9E6B", "accent2": "F4D35E",
        "card": "EEF5F0",
    },
    "violet": {
        "name": "Violet", "bg": "2A1A5E", "surface": "FFFFFF", "ink": "241A4D",
        "on_bg": "F1EBFF", "muted": "6E6390", "accent": "9B5DE5", "accent2": "F15BB5",
        "card": "F4F0FB",
    },
    "crimson": {
        "name": "Crimson", "bg": "380B0B", "surface": "FFFFFF", "ink": "331111",
        "on_bg": "FFE9E4", "muted": "8A625A", "accent": "E63946", "accent2": "F4A261",
        "card": "FBF1ED",
    },
    "midnight": {
        "name": "Midnight", "bg": "0B0B10", "surface": "FFFFFF", "ink": "14141C",
        "on_bg": "F5F0E1", "muted": "6C6C7A", "accent": "C9A227", "accent2": "8D99AE",
        "card": "F2F1EC",
    },
    "mono": {
        "name": "Mono", "bg": "F5F5F0", "surface": "FFFFFF", "ink": "111111",
        "on_bg": "111111", "muted": "777777", "accent": "111111", "accent2": "B03A2E",
        "card": "F0F0EA",
    },
}

DEFAULT_THEME = "ocean"

# Prompt keywords that force a theme (checked before the LLM's own choice).
_THEME_PROMPT_WORDS = {
    "midnight": ("midnight", "black theme", "dark theme", "gold"),
    "ocean": ("ocean", "navy", "sea blue", "deep blue"),
    "sunset": ("sunset", "warm theme", "orange theme"),
    "forest": ("forest", "green theme", "eco theme", "nature theme"),
    "violet": ("violet", "purple theme", "purple coloured", "purple colored"),
    "crimson": ("crimson", "red theme"),
    "mono": ("mono", "minimal theme", "minimalist", "black and white", "greyscale", "grayscale", "grey theme", "gray theme"),
}

SLIDE_TYPES = ("title", "section", "points", "compare", "stats", "steps", "table", "quote", "timeline")

_font = "Calibri"


def user_wants_presentation(text: str) -> bool:
    """Heuristic: did the triggering user message ask for a presentation?

    Typo-tolerant for long words ('presntation', 'powerpont' still count).
    """
    low = (text or "").lower()
    if any(w in low for w in _PPT_WORDS):
        return True
    from app.agents.outputs import _fuzzy_any

    return _fuzzy_any(text, ("presentation", "powerpoint"), max_dist=2)


def theme_from_prompt(prompt: str) -> str | None:
    low = (prompt or "").lower()
    for key, words in _THEME_PROMPT_WORDS.items():
        if any(w in low for w in words):
            return key
    return None


# ---------------------------------------------------------------------------
# Parsing the LLM's deck spec
# ---------------------------------------------------------------------------

def _clip(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _norm_points(raw) -> list[dict]:
    out = []
    # 8 fits on a slide as two compact columns; the builder lays out 5+ that
    # way, and a content slide should be able to carry a full argument.
    for item in (raw or [])[:8]:
        if isinstance(item, str):
            out.append({"headline": _clip(item, 120), "detail": "", "metric": ""})
        elif isinstance(item, dict):
            out.append({
                "headline": _clip(item.get("headline") or item.get("title") or item.get("text"), 120),
                "detail": _clip(item.get("detail") or item.get("description") or item.get("body"), 220),
                "metric": _clip(item.get("metric") or item.get("value") or item.get("stat"), 40),
            })
    return [p for p in out if p["headline"] or p["detail"]]


def _norm_compare_side(raw) -> dict:
    if isinstance(raw, str):
        return {"title": _clip(raw, 80), "items": []}
    raw = raw if isinstance(raw, dict) else {}
    items = raw.get("items") or raw.get("points") or raw.get("bullets") or []
    items = [_clip(i, 160) for i in items if _clip(i, 160)][:5]
    if not items and (raw.get("detail") or raw.get("headline") or raw.get("text")):
        items = [_clip(raw.get("detail") or raw.get("headline") or raw.get("text"), 220)]
    return {"title": _clip(raw.get("title") or raw.get("headline") or raw.get("name"), 80), "items": items}


def _norm_stats(raw) -> list[dict]:
    out = []
    for item in (raw or [])[:4]:
        if isinstance(item, dict):
            out.append({
                "value": _clip(item.get("value") or item.get("metric") or item.get("number"), 24),
                "label": _clip(item.get("label") or item.get("title") or item.get("text"), 120),
            })
    return [s for s in out if s["value"]]


def _norm_steps(raw) -> list[dict]:
    out = []
    for item in (raw or [])[:5]:
        if isinstance(item, str):
            out.append({"title": _clip(item, 80), "detail": ""})
        elif isinstance(item, dict):
            out.append({
                "title": _clip(item.get("title") or item.get("headline") or item.get("name"), 80),
                "detail": _clip(item.get("detail") or item.get("description") or item.get("body"), 180),
            })
    return [s for s in out if s["title"]]


def normalize_deck(raw: dict, prompt: str = "") -> dict:
    """Validate + truncate an LLM deck spec into the builder's shape."""
    slides_in = raw.get("slides") if isinstance(raw, dict) else None
    if not isinstance(slides_in, list) or not slides_in:
        raise ValueError("deck has no slides")

    title = _clip(raw.get("title") or raw.get("name"), 120) or "Presentation"
    subtitle = _clip(raw.get("subtitle") or raw.get("tagline"), 200)
    theme_key = str(raw.get("theme") or "").strip().lower()
    if theme_key not in THEMES:
        theme_key = DEFAULT_THEME
    forced = theme_from_prompt(prompt)
    if forced:
        theme_key = forced

    slides: list[dict] = []
    for s in slides_in[:12]:
        if not isinstance(s, dict):
            continue
        stype = str(s.get("type") or s.get("layout") or "").strip().lower()
        if stype not in SLIDE_TYPES:
            if s.get("stats"):
                stype = "stats"
            elif s.get("steps"):
                stype = "steps"
            elif s.get("headers") and s.get("rows"):
                stype = "table"
            elif s.get("left") or s.get("right"):
                stype = "compare"
            elif s.get("text") and not s.get("points"):
                stype = "quote"
            else:
                stype = "points"
        slide = {
            "type": stype,
            "title": _clip(s.get("title") or s.get("headline") or s.get("heading"), 140),
            "subtitle": _clip(s.get("subtitle") or s.get("description"), 220),
            "kicker": _clip(s.get("kicker") or s.get("eyebrow"), 60),
            "points": _norm_points(s.get("points") or s.get("cards") or s.get("items")),
            "stats": _norm_stats(s.get("stats") or s.get("metrics") or s.get("numbers")),
            "steps": _norm_steps(s.get("steps") or s.get("phases")),
            "left": _norm_compare_side(s.get("left")),
            "right": _norm_compare_side(s.get("right")),
            "headers": [_clip(h, 60) for h in (s.get("headers") or [])][:6],
            "rows": [[_clip(c, 80) for c in (r or [])][:6] for r in (s.get("rows") or [])][:10],
            "text": _clip(s.get("text") or s.get("quote") or s.get("body"), 400),
            "attribution": _clip(s.get("attribution") or s.get("source"), 120),
        }
        if slide["title"] or slide["points"] or slide["text"] or slide["stats"] or slide["steps"]:
            slides.append(slide)

    if not slides:
        raise ValueError("deck has no usable slides")
    # Guarantee an opening title slide.
    if slides[0]["type"] != "title":
        slides.insert(0, {
            "type": "title", "title": title, "subtitle": subtitle, "kicker": "",
            "points": [], "stats": [], "steps": [],
            "left": {"title": "", "items": []}, "right": {"title": "", "items": []},
            "headers": [], "rows": [], "text": "", "attribution": "",
        })
    else:
        slides[0]["title"] = slides[0]["title"] or title
        slides[0]["subtitle"] = slides[0]["subtitle"] or subtitle
    return {"title": title, "subtitle": subtitle, "theme": theme_key, "slides": slides}


def parse_deck_spec(text: str, prompt: str = "") -> tuple[dict, tuple[int, int] | None] | None:
    """Find a deck JSON spec in the LLM reply (fenced block preferred).

    Returns (normalized_deck, consumed_span) or None.
    """
    if not text or not text.strip():
        return None
    candidates: list[tuple[str, tuple[int, int] | None]] = []
    for m in re.finditer(r"```([a-zA-Z0-9_-]*)\n(.*?)```", text, re.DOTALL):
        candidates.append((m.group(2), (m.start(), m.end())))
    stripped = text.strip()
    candidates.append((stripped, (0, len(text))))
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append((text[start:end + 1], (start, end + 1)))

    for payload, span in candidates:
        payload = payload.strip()
        if not payload.startswith("{"):
            continue
        try:
            raw = json.loads(payload)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(raw, dict) or not isinstance(raw.get("slides"), list):
            continue
        try:
            deck = normalize_deck(raw, prompt)
        except ValueError:
            continue
        return deck, span
    return None


# ---------------------------------------------------------------------------
# Filename
# ---------------------------------------------------------------------------

def _sanitize_stem(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9 _-]", " ", name or "").strip()
    base = re.sub(r"\s+", "_", base)[:48].strip("_")
    return base


def extract_pptx_filename(prompt: str, text: str, deck_title: str = "") -> str:
    for source in (prompt or "", text or ""):
        m = re.search(r"([A-Za-z0-9_][\w\-]{1,60}\.(?:pptx|ppt))\b", source, re.IGNORECASE)
        if m:
            stem = m.group(1).rsplit(".", 1)[0]
            if len(stem) > 24 and "_" not in stem and "-" not in stem:
                stem = stem[-24:]
            clean = _sanitize_stem(stem.replace("-", "_"))
            if clean:
                return clean + ".pptx"
    clean = _sanitize_stem(deck_title)
    return (clean + ".pptx") if clean else "presentation.pptx"


# ---------------------------------------------------------------------------
# Building the .pptx
# ---------------------------------------------------------------------------

def _rgb(hex6: str):
    from pptx.dml.color import RGBColor

    return RGBColor.from_string(hex6)


def build_pptx(deck: dict) -> bytes:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    theme = THEMES[deck["theme"]]
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    W, H = 13.333, 7.5

    def rect(slide, x, y, w, h, fill, name="rect", shape=MSO_SHAPE.RECTANGLE):
        sp = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
        sp.name = name
        sp.fill.solid()
        sp.fill.fore_color.rgb = _rgb(fill)
        sp.line.fill.background()
        sp.shadow.inherit = False
        return sp

    def text(slide, x, y, w, h, runs, name="text", size=14, color=None, bold=False,
             align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, italic=False, spacing=1.0):
        """runs: str, or list of paragraphs; each paragraph str or
        list of (txt, overrides-dict) run tuples."""
        tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tb.name = name
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
        if isinstance(runs, str):
            runs = [runs]
        for i, para in enumerate(runs):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.alignment = align
            p.line_spacing = spacing
            if isinstance(para, str):
                para = [(para, {})]
            for txt, ov in para:
                r = p.add_run()
                r.text = txt
                r.font.name = _font
                r.font.size = Pt(ov.get("size", size))
                r.font.bold = ov.get("bold", bold)
                r.font.italic = ov.get("italic", italic)
                r.font.color.rgb = _rgb(ov.get("color", color or theme["ink"]))
        return tb

    def footer(slide, idx, total, dark=False):
        col = theme["muted"] if dark else theme["muted"]
        text(slide, 0.6, 7.05, 8.0, 0.3, deck["title"][:70], name="footer", size=10.5, color=col)
        text(slide, W - 1.6, 7.05, 1.0, 0.3, f"{idx} / {total}", name="footer_num",
             size=10.5, color=col, align=PP_ALIGN.RIGHT)
        # Thin progress rule: how far through the deck this slide is.
        if total > 1:
            track_w = W - 1.2
            rect(slide, 0.6, 7.38, track_w, 0.045, theme["card"] if not dark else theme["bg"],
                 name="progress_track")
            rect(slide, 0.6, 7.38, track_w * idx / total, 0.045, theme["accent"],
                 name="progress_fill")

    def corner_deco(slide):
        """A faint oversized circle bleeding off the corner: gives content
        slides depth without competing with the text."""
        rect(slide, W - 2.6, H - 2.6, 4.2, 4.2, theme["card"], name="deco_soft",
             shape=MSO_SHAPE.OVAL)

    def content_head(slide, slide_data, idx):
        text(slide, 0.6, 0.42, 9.0, 0.3, slide_data["kicker"] or THEMES[deck["theme"]]["name"].upper() + "  ·  " + f"{idx:02d}",
             name="kicker", size=12, color=theme["accent"], bold=True)
        text(slide, 0.6, 0.72, 12.1, 0.85, slide_data["title"], name="heading", size=32,
             color=theme["ink"], bold=True)
        rect(slide, 0.62, 1.52, 1.15, 0.07, theme["accent"], name="rule")

    total = len(deck["slides"])
    for idx, sd in enumerate(deck["slides"], start=1):
        slide = prs.slides.add_slide(blank)
        stype = sd["type"]

        if stype == "title":
            rect(slide, 0, 0, W, H, theme["bg"], name="bg")
            rect(slide, W - 1.7, -1.7, 3.4, 3.4, theme["accent"], name="deco1", shape=MSO_SHAPE.OVAL)
            rect(slide, W - 2.9, 0.55, 1.1, 1.1, theme["accent2"], name="deco2", shape=MSO_SHAPE.OVAL)
            rect(slide, 0, H - 0.9, W, 0.9, theme["accent"], name="bottom_band")
            text(slide, 0.9, 1.55, 11.0, 0.4, sd["kicker"] or "PRESENTATION", name="kicker",
                 size=14, color=theme["accent2"], bold=True)
            text(slide, 0.9, 2.05, 11.4, 2.2, sd["title"], name="title", size=48,
                 color=theme["on_bg"], bold=True, spacing=1.05)
            rect(slide, 0.93, 4.05, 1.5, 0.09, theme["accent2"], name="rule")
            if sd["subtitle"]:
                text(slide, 0.9, 4.35, 10.5, 1.0, sd["subtitle"], name="subtitle", size=21,
                     color=theme["on_bg"], spacing=1.15)
            text(slide, 0.9, H - 0.62, 10.0, 0.35,
                 [[("Prepared with ", {}), ("AgentCrew", {"bold": True}), (f"  ·  {theme['name']} theme", {})]],
                 name="footer_credit", size=12, color=theme["on_bg"])

        elif stype == "section":
            rect(slide, 0, 0, W, H, theme["bg"], name="bg")
            text(slide, W - 5.2, 1.1, 4.6, 3.6, f"{idx:02d}", name="section_num", size=120,
                 color=theme["accent2"], bold=True, align=PP_ALIGN.RIGHT)
            text(slide, 0.9, 2.7, 9.5, 0.4, sd["kicker"] or "SECTION", name="kicker", size=14,
                 color=theme["accent2"], bold=True)
            text(slide, 0.9, 3.15, 10.5, 1.6, sd["title"], name="title", size=44,
                 color=theme["on_bg"], bold=True, spacing=1.05)
            if sd["subtitle"]:
                text(slide, 0.9, 4.75, 9.5, 0.9, sd["subtitle"], name="subtitle", size=19,
                     color=theme["on_bg"], spacing=1.15)
            footer(slide, idx, total, dark=True)

        elif stype == "quote":
            rect(slide, 0, 0, W, H, theme["bg"], name="bg")
            text(slide, 0.9, 1.5, 2.0, 1.4, "“", name="quote_mark", size=90,
                 color=theme["accent"], bold=True)
            text(slide, 1.7, 2.6, 10.0, 2.6, sd["text"] or sd["title"], name="quote_text",
                 size=32, color=theme["on_bg"], italic=True, spacing=1.2)
            if sd["attribution"]:
                text(slide, 1.7, 5.35, 9.0, 0.45, "— " + sd["attribution"], name="quote_attr",
                     size=15, color=theme["accent2"], bold=True)
            footer(slide, idx, total, dark=True)

        elif stype == "stats":
            rect(slide, 0, 0, W, H, theme["surface"], name="bg")
            content_head(slide, sd, idx)
            stats = sd["stats"] or [{"value": "", "label": p["headline"]} for p in sd["points"]]
            if stats:
                tw = 12.13
                gap = 0.35
                cw = (tw - gap * (len(stats) - 1)) / len(stats)
                for i, st in enumerate(stats):
                    x = 0.6 + i * (cw + gap)
                    rect(slide, x, 2.35, cw, 3.6, theme["card"], name=f"statcard{i}",
                         shape=MSO_SHAPE.ROUNDED_RECTANGLE)
                    rect(slide, x, 2.35, cw, 0.13, theme["accent"], name=f"statbar{i}")
                    text(slide, x + 0.3, 3.0, cw - 0.6, 1.3, st["value"], name=f"stat{i}_value",
                         size=40, color=theme["accent"], bold=True, align=PP_ALIGN.CENTER,
                         anchor=MSO_ANCHOR.MIDDLE)
                    text(slide, x + 0.35, 4.45, cw - 0.7, 1.2, st["label"], name=f"stat{i}_label",
                         size=15.5, color=theme["ink"], align=PP_ALIGN.CENTER, spacing=1.1)
            footer(slide, idx, total)

        elif stype == "steps":
            rect(slide, 0, 0, W, H, theme["surface"], name="bg")
            content_head(slide, sd, idx)
            steps = sd["steps"]
            if steps:
                tw = 12.13
                gap = 0.3
                cw = (tw - gap * (len(steps) - 1)) / len(steps)
                cy = 2.5
                rect(slide, 0.75, cy + 0.42, tw - 0.3, 0.05, theme["card"], name="stepline")
                for i, st in enumerate(steps):
                    x = 0.6 + i * (cw + gap)
                    circ = rect(slide, x + cw / 2 - 0.45, cy, 0.9, 0.9, theme["accent"],
                                name=f"step{i}_circle", shape=MSO_SHAPE.OVAL)
                    ctf = circ.text_frame
                    ctf.margin_left = ctf.margin_right = ctf.margin_top = ctf.margin_bottom = 0
                    cp = ctf.paragraphs[0]
                    cp.alignment = PP_ALIGN.CENTER
                    cr = cp.add_run()
                    cr.text = str(i + 1)
                    cr.font.name = _font
                    cr.font.size = Pt(26)
                    cr.font.bold = True
                    cr.font.color.rgb = _rgb("FFFFFF")
                    text(slide, x + 0.08, cy + 1.15, cw - 0.16, 0.75, st["title"],
                         name=f"step{i}_title", size=17, color=theme["ink"], bold=True,
                         align=PP_ALIGN.CENTER, spacing=1.05)
                    if st["detail"]:
                        text(slide, x + 0.12, cy + 1.92, cw - 0.24, 1.7, st["detail"],
                             name=f"step{i}_detail", size=12.5, color=theme["muted"],
                             align=PP_ALIGN.CENTER, spacing=1.12)
            footer(slide, idx, total)

        elif stype == "compare":
            rect(slide, 0, 0, W, H, theme["surface"], name="bg")
            content_head(slide, sd, idx)
            sides = [sd["left"], sd["right"]]
            accents = [theme["accent"], theme["accent2"]]
            cw, ch, cy = 5.85, 4.35, 2.05
            for i, side in enumerate(sides):
                x = 0.6 if i == 0 else W - 0.6 - cw
                rect(slide, x, cy, cw, ch, theme["card"], name=f"cmp{i}_card",
                     shape=MSO_SHAPE.ROUNDED_RECTANGLE)
                rect(slide, x, cy, cw, 0.13, accents[i], name=f"cmp{i}_bar")
                text(slide, x + 0.4, cy + 0.38, cw - 0.8, 0.65, side["title"] or ("Option " + str(i + 1)),
                     name=f"cmp{i}_title", size=21, color=theme["ink"], bold=True)
                body = [[("✓  ", {"color": theme["accent"], "bold": True}), (it, {})] for it in side["items"]]
                text(slide, x + 0.4, cy + 1.15, cw - 0.8, ch - 1.4, body or [""], name=f"cmp{i}_body",
                     size=15, color=theme["ink"], spacing=1.25)
            vs = rect(slide, W / 2 - 0.42, cy + ch / 2 - 0.42, 0.84, 0.84, theme["ink"],
                      name="cmp_vs", shape=MSO_SHAPE.OVAL)
            vtf = vs.text_frame
            vtf.margin_left = vtf.margin_right = vtf.margin_top = vtf.margin_bottom = 0
            vp = vtf.paragraphs[0]
            vp.alignment = PP_ALIGN.CENTER
            vr = vp.add_run()
            vr.text = "VS"
            vr.font.name = _font
            vr.font.size = Pt(17)
            vr.font.bold = True
            vr.font.color.rgb = _rgb("FFFFFF")
            footer(slide, idx, total)

        elif stype == "table":
            rect(slide, 0, 0, W, H, theme["surface"], name="bg")
            content_head(slide, sd, idx)
            headers, rows = sd["headers"], sd["rows"]
            if headers and rows:
                ncols = max(len(headers), max(len(r) for r in rows))
                headers = (headers + [""] * ncols)[:ncols]
                rows = [((r + [""] * ncols)[:ncols]) for r in rows]
                tbl_shape = slide.shapes.add_table(
                    len(rows) + 1, ncols, Inches(0.6), Inches(2.0), Inches(12.13), Inches(4.5))
                tbl_shape.name = "table"
                tbl = tbl_shape.table
                for c in range(ncols):
                    tbl.columns[c].width = Inches(12.13 / ncols)
                for c, h in enumerate(headers):
                    cell = tbl.cell(0, c)
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = _rgb(theme["accent"])
                    cell.margin_left = Inches(0.14)
                    cell.margin_right = Inches(0.14)
                    cell.margin_top = Inches(0.09)
                    cell.margin_bottom = Inches(0.09)
                    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                    p = cell.text_frame.paragraphs[0]
                    p.text = h
                    for run in p.runs:
                        run.font.name = _font
                        run.font.size = Pt(15)
                        run.font.bold = True
                        run.font.color.rgb = _rgb("FFFFFF")
                for r, row in enumerate(rows, start=1):
                    for c, val in enumerate(row):
                        cell = tbl.cell(r, c)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = _rgb(
                            theme["card"] if r % 2 == 0 else "FFFFFF")
                        cell.margin_left = Inches(0.14)
                        cell.margin_right = Inches(0.14)
                        cell.margin_top = Inches(0.08)
                        cell.margin_bottom = Inches(0.08)
                        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                        p = cell.text_frame.paragraphs[0]
                        p.text = val
                        for run in p.runs:
                            run.font.name = _font
                            run.font.size = Pt(13.5)
                            run.font.color.rgb = _rgb(theme["ink"])
            footer(slide, idx, total)

        else:  # points (default content slide)
            rect(slide, 0, 0, W, H, theme["surface"], name="bg")
            content_head(slide, sd, idx)
            pts = sd["points"]
            if sd["subtitle"] and not pts:
                text(slide, 0.6, 2.0, 12.13, 1.6, sd["subtitle"], name="subtitle", size=19,
                     color=theme["muted"], spacing=1.2)
            elif len(pts) == 1:
                p0 = pts[0]
                rect(slide, 0.6, 2.0, 12.13, 4.15, theme["card"], name="point0_card",
                     shape=MSO_SHAPE.ROUNDED_RECTANGLE)
                rect(slide, 0.6, 2.0, 0.14, 4.15, theme["accent"], name="point0_bar")
                tx = 1.15
                if p0["metric"]:
                    text(slide, tx, 2.35, 11.2, 0.9, p0["metric"], name="point0_metric", size=38,
                         color=theme["accent"], bold=True)
                    tx = 2.45
                text(slide, tx, 2.45, 11.3, 1.9, p0["headline"], name="point0_headline", size=27,
                     color=theme["ink"], bold=True, spacing=1.12)
                if p0["detail"]:
                    text(slide, tx, 4.35, 11.1, 1.5, p0["detail"], name="point0_detail", size=16,
                         color=theme["muted"], spacing=1.2)
            elif len(pts) in (2, 3, 4):
                cols = 1 if len(pts) == 2 else 2
                rows_n = 1 if len(pts) == 2 else 2
                gx, gy = 0.3, 0.3
                cw = (12.13 - gx * (cols - 1)) / cols
                ch = (4.25 - gy * (rows_n - 1)) / rows_n
                for i, p0 in enumerate(pts):
                    x = 0.6 + (i % cols) * (cw + gx)
                    y = 1.95 + (i // cols) * (ch + gy)
                    rect(slide, x, y, cw, ch, theme["card"], name=f"point{i}_card",
                         shape=MSO_SHAPE.ROUNDED_RECTANGLE)
                    rect(slide, x, y, 0.12, ch, theme["accent"], name=f"point{i}_bar")
                    if p0["metric"]:
                        text(slide, x + 0.38, y + 0.24, cw - 0.7, 0.75, p0["metric"],
                             name=f"point{i}_metric", size=30, color=theme["accent"], bold=True)
                        hy = y + 1.02
                    else:
                        hy = y + 0.3
                    text(slide, x + 0.38, hy, cw - 0.72, 1.05, p0["headline"],
                         name=f"point{i}_headline", size=18.5, color=theme["ink"], bold=True,
                         spacing=1.1)
                    if p0["detail"]:
                        text(slide, x + 0.38, hy + 1.02, cw - 0.72, ch - (hy - y) - 1.15,
                             p0["detail"], name=f"point{i}_detail", size=13.5,
                             color=theme["muted"], spacing=1.15)
            else:  # 5-8 points: clean numbered rows
                n_pts = len(pts)
                # Fit inside the content area (1.92in -> 7.0in) whatever the
                # count is: 6 points keep the roomy 0.72in row, 8 shrink a
                # little rather than run off the slide.
                row_h = min(0.72, 5.02 / n_pts)
                circ_d = min(0.52, row_h - 0.06)
                for i, p0 in enumerate(pts):
                    y = 1.92 + i * row_h
                    circ = rect(slide, 0.62, y + (row_h - circ_d) / 2 - 0.02, circ_d, circ_d,
                                theme["accent"], name=f"point{i}_circle", shape=MSO_SHAPE.OVAL)
                    ctf = circ.text_frame
                    ctf.margin_left = ctf.margin_right = ctf.margin_top = ctf.margin_bottom = 0
                    cp = ctf.paragraphs[0]
                    cp.alignment = PP_ALIGN.CENTER
                    cr = cp.add_run()
                    cr.text = str(i + 1)
                    cr.font.name = _font
                    cr.font.size = Pt(16 if n_pts <= 6 else 13.5)
                    cr.font.bold = True
                    cr.font.color.rgb = _rgb("FFFFFF")
                    runs = [[(p0["headline"], {"bold": True})]]
                    if p0["detail"]:
                        runs.append([(p0["detail"], {"color": theme["muted"], "size": 12.5 if n_pts <= 6 else 11})])
                    text(slide, 1.4, y, 9.6, row_h - 0.04, runs, name=f"point{i}_headline",
                         size=16.5 if n_pts <= 6 else 15, color=theme["ink"], spacing=1.05)
                    if p0["metric"]:
                        text(slide, 11.15, y + 0.02, 1.6, row_h - 0.1, p0["metric"],
                             name=f"point{i}_metric", size=21 if n_pts <= 6 else 17,
                             color=theme["accent"], bold=True, align=PP_ALIGN.RIGHT)
            footer(slide, idx, total)

        if idx < total:
            corner_deco(slide)

    # Closing slide: decks read as finished, not cut off mid-thought.
    if deck["slides"][-1]["type"] not in ("title", "section", "quote"):
        slide = prs.slides.add_slide(blank)
        rect(slide, 0, 0, W, H, theme["bg"], name="bg")
        rect(slide, W - 1.7, -1.7, 3.4, 3.4, theme["accent"], name="deco1", shape=MSO_SHAPE.OVAL)
        rect(slide, -1.2, H - 1.9, 2.4, 2.4, theme["accent2"], name="deco2", shape=MSO_SHAPE.OVAL)
        text(slide, 0.9, 2.3, 11.4, 1.6, "Thank you", name="closing_title", size=54,
             color=theme["on_bg"], bold=True)
        rect(slide, 0.93, 4.0, 1.5, 0.09, theme["accent2"], name="rule")
        text(slide, 0.9, 4.3, 10.5, 1.0, deck["subtitle"] or deck["title"], name="closing_sub",
             size=20, color=theme["on_bg"], spacing=1.15)
        footer(slide, total, total, dark=True)

    cp = prs.core_properties
    cp.title = deck["title"]
    cp.subject = deck["subtitle"]
    cp.author = "AgentCrew"
    cp.keywords = deck["theme"]
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _clean_reply_text(text: str, span: tuple[int, int] | None) -> str:
    if not span:
        return (text or "").strip()
    start, end = span
    cleaned = (text[:start].rstrip() + "\n" + text[end:].lstrip("\n")).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not cleaned:
        cleaned = "Here's your presentation — download the .pptx file attached to this message."
    return cleaned


def maybe_attach_presentation(
    workspace_id: uuid.UUID,
    prompt: str,
    text: str,
) -> tuple[str, list[dict]]:
    """If the reply carries a deck spec, build a real .pptx and return
    (cleaned_body, attachments). Otherwise returns (text, [])."""
    if not text or not text.strip():
        return text, []
    parsed = parse_deck_spec(text, prompt)
    if not parsed:
        return text, []
    deck, span = parsed
    filename = extract_pptx_filename(prompt, text, deck["title"])
    data = build_pptx(deck)
    file_id = uuid.uuid4()
    key = "/".join([str(workspace_id), "attachments", f"{file_id}.pptx"])
    get_storage().save(key, data)
    attachment = {
        "id": str(file_id),
        "name": filename,
        "filename": filename,
        "mime_type": PPTX_MIME,
        "kind": "pptx",
        "size": len(data),
        "theme": deck["theme"],
        "slides": len(deck["slides"]),
        "storage_key": key,
        "download_url": (
            f"/api/v1/workspaces/{workspace_id}/agent-files/{file_id}/download"
        ),
    }
    return _clean_reply_text(text, span), [attachment]


# ---------------------------------------------------------------------------
# Preview: read a generated .pptx back into structured JSON for the UI.
# Primary path uses our shape names; foreign decks fall back to raw texts.
# ---------------------------------------------------------------------------

def _shape_texts(slide) -> dict[str, str]:
    out: dict[str, str] = {}
    for shape in slide.shapes:
        if shape.has_text_frame:
            txt = shape.text_frame.text.strip()
            if txt:
                out[shape.name] = txt
        if shape.has_table:
            tbl = shape.table
            grid = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
            out[shape.name] = json.dumps(grid)
    return out


def preview_pptx(data: bytes) -> dict | None:
    """Return structured slide data, or None if `data` is not a .pptx."""
    if not data or data[:2] != b"PK":
        return None
    try:
        from pptx import Presentation

        prs = Presentation(io.BytesIO(data))
    except Exception:
        return None

    theme_key = (prs.core_properties.keywords or "").strip().lower()
    theme = THEMES.get(theme_key, THEMES[DEFAULT_THEME])
    deck_title = prs.core_properties.title or ""

    slides_out = []
    for slide in prs.slides:
        texts = _shape_texts(slide)
        names = set(texts)
        entry: dict = {"type": "points", "title": "", "subtitle": "", "kicker": "",
                       "points": [], "stats": [], "steps": [], "left": {"title": "", "items": []},
                       "right": {"title": "", "items": []}, "headers": [], "rows": [],
                       "text": "", "attribution": ""}

        if "closing_title" in names:
            entry["type"] = "title"
            entry["title"] = texts.get("closing_title", "")
            entry["subtitle"] = texts.get("closing_sub", "")
        elif "section_num" in names:
            entry["type"] = "section"
            entry["title"] = texts.get("title", "")
            entry["subtitle"] = texts.get("subtitle", "")
            entry["kicker"] = texts.get("kicker", "")
        elif "title" in names:
            entry["type"] = "title"
            entry["title"] = texts.get("title", "")
            entry["subtitle"] = texts.get("subtitle", "")
            entry["kicker"] = texts.get("kicker", "")
        elif "quote_text" in names:
            entry["type"] = "quote"
            entry["text"] = texts.get("quote_text", "")
            entry["attribution"] = texts.get("quote_attr", "")
        elif "table" in names:
            entry["type"] = "table"
            entry["title"] = texts.get("heading", "")
            entry["kicker"] = texts.get("kicker", "")
            try:
                grid = json.loads(texts["table"])
                if grid:
                    entry["headers"] = grid[0]
                    entry["rows"] = grid[1:]
            except (ValueError, TypeError):
                pass
        elif "cmp0_title" in names:
            entry["type"] = "compare"
            entry["title"] = texts.get("heading", "")
            entry["kicker"] = texts.get("kicker", "")
            for i, side_key in enumerate(("left", "right")):
                items = [ln.strip("✓ ").strip() for ln in texts.get(f"cmp{i}_body", "").split("\n")]
                entry[side_key] = {"title": texts.get(f"cmp{i}_title", ""),
                                   "items": [it for it in items if it]}
        elif "stat0_value" in names:
            entry["type"] = "stats"
            entry["title"] = texts.get("heading", "")
            entry["kicker"] = texts.get("kicker", "")
            i = 0
            while f"stat{i}_value" in names:
                entry["stats"].append({"value": texts.get(f"stat{i}_value", ""),
                                        "label": texts.get(f"stat{i}_label", "")})
                i += 1
        elif "step0_title" in names:
            entry["type"] = "steps"
            entry["title"] = texts.get("heading", "")
            entry["kicker"] = texts.get("kicker", "")
            i = 0
            while f"step{i}_title" in names:
                entry["steps"].append({"title": texts.get(f"step{i}_title", ""),
                                        "detail": texts.get(f"step{i}_detail", "")})
                i += 1
        elif any(n.startswith("point") and n.endswith("_headline") for n in names):
            entry["type"] = "points"
            entry["title"] = texts.get("heading", "")
            entry["kicker"] = texts.get("kicker", "")
            entry["subtitle"] = texts.get("subtitle", "")
            i = 0
            while f"point{i}_headline" in names:
                entry["points"].append({
                    "headline": texts.get(f"point{i}_headline", ""),
                    "detail": texts.get(f"point{i}_detail", ""),
                    "metric": texts.get(f"point{i}_metric", ""),
                })
                i += 1
        else:
            # Foreign deck fallback: first text = title, rest = point lines.
            vals = [v for k, v in texts.items() if k not in ("footer", "footer_num")]
            if vals:
                entry["title"] = vals[0]
                entry["points"] = [{"headline": v, "detail": "", "metric": ""} for v in vals[1:6]]
                entry["type"] = "title" if not slides_out else "points"
        slides_out.append(entry)

    return {
        "title": deck_title,
        "theme": {"key": theme.get("name", "").lower() or DEFAULT_THEME, **theme},
        "slides": slides_out,
        "total_slides": len(slides_out),
    }
