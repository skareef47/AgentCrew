"""Push notifications for the mobile approval app.

Real request-building runs against fake Expo/webhook payloads through the
transport seam; no network. Push tokens never appear in API responses.
"""
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.automation import ApprovalStatus, AutomationApproval
from app.models.notification import PushDevice
from app.models.workspace import User
from app.services import approval_notifier, push_service

from tests.test_agents import make_workspace
from tests.test_automations import create_task, make_rule, wait_for

PREFIX = "/api/v1/workspaces"


def push_transport(calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.method, "url": str(request.url), "body": request.content})
        if request.url.host == "exp.host":
            return httpx.Response(200, json={"data": [{"status": "ok", "id": "ticket-1"}]})
        if request.url.host == "hooks.approvals.test":
            return httpx.Response(200, json={"received": True})
        return httpx.Response(404, text=f"unexpected {request.method} {request.url}")

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _clear_push_transport():
    yield
    push_service.set_push_transport(None)


async def test_register_device_token_never_returned(client):
    ws = await make_workspace(client)
    token = "ExponentPushToken[SECRET-SECRET-1234567]"
    r = await client.post(
        f"{PREFIX}/{ws['id']}/push/devices",
        json={"provider": "expo", "token": token, "platform": "ios", "device_name": "iPhone"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["provider"] == "expo"
    assert token not in r.text
    assert body["token_suffix"] == "…" + token[-6:]
    assert token[:20] not in body["token_suffix"]

    listing = await client.get(f"{PREFIX}/{ws['id']}/push/devices")
    assert listing.status_code == 200
    assert len(listing.json()) == 1
    assert token not in listing.text

    # Re-registering the same token refreshes instead of duplicating.
    again = await client.post(
        f"{PREFIX}/{ws['id']}/push/devices",
        json={"provider": "expo", "token": token, "platform": "ios", "device_name": "iPhone 2"},
    )
    assert again.status_code == 201
    assert len((await client.get(f"{PREFIX}/{ws['id']}/push/devices")).json()) == 1
    assert again.json()["device_name"] == "iPhone 2"

    removed = await client.delete(f"{PREFIX}/{ws['id']}/push/devices/{body['id']}")
    assert removed.status_code == 204
    assert (await client.get(f"{PREFIX}/{ws['id']}/push/devices")).json() == []


async def test_invalid_provider_rejected(client):
    ws = await make_workspace(client)
    r = await client.post(
        f"{PREFIX}/{ws['id']}/push/devices",
        json={"provider": "smoke_signal", "token": "x"},
    )
    assert r.status_code == 422


async def test_pending_approval_is_pushed_once(client, db_engine):
    ws = await make_workspace(client)
    r = await client.post(
        f"{PREFIX}/{ws['id']}/push/devices",
        json={"provider": "expo", "token": "ExponentPushToken[manager-phone-1]", "platform": "android"},
    )
    assert r.status_code == 201, r.text
    calls: list = []
    push_service.set_push_transport(push_transport(calls))

    rule = await make_rule(client, ws["id"], {
        "name": "gated task",
        "trigger": "task.created",
        "requires_approval": True,
        "actions": [{"type": "create_task", "title": "Needs a yes"}],
    })
    await create_task(client, ws["id"], title="Trigger me")
    await wait_for(
        client,
        f"{PREFIX}/{ws['id']}/automations/executions?automation_id={rule['id']}",
        lambda rows: len(rows) >= 1 and rows[0]["status"] == "awaiting_approval",
    )

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        sent = await approval_notifier.notify_pending_approvals(db)
        assert sent == 1
        # A second poll does not push the same notice again.
        assert await approval_notifier.notify_pending_approvals(db) == 0

        approval = (await db.execute(select(AutomationApproval))).scalars().first()
        assert approval.status == ApprovalStatus.PENDING
        assert approval.push_state.get("sent") is True

    expo_calls = [c for c in calls if "exp.host" in c["url"]]
    assert len(expo_calls) == 1
    # The summary is sent, and the payload points at the approval to decide.
    assert b"Needs a yes" in expo_calls[0]["body"]
    assert str(approval.id).encode() in expo_calls[0]["body"]


async def test_no_device_reports_skipped_honestly(client, db_engine):
    ws = await make_workspace(client)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        manager = (await db.execute(select(User))).scalars().first()
        approval = AutomationApproval(
            workspace_id=uuid.UUID(ws["id"]),
            execution_id=uuid.uuid4(),
            step_index=0,
            status=ApprovalStatus.PENDING,
            summary="Delete the archive",
            requested_by_id=manager.id,
        )
        db.add(approval)
        await db.commit()
        report = await approval_notifier.notify_approval(db, approval)
        assert report["sent"] is False
        assert "no device registered" in report["last_skip"]


async def test_webhook_device_receives_payload(client, db_engine):
    ws = await make_workspace(client)
    r = await client.post(
        f"{PREFIX}/{ws['id']}/push/devices",
        json={"provider": "webhook", "token": "https://hooks.approvals.test/in", "device_name": "Company app"},
    )
    assert r.status_code == 201, r.text
    calls: list = []
    push_service.set_push_transport(push_transport(calls))
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        device = (
            await db.execute(select(PushDevice).where(PushDevice.token == "https://hooks.approvals.test/in"))
        ).scalar_one()
        report = await push_service.send_push(
            db, device.workspace_id, device.user_id,
            title="Approval needed",
            body="Send the invoice email",
            data={"kind": "approval", "approval_id": "A-1"},
        )
    assert report["status"] == "sent", report
    assert report["delivered"] == 1
    assert calls and calls[0]["url"] == "https://hooks.approvals.test/in"
    assert b"Send the invoice email" in calls[0]["body"]
    assert b"A-1" in calls[0]["body"]


async def test_test_push_requires_a_device_and_reports_honestly(client):
    ws = await make_workspace(client)
    r = await client.post(f"{PREFIX}/{ws['id']}/push/test")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "skipped"
    assert "no device registered" in body["reason"]

    await client.post(
        f"{PREFIX}/{ws['id']}/push/devices",
        json={"provider": "expo", "token": "ExponentPushToken[test-123456]"},
    )
    calls: list = []
    push_service.set_push_transport(push_transport(calls))
    r = await client.post(f"{PREFIX}/{ws['id']}/push/test")
    assert r.status_code == 200
    assert r.json()["status"] == "sent"
    assert r.json()["delivered"] == 1


async def test_provider_without_credentials_is_skipped_not_faked(client, db_engine):
    ws = await make_workspace(client)
    # An FCM device, but this deployment has no FCM credentials.
    r = await client.post(
        f"{PREFIX}/{ws['id']}/push/devices",
        json={"provider": "fcm", "token": "fcm-token-1", "platform": "android"},
    )
    assert r.status_code == 201, r.text
    calls: list = []
    push_service.set_push_transport(push_transport(calls))
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        device = (
            await db.execute(select(PushDevice).where(PushDevice.token == "fcm-token-1"))
        ).scalar_one()
        report = await push_service.send_push(
            db, device.workspace_id, device.user_id, title="t", body="b", data={},
        )
    assert report["status"] == "skipped"
    assert "FCM" in report["reason"]
    assert calls == []  # nothing was sent anywhere
