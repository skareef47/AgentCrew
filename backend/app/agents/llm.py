"""Provider-independent LLM client (Phase 5).

Talks to any OpenAI-compatible HTTP API (OpenAI, Ollama /v1, Groq,
OpenRouter, LM Studio, Anthropic's compat endpoint, ...). If LLM_BASE_URL /
LLM_MODEL are not configured, calls raise LLMNotConfigured — the system
reports that honestly instead of faking a reply. Tests inject FakeLLMClient
at this boundary so the real orchestration pipeline runs end-to-end.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import httpx

from app.core.config import get_settings


class LLMError(Exception):
    """Provider returned an error or the response was unusable."""


class LLMNotConfigured(Exception):
    """No LLM_BASE_URL / LLM_MODEL configured. Never faked."""


@dataclass
class ChatMessage:
    role: str  # system | user | assistant | tool
    content: str = ""
    tool_calls: list = field(default_factory=list)  # [{id, name, arguments}]
    tool_call_id: str | None = None


@dataclass
class ChatResult:
    message: ChatMessage
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None


@dataclass
class LLMConfig:
    provider: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout: float = 60.0

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)


def resolve_llm_config(provider: str = "", model: str = "") -> LLMConfig:
    """Agent-level provider/model override the server-level LLM_* settings."""
    settings = get_settings()
    return LLMConfig(
        provider=(provider or "").strip() or settings.llm_provider,
        base_url=settings.llm_base_url.rstrip("/"),
        api_key=settings.llm_api_key,
        model=(model or "").strip() or settings.llm_model,
        timeout=settings.llm_timeout_seconds,
    )


class OpenAICompatibleClient:
    """Real HTTP client for OpenAI-compatible chat completions + tool calling."""

    def __init__(self, config: LLMConfig):
        self.config = config

    async def chat(
        self,
        messages: list[ChatMessage],
        tools: list[dict] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> ChatResult:
        cfg = self.config
        if not cfg.configured:
            raise LLMNotConfigured(
                "LLM provider is not configured. Set LLM_BASE_URL and LLM_MODEL "
                "(e.g. Ollama http://localhost:11434/v1 + a model name, or an "
                "OpenAI-compatible endpoint) in .env."
            )
        payload: dict = {
            "model": cfg.model,
            "messages": [self._wire(m) for m in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        headers = {"Content-Type": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"
        url = f"{cfg.base_url}/chat/completions"
        started = time.monotonic()
        # The gateway occasionally resets a connection mid-run (RemoteProtocol
        # error, read timeout). Those are transient: retry a couple of times
        # before failing honestly. HTTP status errors are NOT retried here.
        attempts = 3
        for attempt in range(1, attempts + 1):
            try:
                async with httpx.AsyncClient(timeout=cfg.timeout) as client:
                    response = await client.post(url, json=payload, headers=headers)
                    response.raise_for_status()
                    data = response.json()
                break
            except httpx.HTTPStatusError as exc:
                raise LLMError(f"LLM provider HTTP {exc.response.status_code}: {exc.response.text[:500]}") from exc
            except httpx.HTTPError as exc:
                if attempt == attempts:
                    raise LLMError(f"LLM provider unreachable at {url}: {exc}") from exc
                await asyncio.sleep(2 * attempt)
        latency_ms = int((time.monotonic() - started) * 1000)
        try:
            choice = data["choices"][0]
            message_data = choice["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected LLM response shape: {str(data)[:500]}") from exc
        tool_calls = []
        for call in message_data.get("tool_calls") or []:
            function = call.get("function") or {}
            tool_calls.append(
                {
                    "id": call.get("id", ""),
                    "name": function.get("name", ""),
                    "arguments": function.get("arguments", "{}"),
                }
            )
        usage = data.get("usage") or {}
        return ChatResult(
            message=ChatMessage(
                role=message_data.get("role", "assistant"),
                content=message_data.get("content") or "",
                tool_calls=tool_calls,
            ),
            provider=cfg.provider or "openai-compatible",
            model=cfg.model,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            latency_ms=latency_ms,
        )

    @staticmethod
    def _wire(message: ChatMessage) -> dict:
        wire: dict = {"role": message.role, "content": message.content}
        if message.role == "tool" and message.tool_call_id:
            wire["tool_call_id"] = message.tool_call_id
        if message.tool_calls:
            wire["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": tc["arguments"]},
                }
                for tc in message.tool_calls
            ]
        return wire


class FakeLLMClient:
    """Test double injected at the provider boundary.

    Each call consumes the next scripted ChatResult (or callable). Records
    every request so tests can assert the real pipeline ran. Never used in
    production paths — get_llm_client only returns it when a fake is
    explicitly injected.
    """

    def __init__(self, script: list):
        self._script = list(script)
        self.requests: list[dict] = []

    async def chat(self, messages, tools=None, temperature=0.7, max_tokens=1024) -> ChatResult:
        self.requests.append(
            {"messages": list(messages), "tools": tools, "temperature": temperature, "max_tokens": max_tokens}
        )
        if not self._script:
            raise LLMError("FakeLLMClient script exhausted")
        item = self._script.pop(0)
        if callable(item):
            return item(self.requests[-1])
        return item


_fake_client: FakeLLMClient | None = None


def set_fake_llm_client(client: FakeLLMClient | None) -> None:
    """Tests call this to inject a scripted provider. Production never does."""
    global _fake_client
    _fake_client = client


def get_llm_client(provider: str = "", model: str = "") -> OpenAICompatibleClient | FakeLLMClient:
    if _fake_client is not None:
        return _fake_client
    return OpenAICompatibleClient(resolve_llm_config(provider, model))


def llm_configured(provider: str = "", model: str = "") -> bool:
    if _fake_client is not None:
        return True
    return resolve_llm_config(provider, model).configured


def resolve_subchat_config(model: str = "") -> LLMConfig:
    """The assistant chat's own provider (xAI Grok), separate from agents."""
    settings = get_settings()
    return LLMConfig(
        provider=settings.subchat_llm_provider,
        base_url=settings.subchat_llm_base_url.rstrip("/"),
        api_key=settings.subchat_llm_api_key,
        model=(model or "").strip() or settings.subchat_llm_model,
        timeout=settings.subchat_llm_timeout_seconds,
    )


def get_subchat_client(model: str = "") -> OpenAICompatibleClient | FakeLLMClient:
    if _fake_client is not None:
        return _fake_client
    return OpenAICompatibleClient(resolve_subchat_config(model))
