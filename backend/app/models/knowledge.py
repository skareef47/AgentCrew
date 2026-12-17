"""Phase 6 models: Company Brain — documents, chunks, entities, relationships.

Every node and relationship in the knowledge graph is extracted from text
that was actually ingested. Counts shown in the API are real row counts of
extracted entities/relationships — never artificial counters.

Embeddings are stored as a JSON float array so the same code runs on SQLite
(tests/dev) and PostgreSQL. On Postgres with pgvector available, the
optional `embedding_vector` column can be maintained for ANN search; search
still falls back to exact cosine similarity, so results are never faked.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Enum as SAEnum
from sqlalchemy import Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, new_uuid


class DocumentStatus(str, enum.Enum):
    UPLOADED = "uploaded"
    EXTRACTING = "extracting"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    GRAPHING = "graphing"
    READY = "ready"
    FAILED = "failed"


class SourceKind(str, enum.Enum):
    # Where the bytes came from. Only real origins are allowed.
    UPLOAD = "upload"
    FILE = "file"          # Phase 4 message attachment, already stored
    TEXT = "text"          # pasted text (still real user content)


class BrainScope(str, enum.Enum):
    # Which knowledge store a document feeds. GENERAL is the workspace Brain
    # shown on the Brain page; POLICY is the company-policy store that only
    # the assistant chat retrieves from.
    GENERAL = "general"
    POLICY = "policy"


class Document(Base, TimestampMixin):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(400), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    mime_type: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    source_kind: Mapped[SourceKind] = mapped_column(
        SAEnum(SourceKind, name="document_source_kind"), nullable=False, default=SourceKind.UPLOAD
    )
    # Storage key (local path or S3 object key). Never a public URL.
    storage_key: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    status: Mapped[DocumentStatus] = mapped_column(
        SAEnum(DocumentStatus, name="document_status"),
        nullable=False,
        default=DocumentStatus.UPLOADED,
        index=True,
    )
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Real extraction outcome, so failures are diagnosable per document.
    extracted_chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    folder: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    # General Brain documents vs the assistant's company-policy store.
    scope: Mapped[BrainScope] = mapped_column(
        SAEnum(BrainScope, name="document_scope"),
        nullable=False,
        default=BrainScope.GENERAL,
        index=True,
    )
    tags: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    uploaded_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    chunks: Mapped[list["DocumentChunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", lazy="selectin"
    )


class DocumentChunk(Base, TimestampMixin):
    """A contiguous slice of a document's real extracted text."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "index", name="uq_chunk_document_index"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Page number when the source format exposes pagination (PDF).
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    embedding_error: Mapped[str] = mapped_column(Text, nullable=False, default="")

    document: Mapped[Document] = relationship(back_populates="chunks")


class AssistantChatMessage(Base, TimestampMixin):
    """One turn of a user's conversation with the policy assistant.

    Kept per workspace and per user so a conversation survives a reload;
    the user can clear it at any time.
    """

    __tablename__ = "assistant_chat_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Source chips shown with an assistant answer (document titles etc.).
    sources: Mapped[list] = mapped_column(JSON, nullable=False, default=list)


class KnowledgeEntity(Base, TimestampMixin):
    """A real named entity extracted from ingested text."""

    __tablename__ = "knowledge_entities"
    __table_args__ = (
        UniqueConstraint("workspace_id", "kind", "name_normalized", name="uq_entity_workspace_kind_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(60), nullable=False, default="concept", index=True)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    name_normalized: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    # How often this entity was really extracted across documents.
    mention_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class KnowledgeRelationship(Base, TimestampMixin):
    """A real relationship extracted between two entities."""

    __tablename__ = "knowledge_relationships"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "source_entity_id", "target_entity_id", "relation",
            name="uq_relationship_triple",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_entities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_entities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    relation: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("document_chunks.id", ondelete="SET NULL"), nullable=True
    )
