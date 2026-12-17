"""Google Calendar access for agents (real API calls, no simulation).

Agents use these through the calendar tools in app.agents.tools: list their
calendars, read events in a time window, look at one event, and create, edit
or delete events. Access comes from the workspace's connected Google Calendar
integration; when none is connected the caller gets an honest error telling
the user to connect it.

Reading works with calendar.readonly. Creating, editing and deleting need
calendar.events: the caller gets a clear read-only error until the connection
is re-consented with that scope.

Calendar REST reference: https://developers.google.com/workspace/calendar/api/v3/reference
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.integration import Integration
from app.services import integration_service

CALENDAR = "https://www.googleapis.com/calendar/v3"

# Scopes that allow changing events.
WRITE_SCOPES = {
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/calendar.events.owned",
    "https://www.googleapis.com/auth/calendar.events.owned.readonly",
}

MAX_EVENTS = 50

# Test seam: tests inject an httpx transport so the real request-building and
# response-parsing code runs against realistic Calendar payloads, no network.
_calendar_transport: httpx.AsyncBaseTransport | None = None


def set_calendar_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _calendar_transport
    _calendar_transport = transport


class CalendarNotConnected(Exception):
    """No usable Google Calendar connection in this workspace."""


async def _token(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    try:
        token = await integration_service.usable_access_token(db, workspace_id, "google_calendar")
    except Exception as exc:  # not_found etc. -> one clear message for the agent
        raise CalendarNotConnected(
            "No connected Google Calendar account in this workspace. Connect Google "
            "Calendar in Integrations first (Manager permission)."
        ) from exc
    if not token:
        raise CalendarNotConnected(
            "The stored Google Calendar credential has no access token; reconnect Google Calendar."
        )
    return token


async def _integration(db: AsyncSession, workspace_id: uuid.UUID) -> Integration | None:
    result = await db.execute(
        select(Integration).where(
            Integration.workspace_id == workspace_id,
            Integration.provider == "google_calendar",
            Integration.status == "CONNECTED",
        )
    )
    return result.scalars().first()


async def can_write(db: AsyncSession, workspace_id: uuid.UUID) -> bool:
    """True only when the connected token carries an event-writing scope."""
    integration = await _integration(db, workspace_id)
    if integration is None:
        return False
    return bool(set(integration.scopes or []) & WRITE_SCOPES)


async def _request(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    method: str,
    path: str,
    *,
    params: dict | None = None,
    json: dict | None = None,
):
    token = await _token(db, workspace_id)
    timeout = get_settings().integration_probe_timeout_seconds or 30
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=timeout, transport=_calendar_transport) as client:
        response = await client.request(
            method, f"{CALENDAR}{path}", headers=headers, params=params, json=json
        )
    if response.status_code == 401:
        raise CalendarNotConnected(
            "Google rejected the stored Calendar credential (expired or revoked). "
            "Reconnect Google Calendar in Integrations."
        )
    if response.status_code == 403:
        raise PermissionError(
            "The connected Google account cannot do that in Calendar: the connection is "
            "read-only or the calendar does not allow it. Reconnect Google Calendar and "
            "accept event access to create or change events."
        )
    if response.status_code == 404:
        raise PermissionError(
            "Google Calendar could not find that calendar or event. Check the id "
            "(calendar_list and calendar_events return real ids)."
        )
    if response.status_code >= 400:
        detail = response.text[:300]
        try:
            error = (response.json() or {}).get("error") or {}
            if error.get("message"):
                detail = str(error["message"])[:300]
        except ValueError:
            pass
        raise RuntimeError(f"Google Calendar HTTP {response.status_code}: {detail}")
    if not response.content:
        return {}
    return response.json()


async def _require_write(db: AsyncSession, workspace_id: uuid.UUID) -> None:
    if not await can_write(db, workspace_id):
        raise PermissionError(
            "This Google Calendar connection is READ-ONLY (calendar.readonly): it can list "
            "and read events but not create, change or delete them. Reconnect Google Calendar "
            "in Integrations to grant event write access."
        )


# ---------------------------------------------------------------------------
# Times
# ---------------------------------------------------------------------------


def _tz() -> ZoneInfo:
    name = (get_settings().calendar_timezone or "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo  # type: ignore[return-value]


def _now() -> datetime:
    return datetime.now(_tz())


def _parse_bound(value: str, *, default: time) -> datetime:
    """Accept RFC 3339, "YYYY-MM-DD HH:MM", "YYYY-MM-DDTHH:MM" or a plain date.

    Times without an offset are read in the workspace's calendar time zone;
    an empty value means today at ``default``.
    """
    raw = (value or "").strip().replace(" ", "T", 1)
    if not raw:
        return datetime.combine(_now().date(), default, tzinfo=_tz())
    if len(raw) == 10:  # a plain date
        return datetime.combine(date.fromisoformat(raw), default, tzinfo=_tz())
    parsed = datetime.fromisoformat(raw)  # RFC 3339 offsets are handled here
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_tz())
    return parsed


def _parse_event_time(value: str) -> dict:
    """Turn the user/model's time into a Google EventDateTime."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError("a time is required, e.g. 2026-12-18 15:00 or 2026-12-18")
    tz = _tz()
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        # All-day: Google expects just the date.
        date.fromisoformat(raw)
        return {"date": raw}
    parsed = _parse_bound(raw, default=time(9, 0))
    return {"dateTime": parsed.isoformat(), "timeZone": str(tz)}


