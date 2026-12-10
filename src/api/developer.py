"""MediPay-issued developer keys; distinct from user authentication tokens."""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
import uuid
from datetime import datetime
from typing import Any, Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text

from src.api.auth import verify_firebase_token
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
KEY_PATTERN = re.compile(r"(?:sk|mp)_live_[A-Za-z0-9_-]{43}\Z")
META = (
    "key_id, name, key_prefix, created_at, revoked_at, last_used_at, request_count, "
    "(key_encrypted IS NOT NULL AND revoked_at IS NULL) AS can_copy"
)


def _fernet() -> Fernet:
    settings = get_settings()
    seed = (
        settings.developer_key_encryption_secret.strip()
        or settings.effective_database_url.strip()
        or settings.openai_api_key.strip()
        or "medipay-local-dev-key"
    )
    derived = hashlib.sha256(f"medipay-dev-key-v1:{seed}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_key(raw_key: str) -> str:
    """Encrypt a developer API key for owner-only copy-back from the portal."""
    return _fernet().encrypt(raw_key.encode("ascii")).decode("ascii")


def decrypt_key(ciphertext: str | None) -> str | None:
    """Decrypt a stored developer API key, returning None when invalid or missing."""
    if not ciphertext:
        return None
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("ascii")
    except (InvalidToken, ValueError, TypeError):
        return None


def digest_key(key: str) -> str:
    """Hash a raw developer API key with SHA-256 before persistence or lookup."""
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def generate_key() -> str:
    """Generate a high-entropy MediPay live API key."""
    return "sk_live_" + secrets.token_urlsafe(32)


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
    can_copy: bool = False


class NewKey(KeyInfo):
    api_key: str


class KeySecret(BaseModel):
    key_id: str
    api_key: str


class DeveloperUsage(BaseModel):
    daily_used: int
    daily_limit: int
    active_keys: int
    key_limit: int


def _resolve_owner_profile(
    credentials: HTTPAuthorizationCredentials | None,
) -> dict[str, str]:
    if credentials is not None and credentials.credentials.startswith(("sk_live_", "mp_live_")):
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
            daily_limit=DAILY_LIMIT,
            active_keys=int(active_row.scalar_one() or 0),
            key_limit=KEY_LIMIT,
        )


@router.post("/developer/keys", response_model=NewKey, status_code=201)
async def create_key(
    body: KeyCreate,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
):
    """Create a new developer API key; the raw secret is returned once."""
    response.headers["Cache-Control"] = "no-store"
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
        if count.scalar_one() >= KEY_LIMIT:
            raise HTTPException(409, "Maximum five active keys per account")
        rows = await session.execute(
            text(
                "INSERT INTO public.developer_api_keys"
                "(key_id, owner_uid, name, key_prefix, key_hash, key_encrypted) "
                f"VALUES (:id, :owner, :name, :prefix, :hash, :encrypted) RETURNING {META}"
            ),
            {
                "id": uuid.uuid4().hex,
                "owner": owner,
                "name": body.name,
                "prefix": secret[:16],
                "hash": digest_key(secret),
                "encrypted": encrypt_key(secret),
            },
        )
        result = NewKey(**rows.mappings().one(), api_key=secret)
        await session.commit()
        return result


@router.get("/developer/keys/{key_id}/secret", response_model=KeySecret)
async def get_key_secret(
    key_id: str,
    response: Response,
    owner: str = Depends(require_owner),
):
    """Reveal an active key's decrypted secret to its verified owner for copying."""
    response.headers["Cache-Control"] = "no-store"
    async with session_scope() as session:
        row = await session.execute(
            text(
                "SELECT key_encrypted FROM public.developer_api_keys "
                "WHERE key_id=:id AND owner_uid=:owner AND revoked_at IS NULL"
            ),
            {"id": key_id, "owner": owner},
        )
        encrypted = row.scalar_one_or_none()
    plaintext = decrypt_key(encrypted)
    if plaintext is None:
        raise HTTPException(404, "API key secret is unavailable or revoked")
    return KeySecret(key_id=key_id, api_key=plaintext)


@router.delete("/developer/keys/{key_id}", status_code=204)
async def revoke_key(key_id: str, owner: str = Depends(require_owner)):
    """Soft-revoke a developer API key owned by the current user."""
    async with session_scope() as session:
        rows = await session.execute(
            text(
                "UPDATE public.developer_api_keys "
                "SET revoked_at=COALESCE(revoked_at, now()), key_encrypted=NULL "
                "WHERE key_id=:id AND owner_uid=:owner RETURNING key_id"
            ),
            {"id": key_id, "owner": owner},
        )
        if rows.scalar_one_or_none() is None:
            raise HTTPException(404, "API key not found")
        await session.commit()
    return Response(status_code=204)


async def authenticate_key(
    credentials: HTTPAuthorizationCredentials | None,
    *,
    charge: bool = True,
) -> str:
    """Validate an incoming developer API key and optionally charge daily quota."""
    if credentials is None or not KEY_PATTERN.fullmatch(credentials.credentials):
        raise HTTPException(401, "A valid MediPay developer API key is required")
    async with session_scope() as session:
        rows = await session.execute(
            text(
                "SELECT key_id, owner_uid FROM public.developer_api_keys "
                "WHERE key_hash=:hash AND revoked_at IS NULL FOR UPDATE"
            ),
            {"hash": digest_key(credentials.credentials)},
        )
        row = rows.mappings().first()
        if row is None:
            raise HTTPException(401, "Invalid or revoked API key")
        owner = str(row["owner_uid"])
        if charge:
            quota = await session.execute(
                text(
                    "INSERT INTO public.developer_api_daily_usage(owner_uid, usage_day, requests) "
                    "VALUES (:owner, (now() AT TIME ZONE 'UTC')::date, 1) "
                    "ON CONFLICT(owner_uid, usage_day) DO UPDATE "
                    "SET requests=developer_api_daily_usage.requests+1 "
                    "WHERE developer_api_daily_usage.requests < :limit "
                    "RETURNING requests"
                ),
                {"owner": owner, "limit": DAILY_LIMIT},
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
    await authenticate_key(credentials)
    return await answer_question(body.message, request)


class CompletionMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user"]
    content: str = Field(min_length=1, max_length=5000)

    @field_validator("content")
    @classmethod
    def normalize_content(cls, value: str) -> str:
        return ChatRequest(message=value).message


class CompletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal["medipay-agent"]
    messages: list[CompletionMessage] = Field(min_length=1, max_length=1)
    stream: Literal[False] = False


@router.get("/models")
async def models(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    """OpenAI-compatible models listing endpoint."""
    await authenticate_key(credentials, charge=False)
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
    message = ChatRequest(message=body.messages[0].content).message
    await authenticate_key(credentials)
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
