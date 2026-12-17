"""Company-policy store for the assistant chat: scoped uploads, any non-video
file, isolation from the general Brain, and retrieval grounding.

Real bytes go through the real storage + pipeline; the fake LLM/embedder is
injected only at the provider boundary.
"""
import json

import pytest

from app.agents.llm import ChatMessage, ChatResult, FakeLLMClient, set_fake_llm_client
from app.company_brain.embeddings import FakeEmbeddingClient, set_fake_embedder

from tests.test_knowledge import llm_result, make_workspace, upload, wait_for_document


@pytest.fixture(autouse=True)
def _clear_fakes():
    yield
    set_fake_llm_client(None)
    set_fake_embedder(None)


@pytest.fixture(autouse=True)
def _isolate_llm_env(monkeypatch):
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "")
    monkeypatch.setattr(settings, "llm_model", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "subchat_llm_api_key", "")
    monkeypatch.setattr(settings, "subchat_llm_base_url", "")
    monkeypatch.setattr(settings, "subchat_llm_model", "")
    monkeypatch.setattr(settings, "embedding_base_url", "")
    monkeypatch.setattr(settings, "embedding_model", "")
    monkeypatch.setattr(settings, "embedding_api_key", "")
    yield


async def upload_policy(client, ws_id, filename, content, content_type="text/plain"):
    if isinstance(content, str):
        content = content.encode("utf-8")
    return await client.post(
        f"/api/v1/workspaces/{ws_id}/documents",
        files={"file": (filename, content, content_type)},
        data={"scope": "policy"},
    )


async def test_policy_text_upload_is_listed_in_policy_scope_only(client):
    ws = await make_workspace(client)
    r = await upload_policy(
        client, ws["id"], "leave.md", "Leave policy: 18 paid days and 10 sick days a year.", "text/markdown"
    )
    assert r.status_code == 202, r.text
    final = await wait_for_document(client, ws["id"], r.json()["id"])
    assert final["status"] == "ready"

    policy = await client.get(f"/api/v1/workspaces/{ws['id']}/brain/policy/documents")
    assert policy.status_code == 200, policy.text
    assert policy.headers["X-Total-Count"] == "1"
    assert policy.json()[0]["original_filename"] == "leave.md"

    general = await client.get(f"/api/v1/workspaces/{ws['id']}/documents")
    assert general.headers["X-Total-Count"] == "0"


async def test_policy_accepts_any_non_video_file(client):
    ws = await make_workspace(client)
    # An image is not text-extractable but is stored and downloadable.
    r = await upload_policy(client, ws["id"], "logo.png", b"\x89PNG\r\n\x1a\n", "image/png")
    assert r.status_code == 202, r.text
    final = await wait_for_document(client, ws["id"], r.json()["id"])
    assert final["status"] == "ready"
    assert "not searchable by content" in final["error"]

    download = await client.get(f"/api/v1/workspaces/{ws['id']}/documents/{final['id']}/download")
    assert download.status_code == 200
    assert download.content == b"\x89PNG\r\n\x1a\n"


async def test_policy_rejects_video(client):
    ws = await make_workspace(client)
    r = await upload_policy(client, ws["id"], "demo.mp4", b"\x00\x00\x00\x18ftypmp42", "video/mp4")
    assert r.status_code == 400, r.text
    assert "Video" in r.json()["error"]["message"]


async def test_general_brain_does_not_see_policy_and_search_is_scoped(client, db_engine):
    import uuid

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.models.knowledge import BrainScope
    from app.models.workspace import User
    from app.services import knowledge_service

    ws = await make_workspace(client)
    set_fake_embedder(FakeEmbeddingClient())

    policy_doc = await upload_policy(
        client, ws["id"], "refunds.txt", "Refund policy: refunds within 30 days of purchase."
    )
    await wait_for_document(client, ws["id"], policy_doc.json()["id"])
    general_doc = await upload(client, ws["id"], "notes.txt", "Refund chatter in a general note.")
    await wait_for_document(client, ws["id"], general_doc.json()["id"])

    # Default search (general scope) never returns the policy document.
    general = await client.get(f"/api/v1/workspaces/{ws['id']}/brain/search", params={"q": "refund"})
    titles = {item["document_title"] for item in general.json()["results"]}
    assert "notes.txt" in titles
    assert "refunds.txt" not in titles

    # The assistant's retrieval (POLICY scope) sees only policy documents.
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        owner = (await db.execute(select(User))).scalars().first()
        policy_hits = await knowledge_service.search(
            db, uuid.UUID(ws["id"]), owner, "refund", scope=BrainScope.POLICY
        )
    policy_titles = {item["document_title"] for item in policy_hits["results"]}
    assert policy_titles == {"refunds.txt"}


async def test_policy_pptx_extraction(client):
    from pptx import Presentation
    import io

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Security policy"
    slide.placeholders[1].text = "Passwords rotate every 90 days."
    buffer = io.BytesIO()
    deck.save(buffer)

    ws = await make_workspace(client)
    r = await upload_policy(
        client, ws["id"], "security.pptx", buffer.getvalue(),
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    assert r.status_code == 202, r.text
    final = await wait_for_document(client, ws["id"], r.json()["id"])
    assert final["status"] == "ready", final
    assert final["extracted_chars"] > 0

    chunks = (await client.get(f"/api/v1/workspaces/{ws['id']}/documents/{final['id']}/chunks")).json()
    joined = " ".join(c["text"] for c in chunks)
    assert "Passwords rotate every 90 days." in joined


async def test_assistant_chat_answers_from_policy_store(client):
    ws = await make_workspace(client)
    doc = await upload_policy(
        client, ws["id"], "it.txt", "IT policy: laptops are encrypted and backups run nightly."
    )
    await wait_for_document(client, ws["id"], doc.json()["id"])

    set_fake_llm_client(
        FakeLLMClient([llm_result("Laptops are encrypted and backups run nightly [it.txt].")])
    )
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/brain/policy/chat",
        json={
            "message": "Are our laptops encrypted?",
            "history": [
                {"role": "user", "content": "What does the IT policy cover?"},
                {"role": "assistant", "content": "Encryption and backups [it.txt]."},
            ],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "encrypted" in body["answer"]
    assert [s["document_title"] for s in body["sources"]] == ["it.txt"]


async def test_assistant_chat_without_llm_is_honest(client):
    ws = await make_workspace(client)
    # Exact policy wording so keyword retrieval finds the passage without an
    # embedding provider.
    doc = await upload_policy(client, ws["id"], "hr.txt", "HR policy: probation is 90 days.")
    await wait_for_document(client, ws["id"], doc.json()["id"])

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/brain/policy/chat",
        json={"message": "probation"},
    )
    assert r.status_code == 503, r.text
    assert "LLM" in r.json()["error"]["message"] or "configured" in r.json()["error"]["message"]


async def test_assistant_chat_with_no_matching_policy_says_so(client):
    ws = await make_workspace(client)
    doc = await upload_policy(client, ws["id"], "hr.txt", "HR policy: probation is 90 days.")
    await wait_for_document(client, ws["id"], doc.json()["id"])

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/brain/policy/chat",
        json={"message": "What is the travel reimbursement limit?"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["sources"] == []
    assert "could not find" in r.json()["answer"].lower()
