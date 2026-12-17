"""Phase 6 business logic: Company Brain documents, search, knowledge graph.

Every query filters by workspace_id and re-checks membership. Uploads store
real bytes through the configured storage backend; processing is async and
durable. Semantic search only returns results when real embeddings exist —
otherwise it reports why, and keyword search over real chunk text is used.
"""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.company_brain.embeddings import (
    EmbeddingNotConfigured,
    cosine,
    embeddings_configured,
    get_embedding_client,
    resolve_embedding_config,
)
from app.company_brain.extract import SUPPORTED_EXTENSIONS, is_supported, is_video
from app.company_brain.graph import graph_counts
from app.company_brain.storage import build_key, get_storage
from app.core.config import get_settings
from app.core.errors import AppError, bad_request, forbidden, not_found
from app.database.base import utcnow
from app.models.knowledge import (
    AssistantChatMessage,
    BrainScope,
    Document,
    DocumentChunk,
    DocumentStatus,
    KnowledgeEntity,
    KnowledgeRelationship,
    SourceKind,
)
from app.models.workspace import User, WorkspaceRole
from app.schemas.knowledge import DocumentUpdate
from app.security.permissions import require_manager, require_membership
from app.services.workspace_service import record_activity
from app.workers.dispatcher import enqueue_document_processing


async def _get_document(
    db: AsyncSession, workspace_id: uuid.UUID, document_id: uuid.UUID
) -> Document:
    result = await db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
        )
    )
    document = result.scalar_one_or_none()
    if document is None:
        raise not_found("Document not found in this workspace")
    return document


# ---------------- Documents ----------------


async def upload_document(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    filename: str,
    content_type: str,
    data: bytes,
    title: str = "",
    folder: str = "",
    tags: list[str] | None = None,
    scope: BrainScope = BrainScope.GENERAL,
) -> Document:
    """Store real bytes, create the document row, queue processing."""
    await require_membership(db, workspace_id, user)
    settings = get_settings()
    if not data:
        raise bad_request("Uploaded file is empty")
    if len(data) > settings.knowledge_max_upload_bytes:
        raise bad_request(
            f"File is larger than the {settings.knowledge_max_upload_bytes // (1024 * 1024)} MB limit"
        )
    if scope == BrainScope.POLICY and is_video(filename, content_type):
        raise bad_request("Video files are not accepted. Upload documents, images, audio or archives instead.")
    # The policy store keeps any non-video file; the general Brain only keeps
    # formats whose text we can really read.
    if scope != BrainScope.POLICY and not is_supported(filename, content_type):
        raise bad_request(
            f"Unsupported file type. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )

    document_id = uuid.uuid4()
    key = build_key(workspace_id, document_id, filename)
    try:
        get_storage().save(key, data)
    except Exception as exc:
        raise bad_request(f"Could not store the file: {exc}") from exc

    document = Document(
        id=document_id,
        workspace_id=workspace_id,
        title=(title or "").strip()[:400] or filename[:400],
        original_filename=filename[:400],
        mime_type=(content_type or "")[:160],
        source_kind=SourceKind.UPLOAD,
        storage_key=key,
        size_bytes=len(data),
        status=DocumentStatus.UPLOADED,
        folder=(folder or "")[:400],
        scope=scope,
        tags=list(tags or []),
        uploaded_by_id=user.id,
    )
    db.add(document)
    await db.flush()
    await record_activity(db, workspace_id, user.id, "document.uploaded", "document", document.id)
    await db.commit()
    await db.refresh(document)

    await enqueue_document_processing(document.id)
    return document


async def create_text_document(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    title: str,
    text: str,
    folder: str = "",
    tags: list[str] | None = None,
) -> Document:
    """Pasted text is real user content, so it goes through the same pipeline."""
    await require_membership(db, workspace_id, user)
    if not (text or "").strip():
        raise bad_request("Text must not be empty")
    return await upload_document(
        db,
        workspace_id,
        user,
        filename=f"{title or 'note'}.md",
        content_type="text/markdown",
        data=text.encode("utf-8"),
        title=title,
        folder=folder,
        tags=tags,
    )


async def attach_message_file(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    conversation_id: uuid.UUID,
    filename: str,
    content_type: str,
    data: bytes,
) -> Document:
    """Ingest a file already shared in a conversation. Membership in the
    conversation is required — files are not readable across channels."""
    from app.services.communication_service import require_conversation_member

    await require_conversation_member(db, workspace_id, conversation_id, user)
    document = await upload_document(
        db,
        workspace_id,
        user,
        filename=filename,
        content_type=content_type,
        data=data,
    )
    document.source_kind = SourceKind.FILE
    await db.commit()
    return document


async def list_documents(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    search: str | None = None,
    status: DocumentStatus | None = None,
    folder: str | None = None,
    scope: BrainScope = BrainScope.GENERAL,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Document], int]:
    await require_membership(db, workspace_id, user)
    base = select(Document).where(
        Document.workspace_id == workspace_id,
        Document.deleted_at.is_(None),
        Document.scope == scope,
    )
    count_base = select(func.count(Document.id)).where(
        Document.workspace_id == workspace_id,
        Document.deleted_at.is_(None),
        Document.scope == scope,
    )
    conditions = []
    if search:
        term = f"%{search.strip().lower()}%"
        conditions.append(
            or_(
                func.lower(Document.title).like(term),
                func.lower(Document.original_filename).like(term),
            )
        )
    if status is not None:
        conditions.append(Document.status == status)
    if folder is not None:
        conditions.append(Document.folder == folder)
    for condition in conditions:
        base = base.where(condition)
        count_base = count_base.where(condition)
    total = (await db.execute(count_base)).scalar_one()
    result = await db.execute(
        base.order_by(Document.created_at.desc()).limit(limit).offset(offset)
    )
    return list(result.scalars().all()), total


