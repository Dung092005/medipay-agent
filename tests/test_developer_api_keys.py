from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from src.api.developer import (
    DAILY_LIMIT,
    KEY_LIMIT,
    KEY_PATTERN,
    CompletionRequest,
    KeyCreate,
    authenticate_key,
    decrypt_key,
    digest_key,
    encrypt_key,
    generate_key,
    require_owner,
)


def test_key_format_entropy_and_digest():
    keys = {generate_key() for _ in range(100)}
    assert len(keys) == 100
    assert all(key.startswith("sk_live_") for key in keys)
    assert all(KEY_PATTERN.fullmatch(key) for key in keys)
    assert KEY_PATTERN.fullmatch("mp_live_" + ("A" * 43))
    assert all(len(digest_key(key)) == 64 and key not in digest_key(key) for key in keys)


def test_key_encrypt_decrypt_roundtrip_and_invalid_token():
    raw = generate_key()
    token = encrypt_key(raw)
    assert raw not in token
    assert decrypt_key(token) == raw
    assert decrypt_key("not-a-valid-fernet-token") is None
    assert decrypt_key(None) is None


@pytest.mark.parametrize("name", ["", "   ", "x" * 81])
def test_invalid_name(name: str):
    with pytest.raises(ValidationError):
        KeyCreate(name=name)


def test_completion_rejects_unsupported_streaming():
    with pytest.raises(ValidationError):
        CompletionRequest(
            model="medipay-agent",
            messages=[{"role": "user", "content": "BHYT?"}],
            stream=True,
        )


