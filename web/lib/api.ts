const DEFAULT_PROD_API = "https://api.medipay.tech";

export function getApiUrl(): string {
  if (typeof window !== "undefined" && window.location.hostname !== "localhost" && window.location.hostname !== "127.0.0.1") {
    const envUrl = process.env.NEXT_PUBLIC_API_URL;
    if (envUrl && !envUrl.includes("localhost") && !envUrl.includes("127.0.0.1")) {
      return envUrl;
    }
    return DEFAULT_PROD_API;
  }
  return process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
}

const apiUrl = getApiUrl();
const AUTH_STORAGE_KEY = "bhyt_auth_user";
const AUTH_EXPIRED_EVENT = "medipay:auth-expired";
const DEV_PERSONA_STORAGE_KEY = "medipay_dev_persona";

function readDevPersona(): string {
  if (typeof window === "undefined") return "user-a";
  try {
    const val = window.localStorage.getItem(DEV_PERSONA_STORAGE_KEY) || "user-a";
    return val === "user-b" || val === "admin" ? val : "user-a";
  } catch {
    return "user-a";
  }
}

function notifyAuthExpired(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(AUTH_STORAGE_KEY);
  } catch {
    // ignore storage errors
  }
  window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT));
}

function readStoredIdToken(): string {
  if (typeof window === "undefined") return "";
  try {
    const raw = window.localStorage.getItem(AUTH_STORAGE_KEY);
    if (!raw) return "";
    const parsed = JSON.parse(raw) as { idToken?: unknown };
    return typeof parsed?.idToken === "string" ? parsed.idToken : "";
  } catch {
    return "";
  }
}

async function authorizationHeaders(forceRefresh = false): Promise<Record<string, string>> {
  if (typeof window === "undefined") return {};
  try {
    const { auth } = await import("./firebase");
    const fbToken = await auth?.currentUser?.getIdToken(forceRefresh);
    if (fbToken) {
      return { Authorization: `Bearer ${fbToken}` };
    }
  } catch {
    // Fall back to direct Google OAuth session token stored in localStorage.
  }
  const storedToken = readStoredIdToken();
  if (storedToken) {
    return { Authorization: `Bearer ${storedToken}` };
  }
  try {
    const { authBypassEnabled } = await import("./firebase");
    if (authBypassEnabled) {
      return { "X-Dev-Persona": readDevPersona() };
    }
  } catch {
    // ignore
  }
  return {};
}

export type ChatCitation = {
  title: string;
  document_number: string;
  section_title: string;
  quote: string;
  source_url: string;
  source_checked_at: string;
};

export type AnswerClaim = {
  claim_id: string;
  text: string;
  claim_type: "document" | "status" | "entitlement" | "condition" | "procedure" | "exception" | "general";
  subject: string;
  condition: string;
  entitlement: string;
  exception: string;
  procedure: string;
  effective_from: string;
  evidence_ids: string[];
  source_spans: Array<Array<number | null>>;
  source_hashes: string[];
  verification: "entailed" | "partial" | "unsupported";
  reason: string;
};

export type ChatResponse = {
  response: string;
  citations: ChatCitation[];
  claims?: AnswerClaim[];
};

export type ReviewQueueItem = {
  review_id: string;
  domain: "legal_document" | "hospital_fee_ocr";
  source_id: string;
  title: string;
  status: "pending" | "accepted" | "rejected";
  confidence: number;
  summary: string;
  payload: Record<string, unknown>;
  submitted_by: string;
  assigned_to: string;
  decision_note: string;
  created_at: string;
  updated_at: string;
  decided_at: string | null;
  audit: Array<Record<string, unknown>>;
};

export type ChatStreamEvent =
  | { type: "status"; stage: string }
  | { type: "final"; response: string; citations: ChatCitation[]; claims?: AnswerClaim[] }
  | { type: "done"; ok: boolean }
  | { type: "error"; code: string; message: string };

export type ChatTurnContext = {
  conversationId?: string;
  turnId?: string;
};

export type ConversationSummary = {
  conversation_id: string;
  title: string;
  active_dataset_id: string;
  updated_at: string;
};

export type ConversationTurn = {
  turn_id: string;
  user_message: string;
  assistant_response: string;
  dataset_id: string;
  citations: ChatCitation[];
  claims?: AnswerClaim[];
  created_at: string;
};

type ApiError = {
  code?: string;
  message?: string;
  detail?: string;
};