async def get_document(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, document_id: uuid.UUID
) -> Document:
    await require_membership(db, workspace_id, user)
    return await _get_document(db, workspace_id, document_id)


async def get_document_chunks(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, document_id: uuid.UUID
) -> list[DocumentChunk]:
    await require_membership(db, workspace_id, user)
    await _get_document(db, workspace_id, document_id)
    result = await db.execute(
        select(DocumentChunk)
        .where(DocumentChunk.document_id == document_id)
        .order_by(DocumentChunk.index.asc())
    )
    return list(result.scalars().all())


async def update_document(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    document_id: uuid.UUID,
    payload: DocumentUpdate,
) -> Document:
    await require_membership(db, workspace_id, user)
    document = await _get_document(db, workspace_id, document_id)
    data = payload.model_dump(exclude_unset=True)
    for field_name, value in data.items():
        if value is not None:
            setattr(document, field_name, value)
    await db.commit()
    await db.refresh(document)
    return document


async def delete_document(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, document_id: uuid.UUID
) -> None:
    """Soft delete the row; the stored file is removed when the row is purged."""
    membership = await require_membership(db, workspace_id, user)
    document = await _get_document(db, workspace_id, document_id)
    if document.uploaded_by_id != user.id and membership.role != WorkspaceRole.MANAGER:
        raise forbidden("Only the uploader or a Manager can delete this document")
    document.deleted_at = utcnow()
    await record_activity(db, workspace_id, user.id, "document.deleted", "document", document.id)
    await db.commit()


async def reprocess_document(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, document_id: uuid.UUID
) -> Document:
    await require_membership(db, workspace_id, user)
    document = await _get_document(db, workspace_id, document_id)
    if document.status == DocumentStatus.FAILED or document.status == DocumentStatus.READY:
        document.status = DocumentStatus.UPLOADED
        document.error = ""
        await db.commit()
        await enqueue_document_processing(document.id)
    return document


async def document_file(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, document_id: uuid.UUID
) -> tuple[Document, bytes]:
    await require_membership(db, workspace_id, user)
    document = await _get_document(db, workspace_id, document_id)
    try:
        data = get_storage().read(document.storage_key)
    except FileNotFoundError:
        raise not_found("Stored file is no longer available")
    return document, data


# ---------------- Search ----------------


