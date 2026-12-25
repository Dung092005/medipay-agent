from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from src.api.auth import require_admin
from src.main import app
from src.services.vbpl_ingest import chunk_text, html_to_visible_text, make_chunk_id
from src.services.vbpl_session import (
    VbplSessionManager,
    extract_get_all_documents_action,
    parse_rsc_items,
)
from src.services.vbpl_sync import normalize_item


def test_extract_get_all_documents_action_hash() -> None:
    sample_js = (
        'a=(0,c.createServerReference)("409f33adb14770dd050353aa51175adfc249f963bd",'
        'c.callServer,void 0,c.findSourceMapURL,"getAllDocuments")'
    )
    assert extract_get_all_documents_action(sample_js) == "409f33adb14770dd050353aa51175adfc249f963bd"


def test_parse_rsc_items_extracts_items_array() -> None:
    rsc = '0:["$@1"]\n1:{"total":2,"items":[{"id":"abc-1","docNum":"115/2026/NQ-HĐND","title":"Hỗ trợ BHYT"}]}\n'
    items = parse_rsc_items(rsc)
    assert len(items) == 1
    assert items[0]["docNum"] == "115/2026/NQ-HĐND"


@pytest.mark.asyncio
async def test_fetch_document_detail_merges_references_and_related(monkeypatch) -> None:
    payload = {
        "data": {
            "id": "doc-1",
            "title": "Nghị quyết BHYT",
            "docNum": "115/2026/NQ-HĐND",
            "documentContent": {"content": "<p>Nội dung điều 1</p>"},
            "references": [
                {
                    "id": "ref-1",
                    "referenceType": 3,
                    "targetDocument": {"id": "t-1", "docNum": "51/2024/QH15", "title": "Luật BHYT"},
                }
            ],
            "documentRelatedList": [
                {
                    "id": "ref-2",
                    "relationType": "GUIDED_BY",
                    "relatedDocument": {"id": "t-2", "docNum": "188/2025/NĐ-CP", "title": "Nghị định"},
                }
            ],
        }
    }

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, *_args, **_kwargs):
            return FakeResponse()

    monkeypatch.setattr("src.services.vbpl_session.httpx.AsyncClient", FakeClient)
    detail = await VbplSessionManager.fetch_document_detail("doc-1")
    assert detail["doc_num"] == "115/2026/NQ-HĐND"
    assert len(detail["references"]) == 2
    assert {r["target_id"] for r in detail["references"]} == {"t-1", "t-2"}


def test_chunk_id_is_hyphen_free_hex_and_chunking_overlaps() -> None:
    cid = make_chunk_id("snapshot-abc", "doc-123-xyz", 0)
    assert len(cid) == 32
    assert re.fullmatch(r"[0-9a-f]{32}", cid)

    text_val = html_to_visible_text("<style>.x{}</style><p>Một hai ba</p><table><tr><td>Cột 1</td><td>Cột 2</td></tr></table>")
    assert "style" not in text_val
    assert "Một hai ba" in text_val
    assert "Cột 1" in text_val

    words = " ".join(f"w{i}" for i in range(400))
    chunks = chunk_text(words, max_words=320, overlap=32)
    assert len(chunks) == 2


def test_normalize_item_detects_bhyt() -> None:
    item = normalize_item(
        {
            "id": "uuid-1",
            "title": "Nghị quyết hỗ trợ mức đóng bảo hiểm y tế cho học sinh",
            "docNum": "115/2026/NQ-HĐND",
            "issueDate": "2026-12-20T00:00:00",
            "agencyName": "HĐND Thành phố Hà Nội",
            "docType": {"name": "Nghị quyết"},
            "effStatus": {"name": "Còn hiệu lực"},
        }
    )
    assert item["is_health_related"] is True
    assert item["ingestion_status"] == "not_imported"


@pytest.mark.asyncio
async def test_vbpl_admin_routes_enforce_admin_and_work_with_mocks(client) -> None:
    async def _admin():
        return {"uid": "admin-1", "role": "admin"}

    app.dependency_overrides[require_admin] = _admin
    try:
        with patch(
            "src.api.vbpl_routes.VbplSyncService.cached_discovery",
            new=AsyncMock(
                return_value={
                    "items": [],
                    "last_synced_at": datetime.now(UTC),
                    "stale": False,
                    "refresh_status": "succeeded",
                    "query": "",
                }
            ),
        ):
            res = await client.get("/api/v1/auth/admin/vbpl/discover")
            assert res.status_code == 200

        with patch(
            "src.api.vbpl_routes.VbplJobService.auto_update_bhyt",
            new=AsyncMock(
                return_value={
                    "status": "up_to_date",
                    "new_docs_count": 0,
                    "doc_ids": [],
                    "job_id": "",
                    "poll_url": "",
                    "message": "Đã cập nhật",
                }
            ),
        ):
            res2 = await client.post("/api/v1/auth/admin/vbpl/auto-update")
            assert res2.status_code == 202
            assert res2.json()["status"] == "up_to_date"

        with patch(
            "src.api.vbpl_routes.VbplJobService.list_recent_jobs",
            new=AsyncMock(return_value=[]),
        ):
            res3 = await client.get("/api/v1/auth/admin/vbpl/jobs")
            assert res3.status_code == 200
            assert res3.json() == []
    finally:
        app.dependency_overrides.pop(require_admin, None)


