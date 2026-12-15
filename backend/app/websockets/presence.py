"""Presence tracking: who is online, per workspace and per conversation.

In-memory by default (single-process dev/tests). When Redis is configured,
presence is also mirrored to Redis (with a TTL) and typing/presence events
are published over pub/sub so multiple server processes can fan out.

Redis failures never break requests: presence is best-effort, the database
remains the source of truth for membership and messages.
"""
from __future__ import annotations

import json
import time

from app.core.config import get_settings

settings = get_settings()

# workspace_id(str) -> {user_id(str): last_seen_ts}
_online: dict[str, dict[str, float]] = {}
# (workspace_id, conversation_id) -> {user_id: expiry_ts}
_typing: dict[tuple[str, str], dict[str, float]] = {}
TYPING_TTL_SECONDS = 5.0

# Shared Redis client; when Redis is unreachable we remember that for a
# short window instead of retrying (and timing out) on every event.
_redis_client = None
_redis_down_until = 0.0
REDIS_DOWN_RETRY_SECONDS = 30.0


async def _redis():
    """Return a shared Redis client, or None if unavailable. Never raises."""
    global _redis_client, _redis_down_until
    if _redis_client is not None:
        return _redis_client
    if time.monotonic() < _redis_down_until:
        return None
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=1,
            socket_timeout=2,
        )
        await client.ping()
        _redis_client = client
        return _redis_client
    except Exception:
        _redis_down_until = time.monotonic() + REDIS_DOWN_RETRY_SECONDS
        return None


async def set_online(workspace_id: str, user_id: str) -> None:
    _online.setdefault(workspace_id, {})[user_id] = time.time()
    client = await _redis()
    if client is not None:
        try:
            await client.set(f"presence:{workspace_id}:{user_id}", "1", ex=300)
        except Exception:
            pass


async def set_offline(workspace_id: str, user_id: str) -> None:
    users = _online.get(workspace_id)
    if users is not None:
        users.pop(user_id, None)
    client = await _redis()
    if client is not None:
        try:
            await client.delete(f"presence:{workspace_id}:{user_id}")
        except Exception:
            pass


async def online_user_ids(workspace_id: str) -> list[str]:
    return list(_online.get(workspace_id, {}).keys())


async def is_online(workspace_id: str, user_id: str) -> bool:
    return user_id in _online.get(workspace_id, {})


def set_typing(workspace_id: str, conversation_id: str, user_id: str) -> None:
    key = (workspace_id, conversation_id)
    _typing.setdefault(key, {})[user_id] = time.time() + TYPING_TTL_SECONDS


def clear_typing(workspace_id: str, conversation_id: str, user_id: str) -> None:
    users = _typing.get((workspace_id, conversation_id))
    if users is not None:
        users.pop(user_id, None)


def typing_user_ids(workspace_id: str, conversation_id: str) -> list[str]:
    users = _typing.get((workspace_id, conversation_id), {})
    now = time.time()
    return [uid for uid, expiry in users.items() if expiry > now]


async def publish_event(workspace_id: str, event: dict) -> None:
    """Publish a realtime event to Redis pub/sub (best-effort)."""
    client = await _redis()
    if client is None:
        return
    try:
        await client.publish(f"ws-events:{workspace_id}", json.dumps(event))
    except Exception:
        pass