async def search(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    query: str,
    *,
    mode: str = "auto",
    limit: int = 10,
    scope: BrainScope = BrainScope.GENERAL,
) -> dict:
    """auto = semantic when embeddings exist for this scope, else keyword."""
    await require_membership(db, workspace_id, user)
    query = (query or "").strip()
    if not query:
        raise bad_request("Search query must not be empty")
    if mode not in ("auto", "semantic", "keyword"):
        raise bad_request("mode must be auto, semantic or keyword")

    has_embeddings = (
        await db.execute(
            select(func.count(DocumentChunk.id))
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.workspace_id == workspace_id,
                DocumentChunk.embedding.is_not(None),
                Document.scope == scope,
                Document.deleted_at.is_(None),
            )
        )
    ).scalar_one()

    if mode == "semantic" or (mode == "auto" and has_embeddings):
        try:
            vector = get_embedding_client().embed([query])[0]
        except EmbeddingNotConfigured as exc:
            if mode == "semantic":
                raise bad_request(str(exc)) from exc
            return await _keyword_search(db, workspace_id, query, limit, note=str(exc), scope=scope)
        except Exception as exc:
            if mode == "semantic":
                raise bad_request(f"Embedding provider failed: {exc}") from exc
            return await _keyword_search(db, workspace_id, query, limit, note=f"embedding provider failed: {exc}", scope=scope)

        result = await db.execute(
            select(DocumentChunk, Document)
            .join(Document, Document.id == DocumentChunk.document_id)
            .options(selectinload(Document.chunks))
            .where(
                DocumentChunk.workspace_id == workspace_id,
                DocumentChunk.embedding.is_not(None),
                Document.scope == scope,
                Document.deleted_at.is_(None),
            )
        )
        scored = []
        for chunk, document in result.all():
            score = cosine(vector, chunk.embedding or [])
            if score > 0:
                scored.append((score, chunk, document))
        scored.sort(key=lambda item: item[0], reverse=True)
        return {
            "mode": "semantic",
            "query": query,
            "results": [
                {
                    "score": round(score, 4),
                    "chunk_id": str(chunk.id),
                    "document_id": str(document.id),
                    "document_title": document.title,
                    "chunk_index": chunk.index,
                    "page_number": chunk.page_number,
                    "text": chunk.text,
                }
                for score, chunk, document in scored[:limit]
            ],
        }

    note = None
    if mode == "auto" and not has_embeddings:
        note = (
            "No embeddings exist in this workspace. Set EMBEDDING_BASE_URL / EMBEDDING_MODEL "
            "and reprocess documents, or use mode=keyword."
        )
    return await _keyword_search(db, workspace_id, query, limit, note=note, scope=scope)


async def _keyword_search(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    query: str,
    limit: int,
    note: str | None,
    scope: BrainScope = BrainScope.GENERAL,
) -> dict:
    """Phrase/term match over the real chunk text."""
    term = f"%{query.lower()}%"
    tokens = [t for t in query.lower().split() if len(t) > 2][:8]
    conditions = [func.lower(DocumentChunk.text).like(term)]
    for token in tokens:
        conditions.append(func.lower(DocumentChunk.text).like(f"%{token}%"))
    result = await db.execute(
        select(DocumentChunk, Document)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(
            DocumentChunk.workspace_id == workspace_id,
            Document.scope == scope,
            Document.deleted_at.is_(None),
            or_(*conditions),
        )
        .order_by(Document.created_at.desc())
        .limit(limit)
    )
    rows = result.all()
    payload = {
        "mode": "keyword",
        "query": query,
        "results": [
            {
                "score": None,
                "chunk_id": str(chunk.id),
                "document_id": str(document.id),
                "document_title": document.title,
                "chunk_index": chunk.index,
                "page_number": chunk.page_number,
                "text": chunk.text,
            }
            for chunk, document in rows
        ],
    }
    if note:
        payload["note"] = note
    return payload


# ---------------- Company-policy assistant chat ----------------


async def _record_assistant_turn(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    message: str,
    answer: str,
    sources: list[dict],
) -> None:
    """Save the user turn and the answer. Best effort: a failed save must not
    lose the answer the user already received."""
    try:
        db.add(
            AssistantChatMessage(
                workspace_id=workspace_id, user_id=user.id, role="user", content=message
            )
        )
        if answer:
            db.add(
                AssistantChatMessage(
                    workspace_id=workspace_id,
                    user_id=user.id,
                    role="assistant",
                    content=answer,
                    sources=[
                        {
                            "document_id": s.get("document_id"),
                            "document_title": s.get("document_title"),
                        }
                        for s in sources
                    ],
                )
            )
        await db.commit()
    except Exception:
        await db.rollback()


