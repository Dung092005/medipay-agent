from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from src.api.auth import get_current_user, is_api_key_token, verify_firebase_token
from src.api.developer import (
    DAILY_LIMIT,
    KEY_PATTERN,
    CompletionRequest,
    KeyCreate,
    _legacy_sha256,
    authenticate_key,
    digest_key,
    generate_key,
    require_owner,
    reset_developer_guard,
)


@pytest.fixture(autouse=True)
def _reset_guard():
    reset_developer_guard()
    yield
    reset_developer_guard()


def test_key_format_entropy_and_peppered_digest(monkeypatch):
    keys = {generate_key() for _ in range(100)}
    assert len(keys) == 100
    assert all(key.startswith("sk_live_") for key in keys)
    assert all(KEY_PATTERN.fullmatch(key) for key in keys)
    assert KEY_PATTERN.fullmatch("mp_live_" + ("A" * 43))
    assert all(is_api_key_token(key) for key in keys)

    sample = next(iter(keys))
    monkeypatch.setenv("API_KEY_HASH_PEPPER", "")
    from src.config import get_settings

    get_settings.cache_clear()
    try:
        plain_hash = digest_key(sample)
        assert plain_hash == _legacy_sha256(sample)
        assert len(plain_hash) == 64 and sample not in plain_hash

        monkeypatch.setenv("API_KEY_HASH_PEPPER", "test-pepper-secret")
        get_settings.cache_clear()
        peppered_hash = digest_key(sample)
        assert len(peppered_hash) == 64
        assert peppered_hash != plain_hash
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("name", ["", "   ", "x" * 81])
def test_invalid_name(name: str):
    with pytest.raises(ValidationError):
        KeyCreate(name=name)


def test_completion_request_practical_openai_sdk_compatibility():
    # Single message works
    req_single = CompletionRequest(
        model="medipay-agent",
        messages=[{"role": "user", "content": "BHYT là gì?"}],
    )
    assert req_single.latest_user_message() == "BHYT là gì?"

    # Multi-turn with system prompt + standard OpenAI extra params works without 422
    req_multi = CompletionRequest(
        model="medipay-agent",
        messages=[
            {"role": "system", "content": "You are a helpful assistant"},
            {"role": "user", "content": "Câu hỏi 1"},
            {"role": "assistant", "content": "Trả lời 1"},
            {"role": "user", "content": "Mức hưởng trái tuyến?"},
        ],
        temperature=0.2,
        max_tokens=512,
        top_p=0.95,
    )
    assert req_multi.latest_user_message() == "Mức hưởng trái tuyến?"

    # Content blocks (array of text parts) work
    req_blocks = CompletionRequest(
        model="medipay-agent",
        messages=[{"role": "user", "content": [{"type": "text", "text": "Điều 22 Luật BHYT"}]}],
    )
    assert req_blocks.latest_user_message() == "Điều 22 Luật BHYT"

    # Streaming is rejected
    with pytest.raises(ValidationError):
        CompletionRequest(
            model="medipay-agent",
            messages=[{"role": "user", "content": "BHYT?"}],
            stream=True,
        )

    # No user message is rejected when calling latest_user_message
    req_sys_only = CompletionRequest(
        model="medipay-agent",
        messages=[{"role": "system", "content": "Only system"}],
    )
    with pytest.raises(ValueError):
        req_sys_only.latest_user_message()


@pytest.mark.asyncio
async def test_api_keys_cannot_manage_keys_or_call_user_endpoints():
    for sample in (generate_key(), "mp_live_" + ("A" * 43)):
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=sample)
        with pytest.raises(HTTPException) as owner_exc:
            await require_owner(creds)
        assert owner_exc.value.status_code == 401

        with pytest.raises(HTTPException) as user_exc:
            await get_current_user(creds)
        assert user_exc.value.status_code == 403

        with pytest.raises(HTTPException) as fb_exc:
            verify_firebase_token(creds)
        assert fb_exc.value.status_code == 403


