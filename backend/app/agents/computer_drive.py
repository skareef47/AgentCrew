"""Agent computer driving (Phase 12): let an agent operate its own Browser
Use cloud browser over the encrypted CDP connection using a raw CDP client
over websockets.

Safety: only https/http pages may be navigated to (no file://, no chrome://,
no internal metadata hosts). Page text is clipped before it reaches the LLM.
Screenshots are stored as image attachments via the shared outputs storage.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
import uuid
from urllib.parse import urlparse

import websockets

WS_OPEN_TIMEOUT = 20.0
CMD_TIMEOUT = 45.0
_TEXT_CLIP = 6000


class ComputerDriveError(Exception):
    pass


_BLOCKED_HOSTS = {
    "localhost", "127.0.0.1", "0.0.0.0", "::1", "metadata.google.internal",
    "169.254.169.254",
}
_BLOCKED_SUFFIXES = (".local", ".internal", ".lan", ".home")


def _safe_url(url: str) -> str:
    url = (url or "").strip()
    if re.match(r"^[a-z][a-z0-9+.-]*://", url, re.IGNORECASE) and not re.match(r"^https?://", url, re.IGNORECASE):
        raise ComputerDriveError("only http/https URLs are allowed")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host or host in _BLOCKED_HOSTS or any(host.endswith(s) for s in _BLOCKED_SUFFIXES):
        raise ComputerDriveError(f"refusing to open internal/blocked host: {host or url}")
    if parsed.scheme not in ("http", "https"):
        raise ComputerDriveError("only http/https URLs are allowed")
    return url


def normalize_cdp_url(url: str) -> str:
    """Browser Use returns the CDP endpoint as an https URL; the websocket
    endpoint is the same host/path over wss. Convert before connecting."""
    url = (url or "").strip()
    if url.startswith("https://"):
        return "wss://" + url[len("https://"):]
    if url.startswith("http://"):
        return "ws://" + url[len("http://"):]
    return url


class CdpClient:
    """Minimal async CDP client over one websocket (single page session)."""

    def __init__(self, cdp_url: str):
        self.cdp_url = normalize_cdp_url(cdp_url)
        self.ws = None
        self._next_id = 1
        self._pending: dict[int, asyncio.Future] = {}
        self._task: asyncio.Task | None = None

    async def connect(self) -> None:
        try:
            self.ws = await websockets.connect(
                self.cdp_url, open_timeout=WS_OPEN_TIMEOUT, max_size=64 * 1024 * 1024
            )
        except Exception as exc:
            raise ComputerDriveError(f"could not connect to computer: {type(exc).__name__}: {exc}") from exc
        self._task = asyncio.create_task(self._recv_loop())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None

    async def _recv_loop(self) -> None:
        try:
            async for raw in self.ws:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                mid = msg.get("id")
                fut = self._pending.pop(mid, None) if isinstance(mid, int) else None
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except Exception:
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ComputerDriveError("computer connection closed"))
            self._pending.clear()

    async def call(self, method: str, params: dict | None = None, session_id: str | None = None) -> dict:
        if self.ws is None:
            raise ComputerDriveError("not connected to computer")
        mid = self._next_id
        self._next_id += 1
        payload: dict = {"id": mid, "method": method, "params": params or {}}
        if session_id:
            payload["sessionId"] = session_id
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        await self.ws.send(json.dumps(payload))
        try:
            msg = await asyncio.wait_for(fut, timeout=CMD_TIMEOUT)
        except asyncio.TimeoutError as exc:
            self._pending.pop(mid, None)
            raise ComputerDriveError(f"computer did not respond to {method}") from exc
        if "error" in msg:
            raise ComputerDriveError(f"{method} failed: {str(msg['error'])[:240]}")
        return msg.get("result") or {}

    async def attach_page(self) -> str:
        target = await self.call("Target.getTargets")
        tid = None
        for t in target.get("targetInfos", []):
            if t.get("type") == "page" and t.get("url", "").startswith(("http", "about:")):
                tid = t.get("targetId")
                break
        if not tid:
            infos = target.get("targetInfos", [])
            if infos:
                tid = infos[0].get("targetId")
        if not tid:
            raise ComputerDriveError("computer has no browser page")
        attached = await self.call("Target.attachToTarget", {"targetId": tid, "flatten": True})
        sid = attached.get("sessionId")
        if not sid:
            raise ComputerDriveError("could not attach to computer page")
        await self.call("Page.enable", session_id=sid)
        await self.call("Runtime.enable", session_id=sid)
        await self.call("DOM.enable", session_id=sid)
        return sid

    async def evaluate(self, sid: str, expression: str) -> object:
        res = await self.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
            session_id=sid,
        )
        exc = res.get("exceptionDetails")
        if exc:
            desc = ((exc.get("exception") or {}).get("description") or exc.get("text") or "")[:300]
            raise ComputerDriveError(f"page error: {desc}")
        return (res.get("result") or {}).get("value")


_EXTRACT_JS = """(() => {
  const pick = (sel) => Array.from(document.querySelectorAll(sel)).filter(el => el.offsetParent !== null || el === document.body).slice(0, 60);
  const label = el => (el.getAttribute && (el.getAttribute('aria-label') || el.placeholder || el.value || el.innerText || el.textContent) || '').trim().replace(/\\s+/g,' ').slice(0, 80);
  return {
    url: location.href,
    title: document.title,
    text: (document.body ? document.body.innerText : '').replace(/\\n{3,}/g,'\\n\\n').slice(0, 7000),
    links: pick('a[href]').map(a => ({text: label(a), href: a.href.slice(0, 200)})).filter(x => x.text).slice(0, 30),
    buttons: pick('button, input[type=submit], input[type=button], [role=button]').map(b => label(b)).filter(Boolean).slice(0, 30),
    inputs: pick('input, textarea, select').map(i => ({name: i.getAttribute('name') || '', type: i.type || i.tagName, label: label(i)})).slice(0, 20)
  };
})()"""

_CLICK_JS = """(sel) => {
  let el = null;
  try { el = document.querySelector(sel); } catch (e) { return {ok:false, error:'bad selector'}; }
  if (!el) return {ok:false, error:'element not found'};
  el.scrollIntoView({block:'center'});
  el.click();
  return {ok:true, text:(el.innerText||el.value||el.getAttribute('aria-label')||'').trim().slice(0,120)};
}"""

_TYPE_JS = """(args) => {
  const [sel, text] = args;
  let el = null;
  try { el = document.querySelector(sel); } catch (e) { return {ok:false, error:'bad selector'}; }
  if (!el) return {ok:false, error:'element not found'};
  el.scrollIntoView({block:'center'});
  el.focus();
  const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')?.set || Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  if (setter) setter.call(el, text); else el.value = text;
  el.dispatchEvent(new Event('input', {bubbles:true}));
  el.dispatchEvent(new Event('change', {bubbles:true}));
  return {ok:true};
}"""


async def _with_page(cdp_url: str, fn):
    client = CdpClient(cdp_url)
    try:
        await client.connect()
        sid = await client.attach_page()
        return await fn(client, sid)
    finally:
        await client.close()


async def get_cdp_url(db, computer) -> str:
    """Decrypt a computer's CDP URL (server-side only, never returned)."""
    from app.security import secrets as crypto
    if not computer or not computer.cdp_url_encrypted:
        return ""
    try:
        return str(crypto.decrypt_credentials(computer.cdp_url_encrypted).get("cdp_url") or "")
    except Exception:
        return ""


