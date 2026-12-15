"""Regression tests: bare 'open excel' must give a BLANK sheet, not dummy data.

User report: asked "@0b open the ecel" and got an invented Product Testing
Sheet. Rules:
- No data/topic/columns named in the prompt -> blank workbook (backend
  guarantee in maybe_attach_spreadsheet, plus a blank-only instruction).
- Data named (fruits, products, columns...) -> filled sheet as before.
"""
from __future__ import annotations

import io
import uuid

import pytest
from openpyxl import load_workbook

from app.agents import spreadsheet

TABLE_REPLY = (
    "Here's your Excel sheet:\n\n"
    "| ID | Product Name | Price |\n"
    "| --- | --- | --- |\n"
    "| 1 | LaunchLab Tester | 49 |\n"
    "| 2 | Mobile Fitness App | 19 |\n"
)

BLANK_REPLY = "Here is your blank Excel sheet:"


@pytest.mark.parametrize(
    "prompt",
    [
        "@0b open the ecel",
        "@0b open excel",
        "open the excel please",
        "create a blank excel sheet",
    ],
)
def test_bare_open_excel_is_blank(prompt):
    assert spreadsheet.wants_blank_sheet(prompt) is True
    _body, atts = spreadsheet.maybe_attach_spreadsheet(
        uuid.uuid4(), prompt, TABLE_REPLY
    )
    assert len(atts) == 1
    from app.company_brain.storage import get_storage

    data = get_storage().read(atts[0]["storage_key"])
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    assert ws.max_row == 1 and ws.max_column == 1
    assert ws["A1"].value is None


@pytest.mark.parametrize(
    "prompt",
    [
        "@0b open excel and create a sheet of 5 fruits with their prices",
        "excel sheet of 5 products name and price",
        "make an excel sheet with columns Name and Price",
    ],
)
def test_data_requests_stay_filled(prompt):
    assert spreadsheet.wants_blank_sheet(prompt) is False
    body, atts = spreadsheet.maybe_attach_spreadsheet(
        uuid.uuid4(), prompt, TABLE_REPLY
    )
    assert len(atts) == 1
    assert "LaunchLab Tester" not in body  # table consumed into the file
    from app.company_brain.storage import get_storage

    data = get_storage().read(atts[0]["storage_key"])
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    assert ws.max_row == 3  # header + 2 rows
    assert ws["A2"].value == 1


def test_blank_reply_without_table_still_attaches_blank():
    _body, atts = spreadsheet.maybe_attach_spreadsheet(
        uuid.uuid4(), "@0b open excel", BLANK_REPLY
    )
    assert len(atts) == 1
    assert atts[0]["filename"].endswith(".xlsx")
