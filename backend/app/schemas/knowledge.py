"""Phase 6 schemas: documents, search, knowledge graph."""
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.knowledge import DocumentStatus, SourceKind


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    title: str
    original_filename: str
    mime_type: str
    source_kind: SourceKind
    size_bytes: int
    page_count: int | None
    status: DocumentStatus
    error: str
    extracted_chars: int
    folder: str
    tags: list
    uploaded_by_id: uuid.UUID
    processed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DocumentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=400)
    folder: str | None = Field(default=None, max_length=400)
    tags: list[str] | None = None


class TextDocumentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=400)
    text: str = Field(min_length=1, max_length=2_000_000)
    folder: str = Field(default="", max_length=400)
    tags: list[str] = Field(default_factory=list)

    @field_validator("title", "text")
    @classmethod
    def _trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v


class ChunkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    index: int
    text: str
    char_count: int
    page_number: int | None
    embedding_model: str
    # Whether a real vector exists — vectors themselves are never returned.
    has_embedding: bool = False
    embedding_error: str = ""


class SearchResultOut(BaseModel):
    score: float | None
    chunk_id: str
    document_id: str
    document_title: str
    chunk_index: int
    page_number: int | None
    text: str


class SearchResponse(BaseModel):
    mode: str
    query: str
    note: str | None = None
    results: list[SearchResultOut]


class EntityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    kind: str
    description: str
    mention_count: int


class RelationshipOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source: uuid.UUID
    target: uuid.UUID
    relation: str
    description: str


class PolicyChatTurn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=20000)


class PolicyChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    history: list[PolicyChatTurn] = Field(default_factory=list, max_length=20)