def _event_when(event: dict) -> str:
    """Human-readable start/end without leaking raw Google structure."""
    start = event.get("start") or {}
    end = event.get("end") or {}
    if start.get("date"):
        return start["date"] if not end.get("date") else f"{start['date']} (all day)"
    return start.get("dateTime") or ""


def _summary(event: dict) -> dict:
    start = event.get("start") or {}
    end = event.get("end") or {}
    return {
        "id": event.get("id"),
        "summary": event.get("summary") or "(no title)",
        "start": start.get("dateTime") or start.get("date") or "",
        "end": end.get("dateTime") or end.get("date") or "",
        "all_day": bool(start.get("date")),
        "location": event.get("location") or "",
        "status": event.get("status") or "",
        "html_link": event.get("htmlLink") or "",
        "organizer": ((event.get("organizer") or {}).get("email")) or "",
        "attendees": [
            (a.get("email") or "")
            for a in (event.get("attendees") or [])
            if a.get("email")
        ][:20],
    }


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


async def list_calendars(db: AsyncSession, workspace_id: uuid.UUID) -> dict:
    data = await _request(
        db, workspace_id, "GET", "/users/me/calendarList",
        params={"maxResults": "100", "fields": "items(id,summary,primary,accessRole,timeZone)"},
    )
    calendars = [
        {
            "id": item.get("id"),
            "name": item.get("summary") or "(untitled)",
            "primary": bool(item.get("primary")),
            "access_role": item.get("accessRole") or "",
            "time_zone": item.get("timeZone") or "",
        }
        for item in data.get("items") or []
    ]
    return {"count": len(calendars), "calendars": calendars}


async def list_events(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    time_min: str = "",
    time_max: str = "",
    query: str = "",
    calendar_id: str = "primary",
    limit: int = 20,
) -> dict:
    """Events in a window (default: now -> +7 days), optionally filtered by words."""
    limit = max(1, min(int(limit or 20), MAX_EVENTS))
    start = _parse_bound(time_min, default=time(0, 0))
    end = _parse_bound(time_max, default=time(0, 0)) if time_max.strip() else start + timedelta(days=7)
    if end < start:
        raise ValueError("time_max is before time_min")
    params = {
        "timeMin": start.isoformat(),
        "timeMax": end.isoformat(),
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": str(limit),
        "fields": "items(id,summary,start,end,location,status,htmlLink,organizer,attendees),nextPageToken",
    }
    if query.strip():
        params["q"] = query.strip()
    data = await _request(
        db, workspace_id, "GET", f"/calendars/{calendar_id}/events", params=params
    )
    events = [_summary(e) for e in data.get("items") or []]
    return {
        "calendar_id": calendar_id,
        "time_min": start.isoformat(),
        "time_max": end.isoformat(),
        "count": len(events),
        "events": events,
        "more": bool(data.get("nextPageToken")),
    }


