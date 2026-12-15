"""Phase 2 tests: workspace CRUD, Manager/Member rules, isolation, invitations."""

import uuid

import pytest

from app.models.workspace import WorkspaceRole


def ws_payload(name="Acme"):
    return {"name": name}


async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200
    assert r.json()["phase"] == 11


async def test_create_and_list_workspace(client):
    r = await client.post("/api/v1/workspaces", json=ws_payload())
    assert r.status_code == 201, r.text
    ws = r.json()
    assert ws["name"] == "Acme"
    assert ws["slug"] == "acme"

    r2 = await client.get("/api/v1/workspaces")
    assert r2.status_code == 200
    assert [w["id"] for w in r2.json()] == [ws["id"]]


async def test_creator_is_manager(client):
    r = await client.post("/api/v1/workspaces", json=ws_payload())
    ws_id = r.json()["id"]
    members = (await client.get(f"/api/v1/workspaces/{ws_id}/members")).json()
    assert len(members) == 1
    assert members[0]["role"] == "manager"


async def test_manager_can_update_and_member_view(client, db_engine):
    ws = (await client.post("/api/v1/workspaces", json=ws_payload())).json()

    # Manager updates name/settings.
    r = await client.patch(f"/api/v1/workspaces/{ws['id']}", json={"name": "Acme 2", "settings": {"tz": "UTC"}})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Acme 2"

    # Preferences: any member can update own.
    pref = await client.patch(
        f"/api/v1/workspaces/{ws['id']}/members/me/preferences",
        json={"preferences": {"theme": "dark"}},
    )
    assert pref.status_code == 200
    assert pref.json()["preferences"]["theme"] == "dark"


async def test_soft_delete_blocks_access(client):
    ws = (await client.post("/api/v1/workspaces", json=ws_payload())).json()
    d = await client.delete(f"/api/v1/workspaces/{ws['id']}")
    assert d.status_code == 204

    g = await client.get(f"/api/v1/workspaces/{ws['id']}")
    assert g.status_code == 404

    listing = (await client.get("/api/v1/workspaces")).json()
    assert ws["id"] not in [w["id"] for w in listing]


async def test_unknown_workspace_404(client):
    r = await client.get(f"/api/v1/workspaces/{uuid.uuid4()}")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


async def test_invitation_flow(client):
    ws = (await client.post("/api/v1/workspaces", json=ws_payload())).json()

    inv = await client.post(
        f"/api/v1/workspaces/{ws['id']}/invitations",
        json={"email": "teammate@example.com", "role": "member"},
    )
    assert inv.status_code == 201, inv.text
    assert inv.json()["email"] == "teammate@example.com"
    # Token is returned exactly once, on creation, so the Manager can share it.
    assert inv.json()["token"]


async def test_activity_recorded(client):
    ws = (await client.post("/api/v1/workspaces", json=ws_payload())).json()
    acts = (await client.get(f"/api/v1/workspaces/{ws['id']}/activity")).json()
    actions = [a["action"] for a in acts]
    assert "workspace.created" in actions


async def test_slug_uniqueness(client):
    a = (await client.post("/api/v1/workspaces", json={"name": "Acme"})).json()
    b = (await client.post("/api/v1/workspaces", json={"name": "Acme"})).json()
    assert a["slug"] != b["slug"]


async def test_validation_error_format(client):
    r = await client.post("/api/v1/workspaces", json={"name": ""})
    assert r.status_code == 422
    assert "error" in r.json()


async def test_member_role_gate_service_level(db_engine):
    """Direct service check: a Member cannot update workspace; a Manager can."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.models.workspace import User, WorkspaceMember
    from app.services import workspace_service as svc
    from app.schemas.workspace import WorkspaceCreate, WorkspaceUpdate
    from app.core.errors import AppError
    from app.models.workspace import WorkspaceRole

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        owner = User(external_id="owner-1", email="owner@x.com", display_name="Owner")
        other = User(external_id="other-1", email="other@x.com", display_name="Other")
        db.add_all([owner, other])
        await db.commit()
        await db.refresh(owner)
        await db.refresh(other)

        ws = await svc.create_workspace(db, owner, WorkspaceCreate(name="Gate WS"))
        # Add 'other' as Member directly.
        db.add(WorkspaceMember(workspace_id=ws.id, user_id=other.id, role=WorkspaceRole.MEMBER))
        await db.commit()

        with pytest.raises(AppError) as exc:
            await svc.update_workspace(db, ws.id, other, WorkspaceUpdate(name="Hijack"))
        assert exc.value.status_code == 403

        updated = await svc.update_workspace(db, ws.id, owner, WorkspaceUpdate(name="Renamed"))
        assert updated.name == "Renamed"


async def test_workspace_isolation_service_level(db_engine):
    """A user who is not a member of workspace B cannot access it via workspace A."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.errors import AppError
    from app.models.workspace import User
    from app.services import workspace_service as svc
    from app.schemas.workspace import WorkspaceCreate

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        a_user = User(external_id="a-1", email="a@x.com", display_name="A")
        b_user = User(external_id="b-1", email="b@x.com", display_name="B")
        db.add_all([a_user, b_user])
        await db.commit()
        await db.refresh(a_user)
        await db.refresh(b_user)

        ws_a = await svc.create_workspace(db, a_user, WorkspaceCreate(name="WS A"))
        ws_b = await svc.create_workspace(db, b_user, WorkspaceCreate(name="WS B"))

        with pytest.raises(AppError) as exc:
            await svc.get_workspace_for_member(db, ws_b.id, a_user)
        assert exc.value.status_code == 403

        own = await svc.get_workspace_for_member(db, ws_a.id, a_user)
        assert own[0].id == ws_a.id


async def test_invitation_accept_service_level(db_engine):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.models.workspace import User, WorkspaceRole
    from app.services import workspace_service as svc
    from app.schemas.workspace import WorkspaceCreate

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        manager = User(external_id="mgr-1", email="mgr@x.com", display_name="Mgr")
        joiner = User(external_id="join-1", email="join@x.com", display_name="Joiner")
        db.add_all([manager, joiner])
        await db.commit()
        await db.refresh(manager)
        await db.refresh(joiner)

        ws = await svc.create_workspace(db, manager, WorkspaceCreate(name="Invite WS"))
        invitation = await svc.create_invitation(db, ws.id, manager, "join@x.com", WorkspaceRole.MEMBER)

        workspace, membership = await svc.accept_invitation(db, joiner, invitation.token)
        assert workspace.id == ws.id
        assert membership.role == WorkspaceRole.MEMBER

        # Second accept of same token must fail.
        from app.core.errors import AppError

        with pytest.raises(AppError):
            await svc.accept_invitation(db, joiner, invitation.token)
