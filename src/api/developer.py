"""MediPay-issued developer API keys and OpenAI-compatible developer endpoints."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
import time
import uuid
from collections import deque
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text

from src.api.auth import is_api_key_token, verify_firebase_token
from src.api.public_contract import public_citations
from src.api.routes import run_agent
from src.config import get_settings
from src.db.session import session_scope
from src.models.schemas import ChatRequest, ChatResponse

router = APIRouter(tags=["Developer API"])
bearer = HTTPBearer(auto_error=False)
MODEL = "medipay-agent"
KEY_LIMIT = 5
DAILY_LIMIT = 100  # Per account (UTC), including failed provider calls.
GLOBAL_DAILY_LIMIT = 500  # System-wide daily cap (UTC) across all developer accounts.
KEY_PATTERN = re.compile(r"(?:sk|mp)_live_[A-Za-z0-9_-]{43}\Z")
META = "key_id, name, key_prefix, created_at, revoked_at, last_used_at, request_count"

_IP_401_LIMIT = 20
_IP_401_WINDOW_SECONDS = 60
_MAX_TRACKED_IPS = 4096


def _legacy_sha256(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def digest_key(key: str, *, pepper: str | None = None) -> str:
    """Hash a raw developer API key with HMAC-SHA256 (when peppered) or SHA-256."""
    effective_pepper = (get_settings().api_key_hash_pepper if pepper is None else pepper).strip()
    encoded = key.encode("ascii")
    if effective_pepper:
        return hmac.new(effective_pepper.encode("utf-8"), encoded, hashlib.sha256).hexdigest()
    return hashlib.sha256(encoded).hexdigest()


def _lookup_hashes(key: str) -> tuple[str, str]:
    primary = digest_key(key)
    legacy = _legacy_sha256(key)
    return primary, legacy


def generate_key() -> str:
    """Generate a high-entropy MediPay live API key (256-bit random token)."""
    return "sk_live_" + secrets.token_urlsafe(32)


class _IpFailureGuard:
    """Blocks consecutive invalid-key probing bursts per client IP before hitting DB."""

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

    async def record_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        async with self._lock:
            events = self._failures.setdefault(client_ip, deque())
            while events and events[0] <= cutoff:
                events.popleft()
            events.append(now)
            if len(self._failures) > _MAX_TRACKED_IPS:
                self._failures = {
                    ip: vals for ip, vals in self._failures.items() if vals and vals[-1] > cutoff
                }

    async def record_success(self, client_ip: str) -> None:
        async with self._lock:
            self._failures.pop(client_ip, None)

    def clear(self) -> None:
        self._failures.clear()


_ip_guard = _IpFailureGuard()


def reset_developer_guard() -> None:
    """Reset the in-memory per-IP brute-force guard (intended for tests)."""
    _ip_guard.clear()


class KeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Name cannot be blank")
        return value


class KeyInfo(BaseModel):
    key_id: str
    name: str
    key_prefix: str
    created_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
    request_count: int


class NewKey(KeyInfo):
    api_key: str


class DeveloperUsage(BaseModel):
    daily_used: int
    daily_limit: int
    active_keys: int
    key_limit: int


def _resolve_owner_profile(
    credentials: HTTPAuthorizationCredentials | None,
) -> dict[str, str]:
    if credentials is not None and is_api_key_token(credentials.credentials):
        raise HTTPException(401, "Sign in with Google or Firebase to manage API keys")
    if credentials is None:
        settings = get_settings()
        if settings.app_env == "development":
            return {
                "uid": "dev-anonymous",
                "email": "dev@localhost",
                "display_name": "Developer Local",
                "photo_url": "",
            }
        raise HTTPException(401, "Sign in with Google or Firebase to manage API keys")

    user = verify_firebase_token(credentials)
    uid = str(user.get("uid") or user.get("sub") or "")
    if not uid or user.get("guest"):
        raise HTTPException(401, "A verified user account is required")
    return {
        "uid": uid,
        "email": str(user.get("email") or ""),
        "display_name": str(user.get("name") or ""),
        "photo_url": str(user.get("picture") or ""),
    }


async def require_owner(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> str:
    """Authenticate a logged-in MediPay user for key management endpoints."""
    return _resolve_owner_profile(credentials)["uid"]


async def _ensure_user_row(session: Any, profile: dict[str, str]) -> None:
    await session.execute(
        text(
            "INSERT INTO public.users (uid, email, display_name, photo_url, role) "
            "VALUES (:uid, :email, :display_name, :photo_url, 'user') "
            "ON CONFLICT (uid) DO NOTHING"
        ),
        profile,
    )


@router.get("/developer/keys", response_model=list[KeyInfo])
async def list_keys(response: Response, owner: str = Depends(require_owner)):
    """List developer API keys owned by the current authenticated user."""
    response.headers["Cache-Control"] = "no-store"
    async with session_scope() as session:
        rows = await session.execute(
            text(
                f"SELECT {META} FROM public.developer_api_keys "
                "WHERE owner_uid=:owner "
                "ORDER BY (revoked_at IS NULL) DESC, created_at DESC LIMIT 100"
            ),
            {"owner": owner},
        )
        return [KeyInfo(**row) for row in rows.mappings().all()]


@router.get("/developer/usage", response_model=DeveloperUsage)
async def get_usage(response: Response, owner: str = Depends(require_owner)):
    """Return today's UTC daily request usage and active key count."""
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    key_limit = getattr(settings, "developer_key_limit", KEY_LIMIT)
    daily_limit = getattr(settings, "developer_daily_limit", DAILY_LIMIT)
    async with session_scope() as session:
        used_row = await session.execute(
            text(
                "SELECT requests FROM public.developer_api_daily_usage "
                "WHERE owner_uid=:owner AND usage_day=(now() AT TIME ZONE 'UTC')::date"
            ),
            {"owner": owner},
        )
        active_row = await session.execute(
            text(
                "SELECT count(*) FROM public.developer_api_keys "
                "WHERE owner_uid=:owner AND revoked_at IS NULL"
            ),
            {"owner": owner},
        )
        return DeveloperUsage(
            daily_used=int(used_row.scalar_one_or_none() or 0),
            daily_limit=daily_limit,
            active_keys=int(active_row.scalar_one() or 0),
            key_limit=key_limit,
        )


