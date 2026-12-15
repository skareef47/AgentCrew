"""Phase 3 tests: projects, tasks, labels, comments, history, isolation."""

import uuid

import pytest


def ws_url(ws_id):
    return f"/api/v1/workspaces/{ws_id}"


async def make_workspace(client, name="Acme"):
    r = await client.post("/api/v1/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def test_project_crud(client):
    ws = await make_workspace(client)

    created = await client.post(
        f"{ws_url(ws['id'])}/projects", json={"name": "Launch", "description": "Q1 launch"}
    )
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["name"] == "Launch"
    assert project["workspace_id"] == ws["id"]

    listing = await client.get(f"{ws_url(ws['id'])}/projects")
    assert listing.status_code == 200
    assert [p["id"] for p in listing.json()] == [project["id"]]

    updated = await client.patch(
        f"{ws_url(ws['id'])}/projects/{project['id']}", json={"name": "Launch v2"}
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Launch v2"

    deleted = await client.delete(f"{ws_url(ws['id'])}/projects/{project['id']}")
    assert deleted.status_code == 204

    gone = await client.get(f"{ws_url(ws['id'])}/projects/{project['id']}")
    assert gone.status_code == 404


async def test_task_crud_and_status_flow(client):
    ws = await make_workspace(client)
    project = (
        await client.post(f"{ws_url(ws['id'])}/projects", json={"name": "Website"})
    ).json()

    task = await client.post(
        f"{ws_url(ws['id'])}/tasks",
        json={
            "title": "Build homepage",
            "description": "Hero + pricing",
            "project_id": project["id"],
            "priority": "high",
        },
    )
    assert task.status_code == 201, task.text
    task = task.json()
    assert task["status"] == "todo"
    assert task["priority"] == "high"
    assert task["completed_at"] is None

    # Move to done -> completed_at is set.
    updated = await client.patch(
        f"{ws_url(ws['id'])}/tasks/{task['id']}", json={"status": "done"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["status"] == "done"
    assert updated.json()["completed_at"] is not None

    # Back to in_progress -> completed_at cleared.
    reopened = await client.patch(
        f"{ws_url(ws['id'])}/tasks/{task['id']}", json={"status": "in_progress"}
    )
    assert reopened.json()["completed_at"] is None

    fetched = await client.get(f"{ws_url(ws['id'])}/tasks/{task['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["title"] == "Build homepage"


async def test_task_filtering_search_pagination(client):
    ws = await make_workspace(client)
    base = ws_url(ws["id"])

    await client.post(f"{base}/tasks", json={"title": "Fix login bug", "priority": "urgent"})
    await client.post(f"{base}/tasks", json={"title": "Write docs", "priority": "low"})
    await client.post(f"{base}/tasks", json={"title": "Fix login styling", "priority": "medium", "status": "done"})

    all_tasks = await client.get(f"{base}/tasks")
    assert all_tasks.status_code == 200
    assert all_tasks.headers["X-Total-Count"] == "3"

    urgent = await client.get(f"{base}/tasks?priority=urgent")
    assert [t["title"] for t in urgent.json()] == ["Fix login bug"]

    done = await client.get(f"{base}/tasks?status=done")
    assert [t["title"] for t in done.json()] == ["Fix login styling"]

    search = await client.get(f"{base}/tasks?search=login")
    assert search.headers["X-Total-Count"] == "2"

    page = await client.get(f"{base}/tasks?limit=2&offset=0")
    assert len(page.json()) == 2
    assert page.headers["X-Total-Count"] == "3"

    by_priority = await client.get(f"{base}/tasks?sort=priority")
    priorities = [t["priority"] for t in by_priority.json()]
    assert priorities[0] == "urgent"


async def test_labels_and_task_labels(client):
    ws = await make_workspace(client)
    base = ws_url(ws["id"])

    label = await client.post(f"{base}/labels", json={"name": "bug", "color": "#e0534b"})
    assert label.status_code == 201, label.text
    label = label.json()

    dup = await client.post(f"{base}/labels", json={"name": "bug"})
    assert dup.status_code == 400

    task = (
        await client.post(
            f"{base}/tasks", json={"title": "Crash on save", "label_ids": [label["id"]]}
        )
    ).json()
    assert [x["id"] for x in task["labels"]] == [label["id"]]

    by_label = await client.get(f"{base}/tasks?label_id={label['id']}")
    assert by_label.headers["X-Total-Count"] == "1"

    # Replace labels with empty set.
    cleared = await client.post(
        f"{base}/tasks/{task['id']}/labels", json={"label_ids": []}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["labels"] == []


async def test_comments_and_history(client):
    ws = await make_workspace(client)
    base = ws_url(ws["id"])

    task = (await client.post(f"{base}/tasks", json={"title": "Comment target"})).json()

    comment = await client.post(
        f"{base}/tasks/{task['id']}/comments", json={"body": "Started working on this"}
    )
    assert comment.status_code == 201, comment.text
    comment = comment.json()

    comments = await client.get(f"{base}/tasks/{task['id']}/comments")
    assert len(comments.json()) == 1

    edited = await client.patch(
        f"{base}/tasks/{task['id']}/comments/{comment['id']}", json={"body": "Update: halfway"}
    )
    assert edited.status_code == 200
    assert edited.json()["body"] == "Update: halfway"

    deleted = await client.delete(f"{base}/tasks/{task['id']}/comments/{comment['id']}")
    assert deleted.status_code == 204

    after = await client.get(f"{base}/tasks/{task['id']}/comments")
    assert after.json() == []

    history = await client.get(f"{base}/tasks/{task['id']}/history")
    actions = [h["action"] for h in history.json()]
    assert "task.created" in actions
    assert "task.commented" in actions


async def test_delete_project_detaches_tasks(client):
    ws = await make_workspace(client)
    base = ws_url(ws["id"])

    project = (await client.post(f"{base}/projects", json={"name": "Temp"})).json()
    task = (
        await client.post(f"{base}/tasks", json={"title": "Keep me", "project_id": project["id"]})
    ).json()

    await client.delete(f"{base}/projects/{project['id']}")

    fetched = await client.get(f"{base}/tasks/{task['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["project_id"] is None


async def test_cross_workspace_isolation(client):
    """Tasks/projects created in WS-A are invisible from WS-B."""
    ws_a = await make_workspace(client, "WS A")
    ws_b = await make_workspace(client, "WS B")

    task = (await client.post(f"{ws_url(ws_a['id'])}/tasks", json={"title": "Secret A"})).json()

    # Same dev user belongs to both workspaces here, but the task id must not
    # resolve under the other workspace id (service-layer isolation).
    wrong = await client.get(f"{ws_url(ws_b['id'])}/tasks/{task['id']}")
    assert wrong.status_code == 404

    wrong_list = await client.get(f"{ws_url(ws_b['id'])}/tasks")
    assert wrong_list.json() == []


async def test_assign_requires_workspace_member(client):
    ws = await make_workspace(client)
    base = ws_url(ws["id"])
    task = (await client.post(f"{base}/tasks", json={"title": "Assign me"})).json()

    # Random user id is not a member -> 400.
    r = await client.post(
        f"{base}/tasks/{task['id']}/assign", json={"assignee_id": str(uuid.uuid4())}
    )
    assert r.status_code == 400

    # The dev user (workspace Manager) is assignable.
    members = (await client.get(f"{base}/members")).json()
    me = members[0]["user_id"]
    ok = await client.post(f"{base}/tasks/{task['id']}/assign", json={"assignee_id": me})
    assert ok.status_code == 200, ok.text
    assert ok.json()["assignee_id"] == me


async def test_role_gates_service_level(db_engine):
    """Member can create tasks but cannot delete tasks/labels/projects."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.errors import AppError
    from app.models.workspace import User, WorkspaceMember, WorkspaceRole
    from app.schemas.project_task import ProjectCreate, TaskCreate
    from app.services import project_task_service as svc
    from app.services import workspace_service as ws_svc

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        manager = User(external_id="mgr-3", email="mgr3@x.com", display_name="Mgr")
        member = User(external_id="mem-3", email="mem3@x.com", display_name="Mem")
        db.add_all([manager, member])
        await db.commit()
        await db.refresh(manager)
        await db.refresh(member)

        ws = await ws_svc.create_workspace(
            db, manager, __import__("app.schemas.workspace", fromlist=["WorkspaceCreate"]).WorkspaceCreate(name="Gate WS 3")
        )
        db.add(
            WorkspaceMember(workspace_id=ws.id, user_id=member.id, role=WorkspaceRole.MEMBER)
        )
        await db.commit()

        task = await svc.create_task(db, ws.id, member, TaskCreate(title="Member task"))
        project = await svc.create_project(db, ws.id, member, ProjectCreate(name="Member project"))
        label = await svc.create_label(db, ws.id, member, "member-label", "#111111")

        with pytest.raises(AppError) as exc:
            await svc.delete_task(db, ws.id, member, task.id)
        assert exc.value.status_code == 403

        with pytest.raises(AppError) as exc:
            await svc.delete_project(db, ws.id, member, project.id)
        assert exc.value.status_code == 403

        with pytest.raises(AppError) as exc:
            await svc.delete_label(db, ws.id, member, label.id)
        assert exc.value.status_code == 403

        # Manager can delete all three.
        await svc.delete_label(db, ws.id, manager, label.id)
        await svc.delete_task(db, ws.id, manager, task.id)
        await svc.delete_project(db, ws.id, manager, project.id)


async def test_non_member_blocked_service_level(db_engine):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.errors import AppError
    from app.models.workspace import User
    from app.schemas.project_task import TaskCreate
    from app.services import project_task_service as svc
    from app.services import workspace_service as ws_svc
    from app.schemas.workspace import WorkspaceCreate

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        owner = User(external_id="own-3", email="own3@x.com", display_name="Owner")
        outsider = User(external_id="out-3", email="out3@x.com", display_name="Outsider")
        db.add_all([owner, outsider])
        await db.commit()
        await db.refresh(owner)
        await db.refresh(outsider)

        ws = await ws_svc.create_workspace(db, owner, WorkspaceCreate(name="Private WS"))

        with pytest.raises(AppError) as exc:
            await svc.create_task(db, ws.id, outsider, TaskCreate(title="Nope"))
        assert exc.value.status_code == 403

        with pytest.raises(AppError) as exc:
            await svc.list_tasks(db, ws.id, outsider)
        assert exc.value.status_code == 403
