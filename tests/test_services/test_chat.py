import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.agents.nodes.graphrag_nodes import _pack_context
from src.integrations.qdrant import VectorHit
from src.models.graph import DocumentCandidate, RetrievalResult
from src.services.chat import (
    GraphRagRuntime,
    RetrievalBundle,
    _answer_cache_allowed,
    _format_metadata_answer,
    _limit_evidence,
)


def test_limit_evidence_uses_internal_budget():
    evidence = [
        RetrievalResult(
            chunk_id=f"chunk-{index}",
            document_id="doc-1",
            content=f"Evidence {index}",
            score=index / 10,
        )
        for index in range(12)
    ]

    selected = _limit_evidence(evidence, 10)

    assert len(selected) == 10
    assert selected[0].chunk_id == "chunk-11"
    assert selected[-1].chunk_id == "chunk-2"


def test_metadata_status_fails_closed_without_verified_source():
    document = DocumentCandidate(
        document_id="doc-1",
        title="Văn bản",
        so_ky_hieu="123/2020/TT-BYT",
        legal_status="Còn hiệu lực",
        answer_ready=True,
    )
    answer = _format_metadata_answer("Văn bản 123/2020/TT-BYT còn hiệu lực không?", document)
    assert "chưa xác minh từ nguồn chính thức" in answer


def test_metadata_category_uses_user_facing_labels():
    document = DocumentCandidate(
        document_id="doc-1",
        title="Văn bản",
        so_ky_hieu="123/2020/TT-BYT",
        categories=["bhyt"],
        answer_ready=True,
    )
    answer = _format_metadata_answer("Văn bản 123/2020/TT-BYT thuộc nhóm nào?", document)
    assert "Nhóm nội dung của văn bản số hiệu 123/2020/TT-BYT là bảo hiểm y tế (BHYT) trong bộ dữ liệu" in answer
    assert "Văn bản 123/2020/TT-BYT:" not in answer


def test_metadata_title_and_status_answers_are_intent_focused():
    document = DocumentCandidate(
        document_id="doc-1",
        title="Nghị quyết về hỗ trợ bảo hiểm y tế",
        so_ky_hieu="60/2026/NQ-HĐND",
        ngay_co_hieu_luc="01/07/2026",
        legal_status="Còn hiệu lực",
        legal_status_verified=True,
        categories=["bhyt"],
        answer_ready=True,
    )
    title = _format_metadata_answer("Văn bản 60/2026/NQ-HĐND có tên đầy đủ là gì?", document)
    status = _format_metadata_answer("Văn bản 60/2026/NQ-HĐND có hiệu lực từ ngày nào?", document)
    citation = _format_metadata_answer("Văn bản 60/2026/NQ-HĐND có hiệu lực từ ngày nào?", document, include_context=True)
    assert title == "Tên đầy đủ của văn bản số hiệu 60/2026/NQ-HĐND là: Nghị quyết về hỗ trợ bảo hiểm y tế."
    assert status == "Văn bản số hiệu 60/2026/NQ-HĐND có hiệu lực từ ngày 01/07/2026 và có tình trạng Còn hiệu lực."
    assert "Văn bản 60/2026/NQ-HĐND:" in citation


def test_context_packer_keeps_complete_evidence_blocks():
    evidence = [
        RetrievalResult(
            chunk_id="chunk-1",
            document_id="doc-1",
            dataset_id="release-1",
            content="A" * 40,
        ),
        RetrievalResult(
            chunk_id="chunk-2",
            document_id="doc-1",
            dataset_id="release-1",
            content="B" * 40,
        ),
    ]
    context = _pack_context(evidence, [], 180)
    assert "EVIDENCE_ID=E1" in context
    assert "EVIDENCE_ID=E2" not in context
    assert context.endswith("A" * 40)


def test_context_packer_honors_token_budget():
    evidence = [
        RetrievalResult(
            chunk_id=f"chunk-{index}",
            document_id="doc-1",
            dataset_id="release-1",
            content="Thông tin pháp lý có kiểm chứng " * 80,
        )
        for index in range(3)
    ]
    context = _pack_context(evidence, [], 100_000, token_budget=600, model="gpt-4o-mini")
    assert "EVIDENCE_ID=E1" in context
    assert "EVIDENCE_ID=E3" not in context


