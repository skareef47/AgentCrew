"""Chunking + embeddings (Phase 6).

Chunks are contiguous slices of real extracted text with a character overlap.
Embeddings come from any OpenAI-compatible /embeddings endpoint (OpenAI,
Ollama, Voyage-compatible gateways). If no embedding provider is configured,
chunks are still created and keyword search keeps working over the real
text — semantic search reports itself unavailable instead of pretending.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import httpx

from app.core.config import get_settings


class EmbeddingNotConfigured(Exception):
    pass


class EmbeddingError(Exception):
    pass


@dataclass
class EmbeddingConfig:
    provider: str
    base_url: str
    api_key: str
    model: str
    dimensions: int
    timeout: float

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)


def resolve_embedding_config(model: str = "") -> EmbeddingConfig:
    settings = get_settings()
    return EmbeddingConfig(
        provider=settings.embedding_provider,
        base_url=(settings.embedding_base_url or "").rstrip("/"),
        api_key=settings.embedding_api_key,
        model=(model or settings.embedding_model or "").strip(),
        dimensions=settings.embedding_dimensions,
        timeout=settings.embedding_timeout_seconds,
    )


def chunk_text(text: str, chunk_chars: int, overlap: int) -> list[str]:
    """Split on paragraph boundaries where possible, then hard-split long
    paragraphs. Deterministic and lossless in content coverage."""
    text = (text or "").strip()
    if not text:
        return []
    chunk_chars = max(200, chunk_chars)
    overlap = max(0, min(overlap, chunk_chars // 2))

    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    pieces: list[str] = []
    for paragraph in paragraphs:
        if len(paragraph) <= chunk_chars:
            pieces.append(paragraph)
            continue
        start = 0
        while start < len(paragraph):
            end = min(len(paragraph), start + chunk_chars)
            pieces.append(paragraph[start:end])
            if end >= len(paragraph):
                break
            start = end - overlap

    # Merge tiny consecutive pieces so chunks stay useful.
    merged: list[str] = []
    buffer = ""
    for piece in pieces:
        candidate = f"{buffer}\n\n{piece}".strip() if buffer else piece
        if len(candidate) <= chunk_chars:
            buffer = candidate
            continue
        if buffer:
            merged.append(buffer)
        buffer = piece
    if buffer:
        merged.append(buffer)
    return merged


class EmbeddingClient:
    def __init__(self, config: EmbeddingConfig | None = None):
        self.config = config or resolve_embedding_config()

    def embed(self, texts: list[str]) -> list[list[float]]:
        cfg = self.config
        if not cfg.configured:
            raise EmbeddingNotConfigured(
                "Embedding provider is not configured. Set EMBEDDING_BASE_URL and "
                "EMBEDDING_MODEL (e.g. Ollama http://localhost:11434/v1 + nomic-embed-text)."
            )
        if not texts:
            return []
        headers = {"Content-Type": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"
        payload: dict = {"model": cfg.model, "input": texts}
        if cfg.dimensions:
            payload["dimensions"] = cfg.dimensions
        try:
            with httpx.Client(timeout=cfg.timeout) as client:
                response = client.post(f"{cfg.base_url}/embeddings", json=payload, headers=headers)
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:
            raise EmbeddingError(
                f"Embedding provider HTTP {exc.response.status_code}: {exc.response.text[:400]}"
            ) from exc
        except httpx.HTTPError as exc:
            raise EmbeddingError(f"Embedding provider unreachable at {cfg.base_url}: {exc}") from exc
        items = data.get("data")
        if not isinstance(items, list) or len(items) != len(texts):
            raise EmbeddingError(f"Unexpected embedding response: {str(data)[:400]}")
        vectors: list[list[float]] = []
        for item in items:
            vector = item.get("embedding")
            if not isinstance(vector, list) or not vector:
                raise EmbeddingError("Embedding response contained an empty vector")
            vectors.append([float(v) for v in vector])
        return vectors


_fake_embedder = None


class FakeEmbeddingClient:
    """Test double: deterministic bag-of-words vectors. Injected at the
    provider boundary only; the real chunking/search code runs unchanged."""

    def __init__(self, dimensions: int = 64):
        self.dimensions = dimensions
        self.model = "fake-embedding"
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [self._vector(t) for t in texts]

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for token in (text or "").lower().split():
            vector[hash(token) % self.dimensions] += 1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]


def set_fake_embedder(client) -> None:
    global _fake_embedder
    _fake_embedder = client


def get_embedding_client():
    if _fake_embedder is not None:
        return _fake_embedder
    return EmbeddingClient()


def embeddings_configured() -> bool:
    if _fake_embedder is not None:
        return True
    return resolve_embedding_config().configured


def _l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    return dot / ((math.sqrt(sum(x * x for x in a)) or 1.0) * (math.sqrt(sum(y * y for y in b)) or 1.0))


def embed_in_batches(texts: list[str], batch_size: int) -> tuple[list[list[float] | None], str, str]:
    """Returns (vectors, model, error). Errors are recorded per call, never
    silently swallowed — callers persist them on the chunk rows."""
    client = get_embedding_client()
    vectors: list[list[float]] = []
    model = getattr(client, "model", "") or resolve_embedding_config().model
    started = time.monotonic()
    try:
        for start in range(0, len(texts), max(1, batch_size)):
            batch = texts[start:start + max(1, batch_size)]
            vectors.extend(_l2_normalize(v) for v in client.embed(batch))
    except (EmbeddingNotConfigured, EmbeddingError) as exc:
        return [], model, str(exc)
    except Exception as exc:
        return [], model, f"{type(exc).__name__}: {exc}"
    _ = started
    return vectors, model, ""
