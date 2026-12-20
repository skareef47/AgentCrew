"""Presentation content slides carry up to 8 real points.

User request: a deck slide should hold at least 7-8 points (not 2-4), and the
built .pptx must lay them out inside the slide instead of running off it.
"""
from __future__ import annotations

from app.agents.presentation import build_pptx, normalize_deck, preview_pptx


def _deck(n_points: int) -> dict:
    return {
        "title": "AI",
        "theme": "midnight",
        "slides": [
            {"type": "title", "title": "How AI is taking the world"},
            {
                "type": "points",
                "title": "Eight forces",
                "points": [
                    {"headline": f"Point {i}", "detail": f"Detail {i}"} for i in range(1, n_points + 1)
                ],
            },
        ],
    }


def test_eight_points_are_kept_and_round_trip():
    deck = normalize_deck(_deck(10))  # over the cap: clamped, not dropped all at once
    assert len(deck["slides"][1]["points"]) == 8
    doc = preview_pptx(build_pptx(deck))
    assert doc is not None
    assert len(doc["slides"][1]["points"]) == 8


def test_points_fit_inside_the_slide():
    from pptx import Presentation
    import io

    deck = normalize_deck(_deck(8))
    prs = Presentation(io.BytesIO(build_pptx(deck)))
    slide_h = prs.slide_height
    content = list(prs.slides)[1]
    for shape in content.shapes:
        if shape.name.startswith("point") and shape.has_text_frame:
            assert shape.top + shape.height <= slide_h, shape.name


def test_no_speaker_notes_and_a_closing_slide():
    import io

    from pptx import Presentation

    deck = normalize_deck(_deck(3))
    prs = Presentation(io.BytesIO(build_pptx(deck)))
    slides = list(prs.slides)
    # The 2 real slides + one closing slide.
    assert len(slides) == 3
    for slide in slides:
        assert not slide.has_notes_slide or not slide.notes_slide.notes_text_frame.text.strip()
    closing_text = " ".join(s.text_frame.text for s in slides[-1].shapes if s.has_text_frame)
    assert "Thank you" in closing_text


def test_preview_reads_the_closing_slide():
    deck = normalize_deck(_deck(2))
    doc = preview_pptx(build_pptx(deck))
    assert doc is not None
    assert doc["slides"][-1]["type"] == "title"
    assert doc["slides"][-1]["title"] == "Thank you"
    assert all("notes" not in s for s in doc["slides"])