def test_answer_cache_excludes_temporal_and_high_risk_intents():
    assert _answer_cache_allowed("Quyền lợi BHYT là gì?")
    assert not _answer_cache_allowed("Văn bản này còn hiệu lực không?")
    assert not _answer_cache_allowed("Mức chi trả là bao nhiêu?")


@pytest.mark.asyncio
async def test_generate_uses_configured_llm():
    runtime = GraphRagRuntime()
    result = type("Message", (), {"content": "Grounded answer"})()
    llm = type("Llm", (), {"ainvoke": AsyncMock(return_value=result)})()

    with patch("src.services.chat.get_llm", return_value=llm):
        answer = await runtime.generate("question", "EVIDENCE_ID=chunk-1")

    assert answer == "Grounded answer"
    llm.ainvoke.assert_awaited_once()
    assert "EVIDENCE_ID=chunk-1" in llm.ainvoke.await_args.args[0][1].content


@pytest.mark.asyncio
async def test_generate_cache_is_scoped_to_active_release():
    runtime = GraphRagRuntime()
    runtime._active_release = ("release-1", 10, 0.0)
    result = type("Message", (), {"content": "Grounded answer"})()
    llm = type("Llm", (), {"ainvoke": AsyncMock(return_value=result)})()

    with patch("src.services.chat.get_llm", return_value=llm):
        first = await runtime.generate("same question", "EVIDENCE_ID=chunk-1")
        second = await runtime.generate(" same   question ", "EVIDENCE_ID=chunk-1")

    assert first == second == "Grounded answer"
    llm.ainvoke.assert_awaited_once()

    runtime._active_release = ("release-2", 11, 0.0)
    with patch("src.services.chat.get_llm", return_value=llm):
        await runtime.generate("same question", "EVIDENCE_ID=chunk-1")
    assert llm.ainvoke.await_count == 2

    runtime._active_release = ("release-3", 12, 0.0)
    with patch("src.services.chat.get_llm", return_value=llm):
        await runtime.generate("Văn bản này còn hiệu lực không?", "EVIDENCE_ID=chunk-1")
        await runtime.generate("Văn bản này còn hiệu lực không?", "EVIDENCE_ID=chunk-1")
    assert llm.ainvoke.await_count == 4


@pytest.mark.asyncio
async def test_embedding_singleflight_deduplicates_concurrent_queries():
    runtime = GraphRagRuntime()
    embed = AsyncMock(return_value=[0.1] * 1536)
    runtime._embeddings = SimpleNamespace(embed_query=embed)

    vectors = await asyncio.gather(*(runtime._embed_query("cùng câu hỏi") for _ in range(5)))

    assert len(vectors) == 5
    assert embed.await_count == 1


@pytest.mark.asyncio
async def test_retrieve_bundle_many_batches_embeddings_and_qdrant(monkeypatch):
    runtime = GraphRagRuntime()
    runtime._embeddings = SimpleNamespace(
        embed_queries=AsyncMock(return_value=[[0.1] * 3, [0.2] * 3]),
    )
    runtime._vector_store = SimpleNamespace(
        search_many=AsyncMock(return_value=[[], []]),
    )
    monkeypatch.setattr("src.services.chat.get_settings", lambda: SimpleNamespace(
        embedding_dimensions=3,
        retrieval_top_k=2,
        semantic_similarity_threshold=0.1,
        max_llm_evidence=8,
    ))
    runtime._retrieve_staged = AsyncMock(
        side_effect=lambda query, **_kwargs: RetrievalBundle(
            evidence=[RetrievalResult(chunk_id=query, document_id=query, content=query, score=1.0)],
            relations=[],
        )
    )
    with patch("src.services.chat.session_scope") as scope:
        @asynccontextmanager
        async def fake_scope():
            yield object()
        scope.side_effect = fake_scope
        with patch("src.services.chat.GraphRepository") as repository_factory:
            repository_factory.return_value.current_dataset_release = AsyncMock(return_value=("release", 2))
            result = await runtime.retrieve_bundle_many(["câu hỏi thứ nhất", "câu hỏi thứ hai"])

    runtime._embeddings.embed_queries.assert_awaited_once()
    runtime._vector_store.search_many.assert_awaited_once()
    assert runtime._vector_store.search_many.await_args.kwargs["query_texts"] == [
        "câu hỏi thứ nhất", "câu hỏi thứ hai",
    ]
    assert {item.chunk_id for item in result.evidence} == {"câu hỏi thứ nhất", "câu hỏi thứ hai"}


