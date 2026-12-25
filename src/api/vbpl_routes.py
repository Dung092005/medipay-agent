"""Admin-only endpoints for VBPL discovery, live search, manual & auto-update ingest."""
from __future__ import annotations

import asyncio
import hmac
import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials

from src.api.auth import _bearer_scheme, get_current_user, require_admin
from src.config import get_settings
from src.models.schemas import (
    VbplAutoUpdateResponse,
    VbplDetailStageRequest,
    VbplDetailStageResponse,
    VbplDiscoveryPushRequest,
    VbplDiscoveryResponse,
    VbplDocumentDetail,
    VbplIngestAccepted,
    VbplIngestJob,
    VbplIngestPayloadRequest,
    VbplIngestRequest,
    VbplRefreshResponse,
    VbplRetryRequest,
    VbplSyncStatus,
)
from src.services.vbpl_cache import VbplCache
from src.services.vbpl_jobs import VbplJobService
from src.services.vbpl_session import VbplSessionError, VbplSessionManager
from src.services.vbpl_sync import VbplSyncService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth/admin/vbpl", tags=["Admin VBPL"])
_sync_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}
_job_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}


def _safe_error(error: Exception) -> str:
    value = str(error).replace("\r", " ").replace("\n", " ").strip()
    lowered = value.casefold()
    for marker in (
        "postgresql+asyncpg://",
        "postgresql://",
        "password=",
        "api_key=",
        "authorization:",
        "cookie:",
    ):
        index = lowered.find(marker.casefold())
        if index >= 0:
            value = value[:index].rstrip(" ,;:")
            lowered = value.casefold()
    return value[:1000] or error.__class__.__name__


def _job_accepted(job: dict[str, Any]) -> VbplIngestAccepted:
    job_id = str(job["job_id"])
    return VbplIngestAccepted(
        job_id=job_id,
        dataset_id=str(job.get("dataset_id") or ""),
        status=job.get("status", "queued"),
        poll_url=f"/api/v1/auth/admin/vbpl/jobs/{job_id}",
    )


async def _run_sync(refresh_id: str) -> dict[str, Any]:
    try:
        return await VbplSyncService.sync_latest(refresh_id)
    except Exception as error:
        logger.exception("VBPL sync task failed", extra={"refresh_id": refresh_id})
        return {
            "refresh_id": refresh_id,
            "status": "failed",
            "poll_url": refresh_id,
            "error": _safe_error(error),
            "items_count": 0,
        }
    finally:
        _sync_tasks.pop(refresh_id, None)


async def _run_job(job_id: str) -> dict[str, Any]:
    try:
        return await VbplJobService.process_job(job_id)
    except Exception as error:
        logger.exception("VBPL job task failed", extra={"job_id": job_id})
        try:
            await VbplJobService.fail_job(job_id, _safe_error(error))
            return await VbplJobService.get_job(job_id)
        except Exception:
            return {"job_id": job_id, "status": "failed", "error": _safe_error(error)}
    finally:
        _job_tasks.pop(job_id, None)


def _schedule_sync(refresh_id: str) -> None:
    existing = _sync_tasks.get(refresh_id)
    if existing and not existing.done():
        return
    _sync_tasks[refresh_id] = asyncio.create_task(_run_sync(refresh_id))


def _schedule_job(job_id: str) -> None:
    existing = _job_tasks.get(job_id)
    if existing and not existing.done():
        return
    _job_tasks[job_id] = asyncio.create_task(_run_job(job_id))


async def require_admin_or_sync_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> dict[str, Any]:
    """Allow either a configured X-VBPL-Sync-Token header or an admin bearer token."""
    configured = get_settings().vbpl_sync_token.strip()
    supplied = request.headers.get("X-VBPL-Sync-Token", "").strip()
    if supplied:
        if not configured or not hmac.compare_digest(supplied, configured):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid VBPL sync token",
            )
        return {"uid": "vn-collector", "role": "admin", "auth_type": "sync_token"}
    user = await get_current_user(credentials)
    return await require_admin(user)


@router.get(
    "/discover",
    response_model=VbplDiscoveryResponse,
    dependencies=[Depends(require_admin)],
)
async def discover_vbpl(
    q: str = Query(default="", max_length=200),
    bhyt_only: bool = Query(default=False),
) -> VbplDiscoveryResponse:
    try:
        if q.strip():
            payload = await VbplSyncService.search_live(q, bhyt_only=bhyt_only)
            return VbplDiscoveryResponse(**payload)
        cached = await VbplSyncService.cached_discovery()
        if not cached.get("last_synced_at"):
            result = await VbplSyncService.sync_latest(uuid.uuid4().hex)
            if result.get("status") == "failed":
                raise VbplSessionError(str(result.get("error") or "VBPL source session unavailable"))
            cached = await VbplSyncService.cached_discovery()
        return VbplDiscoveryResponse(**cached)
    except VbplSessionError as error:
        logger.exception("VBPL session unavailable during discover")
        raise HTTPException(
            status_code=503,
            detail=(
                "Cổng vbpl.vn giới hạn IP máy chủ AWS Singapore. "
                "Hãy chạy scripts/vbpl_sync_from_vn.py từ IP Việt Nam để đồng bộ danh sách văn bản mới."
            ),
        ) from error
    except Exception as error:
        logger.exception("VBPL discovery failed")
        raise HTTPException(status_code=500, detail="VBPL discovery failed") from error


