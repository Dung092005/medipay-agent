from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChatRequest(ApiModel):
    message: str = Field(
        ...,
        min_length=1,
        max_length=5000,
        description="Câu hỏi của người dùng về BHYT hoặc viện phí.",
        examples=["Quyền lợi BHYT khi khám trái tuyến là gì?"],
    )
    conversation_id: str = Field(default="", max_length=128)
    turn_id: str = Field(default="", max_length=128)

    @field_validator("message")
    @classmethod
    def normalize_message(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("message must not be blank")
        return normalized

class AnalyzeRequest(ApiModel):
    message: str = Field(
        ...,
        min_length=1,
        max_length=5000,
        description="Nội dung cần phân tích.",
        examples=["Hóa đơn có khoản thu nào cần kiểm tra?"],
    )

    @field_validator("message")
    @classmethod
    def normalize_message(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("message must not be blank")
        return normalized


class ChatCitation(ApiModel):
    title: str = Field(default="", description="Tên văn bản nguồn.")
    document_number: str = Field(default="", description="Số hiệu văn bản công khai nếu có.")
    section_title: str = Field(default="", description="Tiêu đề điều/mục nếu có.")
    quote: str = Field(default="", description="Đoạn trích công khai dùng để trả lời.")
    source_url: str = Field(default="", description="URL nguồn chính thức nếu có.")
    source_checked_at: str = Field(default="", description="Thời điểm kiểm tra provenance.")


class ChatResponse(ApiModel):
    response: str = Field(..., description="Câu trả lời grounded từ evidence và graph relations.")
    citations: list[ChatCitation] = Field(
        default_factory=list,
        description="Nguồn evidence đã được kiểm tra provenance.",
    )
    claims: list[AnswerClaim] = Field(
        default_factory=list,
        description="Audit claim → citation mapping; unsupported high-risk claims are downgraded.",
    )


class AnswerClaim(ApiModel):
    claim_id: str
    text: str
    claim_type: Literal[
        "document", "status", "entitlement", "condition", "procedure", "exception", "general"
    ] = "general"
    subject: str = ""
    condition: str = ""
    entitlement: str = ""
    exception: str = ""
    procedure: str = ""
    effective_from: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    source_spans: list[list[int | None]] = Field(default_factory=list)
    source_hashes: list[str] = Field(default_factory=list)
    verification: Literal["entailed", "partial", "unsupported"]
    reason: str = ""


class AnalyzeResponse(ApiModel):
    analysis: str = Field(..., description="Kết quả phân tích input.")


class ConversationSummary(ApiModel):
    conversation_id: str
    title: str = ""
    active_dataset_id: str = ""
    updated_at: datetime


class ConversationTurn(ApiModel):
    turn_id: str
    user_message: str
    assistant_response: str
    dataset_id: str = ""
    citations: list[dict[str, Any]] = Field(default_factory=list)
    claims: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime


class ReviewQueueItem(ApiModel):
    review_id: str
    domain: Literal["legal_document", "hospital_fee_ocr"]
    source_id: str = ""
    title: str = ""
    status: Literal["pending", "accepted", "rejected"]
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    summary: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    submitted_by: str = ""
    assigned_to: str = ""
    decision_note: str = ""
    created_at: datetime
    updated_at: datetime
    decided_at: datetime | None = None
    audit: list[dict[str, Any]] = Field(default_factory=list)


class ReviewDecisionRequest(ApiModel):
    status: Literal["accepted", "rejected"]
    note: str = Field(default="", max_length=2000)


class AgentStatusResponse(ApiModel):
    status: str = Field(..., description="Trạng thái agent.")
    agent: str = Field(..., description="Tên và phiên bản agent.")


class ErrorResponse(ApiModel):
    code: str = Field(..., description="Mã lỗi ổn định cho client.")
    message: str = Field(..., description="Thông báo lỗi an toàn cho người dùng.")
    request_id: str = Field(..., description="ID dùng để tra log server-side.")


class ReadinessResponse(ApiModel):
    status: str
    database: bool
    qdrant: bool
    neo4j: bool
    llm: bool
    embedding: bool
    details: dict[str, Any] = Field(default_factory=dict)


class VbplDiscoveryItem(ApiModel):
    model_config = ConfigDict(extra="allow")

    doc_id: str
    title: str = ""
    so_ky_hieu: str = ""
    issue_date: str = ""
    issuing_body: str = ""
    doc_type: str = ""
    legal_status: str = ""
    summary: str = ""
    is_health_related: bool = False
    ingestion_status: Literal["not_imported", "queued", "running", "succeeded", "partial", "failed"] = "not_imported"


class VbplDiscoveryResponse(ApiModel):
    items: list[VbplDiscoveryItem] = Field(default_factory=list)
    last_synced_at: datetime | None = None
    stale: bool = True
    refresh_status: Literal["idle", "queued", "running", "succeeded", "failed"] = "idle"
    query: str = ""


class VbplRefreshResponse(ApiModel):
    refresh_id: str
    status: Literal["queued", "running", "succeeded", "failed"]
    poll_url: str = ""


class VbplSyncStatus(ApiModel):
    refresh_id: str
    status: Literal["queued", "running", "succeeded", "failed"]
    poll_url: str = ""
    error: str = ""
    items_count: int = 0
    last_synced_at: datetime | None = None


class VbplDocumentDetail(ApiModel):
    doc_id: str
    title: str = ""
    so_ky_hieu: str = ""
    content_html: str = ""
    relationships: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class VbplStage(ApiModel):
    stage: Literal["database", "embedding", "relationships"]
    status: Literal["pending", "running", "succeeded", "failed", "skipped"]
    attempt: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    error_code: str = ""
    error: str = ""
    retryable: bool = False


class VbplIngestItem(ApiModel):
    doc_id: str
    status: Literal["queued", "running", "succeeded", "partial", "failed"]
    current_stage: Literal["database", "embedding", "relationships"] = "database"
    chunks_count: int = 0
    error: str = ""
    stages: list[VbplStage] = Field(default_factory=list)


class VbplIngestJob(ApiModel):
    job_id: str
    dataset_id: str
    status: Literal["queued", "running", "succeeded", "partial", "failed"]
    requested_by: str = ""
    trigger: Literal["manual", "daily", "retry"] = "manual"
    total_items: int = 0
    succeeded_items: int = 0
    failed_items: int = 0
    error: str = ""
    poll_url: str = ""
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    items: list[VbplIngestItem] = Field(default_factory=list)


class VbplIngestRequest(ApiModel):
    doc_ids: list[str] = Field(..., min_length=1, max_length=10)

    @field_validator("doc_ids")
    @classmethod
    def normalize_doc_ids(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            doc_id = str(item).strip()
            if not doc_id or len(doc_id) > 128:
                raise ValueError("Invalid document ID")
            if doc_id not in seen:
                seen.add(doc_id)
                cleaned.append(doc_id)
        if not cleaned:
            raise ValueError("At least one document ID is required")
        return cleaned


class VbplIngestAccepted(ApiModel):
    job_id: str
    dataset_id: str = ""
    status: Literal["queued", "running", "succeeded", "partial", "failed"] = "queued"
    poll_url: str = ""


class VbplRetryRequest(ApiModel):
    from_stage: Literal["database", "embedding", "relationships"] | None = None


class VbplAutoUpdateResponse(ApiModel):
    status: Literal["queued", "up_to_date", "failed"]
    new_docs_count: int = 0
    doc_ids: list[str] = Field(default_factory=list)
    job_id: str = ""
    poll_url: str = ""
    message: str = ""


class VbplDiscoveryPushRequest(ApiModel):
    items: list[VbplDiscoveryItem] = Field(..., max_length=100)


class VbplIngestPayloadItem(ApiModel):
    doc_id: str = Field(..., min_length=1, max_length=128)
    title: str = ""
    doc_num: str = ""
    doc_type: str = ""
    doc_type_code: str = ""
    issue_date: str = ""
    effective_from: str = ""
    effective_to: str | None = None
    public_date: str = ""
    legal_status: str = ""
    legal_status_code: str = ""
    issuing_body: str = ""
    content_html: str = Field(default="", max_length=5_000_000)
    references: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("doc_id")
    @classmethod
    def normalize_doc_id(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("doc_id must not be blank")
        return cleaned


class VbplIngestPayloadRequest(ApiModel):
    documents: list[VbplIngestPayloadItem] = Field(..., min_length=1, max_length=10)
    trigger: Literal["manual", "daily", "retry"] = "daily"


class VbplDetailStageRequest(ApiModel):
    documents: list[VbplIngestPayloadItem] = Field(..., min_length=1, max_length=30)


class VbplDetailStageResponse(ApiModel):
    staged: int = 0
    doc_ids: list[str] = Field(default_factory=list)


class GraphRelationCount(ApiModel):
    label: str
    count: int = 0


class GraphNode(ApiModel):
    doc_id: str
    title: str = ""
    so_ky_hieu: str = ""
    doc_type: str = ""
    issuing_body: str = ""
    pham_vi: str = ""
    province: str = ""
    issue_date: str = ""
    effective_from: str = ""
    legal_status: str = ""
    source_url: str = ""
    tier: Literal["law", "decree", "circular", "decision", "local"] = "decision"
    chunks_count: int = 0
    degree: int = 0
    in_degree: int = 0
    out_degree: int = 0


class GraphEdge(ApiModel):
    id: str
    source: str
    target: str
    rel_code: str = ""
    label: str = ""
    adverse: bool = False


class GraphStats(ApiModel):
    total_documents: int = 0
    total_chunks: int = 0
    total_nodes: int = 0
    total_edges: int = 0
    connected_nodes: int = 0
    displayed_nodes: int = 0
    displayed_edges: int = 0
    relation_types: list[GraphRelationCount] = Field(default_factory=list)


class GraphOverviewResponse(ApiModel):
    dataset_id: str = ""
    focus_id: str = ""
    hops: int = 1
    stats: GraphStats = Field(default_factory=GraphStats)
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class CorpusDocumentItem(ApiModel):
    doc_id: str
    title: str = ""
    so_ky_hieu: str = ""
    doc_type: str = ""
    issuing_body: str = ""
    pham_vi: str = ""
    province: str = ""
    issue_date: str = ""
    effective_from: str = ""
    legal_status: str = ""
    source_url: str = ""
    tier: Literal["law", "decree", "circular", "decision", "local"] = "decision"
    chunks_count: int = 0
    degree: int = 0
    snippet: str = ""


class CorpusDocumentSearchResponse(ApiModel):
    dataset_id: str = ""
    query: str = ""
    total: int = 0
    items: list[CorpusDocumentItem] = Field(default_factory=list)


class CorpusDocumentChunk(ApiModel):
    chunk_id: str
    chunk_order: int = 0
    section_title: str = ""
    text: str = ""


class CorpusDocumentNeighbor(ApiModel):
    doc_id: str
    so_ky_hieu: str = ""
    title: str = ""
    tier: Literal["law", "decree", "circular", "decision", "local"] = "decision"
    pham_vi: str = ""
    direction: Literal["inbound", "outbound"] = "outbound"
    label: str = ""
    adverse: bool = False


class CorpusDocumentDetailResponse(ApiModel):
    dataset_id: str = ""
    doc_id: str
    title: str = ""
    so_ky_hieu: str = ""
    doc_type: str = ""
    issuing_body: str = ""
    pham_vi: str = ""
    province: str = ""
    issue_date: str = ""
    effective_from: str = ""
    legal_status: str = ""
    source_url: str = ""
    tier: Literal["law", "decree", "circular", "decision", "local"] = "decision"
    content_text: str = ""
    content_length: int = 0
    chunks_count: int = 0
    degree: int = 0
    neighbors: list[CorpusDocumentNeighbor] = Field(default_factory=list)
    chunks: list[CorpusDocumentChunk] = Field(default_factory=list)


TimelineState = Literal["effective", "not_yet_effective", "expired", "unknown"]
TimelineRelationCategory = Literal["repeal", "amend", "guide", "reference"]


class TimelineSuggestItem(ApiModel):
    doc_id: str
    so_ky_hieu: str = ""
    title: str = ""
    doc_type: str = ""
    issuing_body: str = ""
    pham_vi: str = ""
    province: str = ""
    issue_date: str = ""
    effective_from: str = ""
    effective_to: str = ""
    legal_status: str = ""
    source_url: str = ""
    tier: Literal["law", "decree", "circular", "decision", "local"] = "decision"
    degree: int = 0


class TimelineSuggestResponse(ApiModel):
    dataset_id: str = ""
    query: str = ""
    total: int = 0
    items: list[TimelineSuggestItem] = Field(default_factory=list)


class TimelineChunkSnippet(ApiModel):
    chunk_id: str
    chunk_order: int = 0
    section_title: str = ""
    text: str = ""


class TimelineDocumentItem(ApiModel):
    doc_id: str
    so_ky_hieu: str = ""
    title: str = ""
    doc_type: str = ""
    issuing_body: str = ""
    pham_vi: str = ""
    province: str = ""
    issue_date: str = ""
    effective_from: str = ""
    effective_to: str = ""
    legal_status: str = ""
    source_url: str = ""
    tier: Literal["law", "decree", "circular", "decision", "local"] = "decision"
    chunks_count: int = 0
    degree: int = 0
    state_at_date: TimelineState = "unknown"
    is_query: bool = False
    relation_to_query: str = ""
    relation_category: TimelineRelationCategory | Literal["self"] = "reference"
    adverse: bool = False


class TimelineEventItem(ApiModel):
    id: str
    source_doc_id: str
    source_number: str = ""
    source_title: str = ""
    source_effective_from: str = ""
    target_doc_id: str
    target_number: str = ""
    target_title: str = ""
    relation: str
    category: TimelineRelationCategory = "reference"
    adverse: bool = False


class TimelineAlertItem(ApiModel):
    actor_doc_id: str
    actor_number: str = ""
    actor_title: str = ""
    relation: str
    category: Literal["repeal", "amend"] = "amend"
    effective_from: str = ""
    state_at_date: TimelineState = "unknown"


class TimelineStats(ApiModel):
    total_documents: int = 0
    total_events: int = 0
    amend_count: int = 0
    repeal_count: int = 0
    guide_count: int = 0
    reference_count: int = 0


class LegalTimelineResponse(ApiModel):
    dataset_id: str = ""
    as_of: str
    degraded: bool = False
    query_document: TimelineDocumentItem
    alerts: list[TimelineAlertItem] = Field(default_factory=list)
    documents: list[TimelineDocumentItem] = Field(default_factory=list)
    events: list[TimelineEventItem] = Field(default_factory=list)
    stats: TimelineStats = Field(default_factory=TimelineStats)


class TimelineDocumentPreviewResponse(ApiModel):
    dataset_id: str = ""
    doc_id: str
    so_ky_hieu: str = ""
    title: str = ""
    doc_type: str = ""
    issuing_body: str = ""
    pham_vi: str = ""
    province: str = ""
    issue_date: str = ""
    effective_from: str = ""
    effective_to: str = ""
    legal_status: str = ""
    source_url: str = ""
    tier: Literal["law", "decree", "circular", "decision", "local"] = "decision"
    chunks_count: int = 0
    chunks: list[TimelineChunkSnippet] = Field(default_factory=list)
