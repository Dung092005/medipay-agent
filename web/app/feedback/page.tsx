"use client";

import { FormEvent, KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { AuthRoute } from "../../components/auth-route";
import { DevPersonaSwitcher } from "../../components/dev-persona-switcher";
import {
  FeedbackAlertBanner,
  FeedbackFilePicker,
  feedbackStatusLabel,
  feedbackTypeLabel,
  formatFeedbackDateTime,
  useVisibilityPolling,
} from "../../components/feedback-shared";
import { FeedbackThreadView } from "../../components/feedback-thread-view";
import {
  ApiHttpError,
  createFeedbackThread,
  deleteFeedbackMessage,
  deleteFeedbackThread,
  editFeedbackMessage,
  fetchFeedbackThread,
  fetchMyFeedbackThreads,
  sendFeedbackMessage,
  type FeedbackMessage,
  type FeedbackThreadDetail,
  type FeedbackThreadSummary,
  type FeedbackType,
} from "../../lib/api";
import { useAuth } from "../../lib/auth-context";
import "./feedback.css";

const LIST_POLL_INTERVAL_MS = 30_000;
const DETAIL_POLL_INTERVAL_MS = 10_000;

export default function FeedbackPage() {
  return (
    <AuthRoute>
      <FeedbackWorkspace />
    </AuthRoute>
  );
}

function FeedbackWorkspace() {
  const { user } = useAuth();

  const [threads, setThreads] = useState<FeedbackThreadSummary[]>([]);
  const [loadingList, setLoadingList] = useState(true);
  const [selectedThreadId, setSelectedThreadId] = useState<string>("");
  const [activeThread, setActiveThread] = useState<FeedbackThreadDetail | null>(null);
  const [composerMode, setComposerMode] = useState<boolean>(true);

  // New thread composer state (never cleared by 30s auto-refresh)
  const [newType, setNewType] = useState<FeedbackType>("question");
  const [newContent, setNewContent] = useState("");
  const [newFiles, setNewFiles] = useState<File[]>([]);
  const [submittingNew, setSubmittingNew] = useState(false);

  // Follow-up message composer state (never cleared by auto-refresh)
  const [replyContent, setReplyContent] = useState("");
  const [replyFiles, setReplyFiles] = useState<File[]>([]);
  const [submittingReply, setSubmittingReply] = useState(false);
  const [scrollSignal, setScrollSignal] = useState(0);

  // Inline edit state for an unanswered user message
  const [editingMessageId, setEditingMessageId] = useState<string>("");
  const [editContent, setEditContent] = useState<string>("");
  const [editKeepAttachmentIds, setEditKeepAttachmentIds] = useState<string[]>([]);
  const [editNewFiles, setEditNewFiles] = useState<File[]>([]);
  const [savingEdit, setSavingEdit] = useState(false);

  // Confirmation modal state (thread or individual follow-up message)
  const [confirmThreadId, setConfirmThreadId] = useState<string>("");
  const [confirmMessage, setConfirmMessage] = useState<FeedbackMessage | null>(null);
  const [deleting, setDeleting] = useState(false);
  const confirmDialogRef = useRef<HTMLDialogElement>(null);

  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    const dialog = confirmDialogRef.current;
    if (!dialog) return;
    if (confirmThreadId || confirmMessage) {
      if (!dialog.open) dialog.showModal();
    } else if (dialog.open) {
      dialog.close();
    }
  }, [confirmThreadId, confirmMessage]);

  const refreshList = useCallback(async (signal?: AbortSignal) => {
    const items = await fetchMyFeedbackThreads(signal);
    setThreads(items);
    return items;
  }, []);

  const refreshActiveThread = useCallback(async (threadId: string, signal?: AbortSignal) => {
    if (!threadId) return;
    const detail = await fetchFeedbackThread(threadId, signal);
    setActiveThread(detail);
  }, []);

  const currentUid = user?.uid ?? "";

  // Initial load & reload when local dev persona switches
  useEffect(() => {
    const controller = new AbortController();
    async function loadInitial() {
      try {
        const items = await fetchMyFeedbackThreads(controller.signal);
        setThreads(items);
        setActiveThread(null);
        setEditingMessageId("");
        if (items.length > 0) {
          setSelectedThreadId(items[0].thread_id);
          setComposerMode(false);
        } else {
          setSelectedThreadId("");
          setComposerMode(true);
        }
      } catch (err: unknown) {
        if ((err as { name?: string })?.name === "AbortError") return;
        setError(err instanceof Error ? err.message : "Không thể tải danh sách hỏi đáp");
      } finally {
        setLoadingList(false);
      }
    }
    void loadInitial();
    return () => controller.abort();
  }, [currentUid]);

  // Load selected thread when selection changes
  useEffect(() => {
    if (!selectedThreadId || composerMode) return;
    const controller = new AbortController();
    async function loadSelected() {
      try {
        const detail = await fetchFeedbackThread(selectedThreadId, controller.signal);
        setActiveThread(detail);
      } catch (err: unknown) {
        if ((err as { name?: string })?.name === "AbortError") return;
        setError(err instanceof Error ? err.message : "Không thể tải chi tiết cuộc trao đổi");
      }
    }
    void loadSelected();
    return () => controller.abort();
  }, [selectedThreadId, composerMode]);

  const displayedThread =
    !composerMode && selectedThreadId && activeThread?.thread_id === selectedThreadId
      ? activeThread
      : null;
  const loadingDetail = Boolean(selectedThreadId && !composerMode && !displayedThread);

  // R2 & R3: Auto-refresh thread list every 30s (pause when hidden, fetch on return)
  const pollListSilently = useCallback(async () => {
    try {
      await refreshList();
    } catch {
      // Silent background refresh failure
    }
  }, [refreshList]);

  useVisibilityPolling(pollListSilently, LIST_POLL_INTERVAL_MS, Boolean(currentUid));

  // Auto-refresh open thread every 10s (even when answered) without losing drafts or scroll
  const shouldPollActiveDetail = Boolean(currentUid && !composerMode && selectedThreadId);

  const pollActiveThreadSilently = useCallback(async () => {
    if (!selectedThreadId) return;
    try {
      const detail = await fetchFeedbackThread(selectedThreadId);
      let changed = false;
      setActiveThread((prev) => {
        if (
          prev &&
          prev.thread_id === detail.thread_id &&
          prev.version === detail.version &&
          prev.status === detail.status
        ) {
          return prev;
        }
        changed = true;
        return detail;
      });
      if (changed) {
        void refreshList().catch(() => {});
      }
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 404) {
        setActiveThread(null);
        setSelectedThreadId("");
        setError("Cuộc trao đổi không còn tồn tại.");
        void refreshList().catch(() => {});
      }
    }
  }, [selectedThreadId, refreshList]);

  useVisibilityPolling(pollActiveThreadSilently, DETAIL_POLL_INTERVAL_MS, shouldPollActiveDetail);

  function openNewComposer() {
    setComposerMode(true);
    setNotice("");
    setEditingMessageId("");
  }

  function selectThread(threadId: string) {
    setSelectedThreadId(threadId);
    setComposerMode(false);
    setNotice("");
    setEditingMessageId("");
    setReplyContent("");
    setReplyFiles([]);
  }

  async function handleCreateThread(event: FormEvent) {
    event.preventDefault();
    const trimmed = newContent.trim();
    if (trimmed.length < 10 || trimmed.length > 2000) {
      setError("Nội dung câu hỏi / góp ý phải từ 10 đến 2000 ký tự.");
      return;
    }
    setSubmittingNew(true);
    setError("");
    setNotice("");
    try {
      const created = await createFeedbackThread(newType, trimmed, newFiles);
      setNewContent("");
      setNewFiles([]);
      setActiveThread(created);
      setSelectedThreadId(created.thread_id);
      setComposerMode(false);
      setNotice("Đã gửi câu hỏi / góp ý ẩn danh thành công.");
      await refreshList();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Không thể gửi hỏi đáp & góp ý");
    } finally {
      setSubmittingNew(false);
    }
  }

  function startEditMessage(msg: FeedbackMessage) {
    setEditingMessageId(msg.message_id);
    setEditContent(msg.content);
    setEditKeepAttachmentIds(msg.attachments.map((att) => att.attachment_id));
    setEditNewFiles([]);
    setError("");
    setNotice("");
  }

  async function handleSaveEdit(event: FormEvent, messageId: string) {
    event.preventDefault();
    const isFirst = activeThread?.messages[0]?.message_id === messageId;
    const minLen = isFirst ? 10 : 1;
    const trimmed = editContent.trim();
    if (trimmed.length < minLen || trimmed.length > 2000) {
      setError(`Nội dung chỉnh sửa phải từ ${minLen} đến 2000 ký tự.`);
      return;
    }
    setSavingEdit(true);
    setError("");
    try {
      const updated = await editFeedbackMessage(
        messageId,
        trimmed,
        editKeepAttachmentIds,
        editNewFiles,
        activeThread?.version,
      );
      setActiveThread(updated);
      setEditingMessageId("");
      setEditNewFiles([]);
      setNotice("Đã lưu chỉnh sửa tin nhắn.");
      await refreshList();
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 409) {
        setEditingMessageId("");
        if (selectedThreadId) {
          void refreshActiveThread(selectedThreadId).catch(() => {});
        }
        void refreshList().catch(() => {});
      }
      setError(err instanceof Error ? err.message : "Không thể chỉnh sửa tin nhắn");
    } finally {
      setSavingEdit(false);
    }
  }

  async function submitFollowUpMessage() {
    if (!activeThread || submittingReply) return;
    const trimmed = replyContent.trim();
    if (trimmed.length < 1 || trimmed.length > 2000) {
      setError("Nội dung tin nhắn phải từ 1 đến 2000 ký tự.");
      return;
    }
    setSubmittingReply(true);
    setError("");
    setNotice("");
    try {
      const updated = await sendFeedbackMessage(activeThread.thread_id, trimmed, replyFiles);
      setActiveThread(updated);
      setReplyContent("");
      setReplyFiles([]);
      setScrollSignal((value) => value + 1);
      await refreshList();
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 404) {
        setActiveThread(null);
        setSelectedThreadId("");
        void refreshList().catch(() => {});
      }
      setError(err instanceof Error ? err.message : "Không thể gửi tin nhắn");
    } finally {
      setSubmittingReply(false);
    }
  }

  function handleFollowUpSubmit(event: FormEvent) {
    event.preventDefault();
    void submitFollowUpMessage();
  }

  function handleFollowUpKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      if (replyContent.trim().length >= 1) {
        void submitFollowUpMessage();
      }
    }
  }

  async function executeConfirmedDelete() {
    if (!confirmThreadId && !confirmMessage) return;
    setDeleting(true);
    setError("");
    setNotice("");
    try {
      if (confirmThreadId) {
        await deleteFeedbackThread(confirmThreadId);
        setActiveThread(null);
        setSelectedThreadId("");
        setComposerMode(true);
        setNotice("Đã xóa cuộc trao đổi và toàn bộ nội dung liên quan.");
      } else if (confirmMessage) {
        const updated = await deleteFeedbackMessage(confirmMessage.message_id, activeThread?.version);
        setActiveThread(updated);
        if (editingMessageId === confirmMessage.message_id) {
          setEditingMessageId("");
        }
        setNotice("Đã xóa tin nhắn.");
      }
      await refreshList();
    } catch (err: unknown) {
      if (err instanceof ApiHttpError && err.status === 409 && selectedThreadId) {
        void refreshActiveThread(selectedThreadId).catch(() => {});
      }
      setError(err instanceof Error ? err.message : "Không thể xóa nội dung");
    } finally {
      setDeleting(false);
      setConfirmThreadId("");
      setConfirmMessage(null);
    }
  }

  return (
    <div className="fb-shell">
      <aside className="bhyt-app-rail" aria-label="Điều hướng ứng dụng">
        <nav>
          <Link className="bhyt-rail-item" href="/" aria-label="Trang giới thiệu" title="Trang giới thiệu">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" /></svg>
          </Link>
          <Link className="bhyt-rail-item" href="/chat" aria-label="Trợ lý tra cứu" title="Trợ lý tra cứu">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M21 12a8 8 0 0 1-8 8H6l-4 2 1.5-4A9 9 0 1 1 21 12Z" /><path d="M8 12h.01M12 12h.01M16 12h.01" /></svg>
          </Link>
          <Link className="bhyt-rail-item" href="/timeline" aria-label="Dòng thời gian pháp lý" title="Dòng thời gian pháp lý">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5M12 7v5l3 2" /></svg>
          </Link>
          <Link className="bhyt-rail-item" href="/developers" aria-label="Lấy API Key" title="Lấy API Key">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="8" cy="15" r="4" /><path d="m11 12 9-9m-3 3 3 3m-6 0 3 3" /></svg>
          </Link>
          <Link className="bhyt-rail-item is-active" href="/feedback" aria-label="Hỏi đáp & góp ý" title="Hỏi đáp & góp ý">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /><path d="M9 10h6M12 7v6" /></svg>
          </Link>
          {user?.role === "admin" ? (
            <Link className="bhyt-rail-item" href="/admin/review" aria-label="Cổng quản trị" title="Cổng quản trị">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 2 20 5v6c0 5-3.4 9-8 11-4.6-2-8-6-8-11V5z" /><path d="m9 12 2 2 4-5" /></svg>
            </Link>
          ) : null}
        </nav>
      </aside>

      <div>
        <div className="fb-mobile-bar">
          <Link href="/chat">← Trợ lý Chat</Link>
          <Link href="/timeline">Dòng thời gian →</Link>
        </div>

        <main className="fb-main">
          <DevPersonaSwitcher />
          <header className="fb-header">
            <div>
              <p className="fb-eyebrow">Trao đổi ẩn danh</p>
              <h1>Hỏi đáp &amp; Góp ý</h1>
              <p className="fb-subtitle">
                Gửi câu hỏi hoặc góp ý trực tiếp tới đội ngũ quản trị MediPay. Danh tính của bạn được bảo vệ hoàn toàn.
              </p>
            </div>
            <button type="button" className="fb-new-btn" onClick={openNewComposer}>
              <span>+</span>
              <span>Gửi câu hỏi / góp ý mới</span>
            </button>
          </header>

          {error ? (
            <div style={{ marginBottom: 14 }}>
              <FeedbackAlertBanner variant="error" message={error} onClose={() => setError("")} />
            </div>
          ) : null}
          {notice ? (
            <div style={{ marginBottom: 14 }}>
              <FeedbackAlertBanner variant="success" message={notice} onClose={() => setNotice("")} />
            </div>
          ) : null}

          <section className="fb-workspace" aria-label="Danh sách và nội dung hỏi đáp">
            <aside className="fb-thread-list-col">
              <div className="fb-list-head">
                <h2>Cuộc trao đổi của bạn</h2>
                <span>{threads.length}</span>
              </div>
              <div className="fb-thread-list">
                {loadingList ? (
                  <p className="fb-empty-list">Đang tải cuộc trao đổi...</p>
                ) : threads.length === 0 ? (
                  <p className="fb-empty-list">
                    Bạn chưa có cuộc trao đổi nào. Hãy tạo câu hỏi hoặc góp ý đầu tiên ở bên phải.
                  </p>
                ) : (
                  threads.map((item) => (
                    <button
                      type="button"
                      key={item.thread_id}
                      className={`fb-thread-item${!composerMode && selectedThreadId === item.thread_id ? " is-selected" : ""}`}
                      onClick={() => selectThread(item.thread_id)}
                    >
                      <div className="fb-thread-item-top">
                        <span className={`fb-type-badge is-${item.type}`}>
                          {feedbackTypeLabel(item.type)}
                        </span>
                        <span className={`fb-status-badge is-${item.status}`}>
                          {feedbackStatusLabel(item.status)}
                        </span>
                      </div>
                      <p>{item.title || item.first_message_preview || item.last_message_preview}</p>
                      <div className="fb-thread-item-meta">
                        <span>
                          {item.message_count} tin nhắn{item.has_attachments ? " · Có tệp" : ""}
                        </span>
                        <span>{formatFeedbackDateTime(item.updated_at)}</span>
                      </div>
                    </button>
                  ))
                )}
              </div>
            </aside>

            <div className="fb-detail-col">
              {composerMode ? (
                <form className="fb-create-panel" onSubmit={handleCreateThread}>
                  <h2>Tạo cuộc trao đổi mới</h2>
                  <div className="fb-type-switch" role="group" aria-label="Loại nội dung">
                    <button
                      type="button"
                      className={newType === "question" ? "is-active" : ""}
                      onClick={() => setNewType("question")}
                    >
                      Câu hỏi
                    </button>
                    <button
                      type="button"
                      className={newType === "feedback" ? "is-active" : ""}
                      onClick={() => setNewType("feedback")}
                    >
                      Góp ý
                    </button>
                  </div>

                  <label className="fb-field-label">
                    <span>Nội dung (10–2000 ký tự)</span>
                    <textarea
                      value={newContent}
                      onChange={(event) => setNewContent(event.target.value)}
                      placeholder="Nhập câu hỏi về BHYT hoặc góp ý cải thiện hệ thống..."
                      maxLength={2000}
                      disabled={submittingNew}
                    />
                    <span className="fb-char-row">
                      <span>Tối thiểu 10 ký tự</span>
                      <span>{newContent.trim().length}/2000</span>
                    </span>
                  </label>

                  <FeedbackFilePicker
                    files={newFiles}
                    disabled={submittingNew}
                    onChange={setNewFiles}
                    onError={setError}
                  />

                  <div className="fb-anonymity-box">
                    <p className="fb-anonymity-main">
                      Câu hỏi của bạn hoàn toàn ẩn danh, admin không biết bạn là ai.
                    </p>
                    <p className="fb-anonymity-warn">
                      Đừng gửi họ tên, số thẻ BHYT, số điện thoại, kể cả trong file.
                    </p>
                  </div>

                  <div className="fb-form-actions">
                    <button
                      type="submit"
                      className="fb-primary-btn"
                      disabled={submittingNew || newContent.trim().length < 10}
                    >
                      {submittingNew ? "Đang gửi..." : "Gửi"}
                    </button>
                    {threads.length > 0 ? (
                      <button
                        type="button"
                        className="fb-secondary-btn"
                        onClick={() => selectThread(selectedThreadId || threads[0].thread_id)}
                      >
                        Quay lại danh sách
                      </button>
                    ) : null}
                  </div>
                </form>
              ) : loadingDetail ? (
                <p className="fb-empty-list">Đang tải nội dung cuộc trao đổi...</p>
              ) : displayedThread ? (
                <>
                  <div className="fb-detail-header">
                    <div className="fb-detail-title-wrap">
                      <h1 className="fb-thread-title">
                        {displayedThread.title || "Hỏi đáp & góp ý"}
                      </h1>
                      <div className="fb-detail-badges">
                        <span className={`fb-type-badge is-${displayedThread.type}`}>
                          {feedbackTypeLabel(displayedThread.type)}
                        </span>
                        <span className={`fb-status-badge is-${displayedThread.status}`}>
                          {feedbackStatusLabel(displayedThread.status)}
                        </span>
                        <span className="fb-detail-time">
                          Tạo lúc {formatFeedbackDateTime(displayedThread.created_at)}
                        </span>
                      </div>
                    </div>
                    <button
                      type="button"
                      className="fb-danger-btn"
                      onClick={() => setConfirmThreadId(displayedThread.thread_id)}
                    >
                      Xóa cuộc trao đổi
                    </button>
                  </div>

                  <FeedbackThreadView
                    threadId={displayedThread.thread_id}
                    threadStatus={displayedThread.status}
                    messages={displayedThread.messages}
                    viewer="user"
                    editingMessageId={editingMessageId}
                    onStartEdit={startEditMessage}
                    onDeleteMessage={(msg) => setConfirmMessage(msg)}
                    onRequestDelete={() => setConfirmThreadId(displayedThread.thread_id)}
                    scrollToBottomSignal={scrollSignal}
                    renderEditForm={(msg) => {
                      const isFirst = displayedThread.messages[0]?.message_id === msg.message_id;
                      const minLen = isFirst ? 10 : 1;
                      return (
                      <form
                        className="fb-edit-box"
                        onSubmit={(event) => void handleSaveEdit(event, msg.message_id)}
                      >
                        <textarea
                          value={editContent}
                          onChange={(event) => setEditContent(event.target.value)}
                          maxLength={2000}
                          disabled={savingEdit}
                        />
                        <span className="fb-char-row">
                          <span>Tối thiểu {minLen} ký tự</span>
                          <span>{editContent.trim().length}/2000</span>
                        </span>

                        {msg.attachments.length > 0 ? (
                          <div className="fb-keep-attachments">
                            {msg.attachments.map((att) => {
                              const kept = editKeepAttachmentIds.includes(att.attachment_id);
                              return (
                                <label className="fb-keep-pill" key={att.attachment_id}>
                                  <input
                                    type="checkbox"
                                    checked={kept}
                                    onChange={(event) => {
                                      if (event.target.checked) {
                                        if (editKeepAttachmentIds.length + editNewFiles.length >= 3) {
                                          setError("Tổng số tệp tối đa là 3 tệp.");
                                          return;
                                        }
                                        setEditKeepAttachmentIds((prev) => [...prev, att.attachment_id]);
                                      } else {
                                        setEditKeepAttachmentIds((prev) =>
                                          prev.filter((id) => id !== att.attachment_id),
                                        );
                                      }
                                    }}
                                  />
                                  <span>Giữ {att.file_name}</span>
                                </label>
                              );
                            })}
                          </div>
                        ) : null}

                        <FeedbackFilePicker
                          files={editNewFiles}
                          maxAllowed={Math.max(0, 3 - editKeepAttachmentIds.length)}
                          disabled={savingEdit}
                          onChange={setEditNewFiles}
                          onError={setError}
                        />

                        <div className="fb-form-actions">
                          <button type="submit" className="fb-primary-btn" disabled={savingEdit}>
                            {savingEdit ? "Đang lưu..." : "Lưu chỉnh sửa"}
                          </button>
                          <button
                            type="button"
                            className="fb-secondary-btn"
                            disabled={savingEdit}
                            onClick={() => setEditingMessageId("")}
                          >
                            Hủy
                          </button>
                        </div>
                      </form>
                      );
                    }}
                  />

                  <form className="fb-reply-composer" onSubmit={handleFollowUpSubmit}>
                    <div className="fb-reply-composer-head">
                      <label htmlFor="fb-followup-input">
                        Nhắn thêm tới quản trị viên (1–2000 ký tự)
                      </label>
                      <span>{replyContent.trim().length}/2000</span>
                    </div>
                    <textarea
                      id="fb-followup-input"
                      value={replyContent}
                      onChange={(event) => setReplyContent(event.target.value)}
                      onKeyDown={handleFollowUpKeyDown}
                      placeholder="Nhập tin nhắn... (Enter để gửi, Shift+Enter xuống dòng)"
                      maxLength={2000}
                      disabled={submittingReply}
                    />
                    <FeedbackFilePicker
                      files={replyFiles}
                      disabled={submittingReply}
                      onChange={setReplyFiles}
                      onError={setError}
                    />
                    <div className="fb-form-actions">
                      <button
                        type="submit"
                        className="fb-primary-btn"
                        disabled={submittingReply || replyContent.trim().length < 1}
                      >
                        {submittingReply ? "Đang gửi..." : "Gửi tin nhắn"}
                      </button>
                    </div>
                  </form>
                </>
              ) : (
                <p className="fb-empty-list">Chọn một câu hỏi hoặc tạo câu hỏi mới.</p>
              )}
            </div>
          </section>
        </main>
      </div>

      <dialog
        ref={confirmDialogRef}
        className="fb-confirm-dialog"
        onClose={() => {
          setConfirmThreadId("");
          setConfirmMessage(null);
        }}
        onClick={(event) => {
          if (event.target === event.currentTarget) {
            setConfirmThreadId("");
            setConfirmMessage(null);
          }
        }}
      >
        <h3>{confirmThreadId ? "Xóa cuộc trao đổi này?" : "Xóa tin nhắn này?"}</h3>
        <p>
          {confirmThreadId
            ? "Toàn bộ tin nhắn, câu trả lời (nếu có) và tệp đính kèm sẽ bị xóa vĩnh viễn ở cả phía bạn và quản trị viên."
            : "Tin nhắn này và tệp đính kèm (nếu có) sẽ bị xóa vĩnh viễn."}
        </p>
        <div className="fb-confirm-actions">
          <button
            type="button"
            className="fb-secondary-btn"
            disabled={deleting}
            onClick={() => {
              setConfirmThreadId("");
              setConfirmMessage(null);
            }}
          >
            Hủy
          </button>
          <button
            type="button"
            className="fb-danger-btn"
            disabled={deleting}
            onClick={() => void executeConfirmedDelete()}
          >
            {deleting ? "Đang xóa..." : "Xác nhận xóa"}
          </button>
        </div>
      </dialog>
    </div>
  );
}
