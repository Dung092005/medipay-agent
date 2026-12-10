from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import redis.asyncio as redis

logger = logging.getLogger(__name__)


class RedisCacheStore:
    """Bộ nhớ đệm Redis bất đồng bộ có cơ chế bỏ qua lỗi an toàn (Fail-open)."""

    def __init__(
        self,
        *,
        url: str,
        timeout_seconds: float = 1.5,
        key_prefix: str = "medipay:cache",
    ) -> None:
        self._key_prefix = key_prefix
        self._client = redis.from_url(
            url.strip(),
            decode_responses=True,
            socket_timeout=timeout_seconds,
            socket_connect_timeout=timeout_seconds,
        )

    def _make_key(self, namespace: str, raw_key: str) -> str:
        # Băm chuỗi câu hỏi tiếng Việt thành mã SHA-256 gọn 64 ký tự làm key trong Redis
        digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        return f"{self._key_prefix}:{namespace}:{digest}"

    async def get_json(self, namespace: str, raw_key: str) -> Any | None:
        key = self._make_key(namespace, raw_key)
        try:
            payload = await self._client.get(key)
            if payload is None:
                return None
            return json.loads(payload)
        except Exception:
            # Nếu Redis mất mạng -> trả về None để hệ thống tự lùi về RAM/DB, không sập app
            logger.warning("Redis cache read failed for namespace=%s", namespace, exc_info=True)
            return None

    async def set_json(
        self,
        namespace: str,
        raw_key: str,
        value: Any,
        *,
        ttl_seconds: int,
    ) -> bool:
        if ttl_seconds <= 0:
            return False
        key = self._make_key(namespace, raw_key)
        try:
            payload = json.dumps(value, ensure_ascii=False)
            await self._client.set(key, payload, ex=ttl_seconds)
            return True
        except Exception:
            logger.warning("Redis cache write failed for namespace=%s", namespace, exc_info=True)
            return False

    async def delete(self, namespace: str, raw_key: str) -> bool:
        key = self._make_key(namespace, raw_key)
        try:
            await self._client.delete(key)
            return True
        except Exception:
            logger.warning("Redis cache delete failed for namespace=%s", namespace, exc_info=True)
            return False

    async def ping(self) -> bool:
        try:
            return bool(await self._client.ping())
        except Exception:
            return False

    async def close(self) -> None:
        try:
            await self._client.aclose()
        except Exception:
            logger.debug("Redis cache close ignored error", exc_info=True)
