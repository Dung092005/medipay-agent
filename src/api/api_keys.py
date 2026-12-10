"""User-managed MediPay API key generation, hashing, caching, and user-level quotas."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import time
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import Request, status
from sqlalchemy import text

from src.api.errors import ApiHTTPException
from src.api.limits import (
    CostQuota,
    InMemoryCostQuota,
    InMemoryRateLimiter,
    RateLimiter,
    RedisCostQuota,
    RedisRateLimiter,
)
from src.config import Settings, get_settings
from src.db.session import session_scope
from src.integrations.redis_cache import RedisCacheStore
from src.services.metrics import metrics

logger = logging.getLogger(__name__)

API_KEY_SECRET_PREFIX = "mp_live_"
_POSITIVE_CACHE_TTL_SECONDS = 60
_NEGATIVE_CACHE_TTL_SECONDS = 15
_LAST_USED_TOUCH_INTERVAL_SECONDS = 300.0
_IP_401_LIMIT = 20
_IP_401_WINDOW_SECONDS = 60
_MAX_L1_ENTRIES = 4096
_POSITIVE_NS = "api_key_auth"
_NEGATIVE_NS = "api_key_neg"


def generate_api_key() -> str:
    """Generate a high-entropy MediPay API key (>= 256 bits)."""
    return f"{API_KEY_SECRET_PREFIX}{secrets.token_urlsafe(32)}"


def hash_api_key(raw_key: str, *, pepper: str | None = None) -> str:
    """Hash a raw API key using HMAC-SHA256 (with pepper) or SHA-256."""
    settings = get_settings()
    effective_pepper = (settings.api_key_hash_pepper if pepper is None else pepper).strip()
    if settings.app_env == "production" and not effective_pepper:
        raise RuntimeError("API_KEY_HASH_PEPPER is required in production")
    encoded = raw_key.encode("utf-8")
    if effective_pepper:
        return hmac.new(effective_pepper.encode("utf-8"), encoded, hashlib.sha256).hexdigest()
    return hashlib.sha256(encoded).hexdigest()


def _parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _compute_key_status(
    *,
    revoked_at: datetime | None,
    expires_at: datetime | None,
    now: datetime | None = None,
) -> str:
    if revoked_at is not None:
        return "revoked"
    current = now or datetime.now(UTC)
    if expires_at is not None and expires_at <= current:
        return "expired"
    return "active"


def _row_to_item_dict(row: Any, *, now: datetime | None = None) -> dict[str, Any]:
    created_at = _parse_datetime(row["created_at"]) or datetime.now(UTC)
    last_used_at = _parse_datetime(row["last_used_at"])
    revoked_at = _parse_datetime(row["revoked_at"])
    expires_at = _parse_datetime(row["expires_at"])
    return {
        "key_id": str(row["key_id"]),
        "name": str(row["name"]),
        "key_prefix": str(row["key_prefix"]),
        "key_last4": str(row["key_last4"]),
        "created_at": created_at,
        "last_used_at": last_used_at,
        "revoked_at": revoked_at,
        "expires_at": expires_at,
        "status": _compute_key_status(revoked_at=revoked_at, expires_at=expires_at, now=now),
    }


def _client_ip(request: Request | None) -> str:
    if request is None or request.client is None:
        return "unknown"
    return str(request.client.host or "unknown")


class _IpFailureGuard:
    """Blocks consecutive 401 probing bursts per client IP before hitting DB."""

    def __init__(self, *, limit: int = _IP_401_LIMIT, window_seconds: int = _IP_401_WINDOW_SECONDS) -> None:
        self._limit = limit
        self._window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def is_blocked(self, client_ip: str) -> bool:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        async with self._lock:
            events = self._failures.get(client_ip)
            if not events:
                return False
            while events and events[0] <= cutoff:
                events.popleft()
            if not events:
                self._failures.pop(client_ip, None)
                return False
            return len(events) >= self._limit

    async def record_failure(self, client_ip: str) -> bool:
        """Record a 401 attempt; returns True if IP is still below threshold."""
        now = time.monotonic()
        cutoff = now - self._window_seconds
        async with self._lock:
            events = self._failures.setdefault(client_ip, deque())
            while events and events[0] <= cutoff:
                events.popleft()
            events.append(now)
            if len(self._failures) > _MAX_L1_ENTRIES:
                self._failures = {
                    ip: vals for ip, vals in self._failures.items() if vals and vals[-1] > cutoff
                }
            return len(events) <= self._limit

    async def record_success(self, client_ip: str) -> None:
        async with self._lock:
            self._failures.pop(client_ip, None)

    def clear(self) -> None:
        self._failures.clear()


class _ApiKeyRuntimeState:
    """In-process L1 caches, optional Redis L2, and per-user/per-IP limiters."""

    def __init__(self) -> None:
        self._positive_l1: dict[str, tuple[dict[str, Any], float]] = {}
        self._negative_l1: dict[str, float] = {}
        self._last_used_touch: dict[str, float] = {}
        self._cache_lock = asyncio.Lock()
        self._redis_store: RedisCacheStore | None = None
        self._redis_url: str = ""
        self._user_rate_limiter: RateLimiter | None = None
        self._user_rate_key: tuple[int, int, str, str] | None = None
        self._user_cost_quota: CostQuota | None = None
        self._user_cost_key: tuple[int, int, str, str] | None = None
        self._create_limiter: RateLimiter | None = None
        self._create_key: tuple[int, int, str, str] | None = None
        self._ip_guard = _IpFailureGuard()

    def get_redis_store(self, settings: Settings) -> RedisCacheStore | None:
        url = settings.effective_redis_url
        if not url or settings.app_env == "test":
            return None
        if self._redis_store is None or self._redis_url != url:
            self._redis_store = RedisCacheStore(
                url=url,
                timeout_seconds=settings.redis_socket_timeout_seconds,
            )
            self._redis_url = url
        return self._redis_store

    def get_user_rate_limiter(self, settings: Settings) -> RateLimiter:
        key = (
            settings.api_key_user_rate_limit_requests,
            settings.api_key_user_rate_limit_window_seconds,
            settings.effective_redis_url,
            settings.app_env,
        )
        if self._user_rate_limiter is None or self._user_rate_key != key:
            self._user_rate_limiter = _build_rate_limiter(
                limit=key[0],
                window_seconds=key[1],
                settings=settings,
            )
            self._user_rate_key = key
        return self._user_rate_limiter

    def get_user_cost_quota(self, settings: Settings) -> CostQuota:
        key = (
            settings.api_key_user_cost_quota_units,
            settings.cost_quota_window_seconds,
            settings.effective_redis_url,
            settings.app_env,
        )
        if self._user_cost_quota is None or self._user_cost_key != key:
            self._user_cost_quota = _build_cost_quota(
                limit=key[0],
                window_seconds=key[1],
                settings=settings,
            )
            self._user_cost_key = key
        return self._user_cost_quota

    def get_create_limiter(self, settings: Settings) -> RateLimiter:
        key = (
            settings.api_key_create_limit_per_hour,
            3600,
            settings.effective_redis_url,
            settings.app_env,
        )
        if self._create_limiter is None or self._create_key != key:
            self._create_limiter = _build_rate_limiter(
                limit=key[0],
                window_seconds=key[1],
                settings=settings,
            )
            self._create_key = key
        return self._create_limiter

    def get_ip_guard(self) -> _IpFailureGuard:
        return self._ip_guard

    async def get_cached_principal(self, key_hash: str, settings: Settings) -> tuple[str, dict[str, Any] | None]:
        """Return ('hit', data), ('negative', None), or ('miss', None)."""
        now_mono = time.monotonic()
        async with self._cache_lock:
            neg_exp = self._negative_l1.get(key_hash)
            if neg_exp is not None:
                if neg_exp > now_mono:
                    return ("negative", None)
                self._negative_l1.pop(key_hash, None)

            pos = self._positive_l1.get(key_hash)
            if pos is not None:
                payload, pos_exp = pos
                if pos_exp > now_mono:
                    return ("hit", payload)
                self._positive_l1.pop(key_hash, None)

        store = self.get_redis_store(settings)
        if store is not None:
            neg_val = await store.get_json(_NEGATIVE_NS, key_hash)
            if neg_val is not None:
                async with self._cache_lock:
                    self._prune_if_needed(now_mono)
                    self._negative_l1[key_hash] = now_mono + _NEGATIVE_CACHE_TTL_SECONDS
                return ("negative", None)

            cached = await store.get_json(_POSITIVE_NS, key_hash)
            if isinstance(cached, dict) and cached.get("owner_uid") and cached.get("key_id"):
                async with self._cache_lock:
                    self._prune_if_needed(now_mono)
                    self._positive_l1[key_hash] = (cached, now_mono + _POSITIVE_CACHE_TTL_SECONDS)
                return ("hit", cached)

        return ("miss", None)

    async def set_positive(self, key_hash: str, payload: dict[str, Any], settings: Settings) -> None:
        ttl = _POSITIVE_CACHE_TTL_SECONDS
        expires_at = _parse_datetime(payload.get("expires_at"))
        if expires_at is not None:
            remaining = int((expires_at - datetime.now(UTC)).total_seconds())
            if remaining <= 0:
                await self.set_negative(key_hash, settings)
                return
            ttl = min(ttl, remaining)
        now_mono = time.monotonic()
        async with self._cache_lock:
            self._prune_if_needed(now_mono)
            self._negative_l1.pop(key_hash, None)
            self._positive_l1[key_hash] = (payload, now_mono + ttl)
        store = self.get_redis_store(settings)
        if store is not None:
            await store.set_json(_POSITIVE_NS, key_hash, payload, ttl_seconds=ttl)

    async def set_negative(self, key_hash: str, settings: Settings) -> None:
        now_mono = time.monotonic()
        async with self._cache_lock:
            self._prune_if_needed(now_mono)
            self._positive_l1.pop(key_hash, None)
            self._negative_l1[key_hash] = now_mono + _NEGATIVE_CACHE_TTL_SECONDS
        store = self.get_redis_store(settings)
        if store is not None:
            await store.set_json(_NEGATIVE_NS, key_hash, {"invalid": True}, ttl_seconds=_NEGATIVE_CACHE_TTL_SECONDS)

    async def invalidate(self, key_hash: str, settings: Settings) -> None:
        now_mono = time.monotonic()
        async with self._cache_lock:
            self._positive_l1.pop(key_hash, None)
            self._negative_l1[key_hash] = now_mono + _POSITIVE_CACHE_TTL_SECONDS
        store = self.get_redis_store(settings)
        if store is not None:
            await store.delete(_POSITIVE_NS, key_hash)
            await store.set_json(_NEGATIVE_NS, key_hash, {"revoked": True}, ttl_seconds=_POSITIVE_CACHE_TTL_SECONDS)

    def should_touch_last_used(self, key_id: str) -> bool:
        now_mono = time.monotonic()
        last = self._last_used_touch.get(key_id)
        if last is not None and (now_mono - last) < _LAST_USED_TOUCH_INTERVAL_SECONDS:
            return False
        if len(self._last_used_touch) >= _MAX_L1_ENTRIES:
            cutoff = now_mono - _LAST_USED_TOUCH_INTERVAL_SECONDS
            self._last_used_touch = {
                k: v for k, v in self._last_used_touch.items() if v > cutoff
            }
        self._last_used_touch[key_id] = now_mono
        return True

    def _prune_if_needed(self, now_mono: float) -> None:
        if len(self._positive_l1) >= _MAX_L1_ENTRIES:
            self._positive_l1 = {
                k: v for k, v in self._positive_l1.items() if v[1] > now_mono
            }
            if len(self._positive_l1) >= _MAX_L1_ENTRIES:
                self._positive_l1.clear()
        if len(self._negative_l1) >= _MAX_L1_ENTRIES:
            self._negative_l1 = {
                k: v for k, v in self._negative_l1.items() if v > now_mono
            }
            if len(self._negative_l1) >= _MAX_L1_ENTRIES:
                self._negative_l1.clear()

    def clear(self) -> None:
        self._positive_l1.clear()
        self._negative_l1.clear()
        self._last_used_touch.clear()
        self._redis_store = None
        self._redis_url = ""
        self._user_rate_limiter = None
        self._user_rate_key = None
        self._user_cost_quota = None
        self._user_cost_key = None
        self._create_limiter = None
        self._create_key = None
        self._ip_guard.clear()


_state = _ApiKeyRuntimeState()


def reset_api_key_state() -> None:
    """Reset in-memory API key caches and limiters (intended for tests)."""
    _state.clear()


def _build_rate_limiter(*, limit: int, window_seconds: int, settings: Settings) -> RateLimiter:
    if settings.effective_redis_url and settings.app_env != "test":
        return RedisRateLimiter(
            url=settings.effective_redis_url,
            limit=limit,
            window_seconds=window_seconds,
            timeout_seconds=settings.redis_socket_timeout_seconds,
        )
    return InMemoryRateLimiter(limit=limit, window_seconds=window_seconds)


def _build_cost_quota(*, limit: int, window_seconds: int, settings: Settings) -> CostQuota:
    if settings.effective_redis_url and settings.app_env != "test":
        return RedisCostQuota(
            url=settings.effective_redis_url,
            limit=limit,
            window_seconds=window_seconds,
            timeout_seconds=settings.redis_socket_timeout_seconds,
        )
    return InMemoryCostQuota(limit=limit, window_seconds=window_seconds)


def _ensure_api_keys_enabled(settings: Settings) -> None:
    if not settings.api_keys_enabled:
        raise ApiHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tính năng API key hiện chưa được bật",
            code="api_keys_disabled",
        )


async def create_api_key(
    *,
    user: dict[str, Any],
    name: str,
    expires_in_days: int | None,
    client_ip: str = "unknown",
    request_id: str = "",
) -> dict[str, Any]:
    settings = get_settings()
    _ensure_api_keys_enabled(settings)

    if settings.api_key_require_verified_email and user.get("email_verified") is not True:
        raise ApiHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cần xác thực email trước khi tạo API key",
            code="email_not_verified",
        )

    owner_uid = str(user.get("uid") or "").strip()
    if not owner_uid:
        raise ApiHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user identity",
            code="unauthorized",
        )

    create_limiter = _state.get_create_limiter(settings)
    if not await create_limiter.allow(f"apikey_create:{owner_uid}"):
        raise ApiHTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Bạn đã tạo quá nhiều API key trong một giờ qua. Vui lòng thử lại sau.",
            code="rate_limited",
            headers={"Retry-After": "3600"},
        )

    raw_key = generate_api_key()
    key_hash = hash_api_key(raw_key)
    key_id = str(uuid.uuid4())
    key_last4 = raw_key[-4:]
    now = datetime.now(UTC)
    expires_at = now + timedelta(days=expires_in_days) if expires_in_days is not None else None
    email = str(user.get("email") or "")
    display_name = str(user.get("name") or "")
    photo_url = str(user.get("picture") or "")

    async with session_scope() as session:
        await session.execute(
            text(
                """
                INSERT INTO users(uid, email, display_name, photo_url, role)
                VALUES (:uid, :email, :display_name, :photo_url, 'user')
                ON CONFLICT (uid) DO NOTHING
                """
            ),
            {
                "uid": owner_uid,
                "email": email,
                "display_name": display_name,
                "photo_url": photo_url,
            },
        )
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": f"api_keys:{owner_uid}"},
        )
        count_result = await session.execute(
            text(
                """
                SELECT COUNT(*) FROM public.api_keys
                WHERE owner_uid = :owner_uid
                  AND revoked_at IS NULL
                  AND (expires_at IS NULL OR expires_at > now())
                """
            ),
            {"owner_uid": owner_uid},
        )
        active_count = int(count_result.scalar_one() or 0)
        if active_count >= settings.api_key_max_per_user:
            await session.rollback()
            raise ApiHTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Đã đạt giới hạn tối đa {settings.api_key_max_per_user} API key đang hoạt động",
                code="api_key_limit_reached",
            )

        insert_result = await session.execute(
            text(
                """
                INSERT INTO public.api_keys(
                    key_id, owner_uid, name, key_prefix, key_last4, key_hash, expires_at
                ) VALUES (
                    :key_id, :owner_uid, :name, :key_prefix, :key_last4, :key_hash, :expires_at
                )
                RETURNING key_id, name, key_prefix, key_last4, created_at, last_used_at, revoked_at, expires_at
                """
            ),
            {
                "key_id": key_id,
                "owner_uid": owner_uid,
                "name": name,
                "key_prefix": API_KEY_SECRET_PREFIX,
                "key_last4": key_last4,
                "key_hash": key_hash,
                "expires_at": expires_at,
            },
        )
        row = insert_result.mappings().first()
        await session.commit()

    logger.info(
        "API key created",
        extra={
            "event": "api_key_created",
            "owner_uid": owner_uid,
            "key_id": key_id,
            "ip": client_ip,
            "request_id": request_id,
        },
    )
    if row is not None:
        item = _row_to_item_dict(row, now=now)
    else:
        item = {
            "key_id": key_id,
            "name": name,
            "key_prefix": API_KEY_SECRET_PREFIX,
            "key_last4": key_last4,
            "created_at": now,
            "last_used_at": None,
            "revoked_at": None,
            "expires_at": expires_at,
            "status": "active",
        }
    return {**item, "api_key": raw_key}


async def list_api_keys(*, owner_uid: str) -> list[dict[str, Any]]:
    settings = get_settings()
    _ensure_api_keys_enabled(settings)
    now = datetime.now(UTC)
    async with session_scope() as session:
        result = await session.execute(
            text(
                """
                SELECT key_id, name, key_prefix, key_last4, created_at, last_used_at, revoked_at, expires_at
                FROM public.api_keys
                WHERE owner_uid = :owner_uid
                ORDER BY created_at DESC
                """
            ),
            {"owner_uid": owner_uid},
        )
        rows = result.mappings().all()
    return [_row_to_item_dict(row, now=now) for row in rows]


async def revoke_api_key(
    *,
    owner_uid: str,
    key_id: str,
    client_ip: str = "unknown",
    request_id: str = "",
) -> None:
    settings = get_settings()
    _ensure_api_keys_enabled(settings)
    try:
        normalized_id = str(UUID(str(key_id)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ApiHTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API key not found",
            code="not_found",
        ) from exc

    async with session_scope() as session:
        result = await session.execute(
            text(
                """
                UPDATE public.api_keys
                SET revoked_at = COALESCE(revoked_at, now())
                WHERE key_id = :key_id AND owner_uid = :owner_uid
                RETURNING key_id, key_hash
                """
            ),
            {"key_id": normalized_id, "owner_uid": owner_uid},
        )
        row = result.mappings().first()
        if row is None:
            await session.rollback()
            raise ApiHTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="API key not found",
                code="not_found",
            )
        await session.commit()

    key_hash = str(row.get("key_hash") or "")
    if key_hash:
        await _state.invalidate(key_hash, settings)

    logger.info(
        "API key revoked",
        extra={
            "event": "api_key_revoked",
            "owner_uid": owner_uid,
            "key_id": normalized_id,
            "ip": client_ip,
            "request_id": request_id,
        },
    )


async def _touch_last_used_if_due(key_id: str) -> None:
    if not _state.should_touch_last_used(key_id):
        return
    try:
        async with session_scope() as session:
            await session.execute(
                text(
                    "UPDATE public.api_keys SET last_used_at = now() "
                    "WHERE key_id = :key_id AND revoked_at IS NULL"
                ),
                {"key_id": key_id},
            )
            await session.commit()
    except Exception:
        logger.warning("Failed to update api_key last_used_at", extra={"key_id": key_id}, exc_info=True)


def _invalid_api_key_error() -> ApiHTTPException:
    return ApiHTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired API key",
        code="invalid_api_key",
    )


async def _reject_with_ip_guard(
    *,
    client_ip: str,
    outcome: str,
) -> None:
    metrics.inc("api_key_requests_total", outcome=outcome)
    allowed = await _state.get_ip_guard().record_failure(client_ip)
    if not allowed:
        metrics.inc("api_key_requests_total", outcome="ip_rate_limited")
        raise ApiHTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed API key attempts",
            code="rate_limited",
            headers={"Retry-After": str(_IP_401_WINDOW_SECONDS)},
        )
    raise _invalid_api_key_error()


async def authenticate_api_key_request(request: Request | None, raw_token: str) -> dict[str, Any]:
    """Authenticate an API key request and enforce account-level rate/cost limits."""
    settings = get_settings()
    client_ip = _client_ip(request)

    if not settings.api_keys_enabled:
        metrics.inc("api_key_requests_total", outcome="disabled")
        raise _invalid_api_key_error()

    if await _state.get_ip_guard().is_blocked(client_ip):
        metrics.inc("api_key_requests_total", outcome="ip_rate_limited")
        raise ApiHTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed API key attempts",
            code="rate_limited",
            headers={"Retry-After": str(_IP_401_WINDOW_SECONDS)},
        )

    if not raw_token.startswith(API_KEY_SECRET_PREFIX) or not (20 <= len(raw_token) <= 200):
        await _reject_with_ip_guard(client_ip=client_ip, outcome="invalid")

    key_hash = hash_api_key(raw_token)
    cache_status, cached = await _state.get_cached_principal(key_hash, settings)

    if cache_status == "negative":
        await _reject_with_ip_guard(client_ip=client_ip, outcome="invalid")

    principal_record: dict[str, Any] | None = None
    now = datetime.now(UTC)

    if cache_status == "hit" and cached is not None:
        cached_hash = str(cached.get("key_hash") or "")
        if not cached_hash or not hmac.compare_digest(cached_hash, key_hash):
            await _state.set_negative(key_hash, settings)
            await _reject_with_ip_guard(client_ip=client_ip, outcome="invalid")
        expires_at = _parse_datetime(cached.get("expires_at"))
        if expires_at is not None and expires_at <= now:
            await _state.set_negative(key_hash, settings)
            await _reject_with_ip_guard(client_ip=client_ip, outcome="expired")
        principal_record = cached
    else:
        async with session_scope() as session:
            result = await session.execute(
                text(
                    """
                    SELECT key_id, owner_uid, key_hash, revoked_at, expires_at
                    FROM public.api_keys
                    WHERE key_hash = :key_hash
                    """
                ),
                {"key_hash": key_hash},
            )
            row = result.mappings().first()

        if row is None:
            await _state.set_negative(key_hash, settings)
            await _reject_with_ip_guard(client_ip=client_ip, outcome="invalid")

        row_hash = str(row["key_hash"])
        if not hmac.compare_digest(row_hash, key_hash):
            await _state.set_negative(key_hash, settings)
            await _reject_with_ip_guard(client_ip=client_ip, outcome="invalid")

        revoked_at = _parse_datetime(row["revoked_at"])
        expires_at = _parse_datetime(row["expires_at"])
        key_status = _compute_key_status(revoked_at=revoked_at, expires_at=expires_at, now=now)
        if key_status != "active":
            await _state.set_negative(key_hash, settings)
            await _reject_with_ip_guard(client_ip=client_ip, outcome=key_status)

        principal_record = {
            "key_id": str(row["key_id"]),
            "owner_uid": str(row["owner_uid"]),
            "key_hash": row_hash,
            "expires_at": expires_at.isoformat() if expires_at is not None else None,
        }
        await _state.set_positive(key_hash, principal_record, settings)

    await _state.get_ip_guard().record_success(client_ip)
    owner_uid = str(principal_record["owner_uid"])
    key_id = str(principal_record["key_id"])

    await _touch_last_used_if_due(key_id)

    # FR-13 & FR-14: Enforce account-level rate limit and cost quota in dedicated apikey: namespace.
    user_rate_limiter = _state.get_user_rate_limiter(settings)
    if not await user_rate_limiter.allow(f"apikey:{owner_uid}"):
        metrics.inc("api_key_requests_total", outcome="rate_limited")
        raise ApiHTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests",
            code="rate_limited",
            headers={"Retry-After": str(settings.api_key_user_rate_limit_window_seconds)},
        )

    content_length = request.headers.get("content-length") if request is not None else None
    try:
        parsed_length = int(content_length) if content_length else 1_024
    except ValueError:
        parsed_length = 1_024
    body_units = max(256, min(4_096, parsed_length // 4))

    user_cost_quota = _state.get_user_cost_quota(settings)
    if not await user_cost_quota.allow(f"apikey:{owner_uid}", body_units):
        metrics.inc("api_key_requests_total", outcome="quota_exceeded")
        raise ApiHTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Usage quota exceeded",
            code="cost_quota_exceeded",
            headers={"Retry-After": str(settings.cost_quota_window_seconds)},
        )

    metrics.inc("api_key_requests_total", outcome="valid")
    return {
        "uid": owner_uid,
        "key_id": key_id,
        "auth_method": "api_key",
        "role": "user",
    }