@router.post("/developer/keys", response_model=NewKey, status_code=201)
async def create_key(
    body: KeyCreate,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
):
    """Create a new developer API key; the raw secret is returned once only."""
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    key_limit = getattr(settings, "developer_key_limit", KEY_LIMIT)
    profile = _resolve_owner_profile(credentials)
    owner = profile["uid"]
    secret = generate_key()
    async with session_scope() as session:
        await _ensure_user_row(session, profile)
        # Serialize creation per registered account to prevent quota races.
        registered = await session.execute(
            text("SELECT uid FROM public.users WHERE uid=:owner FOR UPDATE"),
            {"owner": owner},
        )
        if registered.scalar_one_or_none() is None:
            raise HTTPException(403, "Register your MediPay account first")
        count = await session.execute(
            text(
                "SELECT count(*) FROM public.developer_api_keys "
                "WHERE owner_uid=:owner AND revoked_at IS NULL"
            ),
            {"owner": owner},
        )
        if count.scalar_one() >= key_limit:
            raise HTTPException(409, f"Maximum {key_limit} active keys per account")
        rows = await session.execute(
            text(
                "INSERT INTO public.developer_api_keys"
                "(key_id, owner_uid, name, key_prefix, key_hash) "
                f"VALUES (:id, :owner, :name, :prefix, :hash) RETURNING {META}"
            ),
            {
                "id": uuid.uuid4().hex,
                "owner": owner,
                "name": body.name,
                "prefix": secret[:16],
                "hash": digest_key(secret),
            },
        )
        result = NewKey(**rows.mappings().one(), api_key=secret)
        await session.commit()
        return result


@router.delete("/developer/keys/{key_id}", status_code=204)
async def revoke_key(key_id: str, owner: str = Depends(require_owner)):
    """Revoke an active developer API key immediately."""
    async with session_scope() as session:
        rows = await session.execute(
            text(
                "UPDATE public.developer_api_keys "
                "SET revoked_at=COALESCE(revoked_at, now()) "
                "WHERE key_id=:id AND owner_uid=:owner RETURNING key_id"
            ),
            {"id": key_id, "owner": owner},
        )
        if rows.scalar_one_or_none() is None:
            raise HTTPException(404, "API key not found")
        await session.commit()
    return Response(status_code=204)


def _extract_raw_key(
    credentials: HTTPAuthorizationCredentials | None,
    request: Request | None = None,
) -> str:
    if request is not None:
        header_key = (request.headers.get("x-api-key") or "").strip()
        if header_key:
            return header_key
    if credentials is not None:
        return credentials.credentials.strip()
    return ""


def _client_ip(request: Request | None) -> str:
    if request is None:
        return "unknown"
    forwarded_for = (request.headers.get("x-forwarded-for") or "").strip()
    if forwarded_for:
        leftmost = forwarded_for.split(",", 1)[0].strip()
        if leftmost:
            return leftmost
    if request.client is not None and request.client.host:
        return str(request.client.host)
    return "unknown"


