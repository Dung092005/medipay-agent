"""Anonymous user feedback & admin support conversation routes."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import text

from src.api.auth import get_current_user, require_admin
from src.config import get_settings
from src.db.session import session_scope
from src.services.feedback_files import (
    MAX_ATTACHMENTS_PER_MESSAGE,
    ProcessedAttachment,
    process_uploaded_attachments,
)
from src.services.feedback_local_store import local_feedback_session_scope
from src.services.feedback_title import fallback_thread_title, summarize_feedback_title

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Feedback"])

FEEDBACK_THREAD_LIMIT_24H = 5
FEEDBACK_MESSAGE_LIMIT_24H = 20
FEEDBACK_QUOTA_WINDOW_SECONDS = 86_400
_DEV_FALLBACK_HMAC_SECRET = "medipay-local-dev-feedback-hmac-secret"
_MAX_IN_MEMORY_OWNERS = 4096


class FeedbackAttachmentOut(BaseModel):
    attachment_id: str
    file_name: str
    mime_type: str
    size_bytes: int


class FeedbackMessageOut(BaseModel):
    message_id: str
    thread_id: str
    sender: Literal["user", "admin"]
    content: str
    created_at: datetime
    edited_at: datetime | None = None
    attachments: list[FeedbackAttachmentOut] = []


class FeedbackThreadSummary(BaseModel):
    thread_id: str
    type: Literal["question", "feedback"]
    title: str
    status: Literal["pending", "answered"]
    version: int
    pending_since: datetime | None = None
    created_at: datetime
    updated_at: datetime
    message_count: int
    first_message_preview: str
    last_message_preview: str
    last_sender: Literal["user", "admin"]
    has_attachments: bool


class FeedbackThreadDetail(BaseModel):
    thread_id: str
    type: Literal["question", "feedback"]
    title: str
    status: Literal["pending", "answered"]
    version: int
    pending_since: datetime | None = None
    created_at: datetime
    updated_at: datetime
    messages: list[FeedbackMessageOut]


class AdminPendingCountResponse(BaseModel):
    pending_count: int


class _FeedbackQuotaStore:
    """24-hour thread and message rate limiter backed by Redis with memory fallback."""

    _REDIS_SCRIPT = """
    local threads_key = KEYS[1]
    local msgs_key = KEYS[2]
    local thread_limit = tonumber(ARGV[1])
    local msg_limit = tonumber(ARGV[2])
    local window = tonumber(ARGV[3])
    local is_new_thread = tonumber(ARGV[4])
    local threads_count = tonumber(redis.call('GET', threads_key) or '0')
    local msgs_count = tonumber(redis.call('GET', msgs_key) or '0')
    if is_new_thread == 1 and threads_count >= thread_limit then
        return -1
    end
    if msgs_count >= msg_limit then
        return -2
    end
    if is_new_thread == 1 then
        local t = redis.call('INCR', threads_key)
        if t == 1 or redis.call('TTL', threads_key) < 0 then
            redis.call('EXPIRE', threads_key, window)
        end
    end
    local m = redis.call('INCR', msgs_key)
    if m == 1 or redis.call('TTL', msgs_key) < 0 then
        redis.call('EXPIRE', msgs_key, window)
    end
    return 1
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._threads: dict[str, deque[float]] = {}
        self._messages: dict[str, deque[float]] = {}

    def reset(self) -> None:
        self._threads.clear()
        self._messages.clear()

    async def _memory_consume(self, owner_hash: str, *, is_new_thread: bool) -> None:
        now = time.monotonic()
        cutoff = now - FEEDBACK_QUOTA_WINDOW_SECONDS
        async with self._lock:
            t_events = self._threads.setdefault(owner_hash, deque())
            while t_events and t_events[0] <= cutoff:
                t_events.popleft()
            m_events = self._messages.setdefault(owner_hash, deque())
            while m_events and m_events[0] <= cutoff:
                m_events.popleft()

            if is_new_thread and len(t_events) >= FEEDBACK_THREAD_LIMIT_24H:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Bạn đã đạt giới hạn 5 cuộc trao đổi mới trong 24 giờ.",
                )
            if len(m_events) >= FEEDBACK_MESSAGE_LIMIT_24H:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Bạn đã đạt giới hạn 20 tin nhắn trong 24 giờ.",
                )

            if is_new_thread:
                t_events.append(now)
            m_events.append(now)

            if len(self._threads) > _MAX_IN_MEMORY_OWNERS:
                self._threads = {k: v for k, v in self._threads.items() if v and v[-1] > cutoff}
            if len(self._messages) > _MAX_IN_MEMORY_OWNERS:
                self._messages = {k: v for k, v in self._messages.items() if v and v[-1] > cutoff}

    async def consume(self, owner_hash: str, *, is_new_thread: bool = True) -> None:
        settings = get_settings()
        redis_url = settings.effective_redis_url
        if redis_url and settings.app_env != "test":
            try:
                import redis.asyncio as redis

                client = redis.from_url(
                    redis_url,
                    decode_responses=False,
                    socket_timeout=settings.redis_socket_timeout_seconds,
                    socket_connect_timeout=settings.redis_socket_timeout_seconds,
                )
                try:
                    code = await client.eval(
                        self._REDIS_SCRIPT,
                        2,
                        f"medipay:feedback:threads:{owner_hash}",
                        f"medipay:feedback:messages:{owner_hash}",
                        FEEDBACK_THREAD_LIMIT_24H,
                        FEEDBACK_MESSAGE_LIMIT_24H,
                        FEEDBACK_QUOTA_WINDOW_SECONDS,
                        1 if is_new_thread else 0,
                    )
                finally:
                    await client.aclose()
                if int(code) == -1:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail="Bạn đã đạt giới hạn 5 cuộc trao đổi mới trong 24 giờ.",
                    )
                if int(code) == -2:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail="Bạn đã đạt giới hạn 20 tin nhắn trong 24 giờ.",
                    )
                return
            except HTTPException:
                raise
            except Exception:
                logger.warning("Redis feedback quota failed; falling back to in-memory limiter")
        await self._memory_consume(owner_hash, is_new_thread=is_new_thread)


