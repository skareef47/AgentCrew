"""Document ingestion pipeline (Phase 6).

Real, inspectable stages over real bytes:
  UPLOADED -> EXTRACTING -> CHUNKING -> EMBEDDING -> GRAPHING -> READY
Any failure records the real error on the document and stops.

Embedding/graph stages degrade honestly: without an embedding provider the
chunks keep their text and semantic search reports itself unavailable;
without a chat LLM the graph stage is skipped and reported. Neither stage
invents data.
"""
from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.company_brain.embeddings import embed_in_batches
from app.company_brain.extract import extension_of, extract
from app.company_brain.graph import extract_graph_for_document
from app.company_brain.storage import get_storage
from app.core.config import get_settings
from app.database.base import utcnow
from app.database.session import get_session_factory
from app.models.knowledge import BrainScope, Document, DocumentChunk, DocumentStatus


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def _set_status(db: AsyncSession, document: Document, status: DocumentStatus) -> None:
    document.status = status
    await db.commit()


async def process_document(db: AsyncSession, document_id: uuid.UUID) -> Document:
    """Run the full pipeline for one document. Idempotent enough to retry."""
    result = await db.execute(select(Document).where(Document.id == document_id))
    document = result.scalar_one_or_none()
    if document is None:
        raise LookupError(f"document {document_id} not found")
    if document.status == DocumentStatus.READY:
        return document

    settings = get_settings()

    # --- Stage 1: read the real bytes and extract text ---
    await _set_status(db, document, DocumentStatus.EXTRACTING)
    try:
        data = get_storage().read(document.storage_key)
    except FileNotFoundError:
        document.status = DocumentStatus.FAILED
        document.error = "Stored file is missing; upload the document again."
        await db.commit()
        return document
    except Exception as exc:
        document.status = DocumentStatus.FAILED
        document.error = f"Could not read stored file: {exc}"
        await db.commit()
        return document

    document.size_bytes = len(data)
    document.content_sha256 = sha256_of(data)
    try:
        extracted = extract(document.original_filename, document.mime_type, data)
    except Exception as exc:
        if document.scope == BrainScope.POLICY:
            # The policy store accepts any non-video file: a format we cannot
            # parse is still stored, listable and downloadable, and keeps its
            # filename searchable. Only the text index is missing.
            document.status = DocumentStatus.READY
            document.processed_at = utcnow()
            document.error = (
                "Stored, but no text could be extracted from this format, so it is "
                "not searchable by content: "
                + (getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
            )
            await db.commit()
            await db.refresh(document)
            return document
        document.status = DocumentStatus.FAILED
        document.error = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
        await db.commit()
        return document

    if not extracted.text.strip():
        if document.scope == BrainScope.POLICY:
            document.status = DocumentStatus.READY
            document.processed_at = utcnow()
            document.error = "Stored, but no readable text was found, so it is not searchable by content."
            await db.commit()
            await db.refresh(document)
            return document
        document.status = DocumentStatus.FAILED
        document.error = (
            "No readable text found in this file. Scanned/image-only PDFs need OCR, "
            "which is not configured."
        )
        await db.commit()
        return document

    document.extracted_chars = len(extracted.text)
    document.page_count = extracted.page_count
    if not document.title:
        document.title = document.original_filename
    await db.commit()

    # --- Stage 2: chunk the extracted text ---
    await _set_status(db, document, DocumentStatus.CHUNKING)
    from app.company_brain.embeddings import chunk_text

    existing_result = await db.execute(
        select(DocumentChunk).where(DocumentChunk.document_id == document.id)
    )
    for old in existing_result.scalars().all():
        await db.delete(old)
    await db.commit()

    chunk_strings = chunk_text(
        extracted.text, settings.knowledge_chunk_chars, settings.knowledge_chunk_overlap
    )
    if not chunk_strings:
        document.status = DocumentStatus.FAILED
        document.error = "Extracted text produced no usable chunks."
        await db.commit()
        return document

    chunks: list[DocumentChunk] = []
    for index, text in enumerate(chunk_strings):
        chunk = DocumentChunk(
            workspace_id=document.workspace_id,
            document_id=document.id,
            index=index,
            text=text,
            char_count=len(text),
            page_number=_page_for_text(extracted.pages, text),
        )
        db.add(chunk)
        chunks.append(chunk)
    await db.flush()
    await db.commit()

    # --- Stage 3: embeddings (honest partial success) ---
    await _set_status(db, document, DocumentStatus.EMBEDDING)
    vectors, model, embed_error = embed_in_batches(
        [c.text for c in chunks], settings.knowledge_embed_batch_size
    )
    if vectors and len(vectors) == len(chunks):
        for chunk, vector in zip(chunks, vectors):
            chunk.embedding = vector
            chunk.embedding_model = model
    else:
        for chunk in chunks:
            chunk.embedding = None
            chunk.embedding_error = embed_error or "embedding provider returned no vectors"
    await db.commit()

    # --- Stage 4: knowledge graph (LLM, grounded in chunk text) ---
    await _set_status(db, document, DocumentStatus.GRAPHING)
    report = await extract_graph_for_document(db, document)

    document.status = DocumentStatus.READY
    document.processed_at = utcnow()
    document.error = ""
    notes: list[str] = []
    if not vectors:
        notes.append(f"embeddings unavailable: {embed_error}")
    if report.get("status") in ("unavailable", "failed", "skipped"):
        notes.append(f"graph extraction {report.get('status')}: {report.get('reason', '')}".strip())
    document.error = "" if not notes else "Partial: " + "; ".join(notes)
    await db.commit()
    await db.refresh(document)

    # Phase 9: publish document completion (identifiers and counts only).
    try:
        from app.automation import events as automation_events

        depth = automation_events.current_depth()
        await automation_events.publish(
            db,
            document.workspace_id,
            "document.ready",
            {
                "document": {
                    "id": str(document.id),
                    "title": document.title,
                    "status": document.status.value,
                    "partial": bool(document.error),
                }
            },
            actor_id=document.uploaded_by_id,
            depth=depth,
            caused_by_execution_id=automation_events.current_execution_id(),
        )
    except Exception:
        pass  # automation must never break document processing
    return document


def _page_for_text(pages: list[tuple[int, str]], text: str) -> int | None:
    """Approximate page attribution by first-token match — best effort, and
    only reported for formats that expose real page text."""
    if not pages:
        return None
    head = text.strip().split("\n", 1)[0][:80]
    for number, page_text in pages:
        if head and head in page_text:
            return number
    return None


async def dispatch_document_processing(document_id: uuid.UUID) -> None:
    """Run the pipeline in a fresh session (inline task or ARQ job)."""
    try:
        async with get_session_factory()() as db:
            await process_document(db, document_id)
    except Exception as exc:
        async with get_session_factory()() as db:
            result = await db.execute(select(Document).where(Document.id == document_id))
            document = result.scalar_one_or_none()
            if document is not None and document.status != DocumentStatus.READY:
                document.status = DocumentStatus.FAILED
                document.error = f"{type(exc).__name__}: {exc}"
                await db.commit()