export class ApiHttpError extends Error {
  status: number;
  code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiHttpError";
    this.status = status;
    this.code = code;
  }
}

async function readApiHttpError(response: Response, fallback: string): Promise<ApiHttpError> {
  const error = (await response.json().catch(() => null)) as ApiError | null;
  const message = error?.message || error?.detail || fallback;
  return new ApiHttpError(message, response.status, error?.code);
}

async function authenticatedRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const authHeaders = await authorizationHeaders();
  const isFormData = typeof FormData !== "undefined" && init.body instanceof FormData;
  const baseHeaders: Record<string, string> = init.body && !isFormData ? { "Content-Type": "application/json" } : {};
  let response = await fetch(`${apiUrl}${path}`, {
    ...init,
    headers: { ...baseHeaders, ...authHeaders, ...(init.headers ?? {}) },
  });
  if (response.status === 401) {
    const refreshedHeaders = await authorizationHeaders(true);
    response = await fetch(`${apiUrl}${path}`, {
      ...init,
      headers: { ...baseHeaders, ...refreshedHeaders, ...(init.headers ?? {}) },
    });
    if (response.status === 401) {
      notifyAuthExpired();
    }
  }
  return response;
}

export async function fetchConversations(limit = 50, signal?: AbortSignal): Promise<ConversationSummary[]> {
  const boundedLimit = Math.max(1, Math.min(50, Math.floor(limit)));
  const response = await authenticatedRequest(`/api/v1/auth/conversations?limit=${boundedLimit}`, {
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể tải lịch sử trò chuyện");
  }
  const payload: unknown = await response.json();
  return Array.isArray(payload) ? (payload as ConversationSummary[]) : [];
}

export async function fetchConversationTurns(
  conversationId: string,
  limit = 100,
  signal?: AbortSignal,
): Promise<ConversationTurn[]> {
  const boundedLimit = Math.max(1, Math.min(100, Math.floor(limit)));
  const response = await authenticatedRequest(
    `/api/v1/auth/conversations/${encodeURIComponent(conversationId)}/turns?limit=${boundedLimit}`,
    {
      cache: "no-store",
      signal,
    },
  );
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể tải nội dung cuộc trò chuyện");
  }
  const payload: unknown = await response.json();
  return Array.isArray(payload) ? (payload as ConversationTurn[]) : [];
}

export async function deleteConversation(conversationId: string): Promise<void> {
  const response = await authenticatedRequest(
    `/api/v1/auth/conversations/${encodeURIComponent(conversationId)}`,
    { method: "DELETE" },
  );
  if (!response.ok && response.status !== 204) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể xóa đoạn chat");
  }
}

async function adminRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const isFormData = typeof FormData !== "undefined" && init.body instanceof FormData;
  return authenticatedRequest(path, {
    ...init,
    headers: {
      ...(init.body && !isFormData ? { "Content-Type": "application/json" } : {}),
      ...(init.headers ?? {}),
    },
  });
}

export async function fetchAdminReviews(status = "pending", domain = "all"): Promise<ReviewQueueItem[]> {
  const response = await adminRequest(`/api/v1/auth/admin/reviews?status=${encodeURIComponent(status)}&domain=${encodeURIComponent(domain)}`);
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể tải hàng đợi kiểm duyệt");
  }
  return (await response.json()) as ReviewQueueItem[];
}

export async function decideAdminReview(reviewId: string, status: "accepted" | "rejected", note = ""): Promise<ReviewQueueItem> {
  const response = await adminRequest(`/api/v1/auth/admin/reviews/${encodeURIComponent(reviewId)}`, {
    method: "PATCH",
    body: JSON.stringify({ status, note }),
  });
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể cập nhật bản kiểm duyệt");
  }
  return (await response.json()) as ReviewQueueItem;
}

export type VbplRefreshStatus = "idle" | "queued" | "running" | "succeeded" | "failed";
export type VbplIngestionStatus = "not_imported" | "queued" | "running" | "succeeded" | "partial" | "failed";
export type VbplStageName = "database" | "embedding" | "relationships";
export type VbplStageStatus = "pending" | "running" | "succeeded" | "failed" | "skipped";

export type VbplDiscoveryItem = {
  doc_id: string;
  title: string;
  so_ky_hieu: string;
  issue_date: string;
  issuing_body: string;
  doc_type: string;
  legal_status: string;
  summary: string;
  is_health_related: boolean;
  ingestion_status: VbplIngestionStatus;
};

