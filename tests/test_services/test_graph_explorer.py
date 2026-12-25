from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from src.api.auth import require_admin
from src.main import app
from src.services.knowledge_graph import classify_tier


def test_classify_tier_maps_vietnamese_legal_instruments() -> None:
    assert classify_tier("Luật", "Trung ương", "Quốc hội", "51/2024/QH15") == "law"
    assert classify_tier("Nghị định", "Trung ương", "Chính phủ", "188/2025/NĐ-CP") == "decree"
    assert classify_tier("Thông tư", "Trung ương", "Bộ Y tế", "37/2024/TT-BYT") == "circular"
    assert classify_tier("Nghị quyết", "Địa phương", "HĐND Tỉnh Gia Lai", "115/2026/NQ-HĐND") == "local"


@pytest.mark.asyncio
async def test_graph_routes_reject_non_admin(client) -> None:
    async def _deny():
        raise HTTPException(status_code=403, detail="Admin access required")

    app.dependency_overrides[require_admin] = _deny
    try:
        r1 = await client.get("/api/v1/auth/admin/graph/overview")
        assert r1.status_code == 403
        r2 = await client.get("/api/v1/auth/admin/graph/documents")
        assert r2.status_code == 403
        r3 = await client.get("/api/v1/auth/admin/graph/documents/172923")
        assert r3.status_code == 403
    finally:
        app.dependency_overrides.pop(require_admin, None)


@pytest.mark.asyncio
async def test_graph_routes_return_overview_search_and_detail(client) -> None:
    async def _admin():
        return {"uid": "admin-1", "role": "admin"}

    app.dependency_overrides[require_admin] = _admin
    try:
        overview_payload = {
            "dataset_id": "snapshot-5dfc6bb64d046a1c",
            "focus_id": "",
            "hops": 1,
            "stats": {
                "total_documents": 319,
                "total_chunks": 11551,
                "total_nodes": 319,
                "total_edges": 173,
                "connected_nodes": 120,
                "displayed_nodes": 2,
                "displayed_edges": 1,
                "relation_types": [{"label": "Căn cứ", "count": 100}],
            },
            "nodes": [
                {
                    "doc_id": "172923",
                    "title": "Luật BHYT sửa đổi 2024",
                    "so_ky_hieu": "51/2024/QH15",
                    "tier": "law",
                    "degree": 1,
                },
                {
                    "doc_id": "179711",
                    "title": "Nghị định 188/2025/NĐ-CP",
                    "so_ky_hieu": "188/2025/NĐ-CP",
                    "tier": "decree",
                    "degree": 1,
                },
            ],
            "edges": [
                {
                    "id": "e1",
                    "source": "179711",
                    "target": "172923",
                    "rel_code": "CAN_CU",
                    "label": "Căn cứ",
                    "adverse": False,
                }
            ],
        }
        with patch(
            "src.api.graph_routes.KnowledgeGraphService.get_graph_overview",
            new=AsyncMock(return_value=overview_payload),
        ):
            r = await client.get("/api/v1/auth/admin/graph/overview")
            assert r.status_code == 200
            assert r.json()["stats"]["total_edges"] == 173

        with patch(
            "src.api.graph_routes.KnowledgeGraphService.search_documents",
            new=AsyncMock(
                return_value={
                    "dataset_id": "snapshot-5dfc6bb64d046a1c",
                    "query": "188/2025",
                    "total": 1,
                    "items": [
                        {
                            "doc_id": "179711",
                            "title": "Nghị định 188/2025/NĐ-CP",
                            "so_ky_hieu": "188/2025/NĐ-CP",
                            "tier": "decree",
                            "chunks_count": 120,
                            "degree": 25,
                            "snippet": "Hướng dẫn thi hành Luật BHYT",
                        }
                    ],
                }
            ),
        ):
            r2 = await client.get("/api/v1/auth/admin/graph/documents?q=188/2025")
            assert r2.status_code == 200
            assert r2.json()["items"][0]["so_ky_hieu"] == "188/2025/NĐ-CP"

        with patch(
            "src.api.graph_routes.KnowledgeGraphService.get_document_detail",
            new=AsyncMock(side_effect=KeyError("missing")),
        ):
            r3 = await client.get("/api/v1/auth/admin/graph/documents/not-exist")
            assert r3.status_code == 404
    finally:
        app.dependency_overrides.pop(require_admin, None)
