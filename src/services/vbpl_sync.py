"""VBPL discovery synchronization, live search, and active-corpus status enrichment."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from src.db.session import session_scope
from src.services.retrieval import normalize_identifier
from src.services.vbpl_cache import VbplCache
from src.services.vbpl_session import VbplSessionManager

HEALTH_TERMS = (
    "bảo hiểm y tế",
    "viện phí",
    "bhyt",
    "khám chữa bệnh",
    "bảo hiểm xã hội",
    "cơ sở khám bệnh",
    "quỹ bảo hiểm",
)
SYNC_LOCK = "vbpl:discovery:sync"


def _now() -> datetime:
    return datetime.now(UTC)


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


def _health_related(item: dict[str, Any]) -> bool:
    value = " ".join(
        str(item.get(key) or "")
        for key in ("title", "summary", "docAbs", "docNum", "agencyName")
    ).casefold()
    return any(term in value for term in HEALTH_TERMS)


def normalize_item(item: dict[str, Any]) -> dict[str, Any]:
    doc_type = item.get("docType") or {}
    status = item.get("effStatus") or {}
    doc_id = str(item.get("id") or item.get("docId") or "").strip()
    return {
        "doc_id": doc_id,
        "title": str(item.get("title") or ""),
        "so_ky_hieu": str(item.get("docNum") or item.get("soKyHieu") or ""),
        "issue_date": str(item.get("issueDate") or ""),
        "issuing_body": str(item.get("agencyName") or ""),
        "doc_type": str(doc_type.get("name") or "") if isinstance(doc_type, dict) else str(doc_type),
        "legal_status": str(status.get("name") or "") if isinstance(status, dict) else str(status),
        "summary": str(item.get("summary") or item.get("docAbs") or ""),
        "is_health_related": _health_related(item),
        "ingestion_status": "not_imported",
    }


async def enrich_ingestion_status(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate discovery rows with real DB presence and latest ingest job status."""
    if not items:
        return []
    doc_ids = [str(item.get("doc_id") or "").strip() for item in items if item.get("doc_id")]
    sigs = [
        normalize_identifier(str(item.get("so_ky_hieu") or ""))
        for item in items
        if str(item.get("so_ky_hieu") or "").strip()
    ]
    existing_ids: set[str] = set()
    existing_sigs: set[str] = set()
    latest_item_status: dict[str, str] = {}

    try:
        async with session_scope() as session:
            dataset_id = await session.scalar(
                text("SELECT active_dataset_id FROM public.dataset_state WHERE singleton = true")
            )
            if dataset_id:
                doc_rows = (
                    await session.execute(
                        text(
                            """
                            SELECT id, COALESCE(signature_normalized, '') AS sig
                            FROM public.documents
                            WHERE dataset_id = :dataset_id
                              AND (id = ANY(:doc_ids) OR (signature_normalized IS NOT NULL AND signature_normalized = ANY(:sigs)))
                            """
                        ),
                        {"dataset_id": str(dataset_id), "doc_ids": doc_ids, "sigs": sigs or ["__none__"]},
                    )
                ).all()
                for doc_id, sig in doc_rows:
                    if doc_id:
                        existing_ids.add(str(doc_id))
                    if sig:
                        existing_sigs.add(normalize_identifier(str(sig)))

            try:
                job_rows = (
                    await session.execute(
                        text(
                            """
                            SELECT DISTINCT ON (doc_id) doc_id, status
                            FROM public.vbpl_ingest_items
                            WHERE doc_id = ANY(:doc_ids)
                            ORDER BY doc_id, updated_at DESC
                            """
                        ),
                        {"doc_ids": doc_ids},
                    )
                ).all()
                for doc_id, status in job_rows:
                    latest_item_status[str(doc_id)] = str(status)
            except Exception:
                # Ignore if migration is not applied yet.
                pass
    except Exception:
        return items

    enriched: list[dict[str, Any]] = []
    for item in items:
        copy = dict(item)
        doc_id = str(copy.get("doc_id") or "")
        sig = normalize_identifier(str(copy.get("so_ky_hieu") or ""))
        if doc_id in existing_ids or (sig and sig in existing_sigs):
            copy["ingestion_status"] = "succeeded"
        elif doc_id in latest_item_status:
            status = latest_item_status[doc_id]
            copy["ingestion_status"] = (
                status
                if status in {"queued", "running", "succeeded", "partial", "failed"}
                else "not_imported"
            )
        else:
            copy["ingestion_status"] = "not_imported"
        enriched.append(copy)
    return enriched