export type VbplDiscoveryEnvelope = {
  items: VbplDiscoveryItem[];
  last_synced_at: string | null;
  stale: boolean;
  refresh_status: VbplRefreshStatus;
  query?: string;
};

export type VbplRefreshResponse = {
  refresh_id: string;
  status: Exclude<VbplRefreshStatus, "idle">;
  poll_url: string;
};

export type VbplSyncStatus = {
  refresh_id: string;
  status: Exclude<VbplRefreshStatus, "idle">;
  poll_url: string;
  error: string;
  items_count: number;
  last_synced_at: string | null;
};

export type VbplStage = {
  stage: VbplStageName;
  status: VbplStageStatus;
  attempt: number;
  started_at?: string | null;
  finished_at?: string | null;
  metrics: Record<string, unknown>;
  error_code?: string;
  error: string;
  retryable: boolean;
};

export type VbplIngestItem = {
  doc_id: string;
  status: Exclude<VbplIngestionStatus, "not_imported">;
  current_stage: VbplStageName;
  chunks_count: number;
  error: string;
  stages: VbplStage[];
};

export type VbplIngestJob = {
  job_id: string;
  dataset_id: string;
  status: Exclude<VbplIngestionStatus, "not_imported">;
  requested_by: string;
  trigger: "manual" | "daily" | "retry";
  total_items: number;
  succeeded_items: number;
  failed_items: number;
  error: string;
  poll_url: string;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  items: VbplIngestItem[];
};

export type VbplIngestAccepted = {
  job_id: string;
  dataset_id: string;
  status: Exclude<VbplIngestionStatus, "not_imported">;
  poll_url: string;
};

export type VbplAutoUpdateResponse = {
  status: "queued" | "up_to_date" | "failed";
  new_docs_count: number;
  doc_ids: string[];
  job_id: string;
  poll_url: string;
  message: string;
};

function resolveVbplPath(value: string, fallback: (id: string) => string): string {
  const trimmed = value.trim();
  if (trimmed.startsWith("/api/")) return trimmed;
  return fallback(trimmed);
}

async function adminJson<T>(path: string, init: RequestInit, fallbackError: string): Promise<T> {
  const response = await adminRequest(path, init);
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? fallbackError);
  }
  return (await response.json()) as T;
}

export async function fetchVbplDiscover(query = "", bhytOnly = false): Promise<VbplDiscoveryEnvelope> {
  const params = new URLSearchParams();
  if (query.trim()) params.set("q", query.trim());
  if (bhytOnly) params.set("bhyt_only", "true");
  const suffix = params.toString() ? `?${params.toString()}` : "";
  return adminJson<VbplDiscoveryEnvelope>(
    `/api/v1/auth/admin/vbpl/discover${suffix}`,
    { cache: "no-store" },
    "Không thể tải danh sách văn bản VBPL",
  );
}

export async function startVbplSync(): Promise<VbplRefreshResponse> {
  return adminJson<VbplRefreshResponse>(
    "/api/v1/auth/admin/vbpl/sync",
    { method: "POST" },
    "Không thể bắt đầu đồng bộ VBPL",
  );
}

export async function fetchVbplSyncStatus(refreshIdOrUrl: string): Promise<VbplSyncStatus> {
  return adminJson<VbplSyncStatus>(
    resolveVbplPath(refreshIdOrUrl, (id) => `/api/v1/auth/admin/vbpl/sync/${encodeURIComponent(id)}`),
    { cache: "no-store" },
    "Không thể kiểm tra tiến trình đồng bộ VBPL",
  );
}

export async function triggerVbplAutoUpdate(): Promise<VbplAutoUpdateResponse> {
  return adminJson<VbplAutoUpdateResponse>(
    "/api/v1/auth/admin/vbpl/auto-update",
    { method: "POST" },
    "Không thể chạy tự động cập nhật BHYT",
  );
}

export async function ingestVbplDocuments(docIds: string[]): Promise<VbplIngestAccepted> {
  return adminJson<VbplIngestAccepted>(
    "/api/v1/auth/admin/vbpl/ingest",
    {
      method: "POST",
      headers: { "Idempotency-Key": `ui-${crypto.randomUUID()}` },
      body: JSON.stringify({ doc_ids: docIds }),
    },
    "Không thể bắt đầu nạp văn bản",
  );
}