@router.post(
    "/discovery/push",
    response_model=VbplDiscoveryResponse,
    dependencies=[Depends(require_admin_or_sync_token)],
)
async def push_vbpl_discovery(body: VbplDiscoveryPushRequest) -> VbplDiscoveryResponse:
    try:
        payload = await VbplSyncService.store_pushed_discovery(
            [item.model_dump() for item in body.items]
        )
        return VbplDiscoveryResponse(**payload)
    except Exception as error:
        logger.exception("VBPL discovery push failed")
        raise HTTPException(status_code=500, detail="VBPL discovery push failed") from error


@router.post(
    "/sync",
    response_model=VbplRefreshResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin)],
)
async def sync_vbpl() -> VbplRefreshResponse:
    refresh_id = uuid.uuid4().hex
    _schedule_sync(refresh_id)
    return VbplRefreshResponse(
        refresh_id=refresh_id,
        status="queued",
        poll_url=f"/api/v1/auth/admin/vbpl/sync/{refresh_id}",
    )


@router.get(
    "/sync/{refresh_id}",
    response_model=VbplSyncStatus,
    dependencies=[Depends(require_admin)],
)
async def get_vbpl_sync(refresh_id: str) -> VbplSyncStatus:
    state = await VbplSyncService.get_status(refresh_id)
    if state is None:
        raise HTTPException(status_code=404, detail="VBPL sync run not found")
    state["poll_url"] = f"/api/v1/auth/admin/vbpl/sync/{refresh_id}"
    return VbplSyncStatus(**state)


@router.post(
    "/details/stage",
    response_model=VbplDetailStageResponse,
    dependencies=[Depends(require_admin_or_sync_token)],
)
async def stage_vbpl_details(body: VbplDetailStageRequest) -> VbplDetailStageResponse:
    staged_ids: list[str] = []
    for doc in body.documents:
        doc_id = str(doc.doc_id).strip()
        if not doc_id or not str(doc.content_html or "").strip():
            continue
        detail = {
            "id": doc_id,
            "title": str(doc.title or ""),
            "doc_num": str(doc.doc_num or ""),
            "doc_type": str(doc.doc_type or ""),
            "doc_type_code": str(doc.doc_type_code or ""),
            "issue_date": str(doc.issue_date or ""),
            "effective_from": str(doc.effective_from or ""),
            "effective_to": doc.effective_to,
            "public_date": str(doc.public_date or ""),
            "legal_status": str(doc.legal_status or ""),
            "legal_status_code": str(doc.legal_status_code or ""),
            "issuing_body": str(doc.issuing_body or ""),
            "content_html": str(doc.content_html or ""),
            "references": list(doc.references or []),
        }
        await VbplCache.set_detail(doc_id, detail)
        staged_ids.append(doc_id)
    return VbplDetailStageResponse(staged=len(staged_ids), doc_ids=staged_ids)


