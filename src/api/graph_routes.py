"""Admin-only endpoints for the interactive Neo4j knowledge graph and document explorer."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api.auth import require_admin
from src.models.schemas import (
    CorpusDocumentDetailResponse,
    CorpusDocumentSearchResponse,
    GraphOverviewResponse,
)
from src.services.knowledge_graph import KnowledgeGraphService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth/admin/graph", tags=["Admin Knowledge Graph"])


@router.get(
    "/overview",
    response_model=GraphOverviewResponse,
    dependencies=[Depends(require_admin)],
)
async def graph_overview(
    focus_id: str = Query(default="", max_length=160),
    hops: int = Query(default=1, ge=1, le=2),
    scope: str = Query(default="all", pattern="^(all|central|hanoi|local)$"),
    relation: str = Query(default="all", max_length=120),
    limit_nodes: int = Query(default=120, ge=10, le=220),
) -> GraphOverviewResponse:
    try:
        payload = await KnowledgeGraphService.get_graph_overview(
            focus_id=focus_id,
            hops=hops,
            scope=scope,
            relation=relation,
            limit_nodes=limit_nodes,
        )
        return GraphOverviewResponse(**payload)
    except Exception as error:
        logger.exception("Knowledge graph overview failed")
        raise HTTPException(status_code=500, detail="Không thể tải đồ thị tri thức") from error


@router.get(
    "/documents",
    response_model=CorpusDocumentSearchResponse,
    dependencies=[Depends(require_admin)],
)
async def search_corpus_documents(
    q: str = Query(default="", max_length=200),
    scope: str = Query(default="all", pattern="^(all|central|hanoi|local)$"),
    connected_only: bool = Query(default=False),
    limit: int = Query(default=80, ge=1, le=200),
) -> CorpusDocumentSearchResponse:
    try:
        payload = await KnowledgeGraphService.search_documents(
            q=q,
            scope=scope,
            connected_only=connected_only,
            limit=limit,
        )
        return CorpusDocumentSearchResponse(**payload)
    except Exception as error:
        logger.exception("Corpus document search failed")
        raise HTTPException(status_code=500, detail="Không thể tra cứu văn bản") from error


@router.get(
    "/documents/{doc_id}",
    response_model=CorpusDocumentDetailResponse,
    dependencies=[Depends(require_admin)],
)
async def get_corpus_document(doc_id: str) -> CorpusDocumentDetailResponse:
    try:
        payload = await KnowledgeGraphService.get_document_detail(doc_id)
        return CorpusDocumentDetailResponse(**payload)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Không tìm thấy văn bản") from error
    except Exception as error:
        logger.exception("Corpus document detail failed for %s", doc_id)
        raise HTTPException(status_code=500, detail="Không thể đọc chi tiết văn bản") from error