@pytest.mark.asyncio
async def test_single_vector_search_keeps_original_query_text():
    runtime = GraphRagRuntime()
    runtime._vector_store = SimpleNamespace(search=AsyncMock(return_value=[]))

    async def call_provider(_stage, _breaker, operation):
        return await operation()

    runtime._provider_call = call_provider

    await runtime._search_vectors(
        [0.1, 0.2, 0.3],
        query_text="khám chữa bệnh không đúng tuyến",
        dataset_id="release-1",
        limit=5,
    )

    assert runtime._vector_store.search.await_args.kwargs["query_text"] == (
        "khám chữa bệnh không đúng tuyến"
    )


@pytest.mark.asyncio
async def test_readiness_coalesces_concurrent_probes():
    runtime = GraphRagRuntime()
    probe = AsyncMock(return_value={"llm": True, "embedding": True, "database": True, "qdrant": True, "neo4j": True})
    runtime._readiness_probe = probe
    results = await asyncio.gather(*(runtime.readiness() for _ in range(20)))
    assert all(result["qdrant"] for result in results)
    probe.assert_awaited_once()


@pytest.mark.asyncio
async def test_retrieve_nests_child_span_names():
    names: list[str] = []

    @asynccontextmanager
    async def fake_span(name, **_kwargs):
        names.append(name)
        yield SimpleNamespace(update=lambda **_kw: None)

    @asynccontextmanager
    async def fake_session_scope():
        yield object()

    evidence = RetrievalResult(
        chunk_id="chunk-1",
        document_id="doc-1",
        dataset_id="dataset-1",
        content="Evidence",
        text_sha256=sha256(b"Evidence").hexdigest(),
        input_sha256=sha256(b"embedding-input").hexdigest(),
        channels=["semantic"],
    )
    repository = SimpleNamespace(
        current_dataset_release=AsyncMock(return_value=("dataset-1", 1)),
        find_documents=AsyncMock(return_value=[]),
            resolve_legal_units=AsyncMock(return_value=[]),
            expand_sibling_legal_units=AsyncMock(return_value=[]),
            search_lexical=AsyncMock(return_value=[]),
        hydrate_chunks=AsyncMock(return_value=[evidence]),
    )
    runtime = GraphRagRuntime()
    runtime._embeddings = SimpleNamespace(embed_query=AsyncMock(return_value=[0.1] * 1536))
    runtime._vector_store = SimpleNamespace(
        search=AsyncMock(
            return_value=[
                VectorHit(
                    "chunk-1", "doc-1", "", 0.9, sha256(b"embedding-input").hexdigest()
                )
            ]
        )
    )

    with (
        patch("src.services.chat.trace_span", fake_span),
        patch("src.services.chat.session_scope", fake_session_scope),
        patch("src.services.chat.GraphRepository", return_value=repository),
    ):
        result_evidence, relations = await runtime.retrieve("Quyền lợi BHYT?")

    assert names == [
        "retrieve-context",
        "get-current-dataset",
        "embedding-query",
        "lexical-search-postgres",
        "qdrant-search",
    ]
    assert result_evidence[0].chunk_id == "chunk-1"
    assert relations == []
    repository.search_lexical.assert_awaited_once()
    repository.hydrate_chunks.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "Luật số 51/2024/QH15 có hiệu lực từ ngày nào?",
        "Tóm tắt điểm chính và hiệu lực hiện hành của Luật số 51/2024/QH15.",
    ],
)
async def test_unverified_status_or_summary_query_retrieves_exact_document_passages(query):
    @asynccontextmanager
    async def fake_session_scope():
        yield object()

    doc = DocumentCandidate(
        document_id="172923",
        title="Luật Bảo hiểm y tế sửa đổi 2024",
        so_ky_hieu="Luật số 51/2024/QH15",
        ngay_co_hieu_luc="01/07/2025",
        legal_status="Còn hiệu lực",
        legal_status_verified=False,
        answer_ready=True,
    )
    chunk = RetrievalResult(
        chunk_id="chunk-51",
        document_id="172923",
        dataset_id="dataset-1",
        title="Luật Bảo hiểm y tế sửa đổi 2024",
        document_number="Luật số 51/2024/QH15",
        section_title="Điều 2. Hiệu lực thi hành",
        content="Luật này có hiệu lực thi hành từ ngày 01 tháng 7 năm 2025.",
        text_sha256=sha256(b"eff").hexdigest(),
        input_sha256=sha256(b"eff-in").hexdigest(),
        channels=["semantic"],
    )
    repository = SimpleNamespace(
        current_dataset_release=AsyncMock(return_value=("dataset-1", 1)),
        find_documents=AsyncMock(return_value=[doc]),
        resolve_legal_units=AsyncMock(return_value=[]),
        expand_sibling_legal_units=AsyncMock(return_value=[]),
        search_lexical=AsyncMock(return_value=[chunk]),
        hydrate_chunks=AsyncMock(return_value=[chunk]),
        document_ranking_metadata=AsyncMock(return_value={}),
    )
    runtime = GraphRagRuntime()
    runtime._embeddings = SimpleNamespace(embed_query=AsyncMock(return_value=[0.1] * 1536))
    runtime._vector_store = SimpleNamespace(
        search=AsyncMock(
            return_value=[
                VectorHit("chunk-51", "172923", "", 0.9, sha256(b"eff-in").hexdigest())
            ]
        )
    )
    runtime._graph_store = SimpleNamespace(expand=AsyncMock(return_value=[]))

    with (
        patch("src.services.chat.session_scope", fake_session_scope),
        patch("src.services.chat.GraphRepository", return_value=repository),
    ):
        bundle = await runtime.retrieve_bundle(query)

    assert bundle.direct_response == ""
    assert bundle.evidence
    assert bundle.evidence[0].document_id == "172923"
    doc_ids_searched = [
        call.kwargs.get("document_ids")
        for call in runtime._vector_store.search.await_args_list
    ]
    assert ["172923"] in doc_ids_searched
    assert any(
        call.kwargs.get("document_ids") == ["172923"]
        for call in repository.search_lexical.await_args_list
    )