@pytest.mark.asyncio
async def test_key_cannot_manage_keys():
    for sample in (generate_key(), "mp_live_" + ("A" * 43)):
        with pytest.raises(HTTPException) as exc:
            await require_owner(HTTPAuthorizationCredentials(scheme="Bearer", credentials=sample))
        assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_require_owner_rejects_missing_credentials_in_test_env():
    with pytest.raises(HTTPException) as exc:
        await require_owner(None)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_invalid_key_rejected_before_database():
    with pytest.raises(HTTPException) as exc:
        await authenticate_key(HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid"))
    assert exc.value.status_code == 401


class _ScalarResult:
    def __init__(self, value=None, rows=None):
        self._value = value
        self._rows = rows or []

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def one(self):
        return self._rows[0]


@pytest.mark.asyncio
async def test_authenticate_key_enforces_daily_quota_and_revocation():
    raw_key = generate_key()
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw_key)

    # 1. Revoked or unknown key -> 401
    session_missing = SimpleNamespace(
        execute=AsyncMock(return_value=_ScalarResult(rows=[])),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_missing():
        yield session_missing

    with patch("src.api.developer.session_scope", scope_missing):
        with pytest.raises(HTTPException) as exc:
            await authenticate_key(creds)
        assert exc.value.status_code == 401

    # 2. Daily quota exhausted -> 429
    session_quota = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                _ScalarResult(rows=[{"key_id": "k1", "owner_uid": "u1"}]),
                _ScalarResult(value=None),  # ON CONFLICT ... WHERE requests < DAILY_LIMIT returns no rows
            ]
        ),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_quota():
        yield session_quota

    with patch("src.api.developer.session_scope", scope_quota):
        with pytest.raises(HTTPException) as exc:
            await authenticate_key(creds)
        assert exc.value.status_code == 429

    # 3. charge=False (e.g. GET /models) does not charge daily quota
    session_no_charge = SimpleNamespace(
        execute=AsyncMock(return_value=_ScalarResult(rows=[{"key_id": "k1", "owner_uid": "u1"}])),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_no_charge():
        yield session_no_charge

    with patch("src.api.developer.session_scope", scope_no_charge):
        owner = await authenticate_key(creds, charge=False)
        assert owner == "u1"
        assert session_no_charge.execute.await_count == 1


@pytest.mark.asyncio
async def test_developer_key_lifecycle_and_chat_routes(client):
    now = datetime.now(UTC)
    fake_user = {"uid": "user-1", "email": "dev@example.com", "name": "Dev"}

    # 1. Create key (201) + list (200) + usage (200)
    created_row = {
        "key_id": "key-1",
        "name": "My Backend",
        "key_prefix": "sk_live_12345678",
        "created_at": now,
        "revoked_at": None,
        "last_used_at": None,
        "request_count": 0,
        "can_copy": True,
    }
    session_create = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                _ScalarResult(),  # _ensure_user_row
                _ScalarResult(value="user-1"),  # SELECT uid ... FOR UPDATE
                _ScalarResult(value=0),  # active count
                _ScalarResult(rows=[created_row]),  # INSERT RETURNING
            ]
        ),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_create():
        yield session_create

    with (
        patch("src.api.developer.verify_firebase_token", return_value=fake_user),
        patch("src.api.developer.session_scope", scope_create),
    ):
        resp = await client.post(
            "/api/v1/developer/keys",
            headers={"Authorization": "Bearer firebase-token"},
            json={"name": "My Backend"},
        )
    assert resp.status_code == 201
    payload = resp.json()
    assert KEY_PATTERN.fullmatch(payload["api_key"])
    assert payload["name"] == "My Backend"
    assert payload["can_copy"] is True

    # 1b. Reveal decrypted secret for copying (200) & 404 when missing/revoked
    raw_saved = generate_key()
    session_secret = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                _ScalarResult(value=encrypt_key(raw_saved)),
                _ScalarResult(value=None),
            ]
        ),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_secret():
        yield session_secret

    with (
        patch("src.api.developer.verify_firebase_token", return_value=fake_user),
        patch("src.api.developer.session_scope", scope_secret),
    ):
        resp_secret = await client.get(
            "/api/v1/developer/keys/key-1/secret",
            headers={"Authorization": "Bearer firebase-token"},
        )
        assert resp_secret.status_code == 200
        assert resp_secret.json() == {"key_id": "key-1", "api_key": raw_saved}

        resp_missing_secret = await client.get(
            "/api/v1/developer/keys/key-old/secret",
            headers={"Authorization": "Bearer firebase-token"},
        )
        assert resp_missing_secret.status_code == 404

    # 2. Enforce KEY_LIMIT (5 active keys -> 409)
    session_limit = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                _ScalarResult(),
                _ScalarResult(value="user-1"),
                _ScalarResult(value=KEY_LIMIT),
            ]
        ),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_limit():
        yield session_limit

    with (
        patch("src.api.developer.verify_firebase_token", return_value=fake_user),
        patch("src.api.developer.session_scope", scope_limit),
    ):
        resp_limit = await client.post(
            "/api/v1/developer/keys",
            headers={"Authorization": "Bearer firebase-token"},
            json={"name": "Key 6"},
        )
    assert resp_limit.status_code == 409

    # 3. Usage endpoint returns daily limit and active count
    session_usage = SimpleNamespace(
        execute=AsyncMock(side_effect=[_ScalarResult(value=7), _ScalarResult(value=2)]),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_usage():
        yield session_usage

    with (
        patch("src.api.developer.verify_firebase_token", return_value=fake_user),
        patch("src.api.developer.session_scope", scope_usage),
    ):
        resp_usage = await client.get(
            "/api/v1/developer/usage",
            headers={"Authorization": "Bearer firebase-token"},
        )
    assert resp_usage.status_code == 200
    assert resp_usage.json() == {
        "daily_used": 7,
        "daily_limit": DAILY_LIMIT,
        "active_keys": 2,
        "key_limit": KEY_LIMIT,
    }

    # 4. Revoke another user's key -> 404 (IDOR protection)
    session_revoke_404 = SimpleNamespace(
        execute=AsyncMock(return_value=_ScalarResult(value=None)),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_revoke_404():
        yield session_revoke_404

    with (
        patch("src.api.developer.verify_firebase_token", return_value=fake_user),
        patch("src.api.developer.session_scope", scope_revoke_404),
    ):
        resp_404 = await client.delete(
            "/api/v1/developer/keys/not-yours",
            headers={"Authorization": "Bearer firebase-token"},
        )
    assert resp_404.status_code == 404

    # 5. Stateless /developer/chat rejects conversation_id (422) and works with valid key (200)
    raw_key = generate_key()
    resp_422 = await client.post(
        "/api/v1/developer/chat",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"message": "Xin chào", "conversation_id": "conv-1"},
    )
    assert resp_422.status_code == 422

    with (
        patch("src.api.developer.authenticate_key", AsyncMock(return_value="user-1")),
        patch(
            "src.api.developer.run_agent",
            AsyncMock(return_value={"response": "Câu trả lời BHYT", "citations": []}),
        ),
    ):
        resp_chat = await client.post(
            "/api/v1/developer/chat",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"message": "Quyền lợi BHYT là gì?"},
        )
        assert resp_chat.status_code == 200
        assert resp_chat.json()["response"] == "Câu trả lời BHYT"

        resp_models = await client.get(
            "/api/v1/models",
            headers={"Authorization": f"Bearer {raw_key}"},
        )
        assert resp_models.status_code == 200
        assert resp_models.json()["data"][0]["id"] == "medipay-agent"

        resp_cmpl = await client.post(
            "/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={
                "model": "medipay-agent",
                "messages": [{"role": "user", "content": "Quyền lợi BHYT?"}],
            },
        )
        assert resp_cmpl.status_code == 200
        cmpl_data = resp_cmpl.json()
        assert cmpl_data["object"] == "chat.completion"
        assert cmpl_data["choices"][0]["message"]["content"] == "Câu trả lời BHYT"