@pytest.mark.asyncio
async def test_require_owner_rejects_missing_credentials_in_test_env():
    with pytest.raises(HTTPException) as exc:
        await require_owner(None)
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_invalid_key_rejected_before_database_and_triggers_ip_guard():
    fake_request = SimpleNamespace(headers={}, client=SimpleNamespace(host="203.0.113.10"))
    for _ in range(20):
        with pytest.raises(HTTPException) as exc:
            await authenticate_key(
                HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid"),
                request=fake_request,
            )
        assert exc.value.status_code == 401

    with pytest.raises(HTTPException) as blocked_exc:
        await authenticate_key(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="invalid"),
            request=fake_request,
        )
    assert blocked_exc.value.status_code == 429
    assert blocked_exc.value.headers["Retry-After"] == "60"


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
async def test_authenticate_key_supports_x_api_key_pepper_quota_and_revocation(monkeypatch):
    raw_key = generate_key()
    monkeypatch.setenv("API_KEY_HASH_PEPPER", "pepper-xyz")
    from src.config import get_settings

    get_settings.cache_clear()
    try:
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
                await authenticate_key(
                    HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw_key)
                )
            assert exc.value.status_code == 401

        # 2. X-API-Key header accepted + lookup passes both primary_hash & legacy_hash
        session_ok = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    _ScalarResult(rows=[{"key_id": "k1", "owner_uid": "u1"}]),
                    _ScalarResult(value=0),
                    _ScalarResult(value=1),
                    _ScalarResult(),
                ]
            ),
            commit=AsyncMock(),
        )

        @asynccontextmanager
        async def scope_ok():
            yield session_ok

        req_with_x_api_key = SimpleNamespace(
            headers={"x-api-key": raw_key},
            client=SimpleNamespace(host="198.51.100.2"),
        )
        with patch("src.api.developer.session_scope", scope_ok):
            owner = await authenticate_key(None, request=req_with_x_api_key)
        assert owner == "u1"
        lookup_params = session_ok.execute.call_args_list[0].args[1]
        assert lookup_params["primary_hash"] == digest_key(raw_key)
        assert lookup_params["legacy_hash"] == _legacy_sha256(raw_key)
        assert lookup_params["primary_hash"] != lookup_params["legacy_hash"]

        # 3. Daily quota exhausted -> 429
        session_quota = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    _ScalarResult(rows=[{"key_id": "k1", "owner_uid": "u1"}]),
                    _ScalarResult(value=0),
                    _ScalarResult(value=None),
                ]
            ),
            commit=AsyncMock(),
        )

        @asynccontextmanager
        async def scope_quota():
            yield session_quota

        with patch("src.api.developer.session_scope", scope_quota):
            with pytest.raises(HTTPException) as exc:
                await authenticate_key(
                    HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw_key)
                )
            assert exc.value.status_code == 429
            assert str(DAILY_LIMIT) in exc.value.detail or "quota" in exc.value.detail.lower()
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_developer_routes_end_to_end(client):
    raw_key = generate_key()
    now = datetime.now(UTC)

    # 1. Legacy /secret endpoint must NOT exist
    secret_resp = await client.get("/api/v1/developer/keys/k1/secret")
    assert secret_resp.status_code == 404

    # 2. List & Usage routes return no-store headers
    list_session = SimpleNamespace(
        execute=AsyncMock(
            return_value=_ScalarResult(
                rows=[
                    {
                        "key_id": "k1",
                        "name": "Prod Backend",
                        "key_prefix": raw_key[:16],
                        "created_at": now,
                        "revoked_at": None,
                        "last_used_at": None,
                        "request_count": 3,
                    }
                ]
            )
        ),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_list():
        yield list_session

    with (
        patch("src.api.developer._resolve_owner_profile", return_value={"uid": "u1", "email": "u1@example.com", "display_name": "U1", "photo_url": ""}),
        patch("src.api.developer.session_scope", scope_list),
    ):
        list_resp = await client.get("/api/v1/developer/keys", headers={"Authorization": "Bearer fake-fb"})
    assert list_resp.status_code == 200
    assert list_resp.headers.get("cache-control") == "no-store"
    assert list_resp.json()[0]["key_id"] == "k1"
    assert "api_key" not in list_resp.json()[0]
    assert "can_copy" not in list_resp.json()[0]

    # 3. Create key returns raw secret once
    create_session = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                _ScalarResult(),  # ensure user row
                _ScalarResult(value="u1"),  # FOR UPDATE
                _ScalarResult(value=0),  # count
                _ScalarResult(
                    rows=[
                        {
                            "key_id": "k2",
                            "name": "My App",
                            "key_prefix": "sk_live_abcdefgh",
                            "created_at": now,
                            "revoked_at": None,
                            "last_used_at": None,
                            "request_count": 0,
                        }
                    ]
                ),
            ]
        ),
        commit=AsyncMock(),
    )

    @asynccontextmanager
    async def scope_create():
        yield create_session

    with (
        patch("src.api.developer._resolve_owner_profile", return_value={"uid": "u1", "email": "u1@example.com", "display_name": "U1", "photo_url": ""}),
        patch("src.api.developer.session_scope", scope_create),
    ):
        create_resp = await client.post(
            "/api/v1/developer/keys",
            headers={"Authorization": "Bearer fake-fb"},
            json={"name": "My App"},
        )
    assert create_resp.status_code == 201
    assert create_resp.headers.get("cache-control") == "no-store"
    assert create_resp.json()["api_key"].startswith("sk_live_")

    # 4. OpenAI-compatible /chat/completions & /models accept X-API-Key and extra SDK fields
    with (
        patch("src.api.developer.authenticate_key", AsyncMock(return_value="u1")),
        patch("src.api.developer.run_agent", AsyncMock(return_value={"response": "Hưởng 80%.", "citations": []})),
    ):
        models_resp = await client.get("/api/v1/models", headers={"X-API-Key": raw_key})
        assert models_resp.status_code == 200
        assert models_resp.json()["data"][0]["id"] == "medipay-agent"

        comp_resp = await client.post(
            "/api/v1/chat/completions",
            headers={"X-API-Key": raw_key},
            json={
                "model": "medipay-agent",
                "messages": [
                    {"role": "system", "content": "Trả lời ngắn gọn"},
                    {"role": "user", "content": "Mức hưởng BHYT?"},
                ],
                "temperature": 0.1,
                "max_tokens": 300,
            },
        )
    assert comp_resp.status_code == 200
    body = comp_resp.json()
    assert body["object"] == "chat.completion"
    assert body["model"] == "medipay-agent"
    assert body["choices"][0]["message"]["content"] == "Hưởng 80%."

    # 5. API keys are rejected from /api/v1/auth/me (403) when real auth dependency runs
    from src.main import app
    from tests.conftest import _test_user

    app.dependency_overrides.pop(get_current_user, None)
    try:
        me_resp = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {raw_key}"})
    finally:
        app.dependency_overrides[get_current_user] = _test_user
    assert me_resp.status_code == 403


