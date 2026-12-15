"""Knowledge graph extraction (Phase 6).

Entities and relationships come from an LLM call per chunk, validated
strictly against the chunk text that was actually ingested. Malformed or
invented output is discarded, never counted. Every stored node/edge is
traceable to a real document and chunk.

If no chat LLM is configured, extraction is skipped and reported — the
document still keeps its real text and chunks.
"""
from __future__ import annotations

import json
import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.llm import ChatMessage, LLMError, LLMNotConfigured, get_llm_client
from app.core.config import get_settings
from app.database.base import utcnow
from app.models.knowledge import (
    Document,
    DocumentChunk,
    KnowledgeEntity,
    KnowledgeRelationship,
)

GRAPH_PROMPT = """Extract a knowledge graph from the SOURCE TEXT below.
Return ONLY JSON, no prose:
{"entities": [{"name": "...", "kind": "person|organization|product|project|concept|technology|location|event|metric", "description": "one sentence"}],
 "relationships": [{"source": "<entity name>", "relation": "short verb phrase", "target": "<entity name>", "description": "optional"}]}
Rules: only facts stated in the text; use exact names from the text; no
duplicates; at most 20 entities and 25 relationships. If the text has no
meaningful entities, return {"entities": [], "relationships": []}."""

_ENTITY_KINDS = {
    "person", "organization", "product", "project", "concept",
    "technology", "location", "event", "metric", "document", "team", "role",
}


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _parse_graph_json(text: str) -> dict:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("graph response was not a JSON object")
    return data


def validate_graph(data: dict, source_text: str) -> tuple[list[dict], list[dict], list[str]]:
    """Keep only grounded entities/relationships. Returns (entities, rels, issues)."""
    issues: list[str] = []
    lowered_source = (source_text or "").lower()

    raw_entities = data.get("entities")
    if not isinstance(raw_entities, list):
        raise ValueError("graph response has no entities list")

    entities: list[dict] = []
    seen: set[str] = set()
    for item in raw_entities[:40]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        kind = str(item.get("kind") or "concept").strip().lower()
        description = str(item.get("description") or "").strip()[:2000]
        if not name or len(name) > 300:
            continue
        if kind not in _ENTITY_KINDS:
            kind = "concept"
        if name.lower() not in lowered_source:
            issues.append(f"dropped entity not present in source text: {name!r}")
            continue
        key = normalize_name(name)
        if key in seen:
            continue
        seen.add(key)
        entities.append({"name": name, "kind": kind, "description": description})

    valid_names = {normalize_name(e["name"]) for e in entities}
    raw_relationships = data.get("relationships")
    relationships: list[dict] = []
    rel_seen: set[tuple[str, str, str]] = set()
    if isinstance(raw_relationships, list):
        for item in raw_relationships[:50]:
            if not isinstance(item, dict):
                continue
            source = normalize_name(str(item.get("source") or ""))
            target = normalize_name(str(item.get("target") or ""))
            relation = re.sub(r"\s+", " ", str(item.get("relation") or "").strip())[:120]
            description = str(item.get("description") or "").strip()[:2000]
            if not source or not target or not relation:
                continue
            if source == target:
                continue
            if source not in valid_names or target not in valid_names:
                issues.append(f"dropped relationship with unknown endpoint: {source!r} -> {target!r}")
                continue
            key = (source, relation.lower(), target)
            if key in rel_seen:
                continue
            rel_seen.add(key)
            relationships.append(
                {"source": source, "target": target, "relation": relation, "description": description}
            )
    return entities, relationships, issues


async def _upsert_entity(
    db: AsyncSession, workspace_id: uuid.UUID, entity: dict, existing: dict[str, KnowledgeEntity]
) -> tuple[KnowledgeEntity, bool]:
    key = normalize_name(entity["name"])
    row = existing.get(key)
    if row is None:
        row = KnowledgeEntity(
            workspace_id=workspace_id,
            kind=entity["kind"],
            name=entity["name"],
            name_normalized=key,
            description=entity["description"],
            mention_count=1,
        )
        db.add(row)
        await db.flush()
        existing[key] = row
        return row, True
    row.mention_count += 1
    if entity["description"] and not row.description:
        row.description = entity["description"]
    return row, False


