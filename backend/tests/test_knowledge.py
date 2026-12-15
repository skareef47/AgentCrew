"""Phase 6 tests: ingestion, chunking, embeddings, search, knowledge graph.

Real files are generated in-test (txt/csv/md), then parsed and chunked by the
real pipeline. Fake LLM/embedding clients are injected only at the provider
boundary; extraction, chunking, search math and graph storage all run for real.
"""
import asyncio
import io
import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm import ChatMessage, ChatResult, FakeLLMClient, set_fake_llm_client
from app.company_brain.embeddings import FakeEmbeddingClient, chunk_text, set_fake_embedder
from app.company_brain.extract import extract, is_supported
from app.models.knowledge import Document, DocumentStatus, KnowledgeEntity, KnowledgeRelationship


def llm_result(content=""):
    return ChatResult(
        message=ChatMessage(role="assistant", content=content),
        provider="fake",
        model="fake-model",
    )


async def wait_for_document(client, ws_id, doc_id, timeout=20.0):
    deadline = asyncio.get_event_loop().time() + timeout
    last = None
    while asyncio.get_event_loop().time() < deadline:
        r = await client.get(f"/api/v1/workspaces/{ws_id}/documents/{doc_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in ("ready", "failed"):
            return last
        await asyncio.sleep(0.1)
    raise AssertionError(f"document never finished: {last}")


async def make_workspace(client, name="Acme"):
    r = await client.post("/api/v1/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def upload(client, ws_id, filename, content, content_type="text/plain"):
    if isinstance(content, str):
        content = content.encode("utf-8")
    r = await client.post(
        f"/api/v1/workspaces/{ws_id}/documents",
        files={"file": (filename, content, content_type)},
        data={"title": "", "folder": "", "tags": ""},
    )
    return r


@pytest.fixture(autouse=True)
def _clear_fakes():
    yield
    set_fake_llm_client(None)
    set_fake_embedder(None)


@pytest.fixture(autouse=True)
def _isolate_llm_env(monkeypatch):
    """Never call a live provider from tests, even with a configured .env."""
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "")
    monkeypatch.setattr(settings, "llm_model", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "embedding_base_url", "")
    monkeypatch.setattr(settings, "embedding_model", "")
    monkeypatch.setattr(settings, "embedding_api_key", "")
    yield


# ---------------- unit level ----------------


def test_chunk_text_is_bounded_and_lossless():
    text = "\n\n".join(f"Paragraph {i} " + ("word " * 80) for i in range(6))
    chunks = chunk_text(text, chunk_chars=400, overlap=50)
    assert len(chunks) > 1
    assert all(len(c) <= 400 + 60 for c in chunks)  # merge allows small overshoot
    # Every paragraph's marker appears somewhere in the union of chunks.
    joined = " ".join(chunks)
    for i in range(6):
        assert f"Paragraph {i}" in joined


def test_chunk_text_empty():
    assert chunk_text("", 1000, 100) == []
    assert chunk_text("   \n\n  ", 1000, 100) == []


def test_extract_formats():
    assert is_supported("a.pdf")
    assert is_supported("notes.MD")  # case-insensitive
    assert not is_supported("image.png")

    csv_text = extract("people.csv", "text/csv", b"name,role\nAda,engineer\nLin,designer")
    assert "Ada | engineer" in csv_text.text

    md_text = extract("doc.md", "text/markdown", b"# Title\n\nBody text here.")
    assert "Body text here." in md_text.text


def test_extract_rejects_unsupported():
    from app.core.errors import AppError

    with pytest.raises(AppError):
        extract("photo.png", "image/png", b"\x89PNG")


# ---------------- upload + pipeline ----------------


async def test_upload_text_document_pipeline_without_providers(client):
    """No LLM/embeddings configured: chunks still real, status partial, honest."""
    ws = await make_workspace(client)
    content = (
        "Acme Corp builds the Orbital widget.\n\n"
        "The Orbital widget is used by the Platform team.\n\n"
        "Ada Lovelace leads the Platform team at Acme Corp."
    )
    r = await upload(client, ws["id"], "acme-notes.txt", content)
    assert r.status_code == 202, r.text
    doc = r.json()
    assert doc["status"] in ("uploaded", "extracting", "chunking", "embedding", "graphing", "ready")

    final = await wait_for_document(client, ws["id"], doc["id"])
    assert final["status"] == "ready", final
    assert final["extracted_chars"] == len(content)
    # Honest partial note: providers unconfigured.
    assert "embeddings unavailable" in final["error"]

    chunks = await client.get(f"/api/v1/workspaces/{ws['id']}/documents/{doc['id']}/chunks")
    assert chunks.status_code == 200, chunks.text
    body = chunks.json()
    assert len(body) >= 1
    assert all(item["has_embedding"] is False for item in body)
    assert "Orbital widget" in " ".join(item["text"] for item in body)


async def test_unicode_and_encoding(client):
    ws = await make_workspace(client)
    content = "Zürich office — naïve café planning, 日本語のメモ."
    r = await upload(client, ws["id"], "notes.txt", content.encode("utf-8"))
    doc = r.json()
    final = await wait_for_document(client, ws["id"], doc["id"])
    assert final["status"] == "ready"
    chunks = (await client.get(f"/api/v1/workspaces/{ws['id']}/documents/{doc['id']}/chunks")).json()
    assert "Zürich" in chunks[0]["text"]


async def test_empty_file_fails_clearly(client):
    ws = await make_workspace(client)
    r = await upload(client, ws["id"], "empty.txt", b"")
    assert r.status_code == 400, r.text


async def test_unsupported_type_rejected(client):
    ws = await make_workspace(client)
    r = await upload(client, ws["id"], "image.png", b"\x89PNG\x0d\x0a", "image/png")
    assert r.status_code == 400, r.text
    assert "Unsupported file type" in r.json()["error"]["message"]


async def test_blank_text_file_fails_with_reason(client):
    ws = await make_workspace(client)
    r = await upload(client, ws["id"], "blank.txt", b"   \n\n\t  \n")
    doc = r.json()
    final = await wait_for_document(client, ws["id"], doc["id"])
    assert final["status"] == "failed"
    assert "No readable text" in final["error"]


async def test_text_document_endpoint(client):
    ws = await make_workspace(client)
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/documents/text",
        json={"title": "Meeting notes", "text": "We agreed to ship the Orbital widget in June."},
    )
    assert r.status_code == 202, r.text
    final = await wait_for_document(client, ws["id"], r.json()["id"])
    assert final["status"] == "ready"
    assert final["title"] == "Meeting notes"


