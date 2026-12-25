from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from src.services.legal_timeline import (
    _build_timeline_payload,
    _resolve_seed_doc_id,
    classify_relation,
    compute_state_at_date,
    parse_legal_date,
)


def test_parse_legal_date_supports_iso_and_vietnamese_formats() -> None:
    assert parse_legal_date("2026-07-01") == date(2026, 7, 1)
    assert parse_legal_date("2026-07-01T10:20:30Z") == date(2026, 7, 1)
    assert parse_legal_date("01/07/2025") == date(2025, 7, 1)
    assert parse_legal_date("") is None
    assert parse_legal_date("không rõ") is None


def test_compute_state_at_date_transitions() -> None:
    assert compute_state_at_date("01/01/2026", "31/12/2026", "Còn hiệu lực", date(2025, 7, 1)) == "not_yet_effective"
    assert compute_state_at_date("01/01/2026", "31/12/2026", "Còn hiệu lực", date(2026, 6, 15)) == "effective"
    assert compute_state_at_date("01/01/2026", "31/12/2026", "Còn hiệu lực", date(2027, 1, 1)) == "expired"
    assert compute_state_at_date("", "", "Hết hiệu lực toàn bộ", date(2026, 6, 15)) == "expired"
    assert compute_state_at_date("", "", "", date(2026, 6, 15)) == "unknown"


def test_classify_relation_detects_vietnamese_amend_and_repeal() -> None:
    assert classify_relation("Sửa đổi, bổ sung", False) == ("amend", True)
    assert classify_relation("Tạm ngưng hiệu lực", False) == ("repeal", True)
    assert classify_relation("Thay thế", False) == ("repeal", True)
    assert classify_relation("Quy định chi tiết, hướng dẫn thi hành", False) == ("guide", False)
    assert classify_relation("Căn cứ", False) == ("reference", False)


def test_build_timeline_resolves_prefix_and_generates_change_alerts() -> None:
    docs = {
        "172923": {
            "doc_id": "172923",
            "so_ky_hieu": "Luật số 51/2024/QH15",
            "title": "Luật Bảo hiểm y tế sửa đổi 2024",
            "doc_type": "Luật",
            "issuing_body": "Quốc hội",
            "pham_vi": "Trung ương",
            "province": "",
            "issue_date": "27/11/2024",
            "effective_from": "01/07/2025",
            "effective_to": "",
            "legal_status": "Còn hiệu lực",
            "source_url": "https://vbpl.vn/van-ban/chi-tiet/--172923",
            "tier": "law",
            "chunks_count": 50,
            "degree": 0,
        },
        "hn19": {
            "doc_id": "hn19",
            "so_ky_hieu": "19/2025/NQ-HĐND",
            "title": "Nghị quyết hỗ trợ đóng BHYT Hà Nội 2025",
            "doc_type": "Nghị quyết",
            "issuing_body": "HĐND Thành phố Hà Nội",
            "pham_vi": "Địa phương",
            "province": "Hà Nội",
            "issue_date": "01/07/2025",
            "effective_from": "01/08/2025",
            "effective_to": "",
            "legal_status": "Còn hiệu lực",
            "source_url": "",
            "tier": "local",
            "chunks_count": 10,
            "degree": 0,
        },
        "hn17": {
            "doc_id": "hn17",
            "so_ky_hieu": "17/2026/NQ-HĐND",
            "title": "Nghị quyết sửa đổi 19/2025/NQ-HĐND",
            "doc_type": "Nghị quyết",
            "issuing_body": "HĐND Thành phố Hà Nội",
            "pham_vi": "Địa phương",
            "province": "Hà Nội",
            "issue_date": "10/01/2026",
            "effective_from": "01/02/2026",
            "effective_to": "",
            "legal_status": "Còn hiệu lực",
            "source_url": "",
            "tier": "local",
            "chunks_count": 8,
            "degree": 0,
        },
    }
    assert _resolve_seed_doc_id("51/2024/QH15", docs) == "172923"

    edges = [
        {
            "id": "e1",
            "source": "hn17",
            "target": "hn19",
            "label": "Sửa đổi, bổ sung",
            "category": "amend",
            "adverse": True,
        }
    ]
    payload = _build_timeline_payload(
        dataset_id="snapshot-test",
        seed_id="hn19",
        docs=docs,
        all_edges=edges,
        as_of=date(2026, 7, 1),
        hops=1,
        degraded=False,
    )
    assert payload["query_document"]["doc_id"] == "hn19"
    assert len(payload["alerts"]) == 1
    assert payload["alerts"][0]["actor_number"] == "17/2026/NQ-HĐND"
    assert payload["alerts"][0]["category"] == "amend"
    assert payload["stats"]["amend_count"] == 1
    assert payload["documents"][0]["doc_id"] == "hn19"
    assert payload["documents"][1]["doc_id"] == "hn17"


