"""Public read-only endpoints for the Legal Timeline explorer (/timeline)."""
from __future__ import annotations

import logging
from datetime import date, datetime

from fastapi import APIRouter, HTTPException, Query

from src.models.schemas import (
    LegalTimelineResponse,
    TimelineDocumentPreviewResponse,
    TimelineSuggestResponse,
)
from src.services.legal_timeline import LegalTimelineService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/timeline", tags=["Legal Timeline"])


def _parse_as_of(raw: str) -> date:
    cleaned = (raw or "").strip()
    if not cleaned:
        return date.today()
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail="Ngày đối chiếu phải theo định dạng YYYY-MM-DD",
        ) from error


@router.get("/suggest", response_model=TimelineSuggestResponse)
async def suggest_timeline_documents(
    q: str = Query(default="", max_length=160),
    limit: int = Query(default=12, ge=1, le=30),
) -> TimelineSuggestResponse:
    try:
        payload = await LegalTimelineService.suggest_documents(q=q, limit=limit)
        return TimelineSuggestResponse(**payload)
    except Exception as error:
        logger.exception("Timeline suggest failed")
        raise HTTPException(status_code=500, detail="Không thể gợi ý văn bản pháp lý") from error


@router.get("", response_model=LegalTimelineResponse)
async def get_legal_timeline(
    doc: str = Query(..., min_length=1, max_length=160),
    as_of: str = Query(default="", max_length=20),
    hops: int = Query(default=1, ge=1, le=2),
) -> LegalTimelineResponse:
    target_date = _parse_as_of(as_of)
    try:
        payload = await LegalTimelineService.get_timeline(
            doc_query=doc,
            as_of=target_date,
            hops=hops,
        )
        return LegalTimelineResponse(**payload)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Không tìm thấy văn bản phù hợp trong kho dữ liệu") from error
    except Exception as error:
        logger.exception("Legal timeline lookup failed for %s", doc)
        raise HTTPException(status_code=500, detail="Không thể dựng dòng thời gian pháp lý") from error


@router.get("/document/{doc_id}", response_model=TimelineDocumentPreviewResponse)
async def get_timeline_document_preview(doc_id: str) -> TimelineDocumentPreviewResponse:
    try:
        payload = await LegalTimelineService.get_document_preview(doc_id)
        return TimelineDocumentPreviewResponse(**payload)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Không tìm thấy văn bản") from error
    except Exception as error:
        logger.exception("Timeline document preview failed for %s", doc_id)
        raise HTTPException(status_code=500, detail="Không thể đọc trích đoạn văn bản") from error
