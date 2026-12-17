"""Google Calendar tools: real API calls through a fake transport.

Covers listing calendars, reading a window of events, reading one event,
creating (timed and all-day) and updating events, the confirmation step before
deleting, the honest read-only refusal, and the error when Calendar is not
connected.
"""
import json
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.tools import ToolContext, execute_tool
from app.integrations import google_calendar
from app.models.integration import Integration, IntegrationStatus, IntegrationAuthKind
from app.models.workspace import WorkspaceMember
from app.security.secrets import encrypt_credentials

from tests.test_agents import make_workspace

READ_SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]
WRITE_SCOPES = READ_SCOPES + ["https://www.googleapis.com/auth/calendar.events"]
PREFIX = "/calendar/v3/calendars"


def calendar_transport(calls: list, *, status_override: int | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({
            "method": request.method,
            "url": str(request.url),
            "path": request.url.path,
            "body": request.content.decode("utf-8") if request.content else "",
        })
        if status_override:
            return httpx.Response(status_override, json={"error": {"message": "denied"}})
        assert request.headers.get("Authorization") == "Bearer test-token"
        path = request.url.path
        if path == "/calendar/v3/users/me/calendarList":
            return httpx.Response(200, json={"items": [
                {"id": "me@acme.com", "summary": "Me", "primary": True,
                 "accessRole": "owner", "timeZone": "Asia/Kolkata"},
                {"id": "family@group.calendar.google.com", "summary": "Family",
                 "accessRole": "owner", "timeZone": "Asia/Kolkata"},
            ]})
        if path == f"{PREFIX}/primary/events" and request.method == "GET":
            assert request.url.params.get("singleEvents") == "true"
            return httpx.Response(200, json={"items": [
                {"id": "E1", "summary": "Standup",
                 "start": {"dateTime": "2026-12-18T09:30:00+05:30"},
                 "end": {"dateTime": "2026-12-18T09:45:00+05:30"},
                 "location": "Room 2", "status": "confirmed",
                 "htmlLink": "https://calendar.google.com/event?eid=E1",
                 "organizer": {"email": "me@acme.com"},
                 "attendees": [{"email": "sam@acme.com"}]},
            ]})
        if path == f"{PREFIX}/primary/events/E1" and request.method == "GET":
            return httpx.Response(200, json={
                "id": "E1", "summary": "Standup",
                "start": {"dateTime": "2026-12-18T09:30:00+05:30"},
                "end": {"dateTime": "2026-12-18T09:45:00+05:30"},
                "description": "Daily sync", "attendees": [
                    {"email": "sam@acme.com", "responseStatus": "accepted"}],
                "conferenceData": {"entryPoints": [{"uri": "https://meet.google.com/abc"}]},
                "updated": "2026-12-17T08:00:00Z",
            })
        if path == f"{PREFIX}/primary/events" and request.method == "POST":
            payload = json.loads(request.content)
            assert payload["summary"] == "Planning"
            assert payload["start"]["dateTime"].startswith("2026-12-18T15:00")
            assert payload["end"]["dateTime"].startswith("2026-12-18T16:00")
            assert payload["attendees"] == [{"email": "sam@acme.com"}]
            return httpx.Response(200, json={
                "id": "NEW1", "summary": "Planning",
                "start": payload["start"], "end": payload["end"],
                "htmlLink": "https://calendar.google.com/event?eid=NEW1",
            })
        if path == f"{PREFIX}/primary/events" and request.method == "POST":
            return httpx.Response(200, json={})
        if path == f"{PREFIX}/primary/events/E1" and request.method == "PATCH":
            payload = json.loads(request.content)
            assert payload["summary"] == "Standup (moved)"
            assert "start" not in payload, "only given fields are patched"
            return httpx.Response(200, json={
                "id": "E1", "summary": "Standup (moved)",
                "start": {"dateTime": "2026-12-18T09:30:00+05:30"},
                "end": {"dateTime": "2026-12-18T09:45:00+05:30"},
            })
        if path == f"{PREFIX}/primary/events/E1" and request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404, json={"error": {"message": f"unexpected {request.method} {path}"}})

    return httpx.MockTransport(handler)


async def connect_calendar(db_engine, ws_id: str, scopes: list[str]) -> None:
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user_id = (
            await db.execute(
                select(WorkspaceMember.user_id).where(
                    WorkspaceMember.workspace_id == uuid.UUID(ws_id)
                )
            )
        ).scalars().first()
        db.add(Integration(
            workspace_id=uuid.UUID(ws_id),
            provider="google_calendar",
            display_name="Google Calendar",
            account_label="me@acme.com",
            auth_kind=IntegrationAuthKind.OAUTH2,
            status=IntegrationStatus.CONNECTED,
            scopes=scopes,
            encrypted_credentials=encrypt_credentials({"access_token": "test-token"}),
            credential_hint="test",
            connected_by_id=user_id,
        ))
        await db.commit()


@pytest.fixture(autouse=True)
def _clear_transport():
    yield
    google_calendar.set_calendar_transport(None)


@pytest.fixture(autouse=True)
def _fixed_zone(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "calendar_timezone", "Asia/Kolkata")