def test_verify_firebase_token_accepts_comma_separated_google_client_ids(monkeypatch):
    from google.oauth2 import id_token as google_id_token

    from src.config import get_settings

    monkeypatch.setenv(
        "GOOGLE_CLIENT_ID",
        "client-a.apps.googleusercontent.com, client-b.apps.googleusercontent.com",
    )
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "")
    get_settings.cache_clear()

    seen_audiences: list[str] = []

    def fake_verify(token, _req, audience=None, clock_skew_in_seconds=0):
        del token, clock_skew_in_seconds
        seen_audiences.append(audience)
        if audience == "client-b.apps.googleusercontent.com":
            return {
                "sub": "google-sub-2",
                "email": "user@example.com",
                "email_verified": True,
                "name": "User Two",
                "picture": "",
                "iss": "https://accounts.google.com",
            }
        raise ValueError("Wrong recipient")

    try:
        with patch.object(google_id_token, "verify_oauth2_token", side_effect=fake_verify):
            user = verify_firebase_token(
                HTTPAuthorizationCredentials(scheme="Bearer", credentials="fake-google-id-token")
            )
        assert user["uid"] == "google-sub-2"
        assert seen_audiences == [
            "client-a.apps.googleusercontent.com",
            "client-b.apps.googleusercontent.com",
        ]

        # Reject unlisted audience
        with (
            patch.object(google_id_token, "verify_oauth2_token", side_effect=ValueError("Wrong recipient")),
            pytest.raises(HTTPException) as exc,
        ):
            verify_firebase_token(
                HTTPAuthorizationCredentials(scheme="Bearer", credentials="bad-aud-token")
            )
        assert exc.value.status_code == 401
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_authenticate_key_enforces_global_daily_cap_and_x_forwarded_for(monkeypatch):
    from src.api.developer import _client_ip
    from src.config import get_settings

    raw_key = generate_key()
    monkeypatch.setenv("DEVELOPER_GLOBAL_DAILY_LIMIT", "10")
    get_settings.cache_clear()
    try:
        forwarded_req = SimpleNamespace(
            headers={"x-forwarded-for": "198.51.100.99, 10.0.0.1"},
            client=SimpleNamespace(host="127.0.0.1"),
        )
        assert _client_ip(forwarded_req) == "198.51.100.99"

        session_global_cap = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    _ScalarResult(rows=[{"key_id": "k1", "owner_uid": "u1"}]),
                    _ScalarResult(value=10),
                ]
            ),
            commit=AsyncMock(),
        )

        @asynccontextmanager
        async def scope_cap():
            yield session_global_cap

        with patch("src.api.developer.session_scope", scope_cap):
            with pytest.raises(HTTPException) as exc:
                await authenticate_key(
                    HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw_key),
                    request=forwarded_req,
                )
        assert exc.value.status_code == 429
        assert "System daily developer quota exhausted" in exc.value.detail
    finally:
        get_settings.cache_clear()