@router.post(
    "/auto-update",
    response_model=VbplAutoUpdateResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_auto_update(
    request: Request,
    limit: int = Query(default=2, ge=1, le=5),
    admin: dict[str, Any] = Depends(require_admin),
) -> VbplAutoUpdateResponse:
    try:
        result = await VbplJobService.auto_update_bhyt(
            limit=limit,
            requested_by=str(admin.get("uid") or "admin"),
            request_id=str(getattr(request.state, "request_id", "") or ""),
            trigger="manual",
        )
        if result.get("job_id"):
            _schedule_job(str(result["job_id"]))
        return VbplAutoUpdateResponse(**result)
    except Exception as error:
        logger.exception("VBPL auto-update trigger failed")
        raise HTTPException(status_code=500, detail="VBPL auto-update failed") from error


@router.get(
    "/detail/{doc_id}",
    response_model=VbplDocumentDetail,
    dependencies=[Depends(require_admin)],
)
async def get_vbpl_detail(doc_id: str) -> VbplDocumentDetail:
    try:
        data = await VbplCache.get_detail(doc_id)
        if not isinstance(data, dict) or not str(data.get("content_html") or "").strip():
            data = await VbplSessionManager.fetch_document_detail(doc_id)
        return VbplDocumentDetail(
            doc_id=str(data.get("id") or doc_id),
            title=str(data.get("title") or ""),
            so_ky_hieu=str(data.get("doc_num") or ""),
            content_html=str(data.get("content_html") or ""),
            relationships=list(data.get("references") or []),
            metadata=data,
        )
    except Exception as error:
        logger.exception("VBPL detail fetch failed for %s", doc_id)
        raise HTTPException(status_code=502, detail="VBPL detail fetch failed") from error


@router.post(
    "/ingest",
    response_model=VbplIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def ingest_vbpl(
    request: Request,
    body: VbplIngestRequest,
    admin: dict[str, Any] = Depends(require_admin),
) -> VbplIngestAccepted:
    try:
        job = await VbplJobService.create_job(
            body.doc_ids,
            requested_by=str(admin.get("uid") or ""),
            request_id=str(getattr(request.state, "request_id", "") or ""),
            idempotency_key=request.headers.get("Idempotency-Key", ""),
            trigger="manual",
        )
        _schedule_job(str(job["job_id"]))
        return _job_accepted(job)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail="VBPL import is not ready") from error
    except Exception as error:
        logger.exception("VBPL ingest job creation failed")
        raise HTTPException(status_code=500, detail="VBPL ingest job creation failed") from error


@router.post(
    "/ingest-payload",
    response_model=VbplIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def ingest_vbpl_payload(
    request: Request,
    body: VbplIngestPayloadRequest,
    actor: dict[str, Any] = Depends(require_admin_or_sync_token),
) -> VbplIngestAccepted:
    try:
        job = await VbplJobService.create_job_with_payloads(
            [doc.model_dump() for doc in body.documents],
            requested_by=str(actor.get("uid") or "vn-collector"),
            request_id=str(getattr(request.state, "request_id", "") or ""),
            idempotency_key=request.headers.get("Idempotency-Key", ""),
            trigger=body.trigger,
        )
        _schedule_job(str(job["job_id"]))
        return _job_accepted(job)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail="VBPL import is not ready") from error
    except Exception as error:
        logger.exception("VBPL payload ingest job creation failed")
        raise HTTPException(status_code=500, detail="VBPL ingest job creation failed") from error


@router.get(
    "/jobs",
    response_model=list[VbplIngestJob],
    dependencies=[Depends(require_admin)],
)
async def list_vbpl_jobs(limit: int = Query(default=10, ge=1, le=30)) -> list[VbplIngestJob]:
    try:
        jobs = await VbplJobService.list_recent_jobs(limit=limit)
        return [VbplIngestJob(**job) for job in jobs]
    except Exception as error:
        logger.exception("VBPL jobs list failed")
        raise HTTPException(status_code=500, detail="VBPL jobs unavailable") from error


@router.get(
    "/jobs/{job_id}",
    response_model=VbplIngestJob,
    dependencies=[Depends(require_admin_or_sync_token)],
)
async def get_vbpl_job(job_id: str) -> VbplIngestJob:
    try:
        return VbplIngestJob(**(await VbplJobService.get_job(job_id)))
    except KeyError as error:
        raise HTTPException(status_code=404, detail="VBPL ingest job not found") from error
    except Exception as error:
        logger.exception("VBPL job read failed for %s", job_id)
        raise HTTPException(status_code=500, detail="VBPL ingest job unavailable") from error


@router.post(
    "/jobs/{job_id}/items/{doc_id}/retry",
    response_model=VbplIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_vbpl_item(
    job_id: str,
    doc_id: str,
    body: VbplRetryRequest | None = None,
    _admin: dict[str, Any] = Depends(require_admin),
) -> VbplIngestAccepted:
    try:
        job = await VbplJobService.retry_item(job_id, doc_id, body.from_stage if body else None)
        _schedule_job(job_id)
        return _job_accepted(job)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="VBPL ingest item not found") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        logger.exception("VBPL item retry failed for %s/%s", job_id, doc_id)
        raise HTTPException(status_code=500, detail="VBPL retry unavailable") from error


@router.post(
    "/jobs/{job_id}/retry",
    response_model=VbplIngestAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_vbpl_job(
    job_id: str,
    body: VbplRetryRequest | None = None,
    _admin: dict[str, Any] = Depends(require_admin),
) -> VbplIngestAccepted:
    try:
        current = await VbplJobService.get_job(job_id)
        items = [item for item in current.get("items", []) if item.get("status") in {"failed", "partial"}]
        if not items:
            items = current.get("items", [])
        job = current
        for item in items:
            job = await VbplJobService.retry_item(job_id, str(item["doc_id"]), body.from_stage if body else None)
        _schedule_job(job_id)
        return _job_accepted(job)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="VBPL ingest job not found") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        logger.exception("VBPL job retry failed for %s", job_id)
        raise HTTPException(status_code=500, detail="VBPL retry unavailable") from error


@router.post("/refresh-session", dependencies=[Depends(require_admin)])
async def refresh_vbpl_session() -> dict[str, bool]:
    try:
        await VbplSessionManager.refresh_session()
        return {"ok": True}
    except Exception as error:
        logger.exception("VBPL session refresh failed")
        raise HTTPException(status_code=500, detail="VBPL session refresh failed") from error
