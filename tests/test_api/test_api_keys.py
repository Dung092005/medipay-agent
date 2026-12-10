from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from src.api import api_keys as api_keys_mod
from src.api.auth import get_current_user, require_firebase_user
from src.config import get_settings
from src.main import app


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None, scalar: Any = None) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar


class _FakeApiKeyStore:
    """In-memory PostgreSQL table & advisory lock simulator for API key tests."""

    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, dict[str, Any]] = {}
        self.db_lookup_count = 0
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def session_scope(self):
        session = _FakeSession(self)
        yield session


class _FakeSession:
    def __init__(self, store: _FakeApiKeyStore) -> None:
        self._store = store
        self._locked = False

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        sql = str(statement)
        params = params or {}

        if "INSERT INTO users" in sql:
            uid = str(params["uid"])
            self._store.users.setdefault(uid, {"uid": uid, "role": "user"})
            return _FakeResult()

        if "pg_advisory_xact_lock" in sql:
            await self._store._lock.acquire()
            self._locked = True
            return _FakeResult(scalar=1)

        if "SELECT COUNT(*) FROM public.api_keys" in sql:
            owner_uid = str(params["owner_uid"])
            now = datetime.now(UTC)
            count = sum(
                1
                for row in self._store.keys.values()
                if row["owner_uid"] == owner_uid
                and row["revoked_at"] is None
                and (row["expires_at"] is None or row["expires_at"] > now)
            )
            return _FakeResult(scalar=count)

        if "INSERT INTO public.api_keys" in sql:
            now = datetime.now(UTC)
            row = {
                "key_id": str(params["key_id"]),
                "owner_uid": str(params["owner_uid"]),
                "name": str(params["name"]),
                "key_prefix": str(params["key_prefix"]),
                "key_last4": str(params["key_last4"]),
                "key_hash": str(params["key_hash"]),
                "created_at": now,
                "last_used_at": None,
                "revoked_at": None,
                "expires_at": params["expires_at"],
            }
            self._store.keys[row["key_id"]] = row
            return _FakeResult(rows=[dict(row)])

        if "FROM public.api_keys" in sql and "WHERE owner_uid = :owner_uid" in sql:
            owner_uid = str(params["owner_uid"])
            rows = [
                {k: v for k, v in row.items() if k != "key_hash"}
                for row in self._store.keys.values()
                if row["owner_uid"] == owner_uid
            ]
            rows.sort(key=lambda item: item["created_at"], reverse=True)
            return _FakeResult(rows=rows)

        if "UPDATE public.api_keys" in sql and "WHERE key_id = :key_id AND owner_uid = :owner_uid" in sql:
            key_id = str(params["key_id"])
            owner_uid = str(params["owner_uid"])
            row = self._store.keys.get(key_id)
            if row is None or row["owner_uid"] != owner_uid:
                return _FakeResult(rows=[])
            if row["revoked_at"] is None:
                row["revoked_at"] = datetime.now(UTC)
            return _FakeResult(rows=[{"key_id": row["key_id"], "key_hash": row["key_hash"]}])

        if "FROM public.api_keys" in sql and "WHERE key_hash = :key_hash" in sql:
            self._store.db_lookup_count += 1
            key_hash = str(params["key_hash"])
            for row in self._store.keys.values():
                if row["key_hash"] == key_hash:
                    return _FakeResult(rows=[dict(row)])
            return _FakeResult(rows=[])

        if "UPDATE public.api_keys SET last_used_at = now()" in sql:
            key_id = str(params["key_id"])
            row = self._store.keys.get(key_id)
            if row is not None and row["revoked_at"] is None:
                row["last_used_at"] = datetime.now(UTC)
            return _FakeResult()

        if "SELECT role FROM users" in sql:
            uid = str(params["uid"])
            user = self._store.users.get(uid)
            return _FakeResult(scalar=user["role"] if user else None)

        if "SELECT uid, email, display_name, photo_url, role FROM users" in sql:
            return _FakeResult(rows=[])

        raise AssertionError(f"Unexpected SQL in test: {sql}")

    async def commit(self) -> None:
        if self._locked:
            self._store._lock.release()
            self._locked = False

    async def rollback(self) -> None:
        if self._locked:
            self._store._lock.release()
            self._locked = False