@pytest.mark.asyncio
async def test_timeline_routes_endpoints(client) -> None:
    sample_suggest = {
        "dataset_id": "snapshot-5dfc6bb64d046a1c",
        "query": "51/2024",
        "total": 1,
        "items": [
            {
                "doc_id": "172923",
                "so_ky_hieu": "Luật số 51/2024/QH15",
                "title": "Luật BHYT sửa đổi 2024",
                "tier": "law",
                "degree": 40,
            }
        ],
    }
    with patch(
        "src.api.timeline_routes.LegalTimelineService.suggest_documents",
        new=AsyncMock(return_value=sample_suggest),
    ):
        r = await client.get("/api/v1/timeline/suggest?q=51/2024")
        assert r.status_code == 200
        assert r.json()["items"][0]["doc_id"] == "172923"

    r_bad_date = await client.get("/api/v1/timeline?doc=51/2024/QH15&as_of=2026-99-99")
    assert r_bad_date.status_code == 422

    sample_timeline = {
        "dataset_id": "snapshot-5dfc6bb64d046a1c",
        "as_of": "2026-07-01",
        "degraded": False,
        "query_document": {
            "doc_id": "172923",
            "so_ky_hieu": "Luật số 51/2024/QH15",
            "title": "Luật BHYT sửa đổi 2024",
            "tier": "law",
            "state_at_date": "effective",
            "is_query": True,
            "relation_category": "self",
        },
        "alerts": [],
        "documents": [],
        "events": [],
        "stats": {
            "total_documents": 1,
            "total_events": 0,
            "amend_count": 0,
            "repeal_count": 0,
            "guide_count": 0,
            "reference_count": 0,
        },
    }
    with patch(
        "src.api.timeline_routes.LegalTimelineService.get_timeline",
        new=AsyncMock(return_value=sample_timeline),
    ):
        r_ok = await client.get("/api/v1/timeline?doc=51/2024/QH15&as_of=2026-07-01")
        assert r_ok.status_code == 200
        assert r_ok.json()["query_document"]["state_at_date"] == "effective"

    with patch(
        "src.api.timeline_routes.LegalTimelineService.get_timeline",
        new=AsyncMock(side_effect=KeyError("missing")),
    ):
        r_404 = await client.get("/api/v1/timeline?doc=khong-ton-tai")
        assert r_404.status_code == 404

    with patch(
        "src.api.timeline_routes.LegalTimelineService.get_document_preview",
        new=AsyncMock(
            return_value={
                "dataset_id": "snapshot-5dfc6bb64d046a1c",
                "doc_id": "172923",
                "so_ky_hieu": "Luật số 51/2024/QH15",
                "title": "Luật BHYT sửa đổi 2024",
                "tier": "law",
                "chunks_count": 1,
                "chunks": [{"chunk_id": "c1", "chunk_order": 0, "section_title": "Điều 1", "text": "Nội dung mẫu"}],
            }
        ),
    ):
        r_prev = await client.get("/api/v1/timeline/document/172923")
        assert r_prev.status_code == 200
        assert r_prev.json()["chunks"][0]["section_title"] == "Điều 1"

    with patch(
        "src.api.timeline_routes.LegalTimelineService.get_document_preview",
        new=AsyncMock(side_effect=KeyError("missing")),
    ):
        r_prev_404 = await client.get("/api/v1/timeline/document/missing")
        assert r_prev_404.status_code == 404


def test_timeline_filters_impossible_temporal_edge_and_labels_guide_direction() -> None:
    docs = {
        "law2024": {
            "doc_id": "law2024",
            "so_ky_hieu": "Luật số 51/2024/QH15",
            "title": "Luật BHYT sửa đổi 2024",
            "doc_type": "Luật",
            "issuing_body": "Quốc hội",
            "pham_vi": "Trung ương",
            "province": "",
            "issue_date": "27/11/2024",
            "effective_from": "01/07/2025",
            "effective_to": "",
            "legal_status": "Còn hiệu lực",
            "source_url": "",
            "tier": "law",
            "chunks_count": 50,
            "degree": 0,
        },
        "decree2025": {
            "doc_id": "decree2025",
            "so_ky_hieu": "188/2025/NĐ-CP",
            "title": "Nghị định hướng dẫn Luật BHYT",
            "doc_type": "Nghị định",
            "issuing_body": "Chính phủ",
            "pham_vi": "Trung ương",
            "province": "",
            "issue_date": "01/07/2025",
            "effective_from": "15/08/2025",
            "effective_to": "",
            "legal_status": "Còn hiệu lực",
            "source_url": "",
            "tier": "decree",
            "chunks_count": 120,
            "degree": 0,
        },
        "bad2014": {
            "doc_id": "bad2014",
            "so_ky_hieu": "163/2014/NQ-HĐND",
            "title": "Nghị quyết Vĩnh Phúc 2014",
            "doc_type": "Nghị quyết",
            "issuing_body": "HĐND tỉnh Vĩnh Phúc",
            "pham_vi": "Địa phương",
            "province": "Vĩnh Phúc",
            "issue_date": "22/12/2014",
            "effective_from": "22/12/2014",
            "effective_to": "",
            "legal_status": "Còn hiệu lực",
            "source_url": "",
            "tier": "local",
            "chunks_count": 6,
            "degree": 0,
        },
    }
    edges = [
        {
            "id": "noise",
            "source": "bad2014",
            "target": "law2024",
            "label": "Căn cứ",
            "category": "reference",
            "adverse": False,
        },
        {
            "id": "guide",
            "source": "law2024",
            "target": "decree2025",
            "label": "Văn bản HD, QĐ chi tiết",
            "category": "guide",
            "adverse": False,
        },
    ]
    payload = _build_timeline_payload(
        dataset_id="snapshot-test",
        seed_id="law2024",
        docs=docs,
        all_edges=edges,
        as_of=date(2026, 7, 1),
        hops=1,
        degraded=False,
    )
    doc_ids = {d["doc_id"] for d in payload["documents"]}
    assert "bad2014" not in doc_ids
    assert "decree2025" in doc_ids
    decree_item = next(d for d in payload["documents"] if d["doc_id"] == "decree2025")
    assert decree_item["relation_to_query"] == "Hướng dẫn, quy định chi tiết văn bản này"