async def extract_graph_for_document(db: AsyncSession, document: Document) -> dict:
    """Run graph extraction over the document's real chunks.

    Returns a report with real counts and any issues. Never raises for
    provider problems — those are reported to the caller.
    """
    settings = get_settings()
    result = await db.execute(
        select(DocumentChunk)
        .where(DocumentChunk.document_id == document.id)
        .order_by(DocumentChunk.index.asc())
    )
    chunks = list(result.scalars().all())
    if not chunks:
        return {"status": "skipped", "reason": "document has no text chunks", "entities": 0, "relationships": 0}

    client = get_llm_client()
    cap = max(1, settings.knowledge_graph_max_chunks)
    selected = chunks[:cap]
    issues: list[str] = []
    created_entities = 0
    created_relationships = 0
    processed = 0

    for chunk in selected:
        messages = [
            ChatMessage(role="system", content=GRAPH_PROMPT),
            ChatMessage(role="user", content=f"SOURCE TEXT:\n{chunk.text}"),
        ]
        try:
            chat = await client.chat(messages, temperature=0.0, max_tokens=1500)
            data = _parse_graph_json(chat.message.content or "")
            entities, relationships, chunk_issues = validate_graph(data, chunk.text)
        except LLMNotConfigured as exc:
            return {
                "status": "unavailable",
                "reason": str(exc),
                "entities": created_entities,
                "relationships": created_relationships,
                "chunks_processed": processed,
            }
        except (LLMError, ValueError, json.JSONDecodeError) as exc:
            issues.append(f"chunk {chunk.index}: {type(exc).__name__}: {exc}")
            continue
        issues.extend(chunk_issues)
        processed += 1

        existing_result = await db.execute(
            select(KnowledgeEntity).where(KnowledgeEntity.workspace_id == document.workspace_id)
        )
        existing: dict[str, KnowledgeEntity] = {
            row.name_normalized: row for row in existing_result.scalars().all()
        }

        for entity in entities:
            _row, is_new = await _upsert_entity(db, document.workspace_id, entity, existing)
            if is_new:
                created_entities += 1

        for relationship in relationships:
            source_row = existing.get(relationship["source"])
            target_row = existing.get(relationship["target"])
            if source_row is None or target_row is None:
                continue
            if source_row.id == target_row.id:
                continue
            duplicate = await db.execute(
                select(KnowledgeRelationship.id).where(
                    KnowledgeRelationship.workspace_id == document.workspace_id,
                    KnowledgeRelationship.source_entity_id == source_row.id,
                    KnowledgeRelationship.target_entity_id == target_row.id,
                    KnowledgeRelationship.relation == relationship["relation"],
                )
            )
            if duplicate.scalar_one_or_none() is not None:
                continue
            db.add(
                KnowledgeRelationship(
                    workspace_id=document.workspace_id,
                    source_entity_id=source_row.id,
                    target_entity_id=target_row.id,
                    relation=relationship["relation"],
                    description=relationship["description"],
                    document_id=document.id,
                    chunk_id=chunk.id,
                )
            )
            created_relationships += 1
        await db.commit()

    return {
        "status": "ok" if processed else "failed",
        "entities": created_entities,
        "relationships": created_relationships,
        "chunks_processed": processed,
        "issues": issues[:20],
        "total_chunks": len(chunks),
        "max_chunks": cap,
    }


async def graph_counts(db: AsyncSession, workspace_id: uuid.UUID) -> dict:
    """Real row counts — the API reports these, never invented numbers."""
    from sqlalchemy import func

    entities = (
        await db.execute(
            select(func.count(KnowledgeEntity.id)).where(KnowledgeEntity.workspace_id == workspace_id)
        )
    ).scalar_one()
    relationships = (
        await db.execute(
            select(func.count(KnowledgeRelationship.id)).where(
                KnowledgeRelationship.workspace_id == workspace_id
            )
        )
    ).scalar_one()
    kinds_result = await db.execute(
        select(KnowledgeEntity.kind, func.count(KnowledgeEntity.id))
        .where(KnowledgeEntity.workspace_id == workspace_id)
        .group_by(KnowledgeEntity.kind)
    )
    return {
        "entities": entities,
        "relationships": relationships,
        "by_kind": {kind: count for kind, count in kinds_result.all()},
    }