@pytest.fixture
def api_key_env(monkeypatch):
    monkeypatch.setenv("API_KEYS_ENABLED", "true")
    monkeypatch.setenv("API_KEY_HASH_PEPPER", "unit-test-pepper")
    monkeypatch.setenv("API_KEY_MAX_PER_USER", "50")
    monkeypatch.setenv("API_KEY_USER_RATE_LIMIT_REQUESTS", "20")
    monkeypatch.setenv("API_KEY_USER_RATE_LIMIT_WINDOW_SECONDS", "60")
    monkeypatch.setenv("API_KEY_USER_COST_QUOTA_UNITS", "30000")
    monkeypatch.setenv("API_KEY_CREATE_LIMIT_PER_HOUR", "10")
    monkeypatch.setenv("API_KEY_REQUIRE_VERIFIED_EMAIL", "true")
    get_settings.cache_clear()
    api_keys_mod.reset_api_key_state()

    store = _FakeApiKeyStore()
    monkeypatch.setattr(api_keys_mod, "session_scope", store.session_scope)

    yield store

    api_keys_mod.reset_api_key_state()
    get_settings.cache_clear()


@pytest.fixture
def firebase_user_override():
    current = {"uid": "fb-user-1", "email": "user1@example.com", "email_verified": True, "name": "User 1"}

    async def _override():
        return dict(current)

    app.dependency_overrides[require_firebase_user] = _override
    yield current
    app.dependency_overrides.pop(require_firebase_user, None)


@pytest.mark.asyncio
async def test_api_key_lifecycle_chat_stream_and_no_history_persistence(
    client, api_key_env, firebase_user_override, caplog
):
    caplog.set_level(logging.INFO)

    create_resp = await client.post(
        "/api/v1/auth/api-keys",
        json={"name": "My backend key", "expires_in_days": None},
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    raw_key = created["api_key"]
    assert raw_key.startswith("mp_live_")
    assert len(raw_key) >= 40
    assert created["key_last4"] == raw_key[-4:]
    assert created["status"] == "active"
    assert created["expires_at"] is None
    assert "key_hash" not in created

    list_resp = await client.get("/api/v1/auth/api-keys")
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert len(items) == 1
    assert "api_key" not in items[0]
    assert "key_hash" not in items[0]
    assert items[0]["key_last4"] == raw_key[-4:]

    # Call /chat with API key: must succeed and must NOT persist conversation history (FR-11)
    with (
        patch("src.api.routes.get_agent") as get_agent,
        patch("src.api.routes._persist_chat_turn", new_callable=AsyncMock) as persist_mock,
    ):
        get_agent.return_value.ainvoke = AsyncMock(return_value={"response": "Trả lời API key", "citations": []})
        chat_resp = await client.post(
            "/api/v1/chat",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={
                "message": "Mức hưởng BHYT?",
                "conversation_id": "11111111-1111-1111-1111-111111111111",
                "turn_id": "22222222-2222-2222-2222-222222222222",
            },
        )
    assert chat_resp.status_code == 200
    assert chat_resp.json()["response"] == "Trả lời API key"
    persist_mock.assert_not_awaited()

    # Call /chat/stream with API key: must succeed and must NOT persist history
    async def _stream_events(*_args, **_kwargs):
        yield {"event": "on_chain_start", "name": "retrieve_vectors", "data": {}}
        yield {
            "event": "on_chain_end",
            "name": "guardrail",
            "data": {"output": {"response": "Stream OK", "citations": []}},
        }

    with (
        patch("src.api.routes.get_agent") as get_agent,
        patch("src.api.routes._persist_chat_turn", new_callable=AsyncMock) as persist_mock,
    ):
        get_agent.return_value.astream_events = _stream_events
        stream_resp = await client.post(
            "/api/v1/chat/stream",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={
                "message": "Câu hỏi stream",
                "conversation_id": "11111111-1111-1111-1111-111111111111",
                "turn_id": "33333333-3333-3333-3333-333333333333",
            },
        )
    assert stream_resp.status_code == 200
    assert '"response": "Stream OK"' in stream_resp.text
    persist_mock.assert_not_awaited()

    # Revoke key -> 204; subsequent /chat call immediately returns 401 invalid_api_key
    revoke_resp = await client.delete(f"/api/v1/auth/api-keys/{created['key_id']}")
    assert revoke_resp.status_code == 204

    after_revoke = await client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"message": "Sau thu hồi"},
    )
    assert after_revoke.status_code == 401
    body = after_revoke.json()
    assert body["code"] == "invalid_api_key"
    assert body["request_id"]
    assert raw_key not in after_revoke.text

    # SEC-3: plaintext API key must never appear in logs
    assert raw_key not in caplog.text


