"""Embedding port with a local model and a deterministic fake.

FastEmbedder runs BAAI/bge-small-en-v1.5 through ONNX on the CPU: no API key, no GPU, ~130 MB
model downloaded once. Swapping in a hosted model (OpenAI, Voyage, Cohere) is one class.
"""

import asyncio
import hashlib
import math
import re
from pathlib import Path
from typing import Protocol

from app.config import Settings
from app.db.models import EMBEDDING_DIM


class Embedder(Protocol):
    model_name: str
    dim: int

    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class FastEmbedder:
    def __init__(self, model_name: str, cache_dir: Path) -> None:
        self.model_name = model_name
        self.dim = EMBEDDING_DIM
        self._cache_dir = cache_dir
        self._model = None

    def _load(self):
        if self._model is None:
            from fastembed import TextEmbedding  # heavy import, only when used
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            self._model = TextEmbedding(self.model_name, cache_dir=str(self._cache_dir))
        return self._model

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        def run():
            return [v.tolist() for v in self._load().embed(texts, batch_size=32)]
        return await asyncio.to_thread(run)

    async def embed_query(self, text: str) -> list[float]:
        # bge models expect an instruction prefix on queries; query_embed adds it.
        def run():
            return next(iter(self._load().query_embed(text))).tolist()
        return await asyncio.to_thread(run)

    async def warm_up(self) -> None:
        await asyncio.to_thread(self._load)


_TOKEN = re.compile(r"[a-z0-9]+")


class HashingEmbedder:
    """Feature-hashed bag of words (and bigrams), L2-normalised. Deterministic and instant;
    captures keyword overlap only. For tests and offline development."""

    model_name = "hashing-v1"

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        toks = _TOKEN.findall(text.lower())
        for feat in toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:], strict=False)]:
            h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "big")
            v[h % self.dim] += 1.0 if (h >> 32) & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def make_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "hashing":
        return HashingEmbedder()
    return FastEmbedder(settings.embedding_model, settings.embedding_cache_dir)