export async function fetchVbplJobs(limit = 10): Promise<VbplIngestJob[]> {
  return adminJson<VbplIngestJob[]>(
    `/api/v1/auth/admin/vbpl/jobs?limit=${Math.max(1, Math.min(30, Math.floor(limit)))}`,
    { cache: "no-store" },
    "Không thể tải lịch sử cập nhật VBPL",
  );
}

export async function fetchVbplJob(jobIdOrUrl: string): Promise<VbplIngestJob> {
  return adminJson<VbplIngestJob>(
    resolveVbplPath(jobIdOrUrl, (id) => `/api/v1/auth/admin/vbpl/jobs/${encodeURIComponent(id)}`),
    { cache: "no-store" },
    "Không thể kiểm tra tiến trình nạp dữ liệu",
  );
}

export async function retryVbplJob(jobId: string, fromStage?: VbplStageName, docId?: string): Promise<VbplIngestAccepted> {
  const path = docId
    ? `/api/v1/auth/admin/vbpl/jobs/${encodeURIComponent(jobId)}/items/${encodeURIComponent(docId)}/retry`
    : `/api/v1/auth/admin/vbpl/jobs/${encodeURIComponent(jobId)}/retry`;
  return adminJson<VbplIngestAccepted>(
    path,
    { method: "POST", body: JSON.stringify(fromStage ? { from_stage: fromStage } : {}) },
    "Không thể thử lại giai đoạn nạp dữ liệu",
  );
}

export async function sendChatMessage(
  message: string,
  context: ChatTurnContext = {},
  signal?: AbortSignal,
): Promise<ChatResponse> {
  const authHeaders = await authorizationHeaders();
  let response = await fetch(`${apiUrl}/api/v1/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders },
    body: JSON.stringify({ message, conversation_id: context.conversationId ?? "", turn_id: context.turnId ?? "" }),
    signal,
  });
  if (response.status === 401) {
    const refreshedHeaders = await authorizationHeaders(true);
    response = await fetch(`${apiUrl}/api/v1/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...refreshedHeaders },
      body: JSON.stringify({ message, conversation_id: context.conversationId ?? "", turn_id: context.turnId ?? "" }),
      signal,
    });
    if (response.status === 401) {
      notifyAuthExpired();
      throw new Error("Phiên đăng nhập Google đã hết hạn. Vui lòng đăng xuất và đăng nhập lại bằng Google.");
    }
  }

  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể kết nối MediPay Agent");
  }

  const payload: unknown = await response.json();
  if (!isChatResponse(payload)) {
    throw new Error("API trả dữ liệu chat không đúng định dạng");
  }
  return payload;
}

/** Consume the safe SSE envelope; raw provider tokens are never exposed. */
export async function sendChatMessageStream(
  message: string,
  onEvent: (event: ChatStreamEvent) => void,
  context: ChatTurnContext = {},
  signal?: AbortSignal,
): Promise<ChatResponse> {
  const authHeaders = await authorizationHeaders();
  let response = await fetch(`${apiUrl}/api/v1/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream", ...authHeaders },
    body: JSON.stringify({ message, conversation_id: context.conversationId ?? "", turn_id: context.turnId ?? "" }),
    signal,
  });
  if (response.status === 401) {
    const refreshedHeaders = await authorizationHeaders(true);
    response = await fetch(`${apiUrl}/api/v1/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream", ...refreshedHeaders },
      body: JSON.stringify({ message, conversation_id: context.conversationId ?? "", turn_id: context.turnId ?? "" }),
      signal,
    });
    if (response.status === 401) {
      notifyAuthExpired();
      throw new Error("Phiên đăng nhập Google đã hết hạn. Vui lòng đăng xuất và đăng nhập lại bằng Google.");
    }
  }
  if (!response.ok || !response.body) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể kết nối MediPay Agent");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let final: ChatResponse | null = null;
  while (true) {
    const chunk = await reader.read();
    buffer += decoder.decode(chunk.value ?? new Uint8Array(), { stream: !chunk.done });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";
    for (const frame of frames) {
      if (!frame.trim()) continue;
      const lines = frame.split("\n");
      const eventLine = lines.find((line) => line.startsWith("event:") || line.startsWith("event: "));
      const eventType = eventLine ? eventLine.replace(/^event:\s*/, "").trim() : undefined;
      const dataLine = lines.find((line) => line.startsWith("data:") || line.startsWith("data: "));
      if (!dataLine) continue;
      try {
        const jsonStr = dataLine.replace(/^data:\s*/, "").trim();
        const data = JSON.parse(jsonStr) as Record<string, unknown>;
        const payload = { ...data, type: eventType ?? data.type } as ChatStreamEvent;
        onEvent(payload);
        if (payload.type === "final") {
          final = {
            response: payload.response,
            citations: payload.citations ?? [],
            claims: payload.claims,
          };
        }
        if (payload.type === "error") throw new Error(payload.message || "Lỗi máy chủ khi xử lý stream");
      } catch (err) {
        if (err instanceof Error && (err.message.includes("stream") || err.message.includes("Lỗi") || err.message.includes("unavailable"))) {
          throw err;
        }
      }
    }
    if (chunk.done) break;
  }
  if (!final || !isChatResponse(final)) throw new Error("API trả dữ liệu stream không đúng định dạng");
  return final;
}

