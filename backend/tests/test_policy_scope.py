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


def sse_events(text):
    events = []
    for line in text.splitlines():
        if line.startswith("data:"):
            events.append(json.loads(line[5:].strip()))
    return events


async def test_assistant_chat_stream_delivers_answer_incrementally(client):
    ws = await make_workspace(client)
    doc = await upload_policy(
        client, ws["id"], "it.txt", "IT policy: laptops are encrypted and backups run nightly."
    )
    await wait_for_document(client, ws["id"], doc.json()["id"])

    set_fake_llm_client(
        FakeLLMClient([llm_result("Laptops are encrypted and backups run nightly [it.txt].")])
    )
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/stream",
        json={"message": "Are our laptops encrypted?"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    events = sse_events(r.text)
    assert events[0]["type"] == "sources"
    assert [s["document_title"] for s in events[0]["sources"]] == ["it.txt"]
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert len(deltas) > 1  # streamed in pieces, not one blob
    final = events[-1]
    assert final["type"] == "done"
    assert final["answer"] == "".join(deltas).strip()
    assert "encrypted" in final["answer"]


async def test_assistant_chat_stream_without_llm_reports_error_event(client):
    ws = await make_workspace(client)
    doc = await upload_policy(client, ws["id"], "hr.txt", "HR policy: probation is 90 days.")
    await wait_for_document(client, ws["id"], doc.json()["id"])

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/stream",
        json={"message": "probation"},
    )
    assert r.status_code == 200, r.text
    events = sse_events(r.text)
    assert events[0]["type"] == "sources"
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == 503


async def test_assistant_chat_is_saved_per_user_and_can_be_cleared(client):
    ws = await make_workspace(client)
    doc = await upload_policy(
        client, ws["id"], "it.txt", "IT policy: laptops are encrypted and backups run nightly."
    )
    await wait_for_document(client, ws["id"], doc.json()["id"])

    empty = await client.get(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")
    assert empty.status_code == 200
    assert empty.json() == []

    set_fake_llm_client(
        FakeLLMClient([llm_result("Laptops are encrypted and backups run nightly [it.txt].")])
    )
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/brain/policy/chat",
        json={"message": "Are our laptops encrypted?"},
    )
    assert r.status_code == 200, r.text

    saved = (await client.get(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")).json()
    assert [m["role"] for m in saved] == ["user", "assistant"]
    assert saved[0]["content"] == "Are our laptops encrypted?"
    assert "encrypted" in saved[1]["content"]
    assert [s["document_title"] for s in saved[1]["sources"]] == ["it.txt"]

    # A streamed answer is saved too, as one assistant turn.
    set_fake_llm_client(FakeLLMClient([llm_result("Backups run nightly [it.txt].")]))
    stream = await client.post(
        f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/stream",
        json={"message": "When do backups run?"},
    )
    assert stream.status_code == 200, stream.text
    saved = (await client.get(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")).json()
    assert len(saved) == 4
    assert saved[-1]["role"] == "assistant"
    assert saved[-1]["content"] == "Backups run nightly [it.txt]."

    cleared = await client.delete(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")
    assert cleared.status_code == 204
    assert (await client.get(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")).json() == []


async def test_assistant_chat_history_is_not_shared_between_users(db_engine, monkeypatch):
    """Each user sees and clears only their own conversation."""
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.config import get_settings
    from app.database.session import get_db
    from app.main import app
    from app.security.identity import get_or_create_internal_user
    from app.services.auth_service import issue_access_token

    settings = get_settings()
    monkeypatch.setattr(settings, "auth_mode", "jwt")
    monkeypatch.setattr(settings, "auth_secret", "test-secret-assistant-chat")

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    import app.database.session as session_module

    monkeypatch.setattr(session_module, "async_session_factory", session_factory)
    app.dependency_overrides[get_db] = override_get_db
    try:
        async with session_factory() as db:
            owner = await get_or_create_internal_user(db, "email:owner@example.com", "owner@example.com", "Owner")
            await db.commit()
            member = await get_or_create_internal_user(db, "email:member@example.com", "member@example.com", "Member")
            await db.commit()
            owner_token, _ = issue_access_token(owner)
            member_token, _ = issue_access_token(member)

        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"Authorization": f"Bearer {owner_token}"},
        ) as owner_client, AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"Authorization": f"Bearer {member_token}"},
        ) as member_client:
            ws = (await owner_client.post("/api/v1/workspaces", json={"name": "Shared"})).json()
            invitation = await owner_client.post(
                f"/api/v1/workspaces/{ws['id']}/invitations",
                json={"email": "member@example.com", "role": "member"},
            )
            assert invitation.status_code == 201, invitation.text
            joined = await member_client.post(
                "/api/v1/workspaces/accept-invitation",
                json={"token": invitation.json()["token"]},
            )
            assert joined.status_code == 200, joined.text
            doc = await upload_policy(
                owner_client, ws["id"], "it.txt", "IT policy: laptops are encrypted."
            )
            await wait_for_document(owner_client, ws["id"], doc.json()["id"])

            set_fake_llm_client(FakeLLMClient([llm_result("Yes, encrypted [it.txt].")]))
            r = await owner_client.post(
                f"/api/v1/workspaces/{ws['id']}/brain/policy/chat",
                json={"message": "Are laptops encrypted?"},
            )
            assert r.status_code == 200, r.text

            owner_history = (await owner_client.get(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")).json()
            assert len(owner_history) == 2
            member_history = (await member_client.get(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")).json()
            assert member_history == []

            cleared = await member_client.delete(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")
            assert cleared.status_code == 204
            owner_history = (await owner_client.get(f"/api/v1/workspaces/{ws['id']}/brain/policy/chat/history")).json()
            assert len(owner_history) == 2
    finally:
        app.dependency_overrides.clear()