@pytest.mark.asyncio
async def test_embedding_failure_with_neo4j_neighbors_falls_back_to_lexical():
    from src.models.graph import Relation

    @asynccontextmanager
    async def fake_session_scope():
        yield object()

    doc = DocumentCandidate(
        document_id="179920",
        title="Nghị quyết 19/2025/NQ-HĐND",
        so_ky_hieu="19/2025/NQ-HĐND",
        legal_status="Còn hiệu lực",
        legal_status_verified=False,
        answer_ready=True,
    )
    neighbor = RetrievalResult(
        chunk_id="chunk-17",
        document_id="doc-17",
        dataset_id="dataset-1",
        title="Nghị quyết 17/2026/NQ-HĐND",
        document_number="17/2026/NQ-HĐND",
        content="Sửa đổi, bổ sung một số điều của Nghị quyết 19/2025/NQ-HĐND.",
        channels=["lexical"],
    )
    relation = Relation(
        relationship_id="rel-1",
        source="Nghị quyết 17/2026/NQ-HĐND",
        target="Nghị quyết 19/2025/NQ-HĐND",
        source_id="doc-17",
        target_id="179920",
        relation_type="SỬA ĐỔI",
        description="17/2026/NQ-HĐND sửa đổi 19/2025/NQ-HĐND",
    )
    repository = SimpleNamespace(
        current_dataset_release=AsyncMock(return_value=("dataset-1", 1)),
        find_documents=AsyncMock(return_value=[doc]),
        resolve_legal_units=AsyncMock(return_value=[]),
        expand_sibling_legal_units=AsyncMock(return_value=[]),
        search_lexical=AsyncMock(return_value=[neighbor]),
        hydrate_chunks=AsyncMock(return_value=[]),
        document_ranking_metadata=AsyncMock(return_value={}),
    )
    runtime = GraphRagRuntime()
    runtime._embeddings = SimpleNamespace(embed_query=AsyncMock(side_effect=RuntimeError("401")))
    runtime._vector_store = SimpleNamespace(search=AsyncMock(return_value=[]))
    runtime._graph_store = SimpleNamespace(expand=AsyncMock(return_value=[relation]))

    with (
        patch("src.services.chat.session_scope", fake_session_scope),
        patch("src.services.chat.GraphRepository", return_value=repository),
    ):
        bundle = await runtime.retrieve_bundle(
            "So sánh và nêu điểm mới khi 17/2026/NQ-HĐND sửa đổi, bổ sung 19/2025/NQ-HĐND."
        )

    assert bundle.evidence
    assert bundle.relations == [relation]
    runtime._vector_store.search.assert_not_awaited()