# ---------------- embeddings + search ----------------


async def test_embeddings_and_semantic_search(client):
    ws = await make_workspace(client)
    set_fake_embedder(FakeEmbeddingClient())

    r = await upload(
        client,
        ws["id"],
        "product.txt",
        "The Orbital widget handles orbital telemetry for satellites.\n\n"
        "Our billing system uses Stripe invoices and quarterly statements.",
    )
    final = await wait_for_document(client, ws["id"], r.json()["id"])
    assert final["status"] == "ready"
    assert "embeddings unavailable" not in final["error"]

    chunks = (await client.get(f"/api/v1/workspaces/{ws['id']}/documents/{r.json()['id']}/chunks")).json()
    assert all(item["has_embedding"] for item in chunks)

    # Semantic search ranks the telemetry chunk first for a related query.
    res = await client.get(
        f"/api/v1/workspaces/{ws['id']}/brain/search",
        params={"q": "orbital telemetry satellites", "mode": "semantic"},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["mode"] == "semantic"
    assert payload["results"], payload
    assert "orbit" in payload["results"][0]["text"].lower()
    assert payload["results"][0]["score"] > 0


async def test_keyword_search_works_without_embeddings(client):
    ws = await make_workspace(client)
    r = await upload(client, ws["id"], "policies.txt", "Refund policy: refunds within 30 days.")
    await wait_for_document(client, ws["id"], r.json()["id"])

    res = await client.get(
        f"/api/v1/workspaces/{ws['id']}/brain/search",
        params={"q": "refund policy", "mode": "auto"},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["mode"] == "keyword"
    assert "note" in payload  # explains why semantic was unavailable
    assert payload["results"] and "Refund" in payload["results"][0]["text"]


async def test_semantic_mode_without_provider_errors_clearly(client):
    ws = await make_workspace(client)
    res = await client.get(
        f"/api/v1/workspaces/{ws['id']}/brain/search",
        params={"q": "anything", "mode": "semantic"},
    )
    assert res.status_code == 400, res.text
    assert "EMBEDDING_BASE_URL" in res.json()["error"]["message"]


# ---------------- knowledge graph ----------------


async def test_knowledge_graph_from_real_text(client):
    ws = await make_workspace(client)
    set_fake_embedder(FakeEmbeddingClient())

    graph_payload = json.dumps(
        {
            "entities": [
                {"name": "Acme Corp", "kind": "organization", "description": "Builds widgets."},
                {"name": "Orbital widget", "kind": "product", "description": "Telemetry product."},
                {"name": "Platform team", "kind": "team", "description": "Owns Orbital."},
                # Not present in the source text -> must be dropped.
                {"name": "Ghost Entity", "kind": "concept", "description": "invented"},
            ],
            "relationships": [
                {"source": "Acme Corp", "relation": "builds", "target": "Orbital widget"},
                {"source": "Platform team", "relation": "owns", "target": "Orbital widget"},
                # Endpoint was dropped -> must be dropped.
                {"source": "Ghost Entity", "relation": "haunts", "target": "Acme Corp"},
            ],
        }
    )
    fake = FakeLLMClient([llm_result(graph_payload)])
    set_fake_llm_client(fake)

    r = await upload(
        client,
        ws["id"],
        "org.md",
        "Acme Corp builds the Orbital widget. The Platform team owns the Orbital widget.",
        "text/markdown",
    )
    final = await wait_for_document(client, ws["id"], r.json()["id"])
    assert final["status"] == "ready", final

    graph = await client.get(f"/api/v1/workspaces/{ws['id']}/brain/graph")
    assert graph.status_code == 200, graph.text
    payload = graph.json()

    names = {node["name"] for node in payload["nodes"]}
    assert {"Acme Corp", "Orbital widget", "Platform team"} <= names
    assert "Ghost Entity" not in names  # ungrounded entity dropped

    assert payload["counts"]["entities"] == len(payload["nodes"])
    assert payload["counts"]["relationships"] == len(payload["edges"])
    assert payload["counts"]["entities"] == 3
    assert payload["counts"]["relationships"] == 2

    relations = {(edge["relation"]) for edge in payload["edges"]}
    assert relations == {"builds", "owns"}

    # Entity detail exposes its real edges.
    entity_id = next(n["id"] for n in payload["nodes"] if n["name"] == "Acme Corp")
    detail = await client.get(f"/api/v1/workspaces/{ws['id']}/brain/entities/{entity_id}")
    assert detail.status_code == 200
    assert len(detail.json()["relationships"]) == 1


async def test_graph_stage_without_llm_is_reported(client):
    ws = await make_workspace(client)
    r = await upload(client, ws["id"], "plain.txt", "Some text about widgets and teams.")
    final = await wait_for_document(client, ws["id"], r.json()["id"])
    assert final["status"] == "ready"
    assert "graph extraction unavailable" in final["error"]

    graph = await client.get(f"/api/v1/workspaces/{ws['id']}/brain/graph")
    assert graph.json()["nodes"] == []
    assert graph.json()["counts"]["entities"] == 0


async def test_graph_dedupes_entities_across_documents(client):
    ws = await make_workspace(client)
    set_fake_embedder(FakeEmbeddingClient())
    payload = json.dumps(
        {
            "entities": [{"name": "Orbital widget", "kind": "product", "description": "A product."}],
            "relationships": [],
        }
    )
    set_fake_llm_client(FakeLLMClient([llm_result(payload), llm_result(payload)]))

    first = await upload(client, ws["id"], "a.txt", "The Orbital widget ships in June.")
    await wait_for_document(client, ws["id"], first.json()["id"])
    second = await upload(client, ws["id"], "b.txt", "The Orbital widget is popular.")
    await wait_for_document(client, ws["id"], second.json()["id"])

    graph = (await client.get(f"/api/v1/workspaces/{ws['id']}/brain/graph")).json()
    assert graph["counts"]["entities"] == 1  # one real entity, two mentions
    assert graph["nodes"][0]["mention_count"] == 2


# ---------------- lifecycle + isolation ----------------


async def test_document_lifecycle_and_download(client):
    ws = await make_workspace(client)
    r = await upload(client, ws["id"], "readme.txt", "Hello world contents.")
    doc = r.json()
    await wait_for_document(client, ws["id"], doc["id"])

    listing = await client.get(f"/api/v1/workspaces/{ws['id']}/documents")
    assert listing.status_code == 200
    assert listing.headers["X-Total-Count"] == "1"

    download = await client.get(f"/api/v1/workspaces/{ws['id']}/documents/{doc['id']}/download")
    assert download.status_code == 200
    assert b"Hello world contents." in download.content

    patched = await client.patch(
        f"/api/v1/workspaces/{ws['id']}/documents/{doc['id']}",
        json={"title": "Renamed", "tags": ["policy"]},
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Renamed"

    deleted = await client.delete(f"/api/v1/workspaces/{ws['id']}/documents/{doc['id']}")
    assert deleted.status_code == 204
    gone = await client.get(f"/api/v1/workspaces/{ws['id']}/documents/{doc['id']}")
    assert gone.status_code == 404


async def test_document_cross_workspace_isolation(client, db_engine):
    ws_a = await make_workspace(client, "Alpha")
    ws_b = await make_workspace(client, "Beta")
    r = await upload(client, ws_a["id"], "secret.txt", "Alpha confidential plans.")
    doc = r.json()
    await wait_for_document(client, ws_a["id"], doc["id"])

    # Same caller is a Manager of both workspaces, but the document id never
    # resolves under the other workspace — and search never leaks it.
    assert (await client.get(f"/api/v1/workspaces/{ws_b['id']}/documents/{doc['id']}")).status_code == 404
    assert (await client.get(f"/api/v1/workspaces/{ws_b['id']}/documents/{doc['id']}/chunks")).status_code == 404
    leaked = await client.get(
        f"/api/v1/workspaces/{ws_b['id']}/brain/search", params={"q": "confidential"}
    )
    assert leaked.status_code == 200
    assert leaked.json()["results"] == []
    assert (await client.get(f"/api/v1/workspaces/{ws_b['id']}/brain/graph")).json()["nodes"] == []


async def test_non_member_blocked(client, db_engine):
    from app.models.workspace import User, WorkspaceMember

    ws = await make_workspace(client)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        outsider = User(external_id="outsider", email="out@x.com", display_name="Out")
        db.add(outsider)
        await db.commit()
        await db.refresh(outsider)

    from app.services import knowledge_service

    async with factory() as db:
        with pytest.raises(Exception) as excinfo:
            await knowledge_service.list_documents(db, uuid.UUID(ws["id"]), outsider)
        assert getattr(excinfo.value, "status_code", None) == 403


async def test_brain_status_is_honest(client):
    ws = await make_workspace(client)
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/brain/status")
    assert r.status_code == 200
    body = r.json()
    assert body["embeddings"]["configured"] is False
    assert "EMBEDDING_BASE_URL" in body["embeddings"]["note"]
    assert body["documents"] == 0
    assert body["graph"]["entities"] == 0
    assert ".pdf" in body["supported_formats"]
