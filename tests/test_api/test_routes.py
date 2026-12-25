from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest

from src.api.auth import get_current_user
from src.main import app
from src.models.graph import RetrievalResult
from src.services.conversations import ConversationStoreError


@pytest.mark.asyncio
async def test_health(client):
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_metrics_endpoint_is_prometheus_text(client):
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert "medipay_metrics_registry_info" in response.text


@pytest.mark.asyncio
async def test_readiness(client):
    response = await client.get("/ready")
    assert response.status_code in {200, 503}
    assert response.json()["status"] in {"ready", "degraded"}


@pytest.mark.asyncio
async def test_chat_success(client):
    result = {
        "response": "Đã xử lý",
        "citations": [
            RetrievalResult(
                chunk_id="chunk-1",
                document_id="doc-1",
                content="Nguồn pháp lý",
                title="Luật BHYT",
                channels=["semantic"],
            ).model_dump()
        ],
    }
    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.ainvoke = AsyncMock(return_value=result)
        response = await client.post("/api/v1/chat", json={"message": "Tôi cần hỗ trợ"})

    assert response.status_code == 200
    assert response.json()["response"] == "Đã xử lý"
    assert response.json()["citations"][0]["title"] == "Luật BHYT"


@pytest.mark.asyncio
async def test_chat_stream_emits_only_verified_final_event(client):
    async def events(*_args, **_kwargs):
        yield {"event": "on_chain_start", "name": "retrieve_vectors", "data": {}}
        yield {
            "event": "on_chain_end",
            "name": "guardrail",
            "data": {"output": {"response": "Đã kiểm chứng", "citations": []}},
        }

    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.astream_events = events
        response = await client.post("/api/v1/chat/stream", json={"message": "Câu hỏi"})

    assert response.status_code == 200
    assert "event: status" in response.text
    assert '"response": "Đã kiểm chứng"' in response.text
    assert "event: done" in response.text


