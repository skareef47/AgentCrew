"""Real text extraction (Phase 6).

Only formats we can genuinely read are accepted; anything else is rejected
with a clear reason instead of producing empty or invented text.
Supported: PDF (pypdf, per-page text), DOCX (python-docx), XLSX (openpyxl),
PPTX (python-pptx), CSV/TSV, and text formats (TXT/MD/JSON/HTML/XML/YAML/LOG/...).
Anything stored but not parseable here still keeps its real bytes for download
and search by filename; nothing is invented.
Video is refused outright (see is_video).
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
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".json": "application/json",
    ".html": "text/html",
    ".htm": "text/html",
    ".xml": "application/xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".log": "text/plain",
}

# Video containers are never accepted for the policy store.
VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".wmv", ".flv",
    ".mpeg", ".mpg", ".3gp", ".ogv", ".ts",
}


def extension_of(filename: str) -> str:
    match = re.search(r"(\.[A-Za-z0-9]+)$", filename or "")
    return match.group(1).lower() if match else ""


def is_video(filename: str, content_type: str = "") -> bool:
    return extension_of(filename) in VIDEO_EXTENSIONS or (content_type or "").lower().startswith("video/")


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
        if ext == ".pptx":
            return _extract_pptx(data)
        if ext == ".csv":
            return _extract_csv(data)
        if ext == ".tsv":
            return _extract_csv(data, delimiter="\t")
        if ext in (".html", ".htm"):
            return _extract_html(data)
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


def _extract_csv(data: bytes, delimiter: str = ",") -> ExtractedText:
    decoded = _decode(data)
    rows = list(csv.reader(io.StringIO(decoded), delimiter=delimiter))
    lines = [" | ".join(cell.strip() for cell in row) for row in rows if any(c.strip() for c in row)]
    return ExtractedText(text=_normalize("\n".join(lines)))


def _extract_pptx(data: bytes) -> ExtractedText:
    from pptx import Presentation

    presentation = Presentation(io.BytesIO(data))
    pages: list[tuple[int, str]] = []
    for index, slide in enumerate(presentation.slides, start=1):
        parts: list[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                for paragraph in shape.text_frame.paragraphs:
                    line = "".join(run.text for run in paragraph.runs).strip()
                    if line:
                        parts.append(line)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"Notes: {notes}")
        if parts:
            pages.append((index, f"# Slide {index}\n" + "\n".join(parts)))
    return ExtractedText(
        text="\n\n".join(text for _, text in pages),
        pages=pages,
        page_count=len(presentation.slides),
    )


def _extract_html(data: bytes) -> ExtractedText:
    raw = _decode(data)
    raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6])>", "\n", raw)
    text = re.sub(r"<[^>]+>", " ", raw)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return ExtractedText(text=_normalize(text))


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