_feedback_quota = _FeedbackQuotaStore()


def reset_feedback_quota() -> None:
    """Reset the in-process feedback quota counters (for tests)."""
    _feedback_quota.reset()


def compute_owner_hash(uid: str) -> str:
    """Derive a keyed HMAC-SHA256 digest so raw UIDs are never persisted."""
    settings = get_settings()
    secret = settings.feedback_hmac_secret.strip()
    if not secret:
        if settings.app_env == "production":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Dịch vụ hỏi đáp ẩn danh chưa được cấu hình",
            )
        secret = _DEV_FALLBACK_HMAC_SECRET
    return hmac.new(secret.encode("utf-8"), uid.encode("utf-8"), hashlib.sha256).hexdigest()


_DEV_PERSONAS: dict[str, dict[str, Any]] = {
    "user-a": {
        "uid": "local-user-a",
        "email": "user-a@local.dev",
        "name": "Người dùng A (Local)",
        "role": "user",
        "dev_persona": "user-a",
    },
    "user-b": {
        "uid": "local-user-b",
        "email": "user-b@local.dev",
        "name": "Người dùng B (Local)",
        "role": "user",
        "dev_persona": "user-b",
    },
    "admin": {
        "uid": "local-admin",
        "email": "admin@local.dev",
        "name": "Quản trị viên (Local)",
        "role": "admin",
        "dev_persona": "admin",
    },
}


def _resolve_dev_persona(request: Request) -> dict[str, Any] | None:
    settings = get_settings()
    if not settings.feedback_dev_bypass_active:
        return None
    persona = request.headers.get("x-dev-persona", "").strip().lower()
    return _DEV_PERSONAS.get(persona)


@asynccontextmanager
async def _feedback_session_scope() -> AsyncIterator[Any]:
    settings = get_settings()
    if settings.feedback_dev_bypass_active and not settings.database_configured:
        async with local_feedback_session_scope() as local_session:
            yield local_session
        return
    async with session_scope() as session:
        yield session


async def require_feedback_user(
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> str:
    """Authenticate a signed-in non-guest user and return their anonymous owner_hash."""
    if user.get("guest"):
        dev_user = _resolve_dev_persona(request)
        if dev_user is not None:
            return compute_owner_hash(str(dev_user["uid"]))
    uid = str(user.get("uid") or "").strip()
    if user.get("guest") or not uid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Vui lòng đăng nhập để sử dụng mục Hỏi đáp & góp ý",
        )
    return compute_owner_hash(uid)