function isChatResponse(payload: unknown): payload is ChatResponse {
  if (!payload || typeof payload !== "object") return false;
  const candidate = payload as Record<string, unknown>;
  return (
    typeof candidate.response === "string" &&
    candidate.response.trim().length > 0 &&
    Array.isArray(candidate.citations)
  );
}

export type LegalTier = "law" | "decree" | "circular" | "decision" | "local";

export type GraphRelationCount = {
  label: string;
  count: number;
};

export type GraphNode = {
  doc_id: string;
  title: string;
  so_ky_hieu: string;
  doc_type: string;
  issuing_body: string;
  pham_vi: string;
  province: string;
  issue_date: string;
  effective_from: string;
  legal_status: string;
  source_url: string;
  tier: LegalTier;
  chunks_count: number;
  degree: number;
  in_degree: number;
  out_degree: number;
};

export type GraphEdge = {
  id: string;
  source: string;
  target: string;
  rel_code: string;
  label: string;
  adverse: boolean;
};

export type GraphStats = {
  total_documents: number;
  total_chunks: number;
  total_nodes: number;
  total_edges: number;
  connected_nodes: number;
  displayed_nodes: number;
  displayed_edges: number;
  relation_types: GraphRelationCount[];
};

export type GraphOverviewResponse = {
  dataset_id: string;
  focus_id: string;
  hops: number;
  stats: GraphStats;
  nodes: GraphNode[];
  edges: GraphEdge[];
};

export type CorpusDocumentItem = {
  doc_id: string;
  title: string;
  so_ky_hieu: string;
  doc_type: string;
  issuing_body: string;
  pham_vi: string;
  province: string;
  issue_date: string;
  effective_from: string;
  legal_status: string;
  source_url: string;
  tier: LegalTier;
  chunks_count: number;
  degree: number;
  snippet: string;
};

export type CorpusDocumentSearchResponse = {
  dataset_id: string;
  query: string;
  total: number;
  items: CorpusDocumentItem[];
};

export type CorpusDocumentChunk = {
  chunk_id: string;
  chunk_order: number;
  section_title: string;
  text: string;
};

export type CorpusDocumentNeighbor = {
  doc_id: string;
  so_ky_hieu: string;
  title: string;
  tier: LegalTier;
  pham_vi: string;
  direction: "inbound" | "outbound";
  label: string;
  adverse: boolean;
};

export type CorpusDocumentDetailResponse = {
  dataset_id: string;
  doc_id: string;
  title: string;
  so_ky_hieu: string;
  doc_type: string;
  issuing_body: string;
  pham_vi: string;
  province: string;
  issue_date: string;
  effective_from: string;
  legal_status: string;
  source_url: string;
  tier: LegalTier;
  content_text: string;
  content_length: number;
  chunks_count: number;
  degree: number;
  neighbors: CorpusDocumentNeighbor[];
  chunks: CorpusDocumentChunk[];
};

export async function fetchAdminGraphOverview(params: {
  focusId?: string;
  hops?: number;
  scope?: "all" | "central" | "hanoi" | "local";
  relation?: string;
  limitNodes?: number;
} = {}): Promise<GraphOverviewResponse> {
  const qs = new URLSearchParams();
  if (params.focusId) qs.set("focus_id", params.focusId);
  if (params.hops) qs.set("hops", String(params.hops));
  if (params.scope) qs.set("scope", params.scope);
  if (params.relation) qs.set("relation", params.relation);
  if (params.limitNodes) qs.set("limit_nodes", String(params.limitNodes));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return adminJson<GraphOverviewResponse>(
    `/api/v1/auth/admin/graph/overview${suffix}`,
    { method: "GET", cache: "no-store" },
    "Không thể tải đồ thị tri thức Neo4j",
  );
}