async def browser_navigate(ctx, cdp_url: str, args: dict) -> dict:
    url = _safe_url(str(args.get("url") or ""))
    async def _run(client, sid):
        await client.call("Page.navigate", {"url": url}, session_id=sid)
        await asyncio.sleep(2.5)
        info = await client.evaluate(sid, _EXTRACT_JS)
        return {"ok": True, **_clip_info(info)}
    return await _with_page(cdp_url, _run)


async def browser_read(ctx, cdp_url: str, args: dict) -> dict:
    async def _run(client, sid):
        info = await client.evaluate(sid, _EXTRACT_JS)
        return {"ok": True, **_clip_info(info)}
    return await _with_page(cdp_url, _run)


def _clip_info(info) -> dict:
    if not isinstance(info, dict):
        return {"title": "", "url": "", "text": ""}
    return {
        "title": str(info.get("title") or "")[:200],
        "url": str(info.get("url") or "")[:300],
        "text": str(info.get("text") or "")[:_TEXT_CLIP],
        "links": (info.get("links") or [])[:20],
        "buttons": (info.get("buttons") or [])[:20],
        "inputs": (info.get("inputs") or [])[:15],
    }


async def browser_click(ctx, cdp_url: str, args: dict) -> dict:
    selector = str(args.get("selector") or "").strip()
    if not selector:
        return {"error": "selector is required (CSS selector of the element to click)"}
    async def _run(client, sid):
        res = await client.evaluate(sid, f"({_CLICK_JS})({json.dumps(selector)})")
        if isinstance(res, dict) and res.get("ok"):
            await asyncio.sleep(1.8)
            info = await client.evaluate(sid, _EXTRACT_JS)
            return {"ok": True, "clicked": res.get("text", ""), **_clip_info(info)}
        return {"error": (res or {}).get("error", "click failed"), "hint": "use browser_read links/buttons to find a valid selector"}
    return await _with_page(cdp_url, _run)


async def browser_type(ctx, cdp_url: str, args: dict) -> dict:
    selector = str(args.get("selector") or "").strip()
    text = str(args.get("text") or "")
    submit = bool(args.get("submit"))
    if not selector:
        return {"error": "selector is required (CSS selector of the input)"}
    async def _run(client, sid):
        res = await client.evaluate(sid, f"({_TYPE_JS})({json.dumps([selector, text])})")
        if not (isinstance(res, dict) and res.get("ok")):
            return {"error": (res or {}).get("error", "type failed"), "hint": "use browser_read inputs to find a valid selector"}
        if submit:
            await client.evaluate(sid, f"document.querySelector({json.dumps(selector)})?.form?.requestSubmit?.() ?? document.querySelector({json.dumps(selector)})?.form?.submit?.()")
            await asyncio.sleep(2.2)
        info = await client.evaluate(sid, _EXTRACT_JS)
        return {"ok": True, "typed": True, "submitted": submit, **_clip_info(info)}
    return await _with_page(cdp_url, _run)


async def browser_screenshot(ctx, cdp_url: str, args: dict) -> tuple[bytes, str]:
    """Returns (png_bytes, page_url). Caller stores it as an attachment."""
    async def _run(client, sid):
        shot = await client.call("Page.captureScreenshot", {"format": "png", "fromSurface": True}, session_id=sid)
        data = shot.get("data") or ""
        if not data:
            raise ComputerDriveError("screenshot returned no data")
        try:
            url = await client.evaluate(sid, "location.href")
        except Exception:
            url = ""
        return base64.b64decode(data), str(url or "")
    return await _with_page(cdp_url, _run)


async def browser_wait(ctx, cdp_url: str, args: dict) -> dict:
    seconds = args.get("seconds")
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        seconds = 3.0
    seconds = max(0.5, min(seconds, 20.0))
    await asyncio.sleep(seconds)
    return {"ok": True, "waited_seconds": seconds}