@pytest.mark.asyncio
async def test_api_key_expiry_ownership_and_missing_key(client, api_key_env, firebase_user_override):
    # Create expiring key (30 days)
    resp = await client.post(
        "/api/v1/auth/api-keys",
        json={"name": "Expiring key", "expires_in_days": 30},
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created["expires_at"] is not None

    # Force expiry in store & clear cache to verify expired key rejection
    api_key_env.keys[created["key_id"]]["expires_at"] = datetime.now(UTC) - timedelta(seconds=5)
    api_keys_mod.reset_api_key_state()

    expired_chat = await client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {created['api_key']}"},
        json={"message": "Test expired"},
    )
    assert expired_chat.status_code == 401
    assert expired_chat.json()["code"] == "invalid_api_key"

    list_resp = await client.get("/api/v1/auth/api-keys")
    assert list_resp.status_code == 200
    assert list_resp.json()[0]["status"] == "expired"

    # Nonexistent key returns 401
    bad_key = "mp_live_" + "a" * 40
    bad_chat = await client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {bad_key}"},
        json={"message": "Test invalid"},
    )
    assert bad_chat.status_code == 401
    assert bad_chat.json()["code"] == "invalid_api_key"

    # FR-6: revoking another user's key returns 404 (never 403)
    firebase_user_override["uid"] = "other-user-2"
    other_revoke = await client.delete(f"/api/v1/auth/api-keys/{created['key_id']}")
    assert other_revoke.status_code == 404


@pytest.mark.asyncio
async def test_api_key_forbidden_on_analyze_and_auth_endpoints_even_for_admin(
    client, api_key_env, firebase_user_override
):
    # Create key owned by an admin user
    firebase_user_override["uid"] = "admin-uid"
    api_key_env.users["admin-uid"] = {"uid": "admin-uid", "role": "admin"}
    created = (await client.post("/api/v1/auth/api-keys", json={"name": "Admin key"})).json()
    raw_key = created["api_key"]

    # Temporarily remove global/test overrides so real auth dependencies execute
    saved_current_override = app.dependency_overrides.pop(get_current_user, None)
    saved_firebase_override = app.dependency_overrides.pop(require_firebase_user, None)
    try:
        headers = {"Authorization": f"Bearer {raw_key}"}
        for method, path, payload in (
            ("POST", "/api/v1/analyze", {"message": "Phân tích"}),
            ("GET", "/api/v1/auth/me", None),
            ("GET", "/api/v1/auth/conversations", None),
            ("GET", "/api/v1/auth/api-keys", None),
            ("POST", "/api/v1/auth/api-keys", {"name": "Nested"}),
            ("GET", "/api/v1/auth/admin/reviews", None),
        ):
            resp = await client.request(method, path, headers=headers, json=payload)
            assert resp.status_code == 403, f"Expected 403 for {method} {path}, got {resp.status_code}"
            assert resp.json()["code"] == "api_key_not_allowed"
    finally:
        if saved_current_override is not None:
            app.dependency_overrides[get_current_user] = saved_current_override
        if saved_firebase_override is not None:
            app.dependency_overrides[require_firebase_user] = saved_firebase_override

    # /analyze continues working with Firebase session
    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.ainvoke = AsyncMock(return_value={"response": "Phân tích OK"})
        ok = await client.post("/api/v1/analyze", json={"message": "Phân tích"})
    assert ok.status_code == 200


