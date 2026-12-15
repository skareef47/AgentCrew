"""Regression tests: typo'd file requests must still build real files.

Caused by a user typing "@0b open the ecel" — exact-substring detection
missed 'ecel', so no .xlsx was built and the agent dumped a raw markdown
table in chat. Excel/PPT detection is now typo-tolerant via the shared
fuzzy matcher in outputs.py.
"""
from __future__ import annotations

import pytest

from app.agents.presentation import user_wants_presentation
from app.agents.spreadsheet import user_wants_excel


@pytest.mark.parametrize(
    "text",
    [
        "@0b open the ecel",
        "exel sheet please",
        "make an excell file",  # double-l typo of excel
        "spredsheet of sales",
        "normal excel file please",
        "create a spreadsheet",
    ],
)
def test_excel_typos_detected(text):
    assert user_wants_excel(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "hello there",
        "what is the weather today",
        "open youtube please",
    ],
)
def test_excel_non_requests_not_detected(text):
    assert user_wants_excel(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "make a presntation about cats",
        "powerpont about dogs",
        "make a ppt about work",
    ],
)
def test_presentation_typos_detected(text):
    assert user_wants_presentation(text) is True


def test_presentation_non_request_not_detected():
    assert user_wants_presentation("just say hi") is False
