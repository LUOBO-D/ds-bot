"""文本向量化：阿里云百炼 text-embedding（OpenAI 兼容接口）。

只做一件事：把文本变成 float 向量，失败时安静返回 None，调用方退回关键词检索。
"""

from __future__ import annotations

import logging
import math
from typing import Any

import httpx

from .config import settings

log = logging.getLogger("qqbot.embeddings")


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / math.sqrt(na * nb)


class Embedder:
    def __init__(self) -> None:
        self.stats: dict[str, Any] = {"requests": 0, "ok": 0, "failed": 0, "last_ms": None, "last_error": None}
        self._client: httpx.AsyncClient | None = None

    def _get_client(self, timeout: float) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=timeout,
                limits=httpx.Limits(max_connections=4, max_keepalive_connections=4, keepalive_expiry=60),
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    @property
    def enabled(self) -> bool:
        return bool(getattr(settings, "memory_embedding_enabled", False)) and bool(self.api_key)

    @property
    def api_key(self) -> str:
        key = str(getattr(settings, "embedding_api_key", "") or "").strip()
        if not key:
            key = str(getattr(settings, "imagegen_wan_key", "") or "").strip()
        return key

    @property
    def model(self) -> str:
        return str(getattr(settings, "embedding_model", "qwen3.7-text-embedding") or "")

    @property
    def dim(self) -> int:
        try:
            return max(64, int(getattr(settings, "embedding_dim", 1024)))
        except Exception:  # noqa: BLE001
            return 1024

    @property
    def base(self) -> str:
        return str(getattr(settings, "embedding_base", "https://dashscope.aliyuncs.com/compatible-mode/v1")).rstrip("/")

    async def embed(self, texts: list[str]) -> list[list[float]] | None:
        texts = [str(t or "").strip()[:2000] for t in texts if str(t or "").strip()]
        if not texts or not self.enabled:
            return None
        batch = max(1, int(getattr(settings, "memory_embed_batch", 8)))
        timeout = float(getattr(settings, "embedding_timeout", 30))
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        out: list[list[float]] = []
        for start in range(0, len(texts), batch):
            chunk = texts[start : start + batch]
            payload = {"model": self.model, "input": chunk, "dimensions": self.dim, "encoding_format": "float"}
            try:
                client = self._get_client(timeout)
                resp = await client.post(f"{self.base}/embeddings", json=payload, headers=headers)
                self.stats["requests"] += 1
                if resp.status_code != 200:
                    self.stats["failed"] += 1
                    self.stats["last_error"] = f"HTTP {resp.status_code}: {resp.text[:120]}"
                    log.warning("向量化失败 %s: %s", resp.status_code, resp.text[:160])
                    return None
                data = resp.json().get("data") or []
                data.sort(key=lambda item: item.get("index", 0))
                vectors = [list(map(float, item.get("embedding") or [])) for item in data]
                if len(vectors) != len(chunk) or any(not v for v in vectors):
                    self.stats["failed"] += 1
                    self.stats["last_error"] = "返回向量数量不匹配"
                    return None
                out.extend(vectors)
            except Exception as exc:  # noqa: BLE001
                self.stats["failed"] += 1
                self.stats["last_error"] = repr(exc)
                log.warning("向量化请求异常：%s", exc)
                return None
        self.stats["ok"] += 1
        return out

    async def embed_one(self, text: str) -> list[float] | None:
        vectors = await self.embed([text])
        if not vectors:
            return None
        return vectors[0]

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "model": self.model,
            "dim": self.dim,
            "base": self.base,
            "stats": dict(self.stats),
        }