class VbplSyncService:
    @classmethod
    async def sync_latest(cls, refresh_id: str = "") -> dict[str, Any]:
        refresh_id = refresh_id or hashlib.sha256(str(_now()).encode("utf-8")).hexdigest()[:24]
        state: dict[str, Any] = {
            "refresh_id": refresh_id,
            "status": "running",
            "poll_url": refresh_id,
            "error": "",
            "items_count": 0,
        }
        await VbplCache.set_sync(refresh_id, state)
        async with VbplCache.lock(SYNC_LOCK, 300) as acquired:
            if not acquired:
                state.update({"status": "failed", "error": "Another VBPL sync is already running"})
                await VbplCache.set_sync(refresh_id, state)
                return state
            await VbplCache.set_sync(refresh_id, state)
            try:
                raw_items = await VbplSessionManager.fetch_latest_bundle(per_feed=15)
                items = [
                    normalized
                    for raw in raw_items
                    if isinstance(raw, dict) and (normalized := normalize_item(raw))["doc_id"]
                ]
                items = await enrich_ingestion_status(items)
                synced_at = _now().isoformat()
                payload = {
                    "items": items,
                    "last_synced_at": synced_at,
                    "stale": False,
                    "refresh_status": "succeeded",
                }
                await VbplCache.set_discovery(payload)
                state.update(
                    {
                        "status": "succeeded",
                        "items_count": len(items),
                        "last_synced_at": synced_at,
                    }
                )
            except Exception as error:
                cached = await VbplCache.get_discovery()
                cached_items = list(cached.get("items") or []) if isinstance(cached, dict) else []
                if cached_items:
                    enriched = await enrich_ingestion_status(cached_items)
                    synced_at = _now().isoformat()
                    payload = {
                        "items": enriched,
                        "last_synced_at": synced_at,
                        "stale": False,
                        "refresh_status": "succeeded",
                    }
                    await VbplCache.set_discovery(payload)
                    state.update(
                        {
                            "status": "succeeded",
                            "items_count": len(enriched),
                            "last_synced_at": synced_at,
                        }
                    )
                else:
                    state.update({"status": "failed", "error": _safe_error(error)})
        await VbplCache.set_sync(refresh_id, state)
        return state

    @classmethod
    async def cached_discovery(cls) -> dict[str, Any]:
        value = await VbplCache.get_discovery()
        if not isinstance(value, dict):
            return {
                "items": [],
                "last_synced_at": None,
                "stale": True,
                "refresh_status": "idle",
                "query": "",
            }
        items = await enrich_ingestion_status(list(value.get("items") or []))
        return {
            "items": items,
            "last_synced_at": value.get("last_synced_at"),
            "stale": bool(value.get("stale", False)),
            "refresh_status": value.get("refresh_status", "idle"),
            "query": "",
        }

    @classmethod
    async def search_live(cls, keyword: str, *, bhyt_only: bool = False) -> dict[str, Any]:
        cleaned = keyword.strip()
        if not cleaned:
            return await cls.cached_discovery()
        option_doc = "" if cleaned[0].isdigit() else "TITLE"
        try:
            raw_items = await VbplSessionManager.fetch_with_fallback(
                keyword=cleaned,
                option_doc=option_doc,
                is_new=False,
                page_size=20,
            )
            items = [
                normalized
                for raw in raw_items
                if isinstance(raw, dict) and (normalized := normalize_item(raw))["doc_id"]
            ]
        except Exception:
            cached = await VbplCache.get_discovery()
            cached_items = list(cached.get("items") or []) if isinstance(cached, dict) else []
            if not cached_items:
                raise
            needle = cleaned.casefold()
            items = [
                item
                for item in cached_items
                if needle
                in " ".join(
                    str(item.get(key) or "")
                    for key in ("title", "so_ky_hieu", "issuing_body", "summary")
                ).casefold()
            ]
        if bhyt_only:
            items = [item for item in items if item.get("is_health_related")]
        items = await enrich_ingestion_status(items)
        return {
            "items": items,
            "last_synced_at": _now().isoformat(),
            "stale": False,
            "refresh_status": "succeeded",
            "query": cleaned,
        }

    @classmethod
    async def store_pushed_discovery(cls, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Store discovery records pushed by a Vietnam-IP collector into Redis."""
        deduped: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in items[:100]:
            if not isinstance(raw, dict):
                continue
            doc_id = str(raw.get("doc_id") or raw.get("id") or "").strip()
            if not doc_id or doc_id in seen:
                continue
            seen.add(doc_id)
            doc_num = str(raw.get("so_ky_hieu") or raw.get("docNum") or "")
            issuing_body = str(raw.get("issuing_body") or raw.get("agencyName") or "")
            summary = str(raw.get("summary") or raw.get("docAbs") or "")
            title = str(raw.get("title") or "")
            is_health = bool(raw.get("is_health_related")) or _health_related(
                {
                    "title": title,
                    "summary": summary,
                    "docNum": doc_num,
                    "agencyName": issuing_body,
                }
            )
            deduped.append(
                {
                    "doc_id": doc_id,
                    "title": title,
                    "so_ky_hieu": doc_num,
                    "issue_date": str(raw.get("issue_date") or raw.get("issueDate") or ""),
                    "issuing_body": issuing_body,
                    "doc_type": str(raw.get("doc_type") or ""),
                    "legal_status": str(raw.get("legal_status") or ""),
                    "summary": summary,
                    "is_health_related": is_health,
                    "ingestion_status": "not_imported",
                }
            )
        enriched = await enrich_ingestion_status(deduped)
        synced_at = _now().isoformat()
        payload = {
            "items": enriched,
            "last_synced_at": synced_at,
            "stale": False,
            "refresh_status": "succeeded",
        }
        await VbplCache.set_discovery(payload)
        return {
            **payload,
            "query": "",
        }

    @classmethod
    async def get_status(cls, refresh_id: str) -> dict[str, Any] | None:
        value = await VbplCache.get_sync(refresh_id)
        return value if isinstance(value, dict) else None