async def assistant_chat_history(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, *, limit: int = 100
) -> list[dict]:
    """The caller's own saved conversation, oldest first."""
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(AssistantChatMessage)
        .where(
            AssistantChatMessage.workspace_id == workspace_id,
            AssistantChatMessage.user_id == user.id,
        )
        .order_by(AssistantChatMessage.created_at.asc())
        .limit(limit)
    )
    return [
        {
            "id": str(row.id),
            "role": row.role,
            "content": row.content,
            "sources": row.sources or [],
            "created_at": row.created_at.isoformat(),
        }
        for row in result.scalars().all()
    ]


async def clear_assistant_chat(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> None:
    """Delete only the caller's own conversation."""
    await require_membership(db, workspace_id, user)
    await db.execute(
        delete(AssistantChatMessage).where(
            AssistantChatMessage.workspace_id == workspace_id,
            AssistantChatMessage.user_id == user.id,
        )
    )
    await db.commit()


async def policy_chat(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    message: str,
    *,
    history: list[dict] | None = None,
    limit: int | None = None,
) -> dict:
    """Answer from the company-policy store only (RAG over POLICY-scoped docs).

    Retrieval always runs and its passages are returned with the answer. If the
    chat LLM is not configured, the caller is told honestly via
    LLMNotConfigured instead of an invented answer.
    """
    from app.agents.llm import ChatMessage, LLMNotConfigured, get_subchat_client

    prepared = await _prepare_policy_chat(db, workspace_id, user, message, history=history, limit=limit)
    if "answer" in prepared:
        await _record_assistant_turn(db, workspace_id, user, message, prepared["answer"], [])
        return {
            "answer": prepared["answer"],
            "sources": [],
            "retrieval": {"mode": prepared["mode"], "matches": 0},
        }
    messages: list[ChatMessage] = prepared["messages"]
    sources = prepared["sources"]
    mode = prepared["mode"]
    matches = prepared["matches"]

    client = get_subchat_client()
    try:
        result = await client.chat(messages, temperature=0.2, max_tokens=2000)
    except LLMNotConfigured as exc:
        # Never invent an answer: a clear service-unavailable error, and the
        # retrieved passages stay reachable through the policy search endpoint.
        raise AppError(
            503,
            "assistant_unavailable",
            "The assistant chat model is not configured. Set SUBCHAT_LLM_API_KEY "
            "(xAI Grok) on the server. The policy passages were still retrieved and "
            "can be searched directly.",
        ) from exc
    answer = (result.message.content or "").strip()
    await _record_assistant_turn(db, workspace_id, user, message, answer, sources)
    return {
        "answer": answer,
        "sources": sources,
        "retrieval": {"mode": mode, "matches": matches},
        "model": result.model,
    }


async def _prepare_policy_chat(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    message: str,
    *,
    history: list[dict] | None = None,
    limit: int | None = None,
) -> dict:
    """Retrieve policy passages and build the chat messages.

    Returns {"answer": ...} when nothing matched (no LLM call needed), else
    {"messages", "sources", "mode", "matches"}.
    """
    from app.agents.llm import ChatMessage

    await require_membership(db, workspace_id, user)
    message = (message or "").strip()
    if not message:
        raise bad_request("Message must not be empty")

    settings = get_settings()
    hits = min(limit or settings.subchat_max_context_chunks, settings.subchat_max_context_chunks)
    search_result = await search(
        db, workspace_id, user, message, mode="auto", limit=hits, scope=BrainScope.POLICY
    )
    passages = search_result["results"]

    if not passages:
        return {
            "answer": (
                "I could not find anything about that in the company policy documents. "
                "Upload the relevant policy file in the Company policy store, then ask again."
            ),
            "mode": search_result["mode"],
        }

    context = "\n\n".join(
        f"[{i + 1}] {p['document_title']} (chunk {p['chunk_index']}"
        + (f", page {p['page_number']}" if p.get("page_number") else "")
        + f"):\n{p['text']}"
        for i, p in enumerate(passages)
    )
    messages = [
        ChatMessage(
            role="system",
            content=(
                "You are the company policy assistant. Answer ONLY from the policy "
                "passages below. Cite the document titles you used in square brackets. "
                "If the passages do not contain the answer, say so plainly instead of "
                "guessing.\n\nPOLICY PASSAGES:\n" + context
            ),
        ),
    ]
    for turn in (history or [])[-6:]:
        # Turns arrive as PolicyChatTurn models from the API (dicts from tests).
        role = turn["role"] if isinstance(turn, dict) else turn.role
        content = str(turn["content"] if isinstance(turn, dict) else turn.content or "").strip()
        if role in ("user", "assistant") and content:
            messages.append(ChatMessage(role=role, content=content[:8000]))
    messages.append(ChatMessage(role="user", content=message))

    sources: list[dict] = []
    seen: set[str] = set()
    for p in passages:
        if p["document_id"] in seen:
            continue
        seen.add(p["document_id"])
        sources.append(
            {
                "document_id": p["document_id"],
                "document_title": p["document_title"],
                "chunk_index": p["chunk_index"],
                "page_number": p.get("page_number"),
            }
        )
    return {
        "messages": messages,
        "sources": sources,
        "mode": search_result["mode"],
        "matches": len(passages),
    }


async def policy_chat_stream(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    message: str,
    *,
    history: list[dict] | None = None,
    limit: int | None = None,
) -> AsyncIterator[dict]:
    """Same as policy_chat, but yields event dicts as the answer streams.

    Events: {"type": "sources", ...} first, then {"type": "delta", "text"},
    ending with {"type": "done", "answer", "model"} or {"type": "error",
    "status", "message"}.
    """
    from app.agents.llm import LLMError, LLMNotConfigured, get_subchat_client

    try:
        prepared = await _prepare_policy_chat(
            db, workspace_id, user, message, history=history, limit=limit
        )
    except AppError as exc:
        yield {"type": "error", "status": exc.status_code, "message": exc.message}
        return
    if "answer" in prepared:
        yield {"type": "sources", "sources": [], "retrieval": {"mode": prepared["mode"], "matches": 0}}
        yield {"type": "delta", "text": prepared["answer"]}
        await _record_assistant_turn(db, workspace_id, user, message, prepared["answer"], [])
        yield {"type": "done", "answer": prepared["answer"], "model": None}
        return

    yield {
        "type": "sources",
        "sources": prepared["sources"],
        "retrieval": {"mode": prepared["mode"], "matches": prepared["matches"]},
    }
    client = get_subchat_client()
    parts: list[str] = []
    try:
        async for piece in client.stream(prepared["messages"], temperature=0.2, max_tokens=2000):
            parts.append(piece)
            yield {"type": "delta", "text": piece}
    except LLMNotConfigured:
        yield {
            "type": "error",
            "status": 503,
            "message": (
                "The assistant chat model is not configured. Set SUBCHAT_LLM_API_KEY "
                "on the server."
            ),
        }
        return
    except LLMError as exc:
        yield {"type": "error", "status": 502, "message": f"The assistant model failed: {exc}"}
        return
    answer = "".join(parts).strip()
    if not answer:
        yield {"type": "error", "status": 502, "message": "The assistant returned an empty answer."}
        return
    model = None
    config = getattr(client, "config", None)
    if config is not None:
        model = config.model
    await _record_assistant_turn(db, workspace_id, user, message, answer, prepared["sources"])
    yield {"type": "done", "answer": answer, "model": model}


# ---------------- Knowledge graph ----------------


async def list_entities(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    kind: str | None = None,
    search: str | None = None,
    limit: int = 100,
) -> list[KnowledgeEntity]:
    await require_membership(db, workspace_id, user)
    stmt = select(KnowledgeEntity).where(KnowledgeEntity.workspace_id == workspace_id)
    if kind:
        stmt = stmt.where(KnowledgeEntity.kind == kind)
    if search:
        stmt = stmt.where(KnowledgeEntity.name_normalized.like(f"%{search.strip().lower()}%"))
    stmt = stmt.order_by(KnowledgeEntity.mention_count.desc(), KnowledgeEntity.name.asc()).limit(limit)
    return list((await db.execute(stmt)).scalars().all())


async def list_relationships(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, *, limit: int = 200
) -> list[KnowledgeRelationship]:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(KnowledgeRelationship)
        .where(KnowledgeRelationship.workspace_id == workspace_id)
        .order_by(KnowledgeRelationship.created_at.asc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def graph_view(db: AsyncSession, workspace_id: uuid.UUID, user: User, limit: int = 200) -> dict:
    """Graph nodes/edges with real counts — no synthetic nodes or counters."""
    await require_membership(db, workspace_id, user)
    entities = await list_entities(db, workspace_id, user, limit=limit)
    ids = [entity.id for entity in entities]
    relationships: list[KnowledgeRelationship] = []
    if ids:
        result = await db.execute(
            select(KnowledgeRelationship).where(
                KnowledgeRelationship.workspace_id == workspace_id,
                KnowledgeRelationship.source_entity_id.in_(ids),
                KnowledgeRelationship.target_entity_id.in_(ids),
            )
        )
        relationships = list(result.scalars().all())
    counts = await graph_counts(db, workspace_id)
    return {
        "nodes": [
            {
                "id": str(entity.id),
                "name": entity.name,
                "kind": entity.kind,
                "description": entity.description,
                "mention_count": entity.mention_count,
            }
            for entity in entities
        ],
        "edges": [
            {
                "id": str(rel.id),
                "source": str(rel.source_entity_id),
                "target": str(rel.target_entity_id),
                "relation": rel.relation,
                "description": rel.description,
                "weight": rel.weight,
            }
            for rel in relationships
        ],
        "counts": counts,
    }


async def entity_detail(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, entity_id: uuid.UUID
) -> dict:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(KnowledgeEntity).where(
            KnowledgeEntity.id == entity_id, KnowledgeEntity.workspace_id == workspace_id
        )
    )
    entity = result.scalar_one_or_none()
    if entity is None:
        raise not_found("Entity not found in this workspace")
    edges = await db.execute(
        select(KnowledgeRelationship).where(
            KnowledgeRelationship.workspace_id == workspace_id,
            or_(
                KnowledgeRelationship.source_entity_id == entity.id,
                KnowledgeRelationship.target_entity_id == entity.id,
            ),
        )
    )
    return {
        "id": str(entity.id),
        "name": entity.name,
        "kind": entity.kind,
        "description": entity.description,
        "mention_count": entity.mention_count,
        "relationships": [
            {
                "id": str(rel.id),
                "source": str(rel.source_entity_id),
                "target": str(rel.target_entity_id),
                "relation": rel.relation,
                "description": rel.description,
            }
            for rel in edges.scalars().all()
        ],
    }


async def brain_status(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> dict:
    """Honest capability report for docs/UI."""
    await require_membership(db, workspace_id, user)
    documents = (
        await db.execute(
            select(func.count(Document.id)).where(
                Document.workspace_id == workspace_id, Document.deleted_at.is_(None)
            )
        )
    ).scalar_one()
    chunks = (
        await db.execute(
            select(func.count(DocumentChunk.id)).where(DocumentChunk.workspace_id == workspace_id)
        )
    ).scalar_one()
    embedded = (
        await db.execute(
            select(func.count(DocumentChunk.id)).where(
                DocumentChunk.workspace_id == workspace_id, DocumentChunk.embedding.is_not(None)
            )
        )
    ).scalar_one()
    counts = await graph_counts(db, workspace_id)
    cfg = resolve_embedding_config()
    return {
        "documents": documents,
        "chunks": chunks,
        "embedded_chunks": embedded,
        "graph": counts,
        "embeddings": {
            "configured": embeddings_configured(),
            "provider": cfg.provider,
            "model": cfg.model,
            "base_url_configured": bool(cfg.base_url),
            "note": (
                "Embedding provider is configured via environment."
                if cfg.configured
                else "Set EMBEDDING_BASE_URL and EMBEDDING_MODEL to enable semantic search."
            ),
        },
        "supported_formats": sorted(SUPPORTED_EXTENSIONS),
    }
