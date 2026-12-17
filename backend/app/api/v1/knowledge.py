"""Phase 6 API: Company Brain documents, search, knowledge graph.

Route shape:
  /api/v1/workspaces/{workspace_id}/documents[...]
  /api/v1/workspaces/{workspace_id}/brain/search
  /api/v1/workspaces/{workspace_id}/brain/graph
  /api/v1/workspaces/{workspace_id}/brain/status
  /api/v1/workspaces/{workspace_id}/conversations/{id}/documents  (share into a channel)

Uploads take real bytes (multipart). Processing is asynchronous: upload
returns 202 with status=uploaded; poll the document for `ready`/`failed`.
"""
import json
import uuid

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.knowledge import BrainScope, DocumentStatus
from app.models.workspace import User
from app.schemas.knowledge import (
    ChunkOut,
    DocumentOut,
    DocumentUpdate,
    EntityOut,
    PolicyChatRequest,
    SearchResponse,
    TextDocumentCreate,
)
from app.security.identity import get_current_user
from app.services import knowledge_service as svc

router = APIRouter(tags=["company-brain"])


@router.post(
    "/workspaces/{workspace_id}/documents",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document(
    workspace_id: uuid.UUID,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    folder: str = Form(default=""),
    tags: str = Form(default=""),
    # "policy" files a document in the assistant's company-policy store.
    scope: BrainScope = Form(default=BrainScope.GENERAL),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await file.read()
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    return await svc.upload_document(
        db,
        workspace_id,
        current_user,
        filename=file.filename or "upload",
        content_type=file.content_type or "",
        data=data,
        title=title,
        folder=folder,
        tags=tag_list,
        scope=scope,
    )


@router.post(
    "/workspaces/{workspace_id}/documents/text",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_text_document(
    workspace_id: uuid.UUID,
    payload: TextDocumentCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.create_text_document(
        db,
        workspace_id,
        current_user,
        title=payload.title,
        text=payload.text,
        folder=payload.folder,
        tags=payload.tags,
    )


@router.post(
    "/workspaces/{workspace_id}/conversations/{conversation_id}/documents",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def share_file_to_brain(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await file.read()
    return await svc.attach_message_file(
        db,
        workspace_id,
        current_user,
        conversation_id=conversation_id,
        filename=file.filename or "upload",
        content_type=file.content_type or "",
        data=data,
    )


@router.get("/workspaces/{workspace_id}/documents")
async def list_documents(
    workspace_id: uuid.UUID,
    response: Response,
    search: str | None = Query(default=None),
    doc_status: DocumentStatus | None = Query(default=None, alias="status"),
    folder: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    documents, total = await svc.list_documents(
        db, workspace_id, current_user,
        search=search, status=doc_status, folder=folder, limit=limit, offset=offset,
    )
    response.headers["X-Total-Count"] = str(total)
    return [DocumentOut.model_validate(d) for d in documents]


@router.get("/workspaces/{workspace_id}/brain/policy/documents")
async def list_policy_documents(
    workspace_id: uuid.UUID,
    response: Response,
    search: str | None = Query(default=None),
    doc_status: DocumentStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Company-policy store that the assistant chat retrieves from."""
    documents, total = await svc.list_documents(
        db, workspace_id, current_user,
        search=search, status=doc_status, limit=limit, offset=offset, scope=BrainScope.POLICY,
    )
    response.headers["X-Total-Count"] = str(total)
    return [DocumentOut.model_validate(d) for d in documents]


@router.get("/workspaces/{workspace_id}/documents/{document_id}", response_model=DocumentOut)
async def get_document(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_document(db, workspace_id, current_user, document_id)


@router.get("/workspaces/{workspace_id}/documents/{document_id}/chunks")
async def get_document_chunks(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    chunks = await svc.get_document_chunks(db, workspace_id, current_user, document_id)
    out = []
    for chunk in chunks:
        payload = ChunkOut.model_validate(chunk).model_dump()
        payload["has_embedding"] = chunk.embedding is not None
        out.append(payload)
    return out


@router.get("/workspaces/{workspace_id}/documents/{document_id}/download")
async def download_document(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    document, data = await svc.document_file(db, workspace_id, current_user, document_id)
    filename = document.original_filename or "document"
    return Response(
        content=data,
        media_type=document.mime_type or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.patch("/workspaces/{workspace_id}/documents/{document_id}", response_model=DocumentOut)
async def update_document(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    payload: DocumentUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.update_document(db, workspace_id, current_user, document_id, payload)


@router.delete("/workspaces/{workspace_id}/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.delete_document(db, workspace_id, current_user, document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/workspaces/{workspace_id}/documents/{document_id}/reprocess",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reprocess_document(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.reprocess_document(db, workspace_id, current_user, document_id)


@router.get("/workspaces/{workspace_id}/brain/policy/chat/history")
async def assistant_chat_history(
    workspace_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The caller's own saved conversation with the assistant, oldest first."""
    return await svc.assistant_chat_history(db, workspace_id, current_user, limit=limit)


@router.delete(
    "/workspaces/{workspace_id}/brain/policy/chat/history",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def clear_assistant_chat(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Clear the caller's own conversation (other users' chats are untouched)."""
    await svc.clear_assistant_chat(db, workspace_id, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/workspaces/{workspace_id}/brain/policy/chat")
async def policy_chat(
    workspace_id: uuid.UUID,
    payload: PolicyChatRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The floating assistant chat: answers grounded in the company-policy store."""
    return await svc.policy_chat(
        db, workspace_id, current_user, payload.message, history=payload.history
    )


@router.post("/workspaces/{workspace_id}/brain/policy/chat/stream")
async def policy_chat_stream(
    workspace_id: uuid.UUID,
    payload: PolicyChatRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Same answer as /policy/chat, streamed as server-sent events.

    Each `data:` line is a JSON event: sources, delta (answer text), done or
    error. Errors after the stream has started arrive as an `error` event.
    """
    events = svc.policy_chat_stream(
        db, workspace_id, current_user, payload.message, history=payload.history
    )

    async def sse():
        async for event in events:
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        sse(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------- Search ----------------


@router.get("/workspaces/{workspace_id}/brain/search", response_model=SearchResponse)
async def brain_search(
    workspace_id: uuid.UUID,
    q: str = Query(min_length=1),
    mode: str = Query(default="auto", pattern="^(auto|semantic|keyword)$"),
    limit: int = Query(default=10, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.search(db, workspace_id, current_user, q, mode=mode, limit=limit)


# ---------------- Knowledge graph ----------------


@router.get("/workspaces/{workspace_id}/brain/graph")
async def brain_graph(
    workspace_id: uuid.UUID,
    limit: int = Query(default=200, ge=1, le=1000),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.graph_view(db, workspace_id, current_user, limit=limit)


@router.get("/workspaces/{workspace_id}/brain/entities", response_model=list[EntityOut])
async def list_entities(
    workspace_id: uuid.UUID,
    kind: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_entities(db, workspace_id, current_user, kind=kind, search=search, limit=limit)


@router.get("/workspaces/{workspace_id}/brain/entities/{entity_id}")
async def entity_detail(
    workspace_id: uuid.UUID,
    entity_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.entity_detail(db, workspace_id, current_user, entity_id)


@router.get("/workspaces/{workspace_id}/brain/status")
async def brain_status(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.brain_status(db, workspace_id, current_user)
