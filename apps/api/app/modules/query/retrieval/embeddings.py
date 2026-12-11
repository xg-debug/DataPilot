from __future__ import annotations

import hashlib
import math
import re
from functools import lru_cache
from typing import List, Optional, Protocol, Sequence

import httpx

from app.core.config import Settings, get_settings


class EmbeddingClient(Protocol):
    """Protocol for text embedding providers returning dense vectors and model id."""

    def embed_texts(self, texts: Sequence[str]) -> tuple[List[List[float]], str]: ...


def _extract_hash_tokens(text: str) -> List[str]:
    cleaned = (text or "").strip().lower()
    if not cleaned:
        return []
    tokens: List[str] = []
    for seg in re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]+", cleaned):
        if re.fullmatch(r"[\u4e00-\u9fff]+", seg):
            tokens.extend(seg)
            for idx in range(len(seg) - 1):
                tokens.append(seg[idx : idx + 2])
        else:
            tokens.append(seg)
    return tokens


class LocalHashEmbeddingClient:
    """Deterministic L2-normalized n-gram hash embeddings for offline tests and fallback."""

    def __init__(self, dimensions: int = 128, model_name: str = "local-hash-v1") -> None:
        self._dimensions = max(16, dimensions)
        self._model_name = model_name

    def embed_texts(self, texts: Sequence[str]) -> tuple[List[List[float]], str]:
        vectors: List[List[float]] = []
        for text in texts:
            vec = [0.0] * self._dimensions
            for tok in _extract_hash_tokens(text):
                digest = hashlib.sha256(tok.encode("utf-8")).digest()
                bucket = int.from_bytes(digest[:4], "big") % self._dimensions
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                vec[bucket] += sign
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0:
                vec = [round(v / norm, 6) for v in vec]
            vectors.append(vec)
        return vectors, self._model_name


class OpenAICompatibleEmbeddingClient:
    """OpenAI-compatible /embeddings gateway client defaulting to Alibaba Cloud Bailian text-embedding-v3."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()

    def embed_texts(self, texts: Sequence[str]) -> tuple[List[List[float]], str]:
        items = [str(t or " ") for t in texts]
        if not items:
            return [], (self._settings.embedding_model or "text-embedding-v3").strip()

        api_base = self._settings.resolved_embedding_api_base
        model = (self._settings.embedding_model or "text-embedding-v3").strip()
        if not api_base:
            return LocalHashEmbeddingClient(
                dimensions=min(max(self._settings.embedding_dimensions, 64), 256)
            ).embed_texts(items)

        url = f"{api_base.rstrip('/')}/embeddings"
        headers = {"Content-Type": "application/json"}
        api_key = self._settings.resolved_embedding_api_key
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        batch_size = max(1, int(self._settings.embedding_batch_size or 10))
        vectors: List[List[float]] = []
        resolved_model = model

        with httpx.Client(timeout=self._settings.embedding_timeout_seconds) as client:
            for start in range(0, len(items), batch_size):
                chunk = items[start : start + batch_size]
                payload = {
                    "model": model,
                    "input": chunk,
                    "dimensions": self._settings.embedding_dimensions,
                }
                resp = client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                body = resp.json()
                data = sorted(body.get("data") or [], key=lambda item: int(item.get("index", 0)))
                chunk_vectors = [[float(v) for v in (item.get("embedding") or [])] for item in data]
                if len(chunk_vectors) != len(chunk):
                    raise ValueError("Embedding response count mismatch.")
                vectors.extend(chunk_vectors)
                if body.get("model"):
                    resolved_model = str(body["model"])

        if len(vectors) != len(items):
            raise ValueError("Embedding response count mismatch.")
        return vectors, resolved_model


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity safely across equal-length vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(float(a) * float(b) for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(float(a) * float(a) for a in vec_a))
    norm_b = math.sqrt(sum(float(b) * float(b) for b in vec_b))
    if norm_a <= 0 or norm_b <= 0:
        return 0.0
    return dot / (norm_a * norm_b)


def format_pgvector_literal(vec: Sequence[float]) -> str:
    """Format a dense vector as a PostgreSQL pgvector literal."""
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


@lru_cache(maxsize=1)
def get_embedding_client() -> EmbeddingClient:
    settings = get_settings()
    if settings.resolved_embedding_api_base:
        return OpenAICompatibleEmbeddingClient(settings)
    return LocalHashEmbeddingClient(dimensions=128)
