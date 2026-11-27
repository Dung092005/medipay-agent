const DEFAULT_PROD_API = "https://medipay-api-1u5t.onrender.com";
export const AUTH_STORAGE_KEY = "bhyt_auth_user";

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

async function authorizationHeaders(forceRefresh = false): Promise<Record<string, string>> {
  if (typeof window === "undefined") return {};
  const { auth } = await import("./firebase");
  const token = await auth?.currentUser?.getIdToken(forceRefresh);
  if (!token && !forceRefresh) {
    try {
      const stored = JSON.parse(window.localStorage.getItem(AUTH_STORAGE_KEY) ?? "null");
      if (typeof stored?.idToken === "string" && stored.idToken) {
        return { Authorization: `Bearer ${stored.idToken}` };
      }
    } catch {
      // Storage can be unavailable in private browsing.
    }
  }
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function isBackendReady(signal?: AbortSignal): Promise<boolean> {
  const response = await fetch(`${apiUrl}/ready`, { cache: "no-store", signal });
  return response.status === 200;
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

type ApiError = {
  code?: string;
  message?: string;
};

async function requestApi(path: string, init: RequestInit = {}): Promise<Response> {
  const request = (authHeaders: Record<string, string>) => fetch(`${apiUrl}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...authHeaders, ...(init.headers ?? {}) },
  });
  const response = await request(await authorizationHeaders());
  if (response.status === 401) {
    const refreshedHeaders = await authorizationHeaders(true);
    if (refreshedHeaders.Authorization) {
      return request(refreshedHeaders);
    }
  }
  return response;
}

export async function fetchAdminReviews(status = "pending", domain = "all"): Promise<ReviewQueueItem[]> {
  const response = await requestApi(`/api/v1/auth/admin/reviews?status=${encodeURIComponent(status)}&domain=${encodeURIComponent(domain)}`);
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể tải hàng đợi kiểm duyệt");
  }
  return (await response.json()) as ReviewQueueItem[];
}

export async function decideAdminReview(reviewId: string, status: "accepted" | "rejected", note = ""): Promise<ReviewQueueItem> {
  const response = await requestApi(`/api/v1/auth/admin/reviews/${encodeURIComponent(reviewId)}`, {
    method: "PATCH",
    body: JSON.stringify({ status, note }),
  });
  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new Error(error?.message ?? "Không thể cập nhật bản kiểm duyệt");
  }
  return (await response.json()) as ReviewQueueItem;
}

export async function sendChatMessage(
  message: string,
  context: ChatTurnContext = {},
  signal?: AbortSignal,
): Promise<ChatResponse> {
  const response = await requestApi("/api/v1/chat", {
    method: "POST",
    body: JSON.stringify({ message, conversation_id: context.conversationId ?? "", turn_id: context.turnId ?? "" }),
    signal,
  });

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
  const response = await requestApi("/api/v1/chat/stream", {
    method: "POST",
    headers: { Accept: "text/event-stream" },
    body: JSON.stringify({ message, conversation_id: context.conversationId ?? "", turn_id: context.turnId ?? "" }),
    signal,
  });
  if (!response.ok || !response.body) {
    const error = (await response.json().catch(() => null)) as ApiError | null;
    throw new ChatStreamError(error?.code ?? "request_failed", error?.message ?? "Không thể kết nối MediPay Agent");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let final: ChatResponse | null = null;
  try {
    while (true) {
      const chunk = await reader.read().catch((error: unknown) => {
        if (signal?.aborted) throw error;
        throw new ChatStreamError("stream_interrupted", "Kết nối bị gián đoạn. Vui lòng gửi lại câu hỏi.");
      });
      buffer += decoder.decode(chunk.value, { stream: !chunk.done });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        const lines = frame.split(/\r?\n/);
        const event = lines.find((line) => line.startsWith("event:"))?.slice(6).trim();
        const data = lines.filter((line) => line.startsWith("data:")).map((line) => line.slice(5)).join("\n");
        if (!data) continue;
        const payload = parseChatStreamEvent(event, data);
        if (!payload) continue;
        onEvent(payload);
        switch (payload.type) {
          case "final":
            final = { response: payload.response, citations: payload.citations, claims: payload.claims };
            break;
          case "error":
            throw new ChatStreamError(payload.code, payload.message);
          case "done":
            if (payload.ok && final) return final;
            throw new ChatStreamError("stream_interrupted", "Kết nối bị gián đoạn. Vui lòng gửi lại câu hỏi.");
        }
      }
      if (chunk.done) {
        throw new ChatStreamError("stream_interrupted", "Kết nối bị gián đoạn. Vui lòng gửi lại câu hỏi.");
      }
    }
  } finally {
    void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export class ChatStreamError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "ChatStreamError";
    this.code = code;
  }
}

function parseChatStreamEvent(event: string | undefined, data: string): ChatStreamEvent | null {
  let payload: Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(data);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("Invalid event payload");
    }
    payload = parsed as Record<string, unknown>;
  } catch {
    throw new ChatStreamError("invalid_stream", "API trả dữ liệu stream không đúng định dạng");
  }

  switch (event ?? payload.type) {
    case "status":
      if (typeof payload.stage === "string") return { type: "status", stage: payload.stage };
      break;
    case "final":
      if (isChatResponse(payload)) return { ...payload, type: "final" };
      break;
    case "done":
      if (typeof payload.ok === "boolean") return { type: "done", ok: payload.ok };
      break;
    case "error":
      return {
        type: "error",
        code: typeof payload.code === "string" ? payload.code : "stream_unavailable",
        message: typeof payload.message === "string" && payload.message ? payload.message : "Lỗi máy chủ khi xử lý stream",
      };
    default:
      return null;
  }
  throw new ChatStreamError("invalid_stream", "API trả dữ liệu stream không đúng định dạng");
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