@pytest.mark.asyncio
async def test_exact_document_semantic_hits_survive_unrelated_lexical_noise():
    @asynccontextmanager
    async def fake_session_scope():
        yield object()

    doc = DocumentCandidate(
        document_id="185524",
        title="Nghị quyết số 818/2025/NQ-HĐND tỉnh Hưng Yên",
        so_ky_hieu="818/2025/NQ-HĐND",
        ngay_co_hieu_luc="01/01/2026",
        legal_status="Còn hiệu lực",
        legal_status_verified=False,
        answer_ready=True,
    )
    exact_chunk = RetrievalResult(
        chunk_id="chunk-818",
        document_id="185524",
        dataset_id="dataset-1",
        title="Nghị quyết số 818/2025/NQ-HĐND tỉnh Hưng Yên",
        document_number="818/2025/NQ-HĐND",
        section_title="Điều 6. Hiệu lực thi hành",
        content="Nghị quyết này có hiệu lực từ ngày 01 tháng 01 năm 2026 đến hết ngày 31 tháng 12 năm 2026.",
        text_sha256=sha256(b"818").hexdigest(),
        input_sha256=sha256(b"818-in").hexdigest(),
        channels=["semantic"],
    )
    noisy_chunk = RetrievalResult(
        chunk_id="chunk-noise",
        document_id="144205",
        dataset_id="dataset-1",
        title="Thông tư 13/2020/TT-BYT",
        document_number="13/2020/TT-BYT",
        section_title="Điều 3. Điều khoản chuyển tiếp",
        content="Điều khoản chuyển tiếp chi phí khám bệnh chữa bệnh BHYT có hiệu lực hiện hành.",
        score=5.0,
        channels=["lexical"],
    )

    async def fake_search(_vector, **kwargs):
        if kwargs.get("document_ids") == ["185524"]:
            return [VectorHit("chunk-818", "185524", "", 0.46, sha256(b"818-in").hexdigest())]
        return []

    repository = SimpleNamespace(
        current_dataset_release=AsyncMock(return_value=("dataset-1", 1)),
        find_documents=AsyncMock(return_value=[doc]),
        resolve_legal_units=AsyncMock(return_value=[]),
        expand_sibling_legal_units=AsyncMock(return_value=[]),
        search_lexical=AsyncMock(return_value=[noisy_chunk]),
        hydrate_chunks=AsyncMock(return_value=[exact_chunk]),
        document_ranking_metadata=AsyncMock(return_value={}),
    )
    runtime = GraphRagRuntime()
    runtime._embeddings = SimpleNamespace(embed_query=AsyncMock(return_value=[0.1] * 1536))
    runtime._vector_store = SimpleNamespace(search=AsyncMock(side_effect=fake_search))
    runtime._graph_store = SimpleNamespace(expand=AsyncMock(return_value=[]))

    with (
        patch("src.services.chat.session_scope", fake_session_scope),
        patch("src.services.chat.GraphRepository", return_value=repository),
    ):
        bundle = await runtime.retrieve_bundle(
            "Tóm tắt điểm chính và hiệu lực hiện hành của 818/2025/NQ-HĐND."
        )

    assert bundle.evidence
    assert bundle.evidence[0].document_id == "185524"
    assert bundle.evidence[0].chunk_id == "chunk-818"