async def require_feedback_admin(
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Require an admin user, supporting local dev persona when explicitly enabled."""
    settings = get_settings()
    if settings.feedback_dev_bypass_active and user.get("guest"):
        dev_user = _resolve_dev_persona(request)
        if dev_user is not None and dev_user.get("role") == "admin":
            return dev_user
        if not settings.database_configured:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin access required",
            )
    override = request.app.dependency_overrides.get(require_admin)
    if override is not None:
        return await override()
    return await require_admin(user)


def _parse_uuid(raw_id: str) -> str:
    try:
        return str(uuid.UUID(str(raw_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy nội dung yêu cầu",
        ) from exc


def _validate_content(raw_content: str, *, min_len: int, max_len: int) -> str:
    cleaned = (raw_content or "").strip()
    if len(cleaned) < min_len or len(cleaned) > max_len:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Nội dung phải có độ dài từ {min_len} đến {max_len} ký tự",
        )
    return cleaned


def _validate_thread_type(raw_type: str) -> Literal["question", "feedback"]:
    value = (raw_type or "").strip()
    if value not in {"question", "feedback"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Loại trao đổi phải là 'question' hoặc 'feedback'",
        )
    return value  # type: ignore[return-value]


def _preview(text_value: str, limit: int = 120) -> str:
    collapsed = " ".join((text_value or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


async def _insert_attachments(
    session: Any,
    *,
    message_id: str,
    attachments: list[ProcessedAttachment],
) -> None:
    for item in attachments:
        await session.execute(
            text(
                """
                INSERT INTO feedback_attachments (message_id, file_name, mime_type, size_bytes, data)
                VALUES (:message_id, :file_name, :mime_type, :size_bytes, :data)
                """
            ),
            {
                "message_id": message_id,
                "file_name": item.file_name,
                "mime_type": item.mime_type,
                "size_bytes": item.size_bytes,
                "data": item.data,
            },
        )


_title_tasks: set[asyncio.Task[None]] = set()


async def _generate_and_persist_title(thread_id: str, first_content: str) -> None:
    expected_hash = hashlib.sha256(first_content.encode("utf-8")).hexdigest()
    title = await summarize_feedback_title(first_content)
    try:
        async with _feedback_session_scope() as session:
            first_row = (
                await session.execute(
                    text(
                        """
                        SELECT content FROM feedback_messages
                        WHERE thread_id = :thread_id
                        ORDER BY created_at ASC, message_id ASC
                        LIMIT 1
                        """
                    ),
                    {"thread_id": thread_id},
                )
            ).mappings().first()
            if first_row is None:
                return
            current_hash = hashlib.sha256(str(first_row["content"] or "").encode("utf-8")).hexdigest()
            if current_hash != expected_hash:
                return
            await session.execute(
                text(
                    """
                    UPDATE feedback_threads
                    SET title = :title
                    WHERE thread_id = :thread_id
                    """
                ),
                {"thread_id": thread_id, "title": title},
            )
            await session.commit()
    except Exception as exc:
        logger.debug("Skipping background feedback title update (%s)", type(exc).__name__)


def schedule_feedback_title_generation(*, thread_id: str, first_content: str) -> asyncio.Task[None]:
    """Run title summarization in the background without blocking the request."""
    task = asyncio.create_task(_generate_and_persist_title(thread_id, first_content))
    _title_tasks.add(task)
    task.add_done_callback(_title_tasks.discard)
    return task


async def drain_feedback_title_tasks() -> None:
    """Await any pending background title tasks (used by tests)."""
    while _title_tasks:
        pending = list(_title_tasks)
        await asyncio.gather(*pending, return_exceptions=True)


async def _load_thread_detail(
    session: Any,
    *,
    thread_id: str,
    owner_hash: str | None = None,
) -> FeedbackThreadDetail:
    if owner_hash is not None:
        thread_res = await session.execute(
            text(
                """
                SELECT thread_id, type, title, status, version, pending_since, created_at, updated_at
                FROM feedback_threads
                WHERE thread_id = :thread_id AND owner_hash = :owner_hash
                """
            ),
            {"thread_id": thread_id, "owner_hash": owner_hash},
        )
    else:
        thread_res = await session.execute(
            text(
                """
                SELECT thread_id, type, title, status, version, pending_since, created_at, updated_at
                FROM feedback_threads
                WHERE thread_id = :thread_id
                """
            ),
            {"thread_id": thread_id},
        )
    thread_row = thread_res.mappings().first()
    if thread_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cuộc trao đổi",
        )

    msg_res = await session.execute(
        text(
            """
            SELECT message_id, thread_id, sender, content, created_at, edited_at
            FROM feedback_messages
            WHERE thread_id = :thread_id
            ORDER BY created_at ASC, message_id ASC
            """
        ),
        {"thread_id": thread_id},
    )
    msg_rows = msg_res.mappings().all()
    message_ids = [str(row["message_id"]) for row in msg_rows]
    attachments_by_message: dict[str, list[FeedbackAttachmentOut]] = {}
    if message_ids:
        att_res = await session.execute(
            text(
                """
                SELECT attachment_id, message_id, file_name, mime_type, size_bytes
                FROM feedback_attachments
                WHERE message_id = ANY(:message_ids)
                ORDER BY created_at ASC, attachment_id ASC
                """
            ),
            {"message_ids": message_ids},
        )
        for att in att_res.mappings().all():
            mid = str(att["message_id"])
            attachments_by_message.setdefault(mid, []).append(
                FeedbackAttachmentOut(
                    attachment_id=str(att["attachment_id"]),
                    file_name=str(att["file_name"]),
                    mime_type=str(att["mime_type"]),
                    size_bytes=int(att["size_bytes"]),
                )
            )

    messages = [
        FeedbackMessageOut(
            message_id=str(row["message_id"]),
            thread_id=str(row["thread_id"]),
            sender=row["sender"],
            content=str(row["content"]),
            created_at=row["created_at"],
            edited_at=row["edited_at"],
            attachments=attachments_by_message.get(str(row["message_id"]), []),
        )
        for row in msg_rows
    ]
    first_content = str(messages[0].content) if messages else ""
    effective_title = str(thread_row.get("title") or "").strip() or fallback_thread_title(first_content)
    return FeedbackThreadDetail(
        thread_id=str(thread_row["thread_id"]),
        type=thread_row["type"],
        title=effective_title,
        status=thread_row["status"],
        version=int(thread_row["version"]),
        pending_since=thread_row["pending_since"],
        created_at=thread_row["created_at"],
        updated_at=thread_row["updated_at"],
        messages=messages,
    )


def _map_thread_summary(row: Any) -> FeedbackThreadSummary:
    first_content = str(row.get("first_content") or "")
    effective_title = str(row.get("title") or "").strip() or fallback_thread_title(first_content)
    return FeedbackThreadSummary(
        thread_id=str(row["thread_id"]),
        type=row["type"],
        title=effective_title,
        status=row["status"],
        version=int(row["version"]),
        pending_since=row["pending_since"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        message_count=int(row["message_count"] or 0),
        first_message_preview=_preview(first_content),
        last_message_preview=_preview(str(row["last_content"] or "")),
        last_sender=row["last_sender"] or "user",
        has_attachments=bool(row["has_attachments"]),
    )


_SUMMARY_SELECT = """
    SELECT
        t.thread_id,
        t.type,
        t.title,
        t.status,
        t.version,
        t.pending_since,
        t.created_at,
        t.updated_at,
        (SELECT count(*) FROM feedback_messages m WHERE m.thread_id = t.thread_id) AS message_count,
        (
            SELECT m.content FROM feedback_messages m
            WHERE m.thread_id = t.thread_id
            ORDER BY m.created_at ASC, m.message_id ASC
            LIMIT 1
        ) AS first_content,
        (
            SELECT m.content FROM feedback_messages m
            WHERE m.thread_id = t.thread_id
            ORDER BY m.created_at DESC, m.message_id DESC
            LIMIT 1
        ) AS last_content,
        (
            SELECT m.sender FROM feedback_messages m
            WHERE m.thread_id = t.thread_id
            ORDER BY m.created_at DESC, m.message_id DESC
            LIMIT 1
        ) AS last_sender,
        EXISTS (
            SELECT 1 FROM feedback_attachments a
            JOIN feedback_messages m ON m.message_id = a.message_id
            WHERE m.thread_id = t.thread_id
        ) AS has_attachments
    FROM feedback_threads t
"""


def _attachment_download_response(row: Any) -> Response:
    file_name = str(row["file_name"] or "attachment").replace('"', "")
    mime_type = str(row["mime_type"] or "application/octet-stream")
    return Response(
        content=bytes(row["data"]),
        media_type=mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{file_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


# ── User endpoints ────────────────────────────────────────────────────────────


@router.post("/feedback", response_model=FeedbackThreadDetail, status_code=status.HTTP_201_CREATED)
async def create_feedback_thread(
    type: str = Form(...),
    content: str = Form(...),
    files: list[UploadFile] | None = File(default=None),
    owner_hash: str = Depends(require_feedback_user),
) -> FeedbackThreadDetail:
    thread_type = _validate_thread_type(type)
    cleaned_content = _validate_content(content, min_len=10, max_len=2000)
    attachments = await process_uploaded_attachments(files)
    await _feedback_quota.consume(owner_hash)

    initial_title = fallback_thread_title(cleaned_content)
    async with _feedback_session_scope() as session:
        thread_row = (
            await session.execute(
                text(
                    """
                    INSERT INTO feedback_threads (owner_hash, type, title, status, version, pending_since)
                    VALUES (:owner_hash, :type, :title, 'pending', 1, now())
                    RETURNING thread_id
                    """
                ),
                {"owner_hash": owner_hash, "type": thread_type, "title": initial_title},
            )
        ).mappings().first()
        thread_id = str(thread_row["thread_id"])

        msg_row = (
            await session.execute(
                text(
                    """
                    INSERT INTO feedback_messages (thread_id, sender, content)
                    VALUES (:thread_id, 'user', :content)
                    RETURNING message_id
                    """
                ),
                {"thread_id": thread_id, "content": cleaned_content},
            )
        ).mappings().first()
        message_id = str(msg_row["message_id"])

        await _insert_attachments(session, message_id=message_id, attachments=attachments)
        await session.commit()
        detail = await _load_thread_detail(session, thread_id=thread_id, owner_hash=owner_hash)
    schedule_feedback_title_generation(thread_id=thread_id, first_content=cleaned_content)
    return detail


@router.get("/feedback/mine", response_model=list[FeedbackThreadSummary])
async def list_my_feedback_threads(
    response: Response,
    owner_hash: str = Depends(require_feedback_user),
    limit: int = Query(default=50, ge=1, le=100),
) -> list[FeedbackThreadSummary]:
    response.headers["Cache-Control"] = "no-store"
    async with _feedback_session_scope() as session:
        res = await session.execute(
            text(
                f"""
                {_SUMMARY_SELECT}
                WHERE t.owner_hash = :owner_hash
                ORDER BY t.updated_at DESC
                LIMIT :limit
                """
            ),
            {"owner_hash": owner_hash, "limit": limit},
        )
        return [_map_thread_summary(row) for row in res.mappings().all()]


@router.get("/feedback/attachments/{attachment_id}")
async def download_my_feedback_attachment(
    attachment_id: str,
    owner_hash: str = Depends(require_feedback_user),
) -> Response:
    att_uuid = _parse_uuid(attachment_id)
    async with _feedback_session_scope() as session:
        res = await session.execute(
            text(
                """
                SELECT a.file_name, a.mime_type, a.data
                FROM feedback_attachments a
                JOIN feedback_messages m ON m.message_id = a.message_id
                JOIN feedback_threads t ON t.thread_id = m.thread_id
                WHERE a.attachment_id = :attachment_id AND t.owner_hash = :owner_hash
                """
            ),
            {"attachment_id": att_uuid, "owner_hash": owner_hash},
        )
        row = res.mappings().first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tệp đính kèm")
    return _attachment_download_response(row)


@router.get("/feedback/{thread_id}", response_model=FeedbackThreadDetail)
async def get_my_feedback_thread(
    thread_id: str,
    response: Response,
    owner_hash: str = Depends(require_feedback_user),
) -> FeedbackThreadDetail:
    response.headers["Cache-Control"] = "no-store"
    tid = _parse_uuid(thread_id)
    async with _feedback_session_scope() as session:
        return await _load_thread_detail(session, thread_id=tid, owner_hash=owner_hash)


def _parse_keep_attachment_ids(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Danh sách tệp giữ lại không hợp lệ",
        ) from exc
    if not isinstance(parsed, list):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Danh sách tệp giữ lại phải là mảng",
        )
    return [_parse_uuid(str(item)) for item in parsed]


async def _has_admin_reply_after(session: Any, *, thread_id: str, created_at: Any, message_id: str) -> bool:
    has_reply = (
        await session.execute(
            text(
                """
                SELECT EXISTS (
                    SELECT 1 FROM feedback_messages a
                    WHERE a.thread_id = :thread_id
                      AND a.sender = 'admin'
                      AND (
                          a.created_at > :created_at
                          OR (a.created_at = :created_at AND a.message_id > :message_id)
                      )
                )
                """
            ),
            {"thread_id": thread_id, "created_at": created_at, "message_id": message_id},
        )
    ).scalar_one()
    return bool(has_reply)


async def _is_first_thread_message(session: Any, *, thread_id: str, message_id: str) -> bool:
    first_id = (
        await session.execute(
            text(
                """
                SELECT message_id FROM feedback_messages
                WHERE thread_id = :thread_id
                ORDER BY created_at ASC, message_id ASC
                LIMIT 1
                """
            ),
            {"thread_id": thread_id},
        )
    ).scalar_one_or_none()
    return first_id is not None and str(first_id) == message_id


@router.post("/feedback/{thread_id}/messages", response_model=FeedbackThreadDetail)
async def send_user_feedback_message(
    thread_id: str,
    content: str = Form(...),
    files: list[UploadFile] | None = File(default=None),
    owner_hash: str = Depends(require_feedback_user),
) -> FeedbackThreadDetail:
    tid = _parse_uuid(thread_id)
    cleaned_content = _validate_content(content, min_len=1, max_len=2000)
    attachments = await process_uploaded_attachments(files)

    async with _feedback_session_scope() as session:
        thread_row = (
            await session.execute(
                text(
                    """
                    SELECT thread_id
                    FROM feedback_threads
                    WHERE thread_id = :thread_id AND owner_hash = :owner_hash
                    FOR UPDATE
                    """
                ),
                {"thread_id": tid, "owner_hash": owner_hash},
            )
        ).mappings().first()
        if thread_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cuộc trao đổi")

        await _feedback_quota.consume(owner_hash, is_new_thread=False)

        msg_row = (
            await session.execute(
                text(
                    """
                    INSERT INTO feedback_messages (thread_id, sender, content)
                    VALUES (:thread_id, 'user', :content)
                    RETURNING message_id
                    """
                ),
                {"thread_id": tid, "content": cleaned_content},
            )
        ).mappings().first()
        message_id = str(msg_row["message_id"])

        await _insert_attachments(session, message_id=message_id, attachments=attachments)
        await session.execute(
            text(
                """
                UPDATE feedback_threads
                SET status = 'pending',
                    pending_since = COALESCE(pending_since, now()),
                    version = version + 1,
                    updated_at = now()
                WHERE thread_id = :thread_id
                """
            ),
            {"thread_id": tid},
        )
        await session.commit()
        return await _load_thread_detail(session, thread_id=tid, owner_hash=owner_hash)


@router.patch("/feedback/messages/{message_id}", response_model=FeedbackThreadDetail)
async def edit_user_feedback_message(
    message_id: str,
    content: str = Form(...),
    keep_attachment_ids: str | None = Form(default=None),
    files: list[UploadFile] | None = File(default=None),
    expected_version: int | None = Form(default=None),
    owner_hash: str = Depends(require_feedback_user),
) -> FeedbackThreadDetail:
    mid = _parse_uuid(message_id)
    keep_ids = _parse_keep_attachment_ids(keep_attachment_ids)
    should_regen_title = False

    async with _feedback_session_scope() as session:
        msg_row = (
            await session.execute(
                text(
                    """
                    SELECT m.message_id, m.thread_id, m.sender, m.created_at, t.status, t.version
                    FROM feedback_messages m
                    JOIN feedback_threads t ON t.thread_id = m.thread_id
                    WHERE m.message_id = :message_id AND t.owner_hash = :owner_hash
                    FOR UPDATE
                    """
                ),
                {"message_id": mid, "owner_hash": owner_hash},
            )
        ).mappings().first()
        if msg_row is None or msg_row["sender"] != "user":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tin nhắn")

        tid = str(msg_row["thread_id"])
        if await _has_admin_reply_after(
            session,
            thread_id=tid,
            created_at=msg_row["created_at"],
            message_id=mid,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Không thể chỉnh sửa tin nhắn sau khi quản trị viên đã trả lời",
            )
        if expected_version is not None and int(msg_row["version"]) != expected_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cuộc trao đổi đã thay đổi phiên bản. Vui lòng tải lại.",
            )

        is_first = await _is_first_thread_message(session, thread_id=tid, message_id=mid)
        cleaned_content = _validate_content(content, min_len=10 if is_first else 1, max_len=2000)

        existing_att_rows = (
            await session.execute(
                text("SELECT attachment_id FROM feedback_attachments WHERE message_id = :message_id"),
                {"message_id": mid},
            )
        ).mappings().all()
        existing_ids = {str(r["attachment_id"]) for r in existing_att_rows}

        if keep_ids is None:
            kept_ids = list(existing_ids)
        else:
            kept_ids = [att_id for att_id in keep_ids if att_id in existing_ids]

        new_attachments = await process_uploaded_attachments(files, existing_count=len(kept_ids))
        if len(kept_ids) + len(new_attachments) > MAX_ATTACHMENTS_PER_MESSAGE:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Mỗi tin nhắn chỉ được đính kèm tối đa {MAX_ATTACHMENTS_PER_MESSAGE} tệp",
            )

        if keep_ids is not None:
            to_delete = list(existing_ids - set(kept_ids))
            if to_delete:
                await session.execute(
                    text(
                        "DELETE FROM feedback_attachments "
                        "WHERE message_id = :message_id AND attachment_id = ANY(:ids)"
                    ),
                    {"message_id": mid, "ids": to_delete},
                )

        await _insert_attachments(session, message_id=mid, attachments=new_attachments)
        await session.execute(
            text(
                """
                UPDATE feedback_messages
                SET content = :content, edited_at = now()
                WHERE message_id = :message_id
                """
            ),
            {"message_id": mid, "content": cleaned_content},
        )
        if is_first:
            should_regen_title = True
            await session.execute(
                text(
                    """
                    UPDATE feedback_threads
                    SET title = :title, version = version + 1, updated_at = now()
                    WHERE thread_id = :thread_id
                    """
                ),
                {"thread_id": tid, "title": fallback_thread_title(cleaned_content)},
            )
        else:
            await session.execute(
                text(
                    """
                    UPDATE feedback_threads
                    SET version = version + 1, updated_at = now()
                    WHERE thread_id = :thread_id
                    """
                ),
                {"thread_id": tid},
            )
        await session.commit()
        detail = await _load_thread_detail(session, thread_id=tid, owner_hash=owner_hash)
    if should_regen_title:
        schedule_feedback_title_generation(thread_id=tid, first_content=cleaned_content)
    return detail


@router.delete("/feedback/messages/{message_id}", response_model=FeedbackThreadDetail)
async def delete_user_feedback_message(
    message_id: str,
    expected_version: int | None = Query(default=None),
    owner_hash: str = Depends(require_feedback_user),
) -> FeedbackThreadDetail:
    mid = _parse_uuid(message_id)
    async with _feedback_session_scope() as session:
        msg_row = (
            await session.execute(
                text(
                    """
                    SELECT m.message_id, m.thread_id, m.sender, m.created_at, t.version
                    FROM feedback_messages m
                    JOIN feedback_threads t ON t.thread_id = m.thread_id
                    WHERE m.message_id = :message_id AND t.owner_hash = :owner_hash
                    FOR UPDATE
                    """
                ),
                {"message_id": mid, "owner_hash": owner_hash},
            )
        ).mappings().first()
        if msg_row is None or msg_row["sender"] != "user":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tin nhắn")

        tid = str(msg_row["thread_id"])
        if expected_version is not None and int(msg_row["version"]) != expected_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cuộc trao đổi đã thay đổi phiên bản. Vui lòng tải lại.",
            )
        if await _is_first_thread_message(session, thread_id=tid, message_id=mid):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Không thể xóa tin nhắn đầu tiên; hãy xóa cả cuộc trao đổi nếu muốn.",
            )
        if await _has_admin_reply_after(
            session,
            thread_id=tid,
            created_at=msg_row["created_at"],
            message_id=mid,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Không thể xóa tin nhắn sau khi quản trị viên đã trả lời",
            )

        await session.execute(
            text("DELETE FROM feedback_messages WHERE message_id = :message_id"),
            {"message_id": mid},
        )
        last_row = (
            await session.execute(
                text(
                    """
                    SELECT sender
                    FROM feedback_messages
                    WHERE thread_id = :thread_id
                    ORDER BY created_at DESC, message_id DESC
                    LIMIT 1
                    """
                ),
                {"thread_id": tid},
            )
        ).mappings().first()
        if last_row is not None and last_row["sender"] == "admin":
            await session.execute(
                text(
                    """
                    UPDATE feedback_threads
                    SET status = 'answered',
                        pending_since = NULL,
                        version = version + 1,
                        updated_at = now()
                    WHERE thread_id = :thread_id
                    """
                ),
                {"thread_id": tid},
            )
        else:
            await session.execute(
                text(
                    """
                    UPDATE feedback_threads
                    SET status = 'pending',
                        pending_since = COALESCE(pending_since, now()),
                        version = version + 1,
                        updated_at = now()
                    WHERE thread_id = :thread_id
                    """
                ),
                {"thread_id": tid},
            )
        await session.commit()
        return await _load_thread_detail(session, thread_id=tid, owner_hash=owner_hash)


@router.delete("/feedback/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user_feedback_thread(
    thread_id: str,
    owner_hash: str = Depends(require_feedback_user),
) -> None:
    tid = _parse_uuid(thread_id)
    async with _feedback_session_scope() as session:
        deleted = (
            await session.execute(
                text(
                    """
                    DELETE FROM feedback_threads
                    WHERE thread_id = :thread_id AND owner_hash = :owner_hash
                    RETURNING thread_id
                    """
                ),
                {"thread_id": tid, "owner_hash": owner_hash},
            )
        ).scalar_one_or_none()
        if deleted is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cuộc trao đổi")
        await session.commit()


# ── Admin endpoints ───────────────────────────────────────────────────────────


@router.get("/admin/feedback", response_model=list[FeedbackThreadSummary])
async def list_admin_feedback_threads(
    response: Response,
    _admin: dict[str, Any] = Depends(require_feedback_admin),
    thread_status: str = Query(default="all", alias="status", pattern="^(pending|answered|all)$"),
    thread_type: str = Query(default="all", alias="type", pattern="^(question|feedback|all)$"),
    limit: int = Query(default=50, ge=1, le=100),
) -> list[FeedbackThreadSummary]:
    response.headers["Cache-Control"] = "no-store"
    conditions: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    if thread_status != "all":
        conditions.append("t.status = :status")
        params["status"] = thread_status
    if thread_type != "all":
        conditions.append("t.type = :type")
        params["type"] = thread_type
    where = " WHERE " + " AND ".join(conditions) if conditions else ""

    async with _feedback_session_scope() as session:
        res = await session.execute(
            text(
                f"""
                {_SUMMARY_SELECT}
                {where}
                ORDER BY (t.status = 'pending') DESC, t.pending_since ASC NULLS LAST, t.updated_at DESC
                LIMIT :limit
                """
            ),
            params,
        )
        return [_map_thread_summary(row) for row in res.mappings().all()]


@router.get("/admin/feedback/pending-count", response_model=AdminPendingCountResponse)
async def get_admin_feedback_pending_count(
    response: Response,
    _admin: dict[str, Any] = Depends(require_feedback_admin),
) -> AdminPendingCountResponse:
    response.headers["Cache-Control"] = "no-store"
    async with _feedback_session_scope() as session:
        count = (
            await session.execute(text("SELECT count(*) FROM feedback_threads WHERE status = 'pending'"))
        ).scalar_one()
    return AdminPendingCountResponse(pending_count=int(count or 0))


@router.get("/admin/feedback/attachments/{attachment_id}")
async def download_admin_feedback_attachment(
    attachment_id: str,
    _admin: dict[str, Any] = Depends(require_feedback_admin),
) -> Response:
    att_uuid = _parse_uuid(attachment_id)
    async with _feedback_session_scope() as session:
        res = await session.execute(
            text(
                """
                SELECT file_name, mime_type, data
                FROM feedback_attachments
                WHERE attachment_id = :attachment_id
                """
            ),
            {"attachment_id": att_uuid},
        )
        row = res.mappings().first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tệp đính kèm")
    return _attachment_download_response(row)


@router.get("/admin/feedback/{thread_id}", response_model=FeedbackThreadDetail)
async def get_admin_feedback_thread(
    thread_id: str,
    response: Response,
    _admin: dict[str, Any] = Depends(require_feedback_admin),
) -> FeedbackThreadDetail:
    response.headers["Cache-Control"] = "no-store"
    tid = _parse_uuid(thread_id)
    async with _feedback_session_scope() as session:
        return await _load_thread_detail(session, thread_id=tid, owner_hash=None)


@router.post("/admin/feedback/{thread_id}/reply", response_model=FeedbackThreadDetail)
async def reply_admin_feedback_thread(
    thread_id: str,
    content: str = Form(...),
    expected_version: int = Form(...),
    files: list[UploadFile] | None = File(default=None),
    _admin: dict[str, Any] = Depends(require_feedback_admin),
) -> FeedbackThreadDetail:
    tid = _parse_uuid(thread_id)
    cleaned_content = _validate_content(content, min_len=1, max_len=5000)
    attachments = await process_uploaded_attachments(files)

    async with _feedback_session_scope() as session:
        thread_row = (
            await session.execute(
                text(
                    """
                    SELECT thread_id, status, version
                    FROM feedback_threads
                    WHERE thread_id = :thread_id
                    FOR UPDATE
                    """
                ),
                {"thread_id": tid},
            )
        ).mappings().first()
        if thread_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cuộc trao đổi không còn tồn tại")
        if int(thread_row["version"]) != expected_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Người dùng vừa cập nhật cuộc trao đổi. Vui lòng xem lại trước khi gửi trả lời.",
            )

        msg_row = (
            await session.execute(
                text(
                    """
                    INSERT INTO feedback_messages (thread_id, sender, content)
                    VALUES (:thread_id, 'admin', :content)
                    RETURNING message_id
                    """
                ),
                {"thread_id": tid, "content": cleaned_content},
            )
        ).mappings().first()
        message_id = str(msg_row["message_id"])

        await _insert_attachments(session, message_id=message_id, attachments=attachments)
        await session.execute(
            text(
                """
                UPDATE feedback_threads
                SET status = 'answered',
                    pending_since = NULL,
                    version = version + 1,
                    updated_at = now()
                WHERE thread_id = :thread_id
                """
            ),
            {"thread_id": tid},
        )
        await session.commit()
        return await _load_thread_detail(session, thread_id=tid, owner_hash=None)


@router.post("/admin/feedback/{thread_id}/close", response_model=FeedbackThreadDetail)
async def close_admin_feedback_thread(
    thread_id: str,
    expected_version: int | None = Form(default=None),
    _admin: dict[str, Any] = Depends(require_feedback_admin),
) -> FeedbackThreadDetail:
    tid = _parse_uuid(thread_id)
    async with _feedback_session_scope() as session:
        thread_row = (
            await session.execute(
                text(
                    """
                    SELECT thread_id, status, version
                    FROM feedback_threads
                    WHERE thread_id = :thread_id
                    FOR UPDATE
                    """
                ),
                {"thread_id": tid},
            )
        ).mappings().first()
        if thread_row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cuộc trao đổi không còn tồn tại")
        if expected_version is not None and int(thread_row["version"]) != expected_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cuộc trao đổi đã thay đổi phiên bản. Vui lòng tải lại.",
            )
        if thread_row["status"] != "answered":
            await session.execute(
                text(
                    """
                    UPDATE feedback_threads
                    SET status = 'answered',
                        pending_since = NULL,
                        version = version + 1,
                        updated_at = now()
                    WHERE thread_id = :thread_id
                    """
                ),
                {"thread_id": tid},
            )
            await session.commit()
        return await _load_thread_detail(session, thread_id=tid, owner_hash=None)