@pytest.mark.asyncio
async def test_api_key_max_cap_atomic_and_ignores_revoked_or_expired(
    client, api_key_env, firebase_user_override, monkeypatch
):
    monkeypatch.setenv("API_KEY_MAX_PER_USER", "3")
    monkeypatch.setenv("API_KEY_CREATE_LIMIT_PER_HOUR", "100")
    get_settings.cache_clear()
    api_keys_mod.reset_api_key_state()

    # Concurrent creation of 5 keys when max=3 -> exactly 3 succeed, 2 get 409 api_key_limit_reached
    results = await asyncio.gather(
        *[
            client.post("/api/v1/auth/api-keys", json={"name": f"Key {i}"})
            for i in range(5)
        ]
    )
    statuses = sorted(r.status_code for r in results)
    assert statuses == [201, 201, 201, 409, 409]
    for r in results:
        if r.status_code == 409:
            assert r.json()["code"] == "api_key_limit_reached"

    # Revoke 1 key -> active count drops to 2 -> creating another succeeds
    first_created = next(r.json() for r in results if r.status_code == 201)
    del_resp = await client.delete(f"/api/v1/auth/api-keys/{first_created['key_id']}")
    assert del_resp.status_code == 204

    fourth = await client.post("/api/v1/auth/api-keys", json={"name": "Replacement"})
    assert fourth.status_code == 201


@pytest.mark.asyncio
async def test_api_key_account_pooled_quota_and_web_isolation(
    client, api_key_env, firebase_user_override, monkeypatch
):
    monkeypatch.setenv("API_KEY_USER_RATE_LIMIT_REQUESTS", "3")
    monkeypatch.setenv("API_KEY_USER_RATE_LIMIT_WINDOW_SECONDS", "60")
    get_settings.cache_clear()
    api_keys_mod.reset_api_key_state()

    k1 = (await client.post("/api/v1/auth/api-keys", json={"name": "Key A"})).json()["api_key"]
    k2 = (await client.post("/api/v1/auth/api-keys", json={"name": "Key B"})).json()["api_key"]

    firebase_user_override["uid"] = "fb-user-2"
    firebase_user_override["email"] = "user2@example.com"
    k_other = (await client.post("/api/v1/auth/api-keys", json={"name": "Other User Key"})).json()["api_key"]

    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.ainvoke = AsyncMock(return_value={"response": "OK", "citations": []})

        # User 1 makes 2 requests with Key A and 1 request with Key B -> pooled count = 3
        for key in (k1, k1, k2):
            r = await client.post(
                "/api/v1/chat",
                headers={"Authorization": f"Bearer {key}"},
                json={"message": "Xin chào"},
            )
            assert r.status_code == 200

        # 4th request on Key B fails with 429 rate_limited + Retry-After (FR-13, FR-15)
        limited = await client.post(
            "/api/v1/chat",
            headers={"Authorization": f"Bearer {k2}"},
            json={"message": "Xin chào"},
        )
        assert limited.status_code == 429
        assert limited.json()["code"] == "rate_limited"
        assert int(limited.headers["Retry-After"]) == 60

        # User 2 is unaffected (FR-13)
        other_ok = await client.post(
            "/api/v1/chat",
            headers={"Authorization": f"Bearer {k_other}"},
            json={"message": "Xin chào"},
        )
        assert other_ok.status_code == 200

        # Web Firebase traffic for User 1 is unaffected (FR-14)
        web_ok = await client.post("/api/v1/chat", json={"message": "Web chat"})
        assert web_ok.status_code == 200

    # Test daily cost quota pooling across keys
    monkeypatch.setenv("API_KEY_USER_RATE_LIMIT_REQUESTS", "100")
    monkeypatch.setenv("API_KEY_USER_COST_QUOTA_UNITS", "1000")
    get_settings.cache_clear()
    api_keys_mod.reset_api_key_state()

    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.ainvoke = AsyncMock(return_value={"response": "OK", "citations": []})
        # Each small request charges 256 units; 3 requests = 768 <= 1000, 4th = 1024 > 1000
        for key in (k1, k2, k1):
            r = await client.post(
                "/api/v1/chat",
                headers={"Authorization": f"Bearer {key}"},
                json={"message": "Q"},
            )
            assert r.status_code == 200
        quota_err = await client.post(
            "/api/v1/chat",
            headers={"Authorization": f"Bearer {k2}"},
            json={"message": "Q"},
        )
        assert quota_err.status_code == 429
        assert quota_err.json()["code"] == "cost_quota_exceeded"
        assert "Retry-After" in quota_err.headers