def test_chat_vertex_gemini_minimal_thinking_config():
    from src.services.llm import ChatVertexGemini

    flash3 = ChatVertexGemini(model="gemini-3-flash-preview")
    assert flash3._build_generate_config()["thinking_config"] == {"thinking_level": "minimal"}

    flash25 = ChatVertexGemini(model="gemini-2.5-flash")
    assert flash25._build_generate_config()["thinking_config"] == {"thinking_budget": 0}

    lite = ChatVertexGemini(model="gemini-3.1-flash-lite")
    assert "thinking_config" not in lite._build_generate_config()


@pytest.mark.asyncio
async def test_interleaved_lexical_variants_preserve_expanded_statutory_hits():
    @asynccontextmanager
    async def fake_session_scope():
        yield object()

    async def fake_search_lexical(q, *, dataset_id, document_ids=None, limit=10):
        if "chuyển cơ sở" in q:
            return [
                RetrievalResult(
                    chunk_id="statute-27",
                    document_id="172923",
                    dataset_id=dataset_id,
                    title="Luật số 51/2024/QH15",
                    document_number="Luật số 51/2024/QH15",
                    document_type="Luật",
                    issued_date="2024-11-27",
                    section_title="Điều 27. Chuyển người bệnh giữa các cơ sở khám bệnh, chữa bệnh BHYT",
                    content="Việc chuyển người bệnh giữa các cơ sở khám bệnh, chữa bệnh được thực hiện theo yêu cầu chuyên môn.",
                    score=1.0,
                    channels=["lexical"],
                )
            ]
        return [
            RetrievalResult(
                chunk_id=f"raw-{i}",
                document_id=f"doc-raw-{i}",
                dataset_id=dataset_id,
                title=f"Luật mẫu {i}",
                document_number=f"{i}/2024/QH15",
                document_type="Luật",
                issued_date="2024-01-01",
                content=f"Nội dung chuyển tuyến số {i}.",
                score=1.0 - i * 0.01,
                channels=["lexical"],
            )
            for i in range(limit)
        ]

    repository = SimpleNamespace(
        current_dataset_release=AsyncMock(return_value=("dataset-1", 1)),
        find_documents=AsyncMock(return_value=[]),
        resolve_legal_units=AsyncMock(return_value=[]),
        expand_sibling_legal_units=AsyncMock(return_value=[]),
        search_lexical=AsyncMock(side_effect=fake_search_lexical),
        hydrate_chunks=AsyncMock(return_value=[]),
        document_ranking_metadata=AsyncMock(return_value={}),
    )
    runtime = GraphRagRuntime()
    runtime._embeddings = SimpleNamespace(embed_query=AsyncMock(return_value=[0.1] * 1536))
    runtime._vector_store = SimpleNamespace(search=AsyncMock(return_value=[]))
    runtime._graph_store = SimpleNamespace(expand=AsyncMock(return_value=[]))

    with (
        patch("src.services.chat.session_scope", fake_session_scope),
        patch("src.services.chat.GraphRepository", return_value=repository),
    ):
        bundle = await runtime.retrieve_bundle("Thủ tục chuyển tuyến khám chữa bệnh BHYT gồm những gì?")

    chunk_ids = [item.chunk_id for item in bundle.evidence]
    assert "statute-27" in chunk_ids
    embed_called_with = runtime._embeddings.embed_query.await_args.args[0]
    assert "chuyển cơ sở khám bệnh chữa bệnh" in embed_called_with
