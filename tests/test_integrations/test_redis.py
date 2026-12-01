from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.api.limits import RedisCostQuota, RedisRateLimiter
from src.config import Settings
from src.integrations.redis_cache import RedisCacheStore
from src.models.graph import Citation, Relation, RetrievalResult
from src.services.chat import GraphRagRuntime, RetrievalBundle


class _FakeRedisClient:
    """Giả lập server Redis trên RAM để chạy Unit Test nhanh, không cần mạng."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.closed = False

    async def get(self, key: str):
        if self.fail:
            raise ConnectionError("Redis offline")
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None):
        if self.fail:
            raise ConnectionError("Redis offline")
        self.data[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True

    async def ping(self):
        if self.fail:
            raise ConnectionError("Redis offline")
        return True

    async def eval(self, *_args, **_kwargs):
        if self.fail:
            raise ConnectionError("Redis offline")
        return 1

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
async def test_redis_cache_store_roundtrip_and_fail_open():
    store = RedisCacheStore(url="redis://localhost:6379/0")
    fake = _FakeRedisClient()
    store._client = fake

    assert await store.ping() is True
    assert await store.set_json("embedding", "bhyt trái tuyến", [0.1, 0.2], ttl_seconds=120) is True
    assert await store.get_json("embedding", "bhyt trái tuyến") == [0.1, 0.2]
    assert list(fake.ttls.values()) == [120]

    # Mô phỏng Redis sập mạng -> phải fail-open (trả None / False, KHÔNG văng lỗi)
    fake.fail = True
    assert await store.get_json("embedding", "bhyt trái tuyến") is None
    assert await store.set_json("embedding", "bhyt trái tuyến", [0.3], ttl_seconds=60) is False
    assert await store.ping() is False

    await store.close()
    assert fake.closed is True


@pytest.mark.asyncio
async def test_redis_rate_limiter_and_cost_quota_fallback_to_memory_when_offline():
    limiter = RedisRateLimiter(url="redis://localhost:6379/0", limit=1, window_seconds=60)
    limiter.client = _FakeRedisClient(fail=True)

    # Redis mất mạng nhưng hệ thống tự lùi về InMemoryRateLimiter vẫn chặn đúng lượt thứ 2
    assert await limiter.allow("user-1") is True
    assert await limiter.allow("user-1") is False

    quota = RedisCostQuota(url="redis://localhost:6379/0", limit=100, window_seconds=3600)
    quota.client = _FakeRedisClient(fail=True)
    assert await quota.allow("user-1", 60) is True
    assert await quota.allow("user-1", 50) is False


@pytest.mark.asyncio
async def test_chat_runtime_uses_redis_cache_for_embedding_retrieval_and_answer(monkeypatch):
    fake_store = RedisCacheStore(url="redis://localhost:6379/0")
    fake_store._client = _FakeRedisClient()

    fake_settings = Settings(
        redis_url="redis://localhost:6379/0",
        redis_cache_ttl_seconds=300,
        redis_socket_timeout_seconds=1.5,
        embedding_dimensions=3,
    )
    monkeypatch.setattr("src.services.chat.get_settings", lambda: fake_settings)

    # 1. Test Embedding Cache xuyên qua 2 runtime khác nhau (giả lập restart server mất RAM)
    runtime_1 = GraphRagRuntime()
    runtime_1._cache_store = fake_store
    embed_mock = AsyncMock(return_value=[0.1, 0.2, 0.3])
    runtime_1._embeddings = SimpleNamespace(embed_query=embed_mock)

    vec_1 = await runtime_1._embed_query("BHYT trái tuyến")
    assert vec_1 == [0.1, 0.2, 0.3]
    assert embed_mock.await_count == 1

    runtime_2 = GraphRagRuntime()  # RAM hoàn toàn rỗng!
    runtime_2._cache_store = fake_store
    runtime_2._embeddings = SimpleNamespace(
        embed_query=AsyncMock(side_effect=AssertionError("Không được gọi lại API!"))
    )
    vec_2 = await runtime_2._embed_query("  bhyt   trái tuyến ")
    assert vec_2 == [0.1, 0.2, 0.3]

    # 2. Test RetrievalBundle Cache xuyên qua restart server
    sample_bundle = RetrievalBundle(
        evidence=[RetrievalResult(chunk_id="c1", document_id="d1", content="Mức hưởng 80%", score=0.9)],
        relations=[Relation(source="A", target="B", relation_type="SUA_DOI")],
        direct_citations=[Citation(document_id="d1", chunk_id="c1", quote="Mức hưởng 80%")],
    )
    runtime_1._active_release = ("release-1", 10, 0.0)
    runtime_1._retrieve = AsyncMock(return_value=sample_bundle)
    bundle_1 = await runtime_1.retrieve_bundle("Quyền lợi BHYT là gì?")
    assert len(bundle_1.evidence) == 1

    runtime_2._active_release = ("release-1", 10, 0.0)
    runtime_2._retrieve = AsyncMock(side_effect=AssertionError("Phải lấy từ Redis, không được query DB!"))
    bundle_2 = await runtime_2.retrieve_bundle("quyền lợi bhyt là gì?")
    assert bundle_2.evidence[0].chunk_id == "c1"
    assert bundle_2.relations[0].relation_type == "SUA_DOI"

    # 3. Test Low-risk Answer Cache xuyên qua restart server
    llm_result = type("Msg", (), {"content": "Trả lời từ nguồn BHYT"})()
    llm_1 = type("Llm", (), {"ainvoke": AsyncMock(return_value=llm_result)})()
    with patch("src.services.chat.get_llm", return_value=llm_1):
        ans_1 = await runtime_1.generate("Quyền lợi BHYT là gì?", "EVIDENCE_ID=c1")
    assert ans_1 == "Trả lời từ nguồn BHYT"

    llm_2 = type(
        "Llm",
        (),
        {"ainvoke": AsyncMock(side_effect=AssertionError("Phải lấy từ Redis, không được gọi LLM!"))},
    )()
    with patch("src.services.chat.get_llm", return_value=llm_2):
        ans_2 = await runtime_2.generate("quyền lợi bhyt là gì?", "EVIDENCE_ID=c1")
    assert ans_2 == "Trả lời từ nguồn BHYT"
