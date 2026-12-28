"use client";

import { FormEvent, KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";
import { useAdminFeedback } from "../../../components/admin/feedback-context";
import {
  FeedbackAlertBanner,
  FeedbackFilePicker,
  feedbackStatusLabel,
  feedbackTypeLabel,
  formatFeedbackDateTime,
  useVisibilityPolling,
} from "../../../components/feedback-shared";
import { FeedbackThreadView } from "../../../components/feedback-thread-view";
import {
  ApiHttpError,
  closeAdminFeedbackThread,
  fetchAdminFeedbackThread,
  fetchAdminFeedbackThreads,
  replyAdminFeedbackThread,
  type FeedbackStatus,
  type FeedbackThreadDetail,
  type FeedbackThreadSummary,
  type FeedbackType,
} from "../../../lib/api";

const LIST_POLL_INTERVAL_MS = 30_000;
const DETAIL_POLL_INTERVAL_MS = 10_000;

export default function AdminFeedbackPage() {
  const { pendingCount, refreshPendingCount } = useAdminFeedback();

  const [threads, setThreads] = useState<FeedbackThreadSummary[]>([]);
  const [loadingList, setLoadingList] = useState(true);
  const [statusFilter, setStatusFilter] = useState<"all" | FeedbackStatus>("all");
  const [typeFilter, setTypeFilter] = useState<"all" | FeedbackType>("all");
  const [selectedId, setSelectedId] = useState<string>("");
  const [activeThread, setActiveThread] = useState<FeedbackThreadDetail | null>(null);

  const [replyContent, setReplyContent] = useState("");
  const [replyFiles, setReplyFiles] = useState<File[]>([]);
  const [submittingReply, setSubmittingReply] = useState(false);
  const [closingThread, setClosingThread] = useState(false);
  const [scrollSignal, setScrollSignal] = useState(0);

  const [conflictMessage, setConflictMessage] = useState("");
  const [needsEditAck, setNeedsEditAck] = useState(false);
  const [deletedMessage, setDeletedMessage] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const activeThreadRef = useRef<FeedbackThreadDetail | null>(null);
  useEffect(() => {
    activeThreadRef.current = activeThread;
  }, [activeThread]);

  const hasUnsavedDraft = replyContent.trim().length > 0 || replyFiles.length > 0;

  const loadQueue = useCallback(
    async (signal?: AbortSignal) => {
      const items = await fetchAdminFeedbackThreads(statusFilter, typeFilter, signal);
      setThreads(items);
      setSelectedId((prev) => {
        const next = prev && items.some((item) => item.thread_id === prev) ? prev : items[0]?.thread_id ?? "";
        if (!next) setActiveThread(null);
        return next;
      });
      return items;
    },
    [statusFilter, typeFilter],
  );

  const loadDetail = useCallback(async (threadId: string, signal?: AbortSignal) => {
    if (!threadId) {
      setActiveThread(null);
      return;
    }
    try {
      const detail = await fetchAdminFeedbackThread(threadId, signal);
      setDeletedMessage("");
      setActiveThread(detail);
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 404) {
        setDeletedMessage("Câu hỏi không còn tồn tại.");
        setActiveThread(null);
        return;
      }
      throw err;
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    async function fetchQueue() {
      try {
        const items = await fetchAdminFeedbackThreads(statusFilter, typeFilter, controller.signal);
        setThreads(items);
        setSelectedId((prev) => {
          const next = prev && items.some((item) => item.thread_id === prev) ? prev : items[0]?.thread_id ?? "";
          if (!next) setActiveThread(null);
          return next;
        });
      } catch (err: unknown) {
        if ((err as { name?: string })?.name === "AbortError") return;
        setError(err instanceof Error ? err.message : "Không thể tải danh sách hỏi đáp");
      } finally {
        setLoadingList(false);
      }
    }
    void fetchQueue();
    return () => controller.abort();
  }, [statusFilter, typeFilter]);

  useEffect(() => {
    if (!selectedId) return;
    const controller = new AbortController();
    async function fetchSelected() {
      try {
        const detail = await fetchAdminFeedbackThread(selectedId, controller.signal);
        setDeletedMessage("");
        setActiveThread(detail);
      } catch (err: unknown) {
        if ((err as { name?: string })?.name === "AbortError") return;
        if (err instanceof ApiHttpError && err.status === 404) {
          setDeletedMessage("Câu hỏi không còn tồn tại.");
          setActiveThread(null);
          return;
        }
        setError(err instanceof Error ? err.message : "Không thể tải chi tiết cuộc trao đổi");
      }
    }
    void fetchSelected();
    return () => controller.abort();
  }, [selectedId]);

  const displayedThread = selectedId && activeThread?.thread_id === selectedId ? activeThread : null;
  const loadingDetail = Boolean(selectedId && !displayedThread);

  // R2 & R3: Refresh queue list every 30s (pause when tab is hidden, fetch immediately on return)
  const pollQueueSilently = useCallback(async () => {
    try {
      const items = await fetchAdminFeedbackThreads(statusFilter, typeFilter);
      setThreads(items);
      if (selectedId && !items.some((item) => item.thread_id === selectedId)) {
        if (activeThreadRef.current?.thread_id === selectedId) {
          try {
            await fetchAdminFeedbackThread(selectedId);
          } catch (err: unknown) {
            if (err instanceof ApiHttpError && err.status === 404) {
              setDeletedMessage("Câu hỏi không còn tồn tại.");
              setActiveThread(null);
              setSelectedId("");
              void refreshPendingCount().catch(() => {});
            }
          }
        }
      } else if (!selectedId && !deletedMessage && items.length > 0) {
        setSelectedId(items[0].thread_id);
      }
    } catch {
      // Ignore transient background errors
    }
  }, [statusFilter, typeFilter, selectedId, deletedMessage, refreshPendingCount]);

  useVisibilityPolling(pollQueueSilently, LIST_POLL_INTERVAL_MS, true);

  // Refresh open thread every 10s (even when answered)
  const shouldPollActiveDetail = Boolean(selectedId && !deletedMessage);

  const pollDetailSilently = useCallback(async () => {
    if (!selectedId) return;
    try {
      const detail = await fetchAdminFeedbackThread(selectedId);
      const prev = activeThreadRef.current;
      if (!prev || prev.thread_id !== detail.thread_id) {
        setDeletedMessage("");
        setActiveThread(detail);
        return;
      }
      if (detail.version !== prev.version || detail.status !== prev.status) {
        setActiveThread(detail);
        void loadQueue().catch(() => {});
        void refreshPendingCount().catch(() => {});
        if (hasUnsavedDraft) {
          setNeedsEditAck(true);
          setConflictMessage(
            "Người dùng vừa cập nhật cuộc trao đổi trong lúc bạn đang soạn. Vui lòng xem lại nội dung mới và xác nhận đã xem trước khi gửi (bản nháp của bạn vẫn được giữ).",
          );
        }
      }
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 404) {
        setDeletedMessage("Cuộc trao đổi không còn tồn tại.");
        setActiveThread(null);
        void loadQueue().catch(() => {});
        void refreshPendingCount().catch(() => {});
      }
    }
  }, [selectedId, hasUnsavedDraft, loadQueue, refreshPendingCount]);

  useVisibilityPolling(pollDetailSilently, DETAIL_POLL_INTERVAL_MS, shouldPollActiveDetail);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), 5000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  function selectThread(threadId: string) {
    setSelectedId(threadId);
    setReplyContent("");
    setReplyFiles([]);
    setConflictMessage("");
    setNeedsEditAck(false);
    setDeletedMessage("");
    setNotice("");
  }

  async function handleReloadActiveThread() {
    if (!selectedId) return;
    setError("");
    setConflictMessage("");
    setNeedsEditAck(false);
    setDeletedMessage("");
    try {
      await Promise.all([loadDetail(selectedId), loadQueue(), refreshPendingCount()]);
      setNotice("Đã tải lại nội dung mới nhất.");
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 404) {
        setDeletedMessage("Câu hỏi không còn tồn tại.");
        setActiveThread(null);
        await Promise.all([loadQueue(), refreshPendingCount()]);
        return;
      }
      setError(err instanceof Error ? err.message : "Không thể tải lại cuộc trao đổi");
    }
  }

  async function submitAdminReply() {
    if (!activeThread || submittingReply || needsEditAck) return;
    const trimmed = replyContent.trim();
    if (trimmed.length < 1 || trimmed.length > 5000) {
      setError("Nội dung trả lời phải từ 1 đến 5000 ký tự.");
      return;
    }
    setSubmittingReply(true);
    setError("");
    setNotice("");
    setConflictMessage("");
    setDeletedMessage("");
    try {
      const updated = await replyAdminFeedbackThread(
        activeThread.thread_id,
        trimmed,
        activeThread.version,
        replyFiles,
      );
      setActiveThread(updated);
      setReplyContent("");
      setReplyFiles([]);
      setScrollSignal((value) => value + 1);
      await Promise.all([loadQueue(), refreshPendingCount()]);
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 404) {
        setDeletedMessage("Câu hỏi không còn tồn tại.");
        void Promise.all([loadQueue(), refreshPendingCount()]).catch(() => {});
      } else if (err instanceof ApiHttpError && err.status === 409) {
        setNeedsEditAck(true);
        setConflictMessage(
          "Người dùng vừa sửa câu hỏi trong lúc bạn đang soạn. Vui lòng xem lại nội dung mới và xác nhận đã xem trước khi gửi (bản nháp của bạn vẫn được giữ).",
        );
        void fetchAdminFeedbackThread(activeThread.thread_id)
          .then((latest) => {
            setActiveThread(latest);
          })
          .catch((reloadErr: unknown) => {
            if (reloadErr instanceof ApiHttpError && reloadErr.status === 404) {
              setNeedsEditAck(false);
              setConflictMessage("");
              setDeletedMessage("Câu hỏi không còn tồn tại.");
              setActiveThread(null);
            }
          });
      } else {
        setError(err instanceof Error ? err.message : "Không thể gửi phản hồi");
      }
    } finally {
      setSubmittingReply(false);
    }
  }

  function handleSendReply(event: FormEvent) {
    event.preventDefault();
    void submitAdminReply();
  }

  function handleReplyKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      if (!needsEditAck && replyContent.trim().length >= 1) {
        void submitAdminReply();
      }
    }
  }

  async function handleClosePendingThread() {
    if (!activeThread || closingThread || activeThread.status !== "pending") return;
    setClosingThread(true);
    setError("");
    setNotice("");
    try {
      const updated = await closeAdminFeedbackThread(activeThread.thread_id, activeThread.version);
      setActiveThread(updated);
      setNotice("Đã chuyển cuộc trao đổi khỏi danh sách chờ trả lời.");
      await Promise.all([loadQueue(), refreshPendingCount()]);
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 409) {
        setNeedsEditAck(true);
        setConflictMessage(
          "Cuộc trao đổi vừa có thay đổi từ người dùng. Vui lòng xem lại nội dung mới.",
        );
        void loadDetail(activeThread.thread_id).catch(() => {});
      } else {
        setError(err instanceof Error ? err.message : "Không thể cập nhật trạng thái");
      }
    } finally {
      setClosingThread(false);
    }
  }

  return (
    <main className="admin-review-page">
      <div className="admin-review-layout admin-feedback-layout">
        <aside className="admin-review-queue" aria-label="Danh sách hỏi đáp và góp ý">
          <div className="admin-queue-heading">
            <div>
              <p className="admin-eyebrow">Trao đổi ẩn danh</p>
              <h2>Hỏi đáp &amp; góp ý</h2>
            </div>
            {pendingCount > 0 ? (
              <span className="admin-count-badge" aria-label={`${pendingCount} trao đổi đang chờ`}>
                {pendingCount}
              </span>
            ) : null}
          </div>

          <div className="admin-filter-row">
            <label>
              <span className="sr-only">Lọc theo loại</span>
              <select
                value={typeFilter}
                onChange={(event) => {
                  setLoadingList(true);
                  setTypeFilter(event.target.value as "all" | FeedbackType);
                }}
              >
                <option value="all">Tất cả loại</option>
                <option value="question">Câu hỏi</option>
                <option value="feedback">Góp ý</option>
              </select>
            </label>
            <label>
              <span className="sr-only">Lọc theo trạng thái</span>
              <select
                value={statusFilter}
                onChange={(event) => {
                  setLoadingList(true);
                  setStatusFilter(event.target.value as "all" | FeedbackStatus);
                }}
              >
                <option value="all">Mọi trạng thái</option>
                <option value="pending">Chờ trả lời</option>
                <option value="answered">Đã trả lời</option>
              </select>
            </label>
          </div>

          <div className="admin-review-list">
            {loadingList ? (
              <p className="admin-empty-state">Đang tải danh sách...</p>
            ) : threads.length === 0 ? (
              <p className="admin-empty-state">Không có cuộc trao đổi phù hợp bộ lọc.</p>
            ) : (
              threads.map((item) => (
                <button
                  type="button"
                  key={item.thread_id}
                  className={`admin-review-item${item.thread_id === selectedId ? " is-selected" : ""}`}
                  onClick={() => selectThread(item.thread_id)}
                >
                  <span className="admin-review-item-topline">
                    <span className={`admin-domain-mark ${item.type === "question" ? "is-ocr" : "is-law"}`} aria-hidden="true">
                      {item.type === "question" ? "?" : "✦"}
                    </span>
                    <span className="admin-review-domain">{feedbackTypeLabel(item.type)}</span>
                    <span className={`admin-status-dot is-${item.status === "pending" ? "pending" : "accepted"}`} />
                  </span>
                  <strong>{item.title || item.first_message_preview || item.last_message_preview}</strong>
                  <span className="admin-review-file">Người dùng ẩn danh</span>
                  <span className="admin-review-item-meta">
                    {item.has_attachments ? <span>có tệp</span> : null}
                    <span>
                      {item.status === "pending" && item.pending_since
                        ? `Chờ từ ${formatFeedbackDateTime(item.pending_since)}`
                        : formatFeedbackDateTime(item.updated_at)}
                    </span>
                  </span>
                  <span className="admin-review-item-footer">
                    <span className={`admin-status-label is-${item.status === "pending" ? "pending" : "accepted"}`}>
                      {feedbackStatusLabel(item.status)}
                    </span>
                  </span>
                </button>
              ))
            )}
          </div>
        </aside>

        {deletedMessage ? (
          <div className="admin-empty-detail" role="alert">
            <span className="admin-empty-icon" aria-hidden="true" />
            <h1>{deletedMessage}</h1>
            <p>Người dùng đã xóa câu hỏi này.</p>
          </div>
        ) : loadingDetail && !displayedThread ? (
          <div className="admin-empty-detail">
            <p>Đang tải nội dung cuộc trao đổi...</p>
          </div>
        ) : displayedThread ? (
          <div className="admin-feedback-detail">
            <header className="admin-detail-header">
              <div>
                <div className="admin-detail-title-row">
                  <span className={`admin-domain-mark large ${displayedThread.type === "question" ? "is-ocr" : "is-law"}`}>
                    {displayedThread.type === "question" ? "?" : "✦"}
                  </span>
                  <div>
                    <p className="admin-eyebrow">
                      {feedbackTypeLabel(displayedThread.type)} · Người dùng ẩn danh
                    </p>
                    <h1>{displayedThread.title || "Hỏi đáp & góp ý"}</h1>
                  </div>
                  <span className={`admin-status-label is-${displayedThread.status === "pending" ? "pending" : "accepted"}`}>
                    {feedbackStatusLabel(displayedThread.status)}
                  </span>
                </div>
              </div>
              <div className="admin-detail-meta">
                <span>Bắt đầu: {formatFeedbackDateTime(displayedThread.created_at)}</span>
                {displayedThread.status === "pending" && displayedThread.pending_since ? (
                  <span>Chờ phản hồi từ: {formatFeedbackDateTime(displayedThread.pending_since)}</span>
                ) : null}
                <button
                  type="button"
                  className="admin-button admin-button-quiet"
                  onClick={() => void handleReloadActiveThread()}
                >
                  Tải lại
                </button>
              </div>
            </header>

            {conflictMessage ? (
              <div className="admin-feedback-conflict" role="alert">
                <div>
                  <strong>Cuộc trao đổi vừa có cập nhật</strong>
                  <p>{conflictMessage}</p>
                </div>
                {needsEditAck ? (
                  <button
                    type="button"
                    className="admin-button admin-button-primary"
                    onClick={() => {
                      setNeedsEditAck(false);
                      setConflictMessage("");
                    }}
                  >
                    Xác nhận đã xem
                  </button>
                ) : (
                  <button
                    type="button"
                    className="admin-button admin-button-primary"
                    onClick={() => void handleReloadActiveThread()}
                  >
                    Tải lại cuộc trao đổi
                  </button>
                )}
              </div>
            ) : null}

            <FeedbackAlertBanner variant="error" message={error} onClose={() => setError("")} />

            <FeedbackThreadView
              threadId={displayedThread.thread_id}
              threadStatus={displayedThread.status}
              messages={displayedThread.messages}
              viewer="admin"
              scrollToBottomSignal={scrollSignal}
            />

            <form className="admin-feedback-reply" onSubmit={handleSendReply}>
              <div className="admin-feedback-reply-head">
                <label htmlFor="admin-feedback-reply-input">
                  Phản hồi tới người dùng (1–5000 ký tự)
                </label>
                <span>{replyContent.trim().length}/5000</span>
              </div>
              <textarea
                id="admin-feedback-reply-input"
                value={replyContent}
                onChange={(event) => setReplyContent(event.target.value)}
                onKeyDown={handleReplyKeyDown}
                placeholder="Nhập câu trả lời... (Enter để gửi, Shift+Enter xuống dòng)"
                maxLength={5000}
                disabled={submittingReply}
              />

              <FeedbackFilePicker
                files={replyFiles}
                disabled={submittingReply}
                onChange={setReplyFiles}
                onError={setError}
              />

              <div className="admin-feedback-reply-actions">
                <button
                  type="submit"
                  className="admin-button admin-button-primary"
                  disabled={submittingReply || needsEditAck || replyContent.trim().length < 1}
                >
                  {submittingReply ? "Đang gửi..." : "Gửi trả lời"}
                </button>
                {displayedThread.status === "pending" ? (
                  <button
                    type="button"
                    className="admin-button admin-button-quiet"
                    disabled={closingThread || submittingReply}
                    onClick={() => void handleClosePendingThread()}
                  >
                    {closingThread ? "Đang xử lý..." : "Không cần trả lời thêm"}
                  </button>
                ) : null}
              </div>
            </form>
          </div>
        ) : (
          <div className="admin-empty-detail">
            <span className="admin-empty-icon" aria-hidden="true" />
            <h1>Chưa có trao đổi nào</h1>
            <p>Các câu hỏi và góp ý ẩn danh từ người dùng sẽ hiển thị tại đây.</p>
          </div>
        )}
      </div>

      {notice ? (
        <div className="admin-toast" role="status">
          <span aria-hidden="true">✓</span>
          <span>{notice}</span>
          <button type="button" aria-label="Đóng thông báo" onClick={() => setNotice("")}>
            Đóng
          </button>
        </div>
      ) : null}
    </main>
  );
}
