"""Durable VBPL import jobs, stage state, and scheduled BHYT auto-update."""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from typing import Any

from sqlalchemy import text

from src.config import get_settings
from src.db.session import session_scope
from src.services.vbpl_cache import VbplCache
from src.services.vbpl_ingest import VbplIngestService
from src.services.vbpl_review import create_vbpl_review_item
from src.services.vbpl_session import VbplSessionManager
from src.services.vbpl_sync import VbplSyncService

logger = logging.getLogger(__name__)

STAGES = ("database", "embedding", "relationships")


def _job_key(doc_ids: list[str], requested_by: str, supplied: str = "") -> str:
    del doc_ids, requested_by
    supplied_key = supplied.strip()
    if supplied_key:
        return (
            supplied_key
            if len(supplied_key) <= 255
            else f"header:{hashlib.sha256(supplied_key.encode('utf-8')).hexdigest()}"
        )
    return f"request:{uuid.uuid4().hex}"


class VbplJobService:
    @classmethod
    async def create_job(
        cls,
        doc_ids: list[str],
        *,
        requested_by: str = "",
        request_id: str = "",
        idempotency_key: str = "",
        trigger: str = "manual",
    ) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(str(item).strip() for item in doc_ids if str(item).strip()))
        if not unique_ids:
            raise ValueError("At least one document ID is required")
        key = _job_key(unique_ids, requested_by, idempotency_key)
        async with session_scope() as session:
            dataset_id = await session.scalar(
                text("SELECT active_dataset_id FROM public.dataset_state WHERE singleton = true")
            )
            if not dataset_id:
                raise RuntimeError("No active dataset is configured")

            job_id = uuid.uuid4()
            inserted = await session.execute(
                text(
                    """
                    INSERT INTO public.vbpl_ingest_jobs
                        (job_id, dataset_id, idempotency_key, requested_by, trigger, total_items, request_id)
                    VALUES (:job_id, :dataset_id, :idempotency_key, :requested_by, :trigger, :total_items, :request_id)
                    ON CONFLICT (idempotency_key) DO NOTHING
                    RETURNING job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "dataset_id": str(dataset_id),
                    "idempotency_key": key,
                    "requested_by": requested_by[:255],
                    "trigger": trigger,
                    "total_items": len(unique_ids),
                    "request_id": request_id[:128],
                },
            )
            inserted_id = inserted.scalar_one_or_none()
            if inserted_id is None:
                existing_id = await session.scalar(
                    text("SELECT job_id FROM public.vbpl_ingest_jobs WHERE idempotency_key = :key"),
                    {"key": key},
                )
                if existing_id is None:
                    raise RuntimeError("VBPL idempotency record disappeared")
                return await cls.get_job(str(existing_id), session=session)
            for doc_id in unique_ids:
                await session.execute(
                    text("INSERT INTO public.vbpl_ingest_items (job_id, doc_id) VALUES (:job_id, :doc_id)"),
                    {"job_id": job_id, "doc_id": doc_id},
                )
                for stage in STAGES:
                    await session.execute(
                        text(
                            "INSERT INTO public.vbpl_ingest_stages (job_id, doc_id, stage) "
                            "VALUES (:job_id, :doc_id, :stage)"
                        ),
                        {"job_id": job_id, "doc_id": doc_id, "stage": stage},
                    )
            await session.commit()
        return await cls.get_job(str(job_id))

    @classmethod
    async def create_job_with_payloads(
        cls,
        documents: list[dict[str, Any]],
        *,
        requested_by: str = "vn-collector",
        request_id: str = "",
        idempotency_key: str = "",
        trigger: str = "daily",
    ) -> dict[str, Any]:
        """Create a durable ingest job pre-populated with full VBPL detail payloads."""
        normalized_docs: list[tuple[str, dict[str, Any]]] = []
        seen: set[str] = set()
        for raw in documents:
            doc_id = str(raw.get("doc_id") or raw.get("id") or "").strip()
            if not doc_id or doc_id in seen:
                continue
            seen.add(doc_id)
            detail = {
                "id": doc_id,
                "title": str(raw.get("title") or ""),
                "doc_num": str(raw.get("doc_num") or ""),
                "doc_type": str(raw.get("doc_type") or ""),
                "doc_type_code": str(raw.get("doc_type_code") or ""),
                "issue_date": str(raw.get("issue_date") or ""),
                "effective_from": str(raw.get("effective_from") or ""),
                "effective_to": raw.get("effective_to"),
                "public_date": str(raw.get("public_date") or ""),
                "legal_status": str(raw.get("legal_status") or ""),
                "legal_status_code": str(raw.get("legal_status_code") or ""),
                "issuing_body": str(raw.get("issuing_body") or ""),
                "content_html": str(raw.get("content_html") or ""),
                "references": list(raw.get("references") or []),
            }
            normalized_docs.append((doc_id, detail))
        if not normalized_docs:
            raise ValueError("At least one document payload is required")

        unique_ids = [doc_id for doc_id, _ in normalized_docs]
        key = _job_key(unique_ids, requested_by, idempotency_key)
        async with session_scope() as session:
            dataset_id = await session.scalar(
                text("SELECT active_dataset_id FROM public.dataset_state WHERE singleton = true")
            )
            if not dataset_id:
                raise RuntimeError("No active dataset is configured")

            job_id = uuid.uuid4()
            inserted = await session.execute(
                text(
                    """
                    INSERT INTO public.vbpl_ingest_jobs
                        (job_id, dataset_id, idempotency_key, requested_by, trigger, total_items, request_id)
                    VALUES (:job_id, :dataset_id, :idempotency_key, :requested_by, :trigger, :total_items, :request_id)
                    ON CONFLICT (idempotency_key) DO NOTHING
                    RETURNING job_id
                    """
                ),
                {
                    "job_id": job_id,
                    "dataset_id": str(dataset_id),
                    "idempotency_key": key,
                    "requested_by": requested_by[:255],
                    "trigger": trigger,
                    "total_items": len(normalized_docs),
                    "request_id": request_id[:128],
                },
            )
            inserted_id = inserted.scalar_one_or_none()
            if inserted_id is None:
                existing_id = await session.scalar(
                    text("SELECT job_id FROM public.vbpl_ingest_jobs WHERE idempotency_key = :key"),
                    {"key": key},
                )
                if existing_id is None:
                    raise RuntimeError("VBPL idempotency record disappeared")
                return await cls.get_job(str(existing_id), session=session)

            for doc_id, detail in normalized_docs:
                await session.execute(
                    text(
                        "INSERT INTO public.vbpl_ingest_items (job_id, doc_id, detail_payload) "
                        "VALUES (:job_id, :doc_id, CAST(:payload AS jsonb))"
                    ),
                    {
                        "job_id": job_id,
                        "doc_id": doc_id,
                        "payload": json.dumps(detail, ensure_ascii=False),
                    },
                )
                for stage in STAGES:
                    await session.execute(
                        text(
                            "INSERT INTO public.vbpl_ingest_stages (job_id, doc_id, stage) "
                            "VALUES (:job_id, :doc_id, :stage)"
                        ),
                        {"job_id": job_id, "doc_id": doc_id, "stage": stage},
                    )
            await session.commit()
        return await cls.get_job(str(job_id))

    @classmethod
    async def list_recent_jobs(cls, limit: int = 10) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 30))
        async with session_scope() as session:
            ids = (
                await session.execute(
                    text(
                        "SELECT job_id::text FROM public.vbpl_ingest_jobs "
                        "ORDER BY created_at DESC LIMIT :limit"
                    ),
                    {"limit": bounded},
                )
            ).scalars().all()
            jobs: list[dict[str, Any]] = []
            for job_id in ids:
                jobs.append(await cls.get_job(str(job_id), session=session))
            return jobs

    @classmethod
    async def auto_update_bhyt(
        cls,
        *,
        limit: int | None = None,
        requested_by: str = "scheduler",
        request_id: str = "",
        trigger: str = "daily",
    ) -> dict[str, Any]:
        """Discover latest VBPL docs and queue up to `limit` new BHYT documents."""
        max_docs = max(1, min(int(limit or get_settings().vbpl_daily_auto_ingest_limit), 20))
        sync_result = await VbplSyncService.sync_latest()
        if sync_result.get("status") == "failed":
            return {
                "status": "failed",
                "new_docs_count": 0,
                "doc_ids": [],
                "job_id": "",
                "poll_url": "",
                "message": str(sync_result.get("error") or "Không thể đồng bộ nguồn VBPL"),
            }
        discovery = await VbplSyncService.cached_discovery()
        raw_candidates = [
            str(item["doc_id"])
            for item in discovery.get("items") or []
            if item.get("is_health_related") and item.get("ingestion_status") == "not_imported"
        ]
        staged_candidates: list[str] = []
        unstaged_candidates: list[str] = []
        for candidate_id in raw_candidates:
            if await VbplCache.has_detail(candidate_id):
                staged_candidates.append(candidate_id)
            else:
                unstaged_candidates.append(candidate_id)
        candidates = (staged_candidates + unstaged_candidates)[:max_docs]
        if not candidates:
            return {
                "status": "up_to_date",
                "new_docs_count": 0,
                "doc_ids": [],
                "job_id": "",
                "poll_url": "",
                "message": "Kho tri thức đã có đầy đủ các văn bản BHYT mới nhất từ VBPL.",
            }
        job = await cls.create_job(
            candidates,
            requested_by=requested_by,
            request_id=request_id,
            trigger=trigger,
        )
        job_id = str(job["job_id"])
        return {
            "status": "queued",
            "new_docs_count": len(candidates),
            "doc_ids": candidates,
            "job_id": job_id,
            "poll_url": f"/api/v1/auth/admin/vbpl/jobs/{job_id}",
            "message": f"Đã xếp hàng nạp tự động {len(candidates)} văn bản BHYT mới.",
        }

    @classmethod
    async def get_job(cls, job_id: str, *, session=None) -> dict[str, Any]:
        owned = session is None
        scope = session_scope() if owned else _SessionPassthrough(session)
        async with scope as current:
            rows = (
                await current.execute(
                    text(
                        """
                        SELECT j.job_id::text AS job_id, j.dataset_id, j.status, j.requested_by, j.trigger,
                               j.total_items, j.succeeded_items, j.failed_items,
                               j.error_message, j.created_at, j.started_at, j.finished_at,
                               i.doc_id, i.status AS item_status, i.current_stage,
                               i.chunks_count, i.error_message AS item_error,
                               s.stage, s.status AS stage_status, s.attempt,
                               s.started_at AS stage_started_at, s.finished_at AS stage_finished_at,
                               s.metrics, s.error_code, s.error_message AS stage_error
                        FROM public.vbpl_ingest_jobs j
                        LEFT JOIN public.vbpl_ingest_items i ON i.job_id = j.job_id
                        LEFT JOIN public.vbpl_ingest_stages s ON s.job_id = i.job_id AND s.doc_id = i.doc_id
                        WHERE j.job_id = CAST(:job_id AS uuid)
                        ORDER BY i.doc_id, CASE s.stage
                            WHEN 'database' THEN 1 WHEN 'embedding' THEN 2 WHEN 'relationships' THEN 3 ELSE 4 END
                        """
                    ),
                    {"job_id": str(job_id)},
                )
            ).mappings().all()
            if not rows:
                raise KeyError("Job not found")
            first = rows[0]
            items: dict[str, dict[str, Any]] = {}
            for row in rows:
                if row["doc_id"] is None:
                    continue
                doc_id = str(row["doc_id"])
                item = items.setdefault(
                    doc_id,
                    {
                        "doc_id": doc_id,
                        "status": str(row["item_status"] or "queued"),
                        "current_stage": str(row["current_stage"] or "database"),
                        "chunks_count": int(row["chunks_count"] or 0),
                        "error": str(row["item_error"] or ""),
                        "stages": [],
                    },
                )
                if row["stage"]:
                    item["stages"].append(
                        {
                            "stage": str(row["stage"]),
                            "status": str(row["stage_status"]),
                            "attempt": int(row["attempt"] or 0),
                            "started_at": row["stage_started_at"],
                            "finished_at": row["stage_finished_at"],
                            "metrics": dict(row["metrics"] or {}),
                            "error_code": str(row["error_code"] or ""),
                            "error": str(row["stage_error"] or ""),
                            "retryable": row["stage_status"] == "failed",
                        }
                    )
            return {
                "job_id": str(first["job_id"]),
                "dataset_id": str(first["dataset_id"]),
                "status": str(first["status"]),
                "requested_by": str(first["requested_by"] or ""),
                "trigger": str(first["trigger"]),
                "total_items": int(first["total_items"] or 0),
                "succeeded_items": int(first["succeeded_items"] or 0),
                "failed_items": int(first["failed_items"] or 0),
                "error": str(first["error_message"] or ""),
                "poll_url": f"/api/v1/auth/admin/vbpl/jobs/{first['job_id']}",
                "created_at": first["created_at"],
                "started_at": first["started_at"],
                "finished_at": first["finished_at"],
                "items": list(items.values()),
            }

    @classmethod
    async def process_job(cls, job_id: str) -> dict[str, Any]:
        async with session_scope() as session:
            claimed = await session.scalar(
                text(
                    """
                    UPDATE public.vbpl_ingest_jobs
                    SET status = 'running',
                        lease_until = now() + interval '15 minutes',
                        heartbeat_at = now(),
                        started_at = COALESCE(started_at, now())
                    WHERE job_id = CAST(:job_id AS uuid)
                      AND (
                          status = 'queued'
                          OR (status = 'running' AND lease_until IS NOT NULL AND lease_until < now())
                      )
                    RETURNING job_id
                    """
                ),
                {"job_id": str(job_id)},
            )
            if claimed is None:
                existing_status = await session.scalar(
                    text("SELECT status FROM public.vbpl_ingest_jobs WHERE job_id = CAST(:job_id AS uuid)"),
                    {"job_id": str(job_id)},
                )
                if existing_status is None:
                    raise KeyError("Job not found")
                await session.commit()
                return await cls.get_job(job_id)
            doc_ids = [
                str(row)
                for row in (
                    await session.execute(
                        text(
                            "SELECT doc_id FROM public.vbpl_ingest_items "
                            "WHERE job_id = CAST(:job_id AS uuid) ORDER BY doc_id"
                        ),
                        {"job_id": str(job_id)},
                    )
                ).scalars().all()
            ]
            if not doc_ids:
                raise KeyError("Job not found")
            await session.commit()

        for doc_id in doc_ids:
            try:
                await cls._process_item(job_id, doc_id)
            except Exception as error:
                await cls._record_item_failure(job_id, doc_id, error)
        return await cls._finish_job(job_id)

    @classmethod
    async def _record_item_failure(cls, job_id: str, doc_id: str, error: Exception) -> None:
        message = str(error).replace("\r", " ").replace("\n", " ").strip()[:1000] or error.__class__.__name__
        async with session_scope() as session:
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_items SET status = 'failed', error_message = :error "
                    "WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id"
                ),
                {"job_id": str(job_id), "doc_id": doc_id, "error": message},
            )
            await session.execute(
                text(
                    """
                    UPDATE public.vbpl_ingest_stages
                    SET status = CASE WHEN status = 'pending' THEN 'failed' ELSE status END,
                        attempt = CASE WHEN status = 'pending' THEN attempt + 1 ELSE attempt END,
                        finished_at = CASE WHEN status = 'pending' THEN now() ELSE finished_at END,
                        error_code = CASE WHEN status = 'pending' THEN 'fetch_error' ELSE error_code END,
                        error_message = CASE WHEN status = 'pending' THEN :error ELSE error_message END
                    WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id
                    """
                ),
                {"job_id": str(job_id), "doc_id": doc_id, "error": message},
            )
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_jobs SET failed_items = failed_items + 1, heartbeat_at = now() "
                    "WHERE job_id = CAST(:job_id AS uuid)"
                ),
                {"job_id": str(job_id)},
            )
            await session.commit()

    @classmethod
    async def _process_item(cls, job_id: str, doc_id: str) -> None:
        detail: dict[str, Any] | None = None
        async with session_scope() as session:
            stored = await session.scalar(
                text(
                    "SELECT detail_payload FROM public.vbpl_ingest_items "
                    "WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id"
                ),
                {"job_id": str(job_id), "doc_id": doc_id},
            )
            if isinstance(stored, str):
                try:
                    stored = json.loads(stored)
                except json.JSONDecodeError:
                    stored = None
            if isinstance(stored, dict) and str(stored.get("content_html") or "").strip():
                detail = stored
                await session.execute(
                    text(
                        "UPDATE public.vbpl_ingest_items "
                        "SET current_stage = 'database', status = 'running' "
                        "WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id"
                    ),
                    {"job_id": str(job_id), "doc_id": doc_id},
                )
                await session.commit()

        if detail is None:
            staged = await VbplCache.get_detail(doc_id)
            if isinstance(staged, dict) and str(staged.get("content_html") or "").strip():
                detail = staged
            else:
                detail = await VbplSessionManager.fetch_document_detail(doc_id)
            async with session_scope() as session:
                await session.execute(
                    text(
                        "UPDATE public.vbpl_ingest_items "
                        "SET detail_payload = CAST(:payload AS jsonb), current_stage = 'database', status = 'running' "
                        "WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id"
                    ),
                    {"payload": json.dumps(detail, ensure_ascii=False), "job_id": str(job_id), "doc_id": doc_id},
                )
                await session.commit()

        result = await VbplIngestService.ingest_document(doc_id, detail)
        await cls._record_result(job_id, doc_id, result)
        if result.get("status") in {"success", "partial"}:
            try:
                await create_vbpl_review_item(doc_id, detail, result, submitted_by="vbpl-auto-update")
            except Exception as error:
                logger.warning("Failed to create review queue item for VBPL doc %s: %s", doc_id, error)

    @classmethod
    async def _record_result(cls, job_id: str, doc_id: str, result: dict[str, Any]) -> None:
        statuses = {
            "database": result.get("supabase", "failed"),
            "embedding": result.get("qdrant", "failed"),
            "relationships": result.get("neo4j", "failed"),
        }
        blocked = False
        async with session_scope() as session:
            for stage, stage_status in statuses.items():
                if blocked:
                    normalized = "skipped"
                    error_code = "blocked"
                else:
                    normalized = (
                        "succeeded"
                        if stage_status == "success"
                        else "failed"
                        if stage_status == "failed"
                        else "skipped"
                    )
                    error_code = "" if normalized != "failed" else "provider_error"
                    if normalized != "succeeded":
                        blocked = True
                await session.execute(
                    text(
                        """
                        UPDATE public.vbpl_ingest_stages
                        SET status = :status,
                            attempt = attempt + 1,
                            finished_at = now(),
                            error_code = :error_code,
                            error_message = :error
                        WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id AND stage = :stage
                        """
                    ),
                    {
                        "status": normalized,
                        "error_code": error_code,
                        "error": str(result.get("error") or "")[:1000],
                        "job_id": str(job_id),
                        "doc_id": doc_id,
                        "stage": stage,
                    },
                )
            item_status = (
                "succeeded"
                if result.get("status") == "success"
                else "partial"
                if result.get("status") == "partial"
                else "failed"
            )
            current_stage = (
                "relationships"
                if item_status == "succeeded"
                else next((stage for stage, val in statuses.items() if val != "success"), "database")
            )
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_items "
                    "SET status = :status, current_stage = :stage, chunks_count = :chunks, error_message = :error "
                    "WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id"
                ),
                {
                    "status": item_status,
                    "stage": current_stage,
                    "chunks": int(result.get("chunks_count") or 0),
                    "error": str(result.get("error") or "")[:1000],
                    "job_id": str(job_id),
                    "doc_id": doc_id,
                },
            )
            await session.commit()

    @classmethod
    async def fail_job(cls, job_id: str, error: str) -> None:
        safe_error = str(error).replace("\r", " ").replace("\n", " ").strip()[:1000]
        async with session_scope() as session:
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_jobs SET status = 'failed', error_message = :error, finished_at = now() "
                    "WHERE job_id = CAST(:job_id AS uuid)"
                ),
                {"job_id": str(job_id), "error": safe_error},
            )
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_items SET status = 'failed', error_message = :error "
                    "WHERE job_id = CAST(:job_id AS uuid) AND status IN ('queued', 'running')"
                ),
                {"job_id": str(job_id), "error": safe_error},
            )
            await session.commit()

    @classmethod
    async def _finish_job(cls, job_id: str) -> dict[str, Any]:
        async with session_scope() as session:
            succeeded, failed = (
                await session.execute(
                    text(
                        "SELECT count(*) FILTER (WHERE status = 'succeeded'), "
                        "count(*) FILTER (WHERE status IN ('partial', 'failed')) "
                        "FROM public.vbpl_ingest_items WHERE job_id = CAST(:job_id AS uuid)"
                    ),
                    {"job_id": str(job_id)},
                )
            ).one()
            total = int(
                await session.scalar(
                    text("SELECT total_items FROM public.vbpl_ingest_jobs WHERE job_id = CAST(:job_id AS uuid)"),
                    {"job_id": str(job_id)},
                )
                or 0
            )
            status = "succeeded" if int(succeeded) == total else "partial" if int(succeeded) > 0 else "failed"
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_jobs "
                    "SET status = :status, succeeded_items = :succeeded, failed_items = :failed, finished_at = now() "
                    "WHERE job_id = CAST(:job_id AS uuid)"
                ),
                {"status": status, "succeeded": int(succeeded), "failed": int(failed), "job_id": str(job_id)},
            )
            await session.commit()
        return await cls.get_job(job_id)

    @classmethod
    async def retry_item(cls, job_id: str, doc_id: str, from_stage: str | None = None) -> dict[str, Any]:
        if from_stage is not None and from_stage not in STAGES:
            raise ValueError("Invalid stage")
        stage_names = list(STAGES[STAGES.index(from_stage) :]) if from_stage else list(STAGES)
        async with session_scope() as session:
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_stages "
                    "SET status = 'pending', error_message = '', error_code = '', finished_at = NULL "
                    "WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id AND stage = ANY(:stages)"
                ),
                {"job_id": str(job_id), "doc_id": doc_id, "stages": stage_names},
            )
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_items SET status = 'queued', error_message = '' "
                    "WHERE job_id = CAST(:job_id AS uuid) AND doc_id = :doc_id"
                ),
                {"job_id": str(job_id), "doc_id": doc_id},
            )
            await session.execute(
                text(
                    "UPDATE public.vbpl_ingest_jobs SET status = 'queued', finished_at = NULL, trigger = 'retry' "
                    "WHERE job_id = CAST(:job_id AS uuid)"
                ),
                {"job_id": str(job_id)},
            )
            await session.commit()
        return await cls.get_job(job_id)


class _SessionPassthrough:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_):
        return False