@pytest.mark.asyncio
async def test_chat_requires_authentication(client, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ALLOW_GUEST_ACCESS", "false")
    from src.config import get_settings
    get_settings.cache_clear()
    app.dependency_overrides.pop(get_current_user, None)
    try:
        response = await client.post("/api/v1/chat", json={"message": "Tôi cần hỗ trợ"})
    finally:
        from tests.conftest import _test_user

        app.dependency_overrides[get_current_user] = _test_user
        get_settings.cache_clear()

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_chat_rejects_removed_public_history_field(client):
    result = {"response": "Xin chào", "citations": []}
    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.ainvoke = AsyncMock(return_value=result)
        response = await client.post(
            "/api/v1/chat",
            json={
                "message": "xin chào",
                "chat_history": [{"role": "user", "content": "xin chào"}],
            },
        )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_chat_rejects_empty_agent_response(client):
    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.ainvoke = AsyncMock(
            return_value={"response": "   ", "citations": []}
        )
        response = await client.post("/api/v1/chat", json={"message": "Xin chào"})

    assert response.status_code == 502
    assert response.json()["code"] == "provider_unavailable"
    assert "empty response" in response.json()["message"]


@pytest.mark.asyncio
async def test_chat_empty_message(client):
    response = await client.post("/api/v1/chat", json={"message": "   "})
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_chat_message_too_long(client):
    response = await client.post("/api/v1/chat", json={"message": "x" * 5001})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_chat_rejects_oversized_http_body_before_parsing(client):
    response = await client.post(
        "/api/v1/chat",
        headers={"content-length": "200000"},
        content=b"{}",
    )
    assert response.status_code == 413
    assert response.json()["code"] == "request_too_large"
    assert response.headers["x-request-id"] == response.json()["request_id"]


@pytest.mark.asyncio
async def test_chat_rejects_history_payload_after_migration(client):
    response = await client.post(
        "/api/v1/chat",
        json={
            "message": "question",
            "chat_history": [
                {"role": "user", "content": "x" * 5000},
                {"role": "assistant", "content": "x" * 5000},
                {"role": "user", "content": "x" * 5000},
                {"role": "assistant", "content": "x" * 5000},
                {"role": "user", "content": "x"},
            ],
        },
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_analyze_success(client):
    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.ainvoke = AsyncMock(return_value={"response": "Phân tích hoàn tất"})
        response = await client.post("/api/v1/analyze", json={"message": "Phân tích hóa đơn"})

    assert response.status_code == 200
    assert response.json() == {"analysis": "Phân tích hoàn tất"}


@pytest.mark.asyncio
async def test_analyze_empty_message(client):
    response = await client.post("/api/v1/analyze", json={"message": ""})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_agent_status(client):
    response = await client.get("/api/v1/status")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


@pytest.mark.asyncio
async def test_agent_failure_does_not_expose_internal_error(client):
    with patch("src.api.routes.get_agent") as get_agent:
        get_agent.return_value.ainvoke = AsyncMock(side_effect=ValueError("secret provider failure"))
        response = await client.post("/api/v1/chat", json={"message": "Xin chào"})

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "secret" not in response.text


@pytest.mark.asyncio
async def test_swagger_and_openapi(client):
    docs_response = await client.get("/docs")
    openapi_response = await client.get("/openapi.json")

    assert docs_response.status_code == 200
    assert openapi_response.status_code == 200
    paths = openapi_response.json()["paths"]
    assert {"/health", "/ready", "/api/v1/status", "/api/v1/chat", "/api/v1/chat/stream", "/api/v1/analyze"} <= paths.keys()
    assert paths["/api/v1/chat"]["post"]["requestBody"]
    assert paths["/api/v1/chat"]["post"]["responses"]["200"]


@pytest.mark.asyncio
async def test_list_conversations_normalizes_uuid_and_null_dataset(client):
    conv_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    now = datetime(2026, 12, 25, 3, 0, 0, tzinfo=timezone.utc)
    fake_store = MagicMock()
    fake_store.list_conversations = AsyncMock(
        return_value=[
            {
                "conversation_id": conv_id,
                "title": "Quyền lợi BHYT 5 năm liên tục",
                "active_dataset_id": None,
                "updated_at": now,
            }
        ]
    )
    with patch("src.api.auth_routes.get_conversation_store", return_value=fake_store):
        response = await client.get("/api/v1/auth/conversations")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["conversation_id"] == str(conv_id)
    assert payload[0]["active_dataset_id"] == ""
    assert payload[0]["title"] == "Quyền lợi BHYT 5 năm liên tục"


@pytest.mark.asyncio
async def test_conversation_turns_strips_anchors_and_sanitizes_citations(client):
    conv_id = "550e8400-e29b-41d4-a716-446655440000"
    turn_id = UUID("660e8400-e29b-41d4-a716-446655440001")
    now = datetime(2026, 12, 25, 3, 5, 0, tzinfo=timezone.utc)
    fake_store = MagicMock()
    fake_store.recent_turns = AsyncMock(
        return_value=[
            {
                "turn_id": turn_id,
                "user_message": "Quyền lợi BHYT?",
                "assistant_response": "Theo Luật BHYT...",
                "dataset_id": None,
                "anchors": [{"document_id": "123", "signature": "51/2024/QH15"}],
                "citations": [
                    {
                        "title": "Luật BHYT",
                        "document_number": "51/2024/QH15",
                        "quote": "Trích dẫn",
                        "document_id": "12345",
                        "chunk_id": "c1",
                        "channels": ["semantic"],
                    }
                ],
                "claims": [{"claim_id": "c1"}],
                "created_at": now,
            }
        ]
    )
    with patch("src.api.auth_routes.get_conversation_store", return_value=fake_store):
        response = await client.get(f"/api/v1/auth/conversations/{conv_id}/turns?limit=100")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    item = payload[0]
    assert item["turn_id"] == str(turn_id)
    assert item["dataset_id"] == ""
    assert "anchors" not in item
    assert item["claims"] == []
    assert len(item["citations"]) == 1
    citation = item["citations"][0]
    assert citation["title"] == "Luật BHYT"
    assert citation["document_number"] == "51/2024/QH15"
    assert citation["quote"] == "Trích dẫn"
    assert citation["source_url"] == "https://vbpl.vn/van-ban/chi-tiet/--12345"
    assert "chunk_id" not in citation
    assert "channels" not in citation
    assert "document_id" not in citation
    fake_store.recent_turns.assert_awaited_once()
    assert fake_store.recent_turns.await_args.kwargs["max_limit"] == 100


@pytest.mark.asyncio
async def test_conversation_turns_rejects_invalid_uuid(client):
    fake_store = MagicMock()
    fake_store.recent_turns = AsyncMock(side_effect=ConversationStoreError("conversation_id must be a UUID"))
    with patch("src.api.auth_routes.get_conversation_store", return_value=fake_store):
        response = await client.get("/api/v1/auth/conversations/not-a-uuid/turns")

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_delete_conversation_returns_204(client):
    conv_id = "550e8400-e29b-41d4-a716-446655440000"
    fake_store = MagicMock()
    fake_store.delete = AsyncMock(return_value=True)
    with patch("src.api.auth_routes.get_conversation_store", return_value=fake_store):
        response = await client.delete(f"/api/v1/auth/conversations/{conv_id}")

    assert response.status_code == 204
    fake_store.delete.assert_awaited_once()