export async function searchAdminDocuments(params: {
  q?: string;
  scope?: "all" | "central" | "hanoi" | "local";
  connectedOnly?: boolean;
  limit?: number;
} = {}): Promise<CorpusDocumentSearchResponse> {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.scope) qs.set("scope", params.scope);
  if (params.connectedOnly) qs.set("connected_only", "true");
  if (params.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return adminJson<CorpusDocumentSearchResponse>(
    `/api/v1/auth/admin/graph/documents${suffix}`,
    { method: "GET", cache: "no-store" },
    "Không thể tra cứu văn bản trong kho tri thức",
  );
}

export async function fetchAdminDocumentDetail(docId: string): Promise<CorpusDocumentDetailResponse> {
  return adminJson<CorpusDocumentDetailResponse>(
    `/api/v1/auth/admin/graph/documents/${encodeURIComponent(docId)}`,
    { method: "GET", cache: "no-store" },
    "Không thể đọc nội dung văn bản",
  );
}

/* ── Public Legal Timeline (/timeline) ───────────────────────────────── */

export type TimelineState = "effective" | "not_yet_effective" | "expired" | "unknown";
export type TimelineRelationCategory = "repeal" | "amend" | "guide" | "reference";

export type TimelineSuggestItem = {
  doc_id: string;
  so_ky_hieu: string;
  title: string;
  doc_type: string;
  issuing_body: string;
  pham_vi: string;
  province: string;
  issue_date: string;
  effective_from: string;
  effective_to: string;
  legal_status: string;
  source_url: string;
  tier: LegalTier;
  degree: number;
};

export type TimelineSuggestResponse = {
  dataset_id: string;
  query: string;
  total: number;
  items: TimelineSuggestItem[];
};

export type TimelineChunkSnippet = {
  chunk_id: string;
  chunk_order: number;
  section_title: string;
  text: string;
};

export type TimelineDocumentItem = {
  doc_id: string;
  so_ky_hieu: string;
  title: string;
  doc_type: string;
  issuing_body: string;
  pham_vi: string;
  province: string;
  issue_date: string;
  effective_from: string;
  effective_to: string;
  legal_status: string;
  source_url: string;
  tier: LegalTier;
  chunks_count: number;
  degree: number;
  state_at_date: TimelineState;
  is_query: boolean;
  relation_to_query: string;
  relation_category: TimelineRelationCategory | "self";
  adverse: boolean;
};

export type TimelineEventItem = {
  id: string;
  source_doc_id: string;
  source_number: string;
  source_title: string;
  source_effective_from: string;
  target_doc_id: string;
  target_number: string;
  target_title: string;
  relation: string;
  category: TimelineRelationCategory;
  adverse: boolean;
};

export type TimelineAlertItem = {
  actor_doc_id: string;
  actor_number: string;
  actor_title: string;
  relation: string;
  category: "repeal" | "amend";
  effective_from: string;
  state_at_date: TimelineState;
};

export type TimelineStats = {
  total_documents: number;
  total_events: number;
  amend_count: number;
  repeal_count: number;
  guide_count: number;
  reference_count: number;
};

export type LegalTimelineResponse = {
  dataset_id: string;
  as_of: string;
  degraded: boolean;
  query_document: TimelineDocumentItem;
  alerts: TimelineAlertItem[];
  documents: TimelineDocumentItem[];
  events: TimelineEventItem[];
  stats: TimelineStats;
};

export type TimelineDocumentPreviewResponse = {
  dataset_id: string;
  doc_id: string;
  so_ky_hieu: string;
  title: string;
  doc_type: string;
  issuing_body: string;
  pham_vi: string;
  province: string;
  issue_date: string;
  effective_from: string;
  effective_to: string;
  legal_status: string;
  source_url: string;
  tier: LegalTier;
  chunks_count: number;
  chunks: TimelineChunkSnippet[];
};

async function readTimelineError(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { message?: string; detail?: string };
    return payload?.message || payload?.detail || fallback;
  } catch {
    return fallback;
  }
}

