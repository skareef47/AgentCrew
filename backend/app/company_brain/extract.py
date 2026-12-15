"""Real text extraction (Phase 6).

Only formats we can genuinely read are accepted; anything else is rejected
with a clear reason instead of producing empty or invented text.
Supported: PDF (pypdf, per-page text), DOCX (python-docx), XLSX (openpyxl),
CSV, TXT/MD/JSON/HTML-like text.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from app.core.errors import bad_request


@dataclass
class ExtractedText:
    text: str
    pages: list[tuple[int, str]] = field(default_factory=list)  # (page_number, text)
    page_count: int | None = None


SUPPORTED_EXTENSIONS = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".json": "application/json",
    ".log": "text/plain",
}


def extension_of(filename: str) -> str:
    match = re.search(r"(\.[A-Za-z0-9]+)$", filename or "")
    return match.group(1).lower() if match else ""


def is_supported(filename: str, content_type: str = "") -> bool:
    if extension_of(filename) in SUPPORTED_EXTENSIONS:
        return True
    return (content_type or "").lower() in set(SUPPORTED_EXTENSIONS.values())


def extract(filename: str, content_type: str, data: bytes) -> ExtractedText:
    """Extract real text. Raises bad_request for unsupported/corrupt input."""
    ext = extension_of(filename)
    if not ext and content_type:
        for candidate, mime in SUPPORTED_EXTENSIONS.items():
            if mime == content_type.lower():
                ext = candidate
                break
    if ext not in SUPPORTED_EXTENSIONS:
        raise bad_request(
            f"Unsupported file type '{ext or content_type or 'unknown'}'. "
            f"Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )
    try:
        if ext == ".pdf":
            return _extract_pdf(data)
        if ext == ".docx":
            return _extract_docx(data)
        if ext == ".xlsx":
            return _extract_xlsx(data)
        if ext == ".csv":
            return _extract_csv(data)
        return _extract_plain(data)
    except bad_request:
        raise
    except Exception as exc:
        raise bad_request(f"Could not read this {ext} file: {exc}") from exc


def _extract_pdf(data: bytes) -> ExtractedText:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages: list[tuple[int, str]] = []
    for index, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        text = _normalize(text)
        if text:
            pages.append((index, text))
    return ExtractedText(
        text="\n\n".join(text for _, text in pages),
        pages=pages,
        page_count=len(reader.pages),
    )


def _extract_docx(data: bytes) -> ExtractedText:
    import docx

    document = docx.Document(io.BytesIO(data))
    parts = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return ExtractedText(text=_normalize("\n".join(parts)))


def _extract_xlsx(data: bytes) -> ExtractedText:
    import openpyxl

    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    pages: list[tuple[int, str]] = []
    for sheet_index, sheet in enumerate(workbook.worksheets, start=1):
        lines: list[str] = []
        for row in sheet.iter_rows(values_only=True):
            cells = [str(value).strip() for value in row if value is not None and str(value).strip()]
            if cells:
                lines.append(" | ".join(cells))
        if lines:
            pages.append((sheet_index, f"# {sheet.title}\n" + "\n".join(lines)))
    return ExtractedText(
        text="\n\n".join(text for _, text in pages),
        pages=pages,
        page_count=len(workbook.worksheets),
    )


def _extract_csv(data: bytes) -> ExtractedText:
    decoded = _decode(data)
    rows = list(csv.reader(io.StringIO(decoded)))
    lines = [" | ".join(cell.strip() for cell in row) for row in rows if any(c.strip() for c in row)]
    return ExtractedText(text=_normalize("\n".join(lines)))


def _extract_plain(data: bytes) -> ExtractedText:
    return ExtractedText(text=_normalize(_decode(data)))


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "utf-16", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
