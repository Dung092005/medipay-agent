"""Create persistent Admin Review Queue records when VBPL documents are ingested."""
from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any

from sqlalchemy import text

from src.db.session import session_scope
from src.services.vbpl_ingest import _detect_scope, chunk_text, html_to_visible_text

logger = logging.getLogger(__name__)


def _safe_slug(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "").strip()).strip("-.")
    return cleaned[:80] or "document"


def build_vbpl_review_record(
    doc_id: str,
    detail: dict[str, Any],
    result: dict[str, Any],
    *,
    submitted_by: str = "vbpl-auto-update",
) -> dict[str, Any]:
    """Build a ReviewDetail-compatible dict backed by real VBPL content and graph links."""
    title = str(detail.get("title") or "").strip() or f"Văn bản VBPL {doc_id}"
    so_ky_hieu = str(detail.get("doc_num") or "").strip()
    doc_type = str(detail.get("doc_type") or "").strip()
    issuing_body = str(detail.get("issuing_body") or "").strip()
    issue_date = str(detail.get("issue_date") or "").strip()
    effective_from = str(detail.get("effective_from") or "").strip()
    legal_status = str(detail.get("legal_status") or "Còn hiệu lực").strip()
    content_html = str(detail.get("content_html") or "")
    references = [ref for ref in (detail.get("references") or []) if isinstance(ref, dict)]

    content_text = html_to_visible_text(content_html)
    raw_chunks = chunk_text(content_text) if content_text else []
    pham_vi, province = _detect_scope(title, issuing_body)
    scope_label = province or pham_vi or "Trung ương"

    safe_slug = _safe_slug(so_ky_hieu or doc_id)
    doc_path = f"corpus/documents/{safe_slug}.md"

    first_chunk_id = f"{doc_id}:c0"
    meta_lines = [
        {"lineNumber": 1, "kind": "context", "text": f"Số ký hiệu: {so_ky_hieu or doc_id}"},
        {"lineNumber": 2, "kind": "context", "text": f"Loại văn bản: {doc_type or 'Văn bản pháp quy'} · Hiệu lực: {legal_status}"},
        {"lineNumber": 3, "kind": "context", "text": f"Cơ quan ban hành: {issuing_body or 'Không rõ'} · Phạm vi: {scope_label}"},
        {"lineNumber": 4, "kind": "context", "text": f"Ngày ban hành: {issue_date[:10] if issue_date else '—'} · Ngày hiệu lực: {effective_from[:10] if effective_from else '—'}"},
    ]
    clause_lines_raw = [
        line.strip()
        for line in content_text.splitlines()
        if line.strip()
    ]
    if len(clause_lines_raw) < 4 and content_text:
        clause_lines_raw = [
            seg.strip()
            for seg in re.split(r"(?<=[.;])\s+", content_text)
            if seg.strip()
        ]
    clause_lines = [
        {
            "lineNumber": idx + len(meta_lines) + 1,
            "kind": "addition",
            "text": line[:280],
            "evidenceIds": [first_chunk_id],
        }
        for idx, line in enumerate(clause_lines_raw[:16])
    ]
    doc_file = {
        "path": doc_path,
        "beforeLabel": "corpus-active",
        "afterLabel": "vbpl-2026",
        "lines": meta_lines + clause_lines,
        "additions": len(clause_lines),
        "deletions": 0,
    }
    files: list[dict[str, Any]] = [doc_file]

    if references:
        rel_lines = []
        for idx, ref in enumerate(references[:12]):
            rel_label = str(ref.get("reference_type_name") or f"REF_TYPE_{ref.get('reference_type') or 'RELATED'}").strip()
            target_label = str(ref.get("target_doc_num") or ref.get("target_title") or ref.get("target_id") or "").strip()
            rel_lines.append(
                {
                    "lineNumber": idx + 1,
                    "kind": "addition",
                    "text": f"MERGE (:Document {{id: '{so_ky_hieu or doc_id}'}})-[:{re.sub(r'[^A-Za-z0-9_]+', '_', rel_label).strip('_').upper() or 'RELATED'}]->(:Document {{id: '{target_label}'}})",
                    "evidenceIds": [first_chunk_id],
                }
            )
        files.append(
            {
                "path": f"graph/relations/{safe_slug}.cypher",
                "beforeLabel": "neo4j-active",
                "afterLabel": "vbpl-refs",
                "lines": rel_lines,
                "additions": len(rel_lines),
                "deletions": 0,
            }
        )

    chunks_preview = [
        {
            "id": f"{doc_id}:c{idx}",
            "text": chunk[:420],
            "sourceFile": doc_path,
            "page": 1,
            "lineRange": f"{idx * 10 + 1}-{(idx + 1) * 10}",
            "confidence": 0.95,
        }
        for idx, chunk in enumerate(raw_chunks[:8])
    ]

    entities: list[dict[str, Any]] = [
        {
            "id": "ent-doc",
            "label": so_ky_hieu or title[:60],
            "type": doc_type or "LegalDocument",
            "confidence": 0.98,
            "chunkIds": [first_chunk_id] if chunks_preview else [],
        },
        {
            "id": "ent-scope",
            "label": scope_label,
            "type": "Jurisdiction",
            "confidence": 0.92,
            "chunkIds": [first_chunk_id] if chunks_preview else [],
        },
    ]
    relations: list[dict[str, Any]] = [
        {
            "id": "rel-scope",
            "sourceEntityId": "ent-doc",
            "targetEntityId": "ent-scope",
            "label": "ÁP_DỤNG_TẠI",
            "confidence": 0.92,
            "evidenceChunkIds": [first_chunk_id] if chunks_preview else [],
        }
    ]
    if issuing_body:
        entities.append(
            {
                "id": "ent-agency",
                "label": issuing_body,
                "type": "IssuingBody",
                "confidence": 0.96,
                "chunkIds": [first_chunk_id] if chunks_preview else [],
            }
        )
        relations.append(
            {
                "id": "rel-agency",
                "sourceEntityId": "ent-doc",
                "targetEntityId": "ent-agency",
                "label": "BAN_HÀNH_BỞI",
                "confidence": 0.96,
                "evidenceChunkIds": [first_chunk_id] if chunks_preview else [],
            }
        )

    for idx, ref in enumerate(references[:6]):
        target_label = str(ref.get("target_doc_num") or ref.get("target_title") or ref.get("target_id") or "").strip()
        if not target_label:
            continue
        ent_id = f"ent-ref-{idx}"
        entities.append(
            {
                "id": ent_id,
                "label": target_label[:80],
                "type": "ReferencedDocument",
                "confidence": 0.9,
                "chunkIds": [first_chunk_id] if chunks_preview else [],
            }
        )
        relations.append(
            {
                "id": f"rel-ref-{idx}",
                "sourceEntityId": "ent-doc",
                "targetEntityId": ent_id,
                "label": str(ref.get("reference_type_name") or "LIÊN_KẾT_PHÁP_LÝ"),
                "confidence": 0.9,
                "evidenceChunkIds": [first_chunk_id] if chunks_preview else [],
            }
        )

    is_bhyt = any(
        term in f"{title} {so_ky_hieu} {issuing_body}".casefold()
        for term in ("bảo hiểm y tế", "bhyt", "viện phí", "khám chữa bệnh", "bảo hiểm xã hội")
    )
    flags = [
        "VBPL 2026",
        "BHYT" if is_bhyt else (doc_type or "Pháp quy"),
        f"{len(references)} liên kết pháp lý" if references else "Cần soát liên kết",
    ]
    chunks_count = int(result.get("chunks_count") or len(raw_chunks))
    ingest_status = str(result.get("status") or "success")
    summary = (
        f"Đã nạp văn bản {so_ky_hieu or doc_id} ({chunks_count} chunks, {len(references)} liên kết pháp lý) "
        f"vào Neon PostgreSQL / Qdrant / Neo4j (trạng thái: {ingest_status}). "
        "Kiểm tra nội dung trích xuất, thực thể và quan hệ trước khi xác nhận duyệt."
    )
    confidence = 0.95 if ingest_status == "success" else 0.78

    return {
        "review_id": f"vbpl-{doc_id}",
        "domain": "legal_document",
        "source_id": so_ky_hieu or doc_id,
        "title": title[:250],
        "status": "pending",
        "confidence": max(0.0, min(1.0, float(confidence))),
        "summary": summary,
        "submitted_by": submitted_by,
        "payload": {
            "sourceName": f"VBPL · {so_ky_hieu or doc_id}",
            "branchLabel": "vbpl-auto-update",
            "flags": flags,
            "changedFileCount": len(files),
            "files": files,
            "chunks": chunks_preview,
            "entities": entities,
            "relations": relations,
            "ocrFields": [],
        },
    }