async def read_event(
    db: AsyncSession, workspace_id: uuid.UUID, event_id: str, calendar_id: str = "primary"
) -> dict:
    event = await _request(db, workspace_id, "GET", f"/calendars/{calendar_id}/events/{event_id}")
    info = _summary(event)
    info["description"] = event.get("description") or ""
    info["recurrence"] = event.get("recurrence") or []
    info["recurring_event_id"] = event.get("recurringEventId") or ""
    info["created"] = event.get("created") or ""
    info["updated"] = event.get("updated") or ""
    info["attendees"] = [
        {"email": a.get("email") or "", "response": a.get("responseStatus") or ""}
        for a in (event.get("attendees") or [])
    ][:50]
    info["conference"] = next(
        (
            e.get("uri")
            for e in ((event.get("conferenceData") or {}).get("entryPoints") or [])
            if e.get("uri")
        ),
        "",
    )
    return info


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


async def create_event(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    summary: str,
    start: str,
    end: str = "",
    description: str = "",
    location: str = "",
    attendees: list[str] | None = None,
    calendar_id: str = "primary",
    send_updates: str = "none",
) -> dict:
    await _require_write(db, workspace_id)
    start_dt = _parse_event_time(start)
    if end.strip():
        end_dt = _parse_event_time(end)
    elif "date" in start_dt:
        end_dt = {"date": (date.fromisoformat(start_dt["date"]) + timedelta(days=1)).isoformat()}
    else:
        end_dt = {
            "dateTime": (
                datetime.fromisoformat(start_dt["dateTime"]) + timedelta(hours=1)
            ).isoformat(),
            "timeZone": start_dt.get("timeZone", ""),
        }
    payload: dict = {"summary": summary, "start": start_dt, "end": end_dt}
    if description.strip():
        payload["description"] = description
    if location.strip():
        payload["location"] = location
    emails = [e.strip() for e in (attendees or []) if e and "@" in e]
    if emails:
        payload["attendees"] = [{"email": e} for e in emails]
    params = {"sendUpdates": send_updates if send_updates in ("none", "all") else "none"}
    event = await _request(
        db, workspace_id, "POST", f"/calendars/{calendar_id}/events", params=params, json=payload
    )
    info = _summary(event)
    info["created"] = True
    return info


async def update_event(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    event_id: str,
    *,
    calendar_id: str = "primary",
    summary: str = "",
    start: str = "",
    end: str = "",
    description: str = "",
    location: str = "",
) -> dict:
    """Patch only the fields the caller gives."""
    await _require_write(db, workspace_id)
    payload: dict = {}
    if summary.strip():
        payload["summary"] = summary
    if start.strip():
        payload["start"] = _parse_event_time(start)
    if end.strip():
        payload["end"] = _parse_event_time(end)
    if description.strip():
        payload["description"] = description
    if location.strip():
        payload["location"] = location
    if not payload:
        raise ValueError("nothing to change: give summary, start, end, description or location")
    event = await _request(
        db, workspace_id, "PATCH", f"/calendars/{calendar_id}/events/{event_id}", json=payload
    )
    info = _summary(event)
    info["updated"] = True
    return info


async def delete_event(
    db: AsyncSession, workspace_id: uuid.UUID, event_id: str, calendar_id: str = "primary"
) -> dict:
    await _require_write(db, workspace_id)
    await _request(db, workspace_id, "DELETE", f"/calendars/{calendar_id}/events/{event_id}")
    return {"deleted": True, "event_id": event_id, "calendar_id": calendar_id}