@pytest.mark.asyncio
async def test_api_key_creation_rate_limit_verified_email_and_guest_rejection(
    client, api_key_env, monkeypatch
):
    monkeypatch.setenv("API_KEY_CREATE_LIMIT_PER_HOUR", "2")
    get_settings.cache_clear()
    api_keys_mod.reset_api_key_state()

    # Unauthenticated / guest rejected
    no_auth = await client.post("/api/v1/auth/api-keys", json={"name": "NoAuth"})
    assert no_auth.status_code == 401

    current_user = {"uid": "u-verify", "email": "u@example.com", "email_verified": False}
    app.dependency_overrides[require_firebase_user] = lambda: dict(current_user)
    try:
        # Unverified email rejected with 403 email_not_verified
        unverified = await client.post("/api/v1/auth/api-keys", json={"name": "Unverified"})
        assert unverified.status_code == 403
        assert unverified.json()["code"] == "email_not_verified"

        # Verified email succeeds up to hourly limit (2), 3rd gets 429
        current_user["email_verified"] = True
        assert (await client.post("/api/v1/auth/api-keys", json={"name": "K1"})).status_code == 201
        assert (await client.post("/api/v1/auth/api-keys", json={"name": "K2"})).status_code == 201
        third = await client.post("/api/v1/auth/api-keys", json={"name": "K3"})
        assert third.status_code == 429
        assert third.json()["code"] == "rate_limited"
        assert third.headers["Retry-After"] == "3600"
    finally:
        app.dependency_overrides.pop(require_firebase_user, None)


@pytest.mark.asyncio
async def test_api_key_negative_cache_and_ip_401_guard(client, api_key_env):
    bad_key = "mp_live_" + "z" * 40
    # First attempt hits DB (count=1); second attempt hits negative cache (count stays 1)
    r1 = await client.post("/api/v1/chat", headers={"Authorization": f"Bearer {bad_key}"}, json={"message": "hi"})
    r2 = await client.post("/api/v1/chat", headers={"Authorization": f"Bearer {bad_key}"}, json={"message": "hi"})
    assert r1.status_code == 401
    assert r2.status_code == 401
    assert api_key_env.db_lookup_count == 1

    # Exceed IP consecutive 401 threshold (20) -> 21st attempt blocked with 429 before DB
    for idx in range(18):
        key_i = f"mp_live_{idx:02d}" + "y" * 38
        resp = await client.post("/api/v1/chat", headers={"Authorization": f"Bearer {key_i}"}, json={"message": "hi"})
        assert resp.status_code == 401

    blocked = await client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {'mp_live_' + 'w' * 40}"},
        json={"message": "hi"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "rate_limited"
    assert "Retry-After" in blocked.headers


@pytest.mark.asyncio
async def test_api_key_feature_flag_disabled_blocks_requests(
    client, api_key_env, firebase_user_override, monkeypatch
):
    monkeypatch.setenv("API_KEYS_ENABLED", "false")
    get_settings.cache_clear()
    api_keys_mod.reset_api_key_state()

    create_resp = await client.post("/api/v1/auth/api-keys", json={"name": "Blocked"})
    assert create_resp.status_code == 403
    assert create_resp.json()["code"] == "api_keys_disabled"

    chat_resp = await client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {'mp_live_' + 'x' * 40}"},
        json={"message": "Hi"},
    )
    assert chat_resp.status_code == 401
    assert chat_resp.json()["code"] == "invalid_api_key"