async def create_vbpl_review_item(
    doc_id: str,
    detail: dict[str, Any],
    result: dict[str, Any],
    *,
    submitted_by: str = "vbpl-auto-update",
) -> str:
    """Upsert a pending legal_document review ticket and append a submitted audit event."""
    record = build_vbpl_review_record(doc_id, detail, result, submitted_by=submitted_by)
    review_id = str(record["review_id"])
    note = f"Tự động tạo từ pipeline VBPL ({result.get('chunks_count') or 0} chunks)."

    async with session_scope() as session:
        await session.execute(
            text(
                """
                INSERT INTO public.review_queue_items
                    (review_id, domain, source_id, title, status, confidence, summary,
                     payload, submitted_by, assigned_to, decision_note, decided_at)
                VALUES
                    (:review_id, :domain, :source_id, :title, 'pending', :confidence, :summary,
                     CAST(:payload AS jsonb), :submitted_by, '', '', NULL)
                ON CONFLICT (review_id) DO UPDATE SET
                    source_id = EXCLUDED.source_id,
                    title = EXCLUDED.title,
                    status = 'pending',
                    confidence = EXCLUDED.confidence,
                    summary = EXCLUDED.summary,
                    payload = EXCLUDED.payload,
                    submitted_by = EXCLUDED.submitted_by,
                    decision_note = '',
                    decided_at = NULL
                """
            ),
            {
                "review_id": review_id,
                "domain": record["domain"],
                "source_id": record["source_id"],
                "title": record["title"],
                "confidence": record["confidence"],
                "summary": record["summary"],
                "payload": json.dumps(record["payload"], ensure_ascii=False),
                "submitted_by": record["submitted_by"],
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO public.review_audit_events (event_id, review_id, action, actor_uid, note)
                VALUES (:event_id, :review_id, 'submitted', :actor, :note)
                """
            ),
            {
                "event_id": str(uuid.uuid4()),
                "review_id": review_id,
                "actor": submitted_by,
                "note": note,
            },
        )
        await session.commit()

    logger.info("Created VBPL review queue item %s", review_id)
    return review_id


__all__ = ["build_vbpl_review_record", "create_vbpl_review_item"]