export async function fetchTimelineSuggestions(
  q = "",
  limit = 12,
  signal?: AbortSignal,
): Promise<TimelineSuggestResponse> {
  const qs = new URLSearchParams();
  if (q.trim()) qs.set("q", q.trim());
  qs.set("limit", String(limit));
  const response = await fetch(`${getApiUrl()}/api/v1/timeline/suggest?${qs.toString()}`, {
    method: "GET",
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw new Error(await readTimelineError(response, "Không thể gợi ý văn bản pháp lý"));
  }
  return (await response.json()) as TimelineSuggestResponse;
}

export async function fetchLegalTimeline(
  doc: string,
  asOf?: string,
  hops = 1,
  signal?: AbortSignal,
): Promise<LegalTimelineResponse> {
  const qs = new URLSearchParams({ doc: doc.trim(), hops: String(hops) });
  if (asOf) qs.set("as_of", asOf);
  const response = await fetch(`${getApiUrl()}/api/v1/timeline?${qs.toString()}`, {
    method: "GET",
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw new Error(await readTimelineError(response, "Không thể dựng dòng thời gian pháp lý"));
  }
  return (await response.json()) as LegalTimelineResponse;
}

export async function fetchTimelineDocumentPreview(
  docId: string,
  signal?: AbortSignal,
): Promise<TimelineDocumentPreviewResponse> {
  const response = await fetch(
    `${getApiUrl()}/api/v1/timeline/document/${encodeURIComponent(docId)}`,
    {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal,
    },
  );
  if (!response.ok) {
    throw new Error(await readTimelineError(response, "Không thể đọc trích đoạn văn bản"));
  }
  return (await response.json()) as TimelineDocumentPreviewResponse;
}

/* ── Anonymous Feedback (/feedback & /admin/feedback) ────────────────── */

export type FeedbackType = "question" | "feedback";
export type FeedbackStatus = "pending" | "answered";
export type FeedbackSender = "user" | "admin";

export type FeedbackAttachment = {
  attachment_id: string;
  file_name: string;
  mime_type: string;
  size_bytes: number;
};

export type FeedbackMessage = {
  message_id: string;
  thread_id: string;
  sender: FeedbackSender;
  content: string;
  created_at: string;
  edited_at: string | null;
  attachments: FeedbackAttachment[];
};

export type FeedbackThreadSummary = {
  thread_id: string;
  type: FeedbackType;
  title: string;
  status: FeedbackStatus;
  version: number;
  pending_since: string | null;
  created_at: string;
  updated_at: string;
  message_count: number;
  first_message_preview: string;
  last_message_preview: string;
  last_sender: FeedbackSender;
  has_attachments: boolean;
};

export type FeedbackThreadDetail = {
  thread_id: string;
  type: FeedbackType;
  title: string;
  status: FeedbackStatus;
  version: number;
  pending_since: string | null;
  created_at: string;
  updated_at: string;
  messages: FeedbackMessage[];
};

export async function fetchMyFeedbackThreads(signal?: AbortSignal): Promise<FeedbackThreadSummary[]> {
  const response = await authenticatedRequest("/api/v1/feedback/mine", { cache: "no-store", signal });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể tải danh sách hỏi đáp");
  }
  const data: unknown = await response.json();
  return Array.isArray(data) ? (data as FeedbackThreadSummary[]) : [];
}

export async function fetchFeedbackThread(threadId: string, signal?: AbortSignal): Promise<FeedbackThreadDetail> {
  const response = await authenticatedRequest(`/api/v1/feedback/${encodeURIComponent(threadId)}`, {
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể tải nội dung cuộc trao đổi");
  }
  return (await response.json()) as FeedbackThreadDetail;
}

export async function createFeedbackThread(
  type: FeedbackType,
  content: string,
  files: File[],
): Promise<FeedbackThreadDetail> {
  const form = new FormData();
  form.append("type", type);
  form.append("content", content);
  for (const file of files) {
    form.append("files", file);
  }
  const response = await authenticatedRequest("/api/v1/feedback", {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể gửi hỏi đáp & góp ý");
  }
  return (await response.json()) as FeedbackThreadDetail;
}

export async function sendFeedbackMessage(
  threadId: string,
  content: string,
  files: File[],
): Promise<FeedbackThreadDetail> {
  const form = new FormData();
  form.append("content", content);
  for (const file of files) {
    form.append("files", file);
  }
  const response = await authenticatedRequest(`/api/v1/feedback/${encodeURIComponent(threadId)}/messages`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể gửi tin nhắn");
  }
  return (await response.json()) as FeedbackThreadDetail;
}

export async function editFeedbackMessage(
  messageId: string,
  content: string,
  keepAttachmentIds: string[],
  files: File[],
  expectedVersion?: number,
): Promise<FeedbackThreadDetail> {
  const form = new FormData();
  form.append("content", content);
  form.append("keep_attachment_ids", JSON.stringify(keepAttachmentIds));
  if (expectedVersion !== undefined) {
    form.append("expected_version", String(expectedVersion));
  }
  for (const file of files) {
    form.append("files", file);
  }
  const response = await authenticatedRequest(`/api/v1/feedback/messages/${encodeURIComponent(messageId)}`, {
    method: "PATCH",
    body: form,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể chỉnh sửa câu hỏi");
  }
  return (await response.json()) as FeedbackThreadDetail;
}

export async function deleteFeedbackMessage(
  messageId: string,
  expectedVersion?: number,
): Promise<FeedbackThreadDetail> {
  const qs = expectedVersion !== undefined ? `?expected_version=${encodeURIComponent(String(expectedVersion))}` : "";
  const response = await authenticatedRequest(`/api/v1/feedback/messages/${encodeURIComponent(messageId)}${qs}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể xóa tin nhắn");
  }
  return (await response.json()) as FeedbackThreadDetail;
}

export async function deleteFeedbackThread(threadId: string): Promise<void> {
  const response = await authenticatedRequest(`/api/v1/feedback/${encodeURIComponent(threadId)}`, {
    method: "DELETE",
  });
  if (!response.ok && response.status !== 204) {
    throw await readApiHttpError(response, "Không thể xóa câu hỏi");
  }
}

export async function fetchFeedbackAttachment(attachmentId: string, isAdmin = false): Promise<Blob> {
  const prefix = isAdmin ? "/api/v1/admin/feedback/attachments" : "/api/v1/feedback/attachments";
  const response = await authenticatedRequest(`${prefix}/${encodeURIComponent(attachmentId)}`, {
    method: "GET",
    cache: "no-store",
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể tải tệp đính kèm");
  }
  return await response.blob();
}

export async function fetchAdminFeedbackThreads(
  status: "all" | FeedbackStatus = "all",
  type: "all" | FeedbackType = "all",
  signal?: AbortSignal,
): Promise<FeedbackThreadSummary[]> {
  const qs = new URLSearchParams({ status, type });
  const response = await adminRequest(`/api/v1/admin/feedback?${qs.toString()}`, {
    method: "GET",
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể tải danh sách hỏi đáp");
  }
  const data: unknown = await response.json();
  return Array.isArray(data) ? (data as FeedbackThreadSummary[]) : [];
}

export async function fetchAdminFeedbackPendingCount(signal?: AbortSignal): Promise<number> {
  const response = await adminRequest("/api/v1/admin/feedback/pending-count", {
    method: "GET",
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể tải số lượng câu hỏi chờ trả lời");
  }
  const payload = (await response.json()) as { pending_count?: number };
  return Number(payload.pending_count ?? 0);
}

export async function fetchAdminFeedbackThread(threadId: string, signal?: AbortSignal): Promise<FeedbackThreadDetail> {
  const response = await adminRequest(`/api/v1/admin/feedback/${encodeURIComponent(threadId)}`, {
    method: "GET",
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể tải chi tiết cuộc trao đổi");
  }
  return (await response.json()) as FeedbackThreadDetail;
}

export async function replyAdminFeedbackThread(
  threadId: string,
  content: string,
  expectedVersion: number,
  files: File[],
): Promise<FeedbackThreadDetail> {
  const form = new FormData();
  form.append("content", content);
  form.append("expected_version", String(expectedVersion));
  for (const file of files) {
    form.append("files", file);
  }
  const response = await adminRequest(`/api/v1/admin/feedback/${encodeURIComponent(threadId)}/reply`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể gửi phản hồi");
  }
  return (await response.json()) as FeedbackThreadDetail;
}

export async function closeAdminFeedbackThread(
  threadId: string,
  expectedVersion?: number,
): Promise<FeedbackThreadDetail> {
  const form = new FormData();
  if (expectedVersion !== undefined) {
    form.append("expected_version", String(expectedVersion));
  }
  const response = await adminRequest(`/api/v1/admin/feedback/${encodeURIComponent(threadId)}/close`, {
    method: "POST",
    body: form,
  });
  if (!response.ok) {
    throw await readApiHttpError(response, "Không thể đóng chờ phản hồi");
  }
  return (await response.json()) as FeedbackThreadDetail;
}
