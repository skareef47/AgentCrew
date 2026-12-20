"""Phase 4 tests: channels, DMs, messages, threads, reactions, read receipts, WebSockets."""
import uuid

import pytest


def ws_url(ws_id):
    return f"/api/v1/workspaces/{ws_id}"


async def make_workspace(client, name="Comm WS"):
    r = await client.post("/api/v1/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def _add_second_user(client, ws_id, db_engine):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.models.workspace import User, WorkspaceMember, WorkspaceRole

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user = User(external_id="second-user", email="second@x.com", display_name="Second")
        db.add(user)
        await db.flush()
        db.add(
            WorkspaceMember(
                workspace_id=uuid.UUID(ws_id), user_id=user.id, role=WorkspaceRole.MEMBER
            )
        )
        await db.commit()
        await db.refresh(user)
        return str(user.id)


async def make_channel(client, ws_id, **overrides):
    payload = {"name": "general"}
    payload.update(overrides)
    r = await client.post(f"{ws_url(ws_id)}/channels", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def test_channel_crud_and_membership(client):
    ws = await make_workspace(client)
    base = ws_url(ws["id"])

    channel = await make_channel(client, ws["id"], name="announcements")
    assert channel["slug"] == "announcements"
    assert channel["kind"] == "channel"
    assert len(channel["member_ids"]) == 1  # creator auto-joined as admin

    listing = await client.get(f"{base}/channels")
    assert listing.status_code == 200
    assert [c["id"] for c in listing.json()] == [channel["id"]]

    got = await client.get(f"{base}/channels/{channel['id']}")
    assert got.status_code == 200
    assert got.json()["name"] == "announcements"

    updated = await client.patch(
        f"{base}/channels/{channel['id']}", json={"topic": "Company news"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["topic"] == "Company news"

    members = await client.get(f"{base}/conversations/{channel['id']}/members")
    assert members.status_code == 200
    assert len(members.json()) == 1
    assert members.json()[0]["role"] == "admin"

    joined_again = await client.post(f"{base}/channels/{channel['id']}/join")
    assert joined_again.status_code == 200  # idempotent


async def test_private_channel_hidden_from_non_members(client, db_engine):
    ws = await make_workspace(client, "Priv WS")
    base = ws_url(ws["id"])
    second_id = await _add_second_user(client, ws["id"], db_engine)

    private = await make_channel(
        client, ws["id"], name="secrets", visibility="private"
    )

    # Creator can read it; a non-member workspace user cannot join/read.
    assert (await client.get(f"{base}/channels/{private['id']}")).status_code == 200

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.models.workspace import User
    from app.services import communication_service as svc

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        second = await db.get(User, uuid.UUID(second_id))
        # Joining a private channel is forbidden.
        with pytest.raises(Exception) as exc:
            await svc.join_channel(db, uuid.UUID(ws["id"]), second, uuid.UUID(private["id"]))
        assert exc.value.status_code == 403
        # Reading a private channel as non-member is forbidden.
        with pytest.raises(Exception) as exc2:
            await svc.get_channel(db, uuid.UUID(ws["id"]), second, uuid.UUID(private["id"]))
        assert exc2.value.status_code == 403
        # Listing channels only shows public ones to non-members.
        channels = await svc.list_channels(db, uuid.UUID(ws["id"]), second)
        assert private["id"] not in [str(c.id) for c in channels]


async def test_dm_create_idempotent_and_group(client, db_engine):
    ws = await make_workspace(client, "DM WS")
    base = ws_url(ws["id"])
    second_id = await _add_second_user(client, ws["id"], db_engine)

    dm1 = await client.post(f"{base}/conversations/dm", json={"user_id": second_id})
    assert dm1.status_code == 201, dm1.text
    dm1 = dm1.json()
    assert dm1["kind"] == "dm"
    assert set(dm1["member_ids"]) == {dm1["created_by_id"], second_id}

    dm2 = await client.post(f"{base}/conversations/dm", json={"user_id": second_id})
    assert dm2.status_code == 201
    assert dm2.json()["id"] == dm1["id"]  # same conversation reused

    self_dm = await client.post(
        f"{base}/conversations/dm", json={"user_id": dm1["created_by_id"]}
    )
    assert self_dm.status_code == 400

    group = await client.post(
        f"{base}/conversations/group",
        json={"name": "Trio", "member_ids": [second_id, dm1["created_by_id"]]},
    )
    assert group.status_code == 201, group.text
    assert group.json()["kind"] == "group"

    mine = await client.get(f"{base}/conversations")
    assert mine.status_code == 200
    ids = {c["id"] for c in mine.json()}
    assert dm1["id"] in ids and group.json()["id"] in ids


async def test_messages_threads_pins_reactions(client):
    ws = await make_workspace(client, "Msg WS")
    base = ws_url(ws["id"])
    channel = await make_channel(client, ws["id"])
    conv = channel["id"]

    r = await client.post(f"{base}/conversations/{conv}/messages", json={"body": "hello world"})
    assert r.status_code == 201, r.text
    msg = r.json()
    assert msg["body"] == "hello world"
    # Timestamps are UTC and say so, so a browser in IST (+5:30) renders
    # them in local time instead of reading UTC as local.
    assert msg["created_at"].endswith(("Z", "+00:00")), msg["created_at"]
    from datetime import datetime, timedelta, timezone

    created = datetime.fromisoformat(msg["created_at"].replace("Z", "+00:00"))
    ist = created.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert abs((datetime.now(timezone.utc) - created).total_seconds()) < 120
    assert ist.utcoffset() == timedelta(hours=5, minutes=30)

    empty = await client.post(f"{base}/conversations/{conv}/messages", json={"body": "   "})
    assert empty.status_code == 400

    # Thread reply
    reply = await client.post(
        f"{base}/conversations/{conv}/messages",
        json={"body": "reply!", "parent_id": msg["id"]},
    )
    assert reply.status_code == 201, reply.text
    assert reply.json()["parent_id"] == msg["id"]

    # Reply to a reply is rejected
    nested = await client.post(
        f"{base}/conversations/{conv}/messages",
        json={"body": "nested", "parent_id": reply.json()["id"]},
    )
    assert nested.status_code == 400

    thread = await client.get(f"{base}/conversations/{conv}/messages/{msg['id']}/thread")
    assert thread.status_code == 200
    assert [m["body"] for m in thread.json()] == ["reply!"]

    # The channel listing carries the real reply count for the root message.
    with_count = await client.get(f"{base}/conversations/{conv}/messages")
    assert with_count.json()[0]["reply_count"] == 1

    listing = await client.get(
        f"{base}/conversations/{conv}/messages",
        headers={},
    )
    assert listing.status_code == 200
    assert listing.headers.get("x-total-count") == "1"  # top-level only
    assert listing.json()[0]["id"] == msg["id"]
    assert listing.json()[0]["reply_count"] == 1

    # Edit
    edited = await client.patch(
        f"{base}/conversations/{conv}/messages/{msg['id']}", json={"body": "hello edited"}
    )
    assert edited.status_code == 200
    assert edited.json()["edited_at"] is not None

    # Pin / unpin
    pinned = await client.post(f"{base}/conversations/{conv}/messages/{msg['id']}/pin")
    assert pinned.status_code == 200
    assert pinned.json()["pinned_at"] is not None

    pinned_list = await client.get(f"{base}/conversations/{conv}/messages/pinned")
    assert pinned_list.status_code == 200
    assert [m["id"] for m in pinned_list.json()] == [msg["id"]]

    unpinned = await client.post(f"{base}/conversations/{conv}/messages/{msg['id']}/unpin")
    assert unpinned.status_code == 200
    assert unpinned.json()["pinned_at"] is None

    # Reactions
    reaction = await client.post(
        f"{base}/conversations/{conv}/messages/{msg['id']}/reactions", json={"emoji": "👍"}
    )
    assert reaction.status_code == 201, reaction.text

    dup = await client.post(
        f"{base}/conversations/{conv}/messages/{msg['id']}/reactions", json={"emoji": "👍"}
    )
    assert dup.status_code == 409

    removed = await client.request(
        "DELETE",
        f"{base}/conversations/{conv}/messages/{msg['id']}/reactions",
        json={"emoji": "👍"},
    )
    assert removed.status_code == 204

    # Attachments-only message is allowed
    att = await client.post(
        f"{base}/conversations/{conv}/messages",
        json={"attachments": [{"name": "photo.png", "url": "https://x/y.png"}]},
    )
    assert att.status_code == 201, att.text

    # Delete (soft)
    deleted = await client.delete(f"{base}/conversations/{conv}/messages/{msg['id']}")
    assert deleted.status_code == 204
    gone = await client.get(f"{base}/conversations/{conv}/messages/{msg['id']}")
    assert gone.status_code == 404


async def test_read_receipts_and_unread(client, db_engine):
    ws = await make_workspace(client, "Read WS")
    base = ws_url(ws["id"])
    channel = await make_channel(client, ws["id"])
    conv = channel["id"]

    msg = (await client.post(f"{base}/conversations/{conv}/messages", json={"body": "hi"})).json()

    # Own messages never count as unread for the author.
    unread = await client.get(f"{base}/conversations/{conv}/unread-count")
    assert unread.json()["unread_count"] == 0

    second_id = await _add_second_user(client, ws["id"], db_engine)
    await client.post(f"{base}/conversations/{conv}/members", json={"user_ids": [second_id]})

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.models.workspace import User
    from app.services import communication_service as svc

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        second = await db.get(User, uuid.UUID(second_id))
        count = await svc.unread_count(db, uuid.UUID(ws["id"]), second, uuid.UUID(conv))
        assert count == 1
        member = await svc.mark_read(
            db, uuid.UUID(ws["id"]), second, uuid.UUID(conv), uuid.UUID(msg["id"])
        )
        assert str(member.last_read_message_id) == msg["id"]
        count_after = await svc.unread_count(db, uuid.UUID(ws["id"]), second, uuid.UUID(conv))
        assert count_after == 0


async def test_cross_workspace_conversation_isolation(client):
    ws_a = await make_workspace(client, "Iso A")
    ws_b = await make_workspace(client, "Iso B")
    channel = await make_channel(client, ws_a["id"])
    msg = (
        await client.post(
            f"{ws_url(ws_a['id'])}/conversations/{channel['id']}/messages",
            json={"body": "secret"},
        )
    ).json()

    # Same user is manager of both workspaces, but IDs must not resolve across.
    wrong_ws = await client.get(
        f"/api/v1/workspaces/{ws_b['id']}/conversations/{channel['id']}/messages"
    )
    assert wrong_ws.status_code == 404

    wrong_msg = await client.get(
        f"/api/v1/workspaces/{ws_b['id']}/conversations/{channel['id']}/messages/{msg['id']}"
    )
    assert wrong_msg.status_code == 404


async def test_archive_channel_manager_only(client, db_engine):
    ws = await make_workspace(client, "Archive WS")
    base = ws_url(ws["id"])
    second_id = await _add_second_user(client, ws["id"], db_engine)
    channel = await make_channel(client, ws["id"], member_ids=[second_id])
    await client.post(f"{base}/channels/{channel['id']}/join")  # no-op for creator

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.models.workspace import User
    from app.services import communication_service as svc

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        second = await db.get(User, uuid.UUID(second_id))
        with pytest.raises(Exception) as exc:
            await svc.archive_channel(db, uuid.UUID(ws["id"]), second, uuid.UUID(channel["id"]))
        assert exc.value.status_code == 403

    archived = await client.post(f"{base}/channels/{channel['id']}/archive")
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived_at"] is not None

    # Posting to an archived channel is forbidden.
    post = await client.post(
        f"{base}/conversations/{channel['id']}/messages", json={"body": "too late"}
    )
    assert post.status_code == 403


async def test_websocket_connect_and_typing(client, db_engine):
    """Live WebSocket test: real uvicorn server + real socket connection.

    Verifies handshake auth/membership, the connected event, ping/pong,
    typing broadcast, and presence going offline after disconnect.
    """
    import asyncio
    import json
    import socket

    import uvicorn
    import websockets

    from app.main import app
    from app.websockets import presence

    ws = await make_workspace(client, "WS Live")
    channel = await make_channel(client, ws["id"])
    members = (
        await client.get(f"{ws_url(ws['id'])}/conversations/{channel['id']}/members")
    ).json()
    dev_id = members[0]["user_id"]

    # Pick a free port up front: uvicorn does not expose the bound port
    # consistently across versions.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started, "uvicorn test server did not start"
        uri = (
            f"ws://127.0.0.1:{port}/api/v1/workspaces/{ws['id']}/ws"
            f"?conversation_id={channel['id']}"
        )
        async def next_event(socket, want_type=None, timeout=5):
            """Read events until one matches want_type (order-independent)."""
            deadline = asyncio.get_event_loop().time() + timeout
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                assert remaining > 0, f"timed out waiting for event type={want_type}"
                event = json.loads(await asyncio.wait_for(socket.recv(), timeout=remaining))
                if want_type is None or event.get("type") == want_type:
                    return event

        async with websockets.connect(uri) as socket:
            connected = await next_event(socket, want_type="connected")
            assert connected["type"] == "connected"
            assert connected["user_id"] == dev_id
            assert await presence.is_online(ws["id"], dev_id)

            await socket.send(json.dumps({"type": "ping"}))
            pong = await next_event(socket, want_type="pong")
            assert pong["type"] == "pong"

            await socket.send(
                json.dumps(
                    {"type": "typing", "conversation_id": channel["id"], "is_typing": True}
                )
            )
            event = await next_event(socket, want_type="presence")
            assert event["action"] == "typing"
            assert event["is_typing"] is True
            assert dev_id in event["typing_user_ids"]

        # After disconnect the user is marked offline (first connection closed).
        for _ in range(20):
            if not await presence.is_online(ws["id"], dev_id):
                break
            await asyncio.sleep(0.1)
        assert not await presence.is_online(ws["id"], dev_id)
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=10)
        except asyncio.TimeoutError:
            task.cancel()


async def test_dm_with_an_agent_is_allowed_but_a_stranger_is_not(client, db_engine):
    """An agent's system user is not a workspace member, yet a personal DM
    with the agent must work; an unrelated user is still refused."""
    from tests.test_agents import make_agent

    ws = await make_workspace(client, "Agent DM WS")
    base = ws_url(ws["id"])
    agent = await make_agent(client, ws["id"], name="Helper")

    dm = await client.post(f"{base}/conversations/dm", json={"user_id": agent["system_user_id"]})
    assert dm.status_code == 201, dm.text
    assert dm.json()["kind"] == "dm"

    stranger = await client.post(
        f"{base}/conversations/dm", json={"user_id": str(uuid.uuid4())}
    )
    assert stranger.status_code == 400, stranger.text


async def test_agent_answers_plain_messages_in_its_dm(client):
    """A 1:1 DM with an agent is a personal chat: no tag needed."""
    import asyncio

    from app.agents.llm import FakeLLMClient, set_fake_llm_client
    from tests.test_agents import make_agent, result

    ws = await make_workspace(client, "Agent Chat WS")
    base = ws_url(ws["id"])
    agent = await make_agent(client, ws["id"], name="Helper")
    dm = (await client.post(f"{base}/conversations/dm", json={"user_id": agent["system_user_id"]})).json()
    set_fake_llm_client(FakeLLMClient([result("Happy to help!")]))

    r = await client.post(
        f"{base}/conversations/{dm['id']}/messages", json={"body": "hi there"}
    )
    assert r.status_code == 201, r.text
    root_id = r.json()["id"]

    runs = []
    for _ in range(100):
        runs = (await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")).json()
        if runs and runs[0]["status"] in ("succeeded", "failed"):
            break
        await asyncio.sleep(0.1)
    assert [x["agent_id"] for x in runs] == [agent["id"]]
    assert runs[0]["status"] == "succeeded"

    thread = (await client.get(f"{base}/conversations/{dm['id']}/messages/{root_id}/thread")).json()
    assert [m["body"] for m in thread] == ["Happy to help!"]
    set_fake_llm_client(None)