async def authenticate_key(
    credentials: HTTPAuthorizationCredentials | None,
    *,
    charge: bool = True,
    request: Request | None = None,
) -> str:
    """Validate an incoming developer API key (Bearer or X-API-Key) and charge daily quota."""
    client_ip = _client_ip(request)
    if client_ip != "unknown" and await _ip_guard.is_blocked(client_ip):
        raise HTTPException(
            status_code=429,
            detail="Too many failed API key attempts; retry later",
            headers={"Retry-After": str(_IP_401_WINDOW_SECONDS)},
        )

    raw_key = _extract_raw_key(credentials, request)
    if not raw_key or not KEY_PATTERN.fullmatch(raw_key):
        if client_ip != "unknown":
            await _ip_guard.record_failure(client_ip)
        raise HTTPException(401, "A valid MediPay developer API key is required")

    settings = get_settings()
    daily_limit = getattr(settings, "developer_daily_limit", DAILY_LIMIT)
    global_daily_limit = getattr(settings, "developer_global_daily_limit", GLOBAL_DAILY_LIMIT)
    primary_hash, legacy_hash = _lookup_hashes(raw_key)

    async with session_scope() as session:
        rows = await session.execute(
            text(
                "SELECT key_id, owner_uid FROM public.developer_api_keys "
                "WHERE key_hash IN (:primary_hash, :legacy_hash) "
                "AND revoked_at IS NULL FOR UPDATE"
            ),
            {"primary_hash": primary_hash, "legacy_hash": legacy_hash},
        )
        row = rows.mappings().first()
        if row is None:
            if client_ip != "unknown":
                await _ip_guard.record_failure(client_ip)
            raise HTTPException(401, "Invalid or revoked API key")

        owner = str(row["owner_uid"])
        if charge:
            if global_daily_limit > 0:
                global_used_row = await session.execute(
                    text(
                        "SELECT COALESCE(SUM(requests), 0) "
                        "FROM public.developer_api_daily_usage "
                        "WHERE usage_day=(now() AT TIME ZONE 'UTC')::date"
                    )
                )
                if int(global_used_row.scalar_one() or 0) >= global_daily_limit:
                    raise HTTPException(
                        429,
                        "System daily developer quota exhausted (resets at 00:00 UTC)",
                    )
            quota = await session.execute(
                text(
                    "INSERT INTO public.developer_api_daily_usage(owner_uid, usage_day, requests) "
                    "VALUES (:owner, (now() AT TIME ZONE 'UTC')::date, 1) "
                    "ON CONFLICT(owner_uid, usage_day) DO UPDATE "
                    "SET requests=developer_api_daily_usage.requests+1 "
                    "WHERE developer_api_daily_usage.requests < :limit "
                    "RETURNING requests"
                ),
                {"owner": owner, "limit": daily_limit},
            )
            if quota.scalar_one_or_none() is None:
                raise HTTPException(429, "Daily developer quota exhausted (resets at 00:00 UTC)")
            await session.execute(
                text(
                    "UPDATE public.developer_api_keys "
                    "SET last_used_at=now(), request_count=request_count+1 "
                    "WHERE key_id=:id"
                ),
                {"id": row["key_id"]},
            )
        await session.commit()
        if client_ip != "unknown":
            await _ip_guard.record_success(client_ip)
        return owner


async def answer_question(message: str, request: Request) -> ChatResponse:
    """Execute the grounded MediPay GraphRAG agent for a developer API call."""
    result = await run_agent(
        message,
        feature="chat",
        request_id=getattr(request.state, "request_id", None),
    )
    answer = result.get("response")
    if not isinstance(answer, str) or not answer.strip():
        raise HTTPException(502, "Chat provider returned an empty response")
    citations = public_citations([v for v in result.get("citations", []) if isinstance(v, dict)])
    return ChatResponse(response=answer.strip(), citations=citations)


@router.post("/developer/chat", response_model=ChatResponse)
async def developer_chat(
    body: ChatRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
):
    """Stateless MediPay chat endpoint authenticated by a developer API key."""
    if body.conversation_id or body.turn_id:
        raise HTTPException(422, "Developer chat is stateless; omit conversation_id and turn_id")
    await authenticate_key(credentials, request=request)
    return await answer_question(body.message, request)


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    raise ValueError("Message content must be a string or text content blocks")


class CompletionMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: Literal["system", "user", "assistant"]
    content: str | list[dict[str, Any]]

    @field_validator("content")
    @classmethod
    def normalize_content(cls, value: str | list[dict[str, Any]]) -> str:
        text_value = _extract_message_text(value).strip()
        if not text_value:
            raise ValueError("Message content cannot be empty")
        if len(text_value) > 5000:
            raise ValueError("Message content cannot exceed 5000 characters")
        return text_value


class CompletionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    model: Literal["medipay-agent"] = MODEL
    messages: list[CompletionMessage] = Field(min_length=1, max_length=20)
    stream: Literal[False] = False

    def latest_user_message(self) -> str:
        for item in reversed(self.messages):
            if item.role == "user":
                return ChatRequest(message=item.content).message
        raise ValueError("At least one user message is required")


@router.get("/models")
async def models(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
):
    """OpenAI-compatible models listing endpoint."""
    await authenticate_key(credentials, charge=False, request=request)
    return {
        "object": "list",
        "data": [{"id": MODEL, "object": "model", "created": 0, "owned_by": "medipay"}],
    }


@router.post("/chat/completions")
async def completions(
    body: CompletionRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict[str, Any]:
    """OpenAI-compatible chat completions endpoint backed by MediPay GraphRAG."""
    try:
        message = body.latest_user_message()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await authenticate_key(credentials, request=request)
    answer = await answer_question(message, request)
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": answer.response},
                "finish_reason": "stop",
            }
        ],
        "citations": [c.model_dump(mode="json") for c in answer.citations],
    }