@pytest.mark.asyncio
async def test_vbpl_admin_routes_reject_non_admin(client) -> None:
    from fastapi import HTTPException

    async def _deny():
        raise HTTPException(status_code=403, detail="Admin access required")

    app.dependency_overrides[require_admin] = _deny
    try:
        res = await client.get("/api/v1/auth/admin/vbpl/discover")
        assert res.status_code == 403
        res2 = await client.post("/api/v1/auth/admin/vbpl/auto-update")
        assert res2.status_code == 403
    finally:
        app.dependency_overrides.pop(require_admin, None)


@pytest.mark.asyncio
async def test_vbpl_push_endpoints_sync_token_auth(client, monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "src.api.vbpl_routes.get_settings",
        lambda: SimpleNamespace(vbpl_sync_token="secret-sync-token-123"),
    )

    sample_item = {
        "doc_id": "uuid-2026-1",
        "title": "Nghị quyết hỗ trợ mức đóng BHYT năm 2026",
        "so_ky_hieu": "115/2026/NQ-HĐND",
        "issue_date": "2026-12-20T00:00:00",
        "issuing_body": "HĐND Thành phố Hà Nội",
        "doc_type": "Nghị quyết",
        "legal_status": "Còn hiệu lực",
        "summary": "",
        "is_health_related": True,
        "ingestion_status": "not_imported",
    }

    # Missing token & no JWT -> 401/403
    missing = await client.post("/api/v1/auth/admin/vbpl/discovery/push", json={"items": [sample_item]})
    assert missing.status_code in (401, 403)

    # Wrong token -> 403
    wrong = await client.post(
        "/api/v1/auth/admin/vbpl/discovery/push",
        headers={"X-VBPL-Sync-Token": "wrong-token"},
        json={"items": [sample_item]},
    )
    assert wrong.status_code == 403

    # Valid token -> 200 on /discovery/push
    with patch(
        "src.api.vbpl_routes.VbplSyncService.store_pushed_discovery",
        new=AsyncMock(
            return_value={
                "items": [sample_item],
                "last_synced_at": datetime.now(UTC),
                "stale": False,
                "refresh_status": "succeeded",
                "query": "",
            }
        ),
    ):
        ok_push = await client.post(
            "/api/v1/auth/admin/vbpl/discovery/push",
            headers={"X-VBPL-Sync-Token": "secret-sync-token-123"},
            json={"items": [sample_item]},
        )
        assert ok_push.status_code == 200
        assert len(ok_push.json()["items"]) == 1

    # Valid token -> 202 on /ingest-payload
    with (
        patch(
            "src.api.vbpl_routes.VbplJobService.create_job_with_payloads",
            new=AsyncMock(
                return_value={
                    "job_id": "00000000-0000-0000-0000-000000000001",
                    "dataset_id": "snapshot-5dfc6bb64d046a1c",
                    "status": "queued",
                }
            ),
        ),
        patch("src.api.vbpl_routes._schedule_job"),
    ):
        ok_ingest = await client.post(
            "/api/v1/auth/admin/vbpl/ingest-payload",
            headers={"X-VBPL-Sync-Token": "secret-sync-token-123"},
            json={
                "trigger": "daily",
                "documents": [
                    {
                        "doc_id": "uuid-2026-1",
                        "title": "Nghị quyết BHYT",
                        "doc_num": "115/2026/NQ-HĐND",
                        "content_html": "<p>Nội dung văn bản</p>",
                        "references": [],
                    }
                ],
            },
        )
        assert ok_ingest.status_code == 202
        assert ok_ingest.json()["job_id"] == "00000000-0000-0000-0000-000000000001"


@pytest.mark.asyncio
async def test_vbpl_job_poll_allows_sync_token(client, monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "src.api.vbpl_routes.get_settings",
        lambda: SimpleNamespace(vbpl_sync_token="secret-sync-token-123"),
    )
    now = datetime.now(UTC)
    with patch(
        "src.api.vbpl_routes.VbplJobService.get_job",
        new=AsyncMock(
            return_value={
                "job_id": "00000000-0000-0000-0000-000000000001",
                "dataset_id": "snapshot-5dfc6bb64d046a1c",
                "status": "succeeded",
                "requested_by": "vn-collector",
                "trigger": "daily",
                "total_items": 1,
                "succeeded_items": 1,
                "failed_items": 0,
                "error": "",
                "poll_url": "/api/v1/auth/admin/vbpl/jobs/00000000-0000-0000-0000-000000000001",
                "created_at": now,
                "started_at": now,
                "finished_at": now,
                "items": [],
            }
        ),
    ):
        res = await client.get(
            "/api/v1/auth/admin/vbpl/jobs/00000000-0000-0000-0000-000000000001",
            headers={"X-VBPL-Sync-Token": "secret-sync-token-123"},
        )
        assert res.status_code == 200
        assert res.json()["status"] == "succeeded"