def _ctx(db, ws_id: str) -> ToolContext:
    return ToolContext(db, uuid.UUID(ws_id), uuid.uuid4())


@pytest.mark.asyncio
async def test_calendar_tools_require_a_connection(client, db_engine):
    ws = await make_workspace(client)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        out = json.loads(await execute_tool(_ctx(db, ws["id"]), "calendar_events", "{}"))
        assert "No connected Google Calendar" in out["error"]


@pytest.mark.asyncio
async def test_calendar_list_events_and_read(client, db_engine):
    ws = await make_workspace(client)
    await connect_calendar(db_engine, ws["id"], READ_SCOPES)
    calls: list = []
    google_calendar.set_calendar_transport(calendar_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = _ctx(db, ws["id"])
        calendars = json.loads(await execute_tool(ctx, "calendar_list", "{}"))
        assert calendars["count"] == 2
        assert calendars["calendars"][0]["primary"] is True

        events = json.loads(await execute_tool(ctx, "calendar_events", json.dumps({
            "time_min": "2026-12-18", "time_max": "2026-12-19",
        })))
        assert events["count"] == 1
        assert events["events"][0]["summary"] == "Standup"
        assert events["events"][0]["attendees"] == ["sam@acme.com"]

        one = json.loads(await execute_tool(ctx, "calendar_read", '{"event_id": "E1"}'))
        assert one["description"] == "Daily sync"
        assert one["conference"] == "https://meet.google.com/abc"
        assert one["attendees"][0]["response"] == "accepted"


@pytest.mark.asyncio
async def test_calendar_create_and_update_when_write_scope_present(client, db_engine):
    ws = await make_workspace(client)
    await connect_calendar(db_engine, ws["id"], WRITE_SCOPES)
    google_calendar.set_calendar_transport(calendar_transport([]))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = _ctx(db, ws["id"])
        created = json.loads(await execute_tool(ctx, "calendar_create_event", json.dumps({
            "summary": "Planning", "start": "2026-12-18 15:00",
            "attendees": ["sam@acme.com"],
        })))
        assert created["id"] == "NEW1"
        assert created["created"] is True

        updated = json.loads(await execute_tool(ctx, "calendar_update_event", json.dumps({
            "event_id": "E1", "summary": "Standup (moved)",
        })))
        assert updated["summary"] == "Standup (moved)"


@pytest.mark.asyncio
async def test_calendar_all_day_event_uses_dates(client, db_engine):
    ws = await make_workspace(client)
    await connect_calendar(db_engine, ws["id"], WRITE_SCOPES)

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen.update(json.loads(request.content))
            return httpx.Response(200, json={"id": "D1", "summary": seen["summary"],
                                             "start": seen["start"], "end": seen["end"]})
        return httpx.Response(404, json={})

    google_calendar.set_calendar_transport(httpx.MockTransport(handler))
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        out = json.loads(await execute_tool(_ctx(db, ws["id"]), "calendar_create_event",
                                           '{"summary": "Holiday", "start": "2026-12-25"}'))
        assert "error" not in out
        assert seen["start"] == {"date": "2026-12-25"}
        assert seen["end"] == {"date": "2026-12-26"}, "all-day events default to one day"


@pytest.mark.asyncio
async def test_calendar_delete_asks_before_deleting(client, db_engine):
    ws = await make_workspace(client)
    await connect_calendar(db_engine, ws["id"], WRITE_SCOPES)
    calls: list = []
    google_calendar.set_calendar_transport(calendar_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = _ctx(db, ws["id"])
        asked = json.loads(await execute_tool(ctx, "calendar_delete_event", '{"event_id": "E1"}'))
        assert asked["status"] == "confirmation_required"
        assert not any(c["method"] == "DELETE" for c in calls), "nothing deleted before confirmation"

        done = json.loads(await execute_tool(ctx, "calendar_delete_event",
                                             '{"event_id": "E1", "confirmed": true}'))
        assert done["deleted"] is True
        assert any(c["method"] == "DELETE" for c in calls)


@pytest.mark.asyncio
async def test_calendar_write_refused_when_read_only(client, db_engine):
    ws = await make_workspace(client)
    await connect_calendar(db_engine, ws["id"], READ_SCOPES)
    calls: list = []
    google_calendar.set_calendar_transport(calendar_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        out = json.loads(await execute_tool(_ctx(db, ws["id"]), "calendar_create_event",
                                           '{"summary": "X", "start": "2026-12-18 10:00"}'))
        assert "READ-ONLY" in out["error"]
        assert "Reconnect" in out["error"]
        assert not any(c["method"] == "POST" for c in calls), "no write must be attempted"


@pytest.mark.asyncio
async def test_calendar_permission_error_is_honest(client, db_engine):
    ws = await make_workspace(client)
    await connect_calendar(db_engine, ws["id"], READ_SCOPES)
    google_calendar.set_calendar_transport(calendar_transport([], status_override=403))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        out = json.loads(await execute_tool(_ctx(db, ws["id"]), "calendar_events", "{}"))
        assert "cannot do that in Calendar" in out["error"]
