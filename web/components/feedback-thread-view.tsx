"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { FeedbackMessage, FeedbackSender, FeedbackStatus } from "../lib/api";
import { FeedbackAttachmentChips, formatFeedbackDateTime, hasAdminReplyAfter } from "./feedback-shared";

const GROUP_WINDOW_MS = 5 * 60 * 1000;

type MessageEntry = {
  msg: FeedbackMessage;
  index: number;
};

type MessageGroup = {
  id: string;
  sender: FeedbackSender;
  entries: MessageEntry[];
  lastCreatedAt: string;
};

function groupMessages(messages: FeedbackMessage[]): MessageGroup[] {
  const groups: MessageGroup[] = [];
  for (let i = 0; i < messages.length; i += 1) {
    const msg = messages[i];
    const currentGroup = groups[groups.length - 1];
    if (currentGroup && currentGroup.sender === msg.sender) {
      const prevTs = new Date(currentGroup.lastCreatedAt).getTime();
      const currTs = new Date(msg.created_at).getTime();
      if (!Number.isNaN(prevTs) && !Number.isNaN(currTs) && Math.abs(currTs - prevTs) <= GROUP_WINDOW_MS) {
        currentGroup.entries.push({ msg, index: i });
        currentGroup.lastCreatedAt = msg.created_at;
        continue;
      }
    }
    groups.push({
      id: msg.message_id,
      sender: msg.sender,
      entries: [{ msg, index: i }],
      lastCreatedAt: msg.created_at,
    });
  }
  return groups;
}

function formatGroupTimestamp(raw: string): string {
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return raw;
  const now = new Date();
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  if (sameDay) {
    return new Intl.DateTimeFormat("vi-VN", {
      hour: "2-digit",
      minute: "2-digit",
    }).format(date);
  }
  return formatFeedbackDateTime(raw);
}

export function FeedbackThreadView({
  threadId,
  threadStatus: _threadStatus,
  messages,
  viewer,
  editingMessageId = "",
  renderEditForm,
  onStartEdit,
  onDeleteMessage,
  onRequestDelete,
  scrollToBottomSignal = 0,
}: {
  threadId: string;
  threadStatus: FeedbackStatus;
  messages: FeedbackMessage[];
  viewer: FeedbackSender;
  editingMessageId?: string;
  renderEditForm?: (msg: FeedbackMessage) => ReactNode;
  onStartEdit?: (msg: FeedbackMessage) => void;
  onDeleteMessage?: (msg: FeedbackMessage) => void;
  onRequestDelete?: () => void;
  scrollToBottomSignal?: number;
}) {
  const [openMenuId, setOpenMenuId] = useState<string>("");
  const [hasNewMessages, setHasNewMessages] = useState<boolean>(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const isNearBottomRef = useRef<boolean>(true);
  const prevThreadIdRef = useRef<string>("");
  const prevSignalRef = useRef<number>(scrollToBottomSignal);
  const prevMessageCountRef = useRef<number>(0);

  const groups = useMemo(() => groupMessages(messages), [messages]);

  useEffect(() => {
    if (!openMenuId) return;
    function handlePointerDown(event: PointerEvent) {
      const target = event.target as HTMLElement | null;
      if (target?.closest("[data-fb-menu-root]")) return;
      setOpenMenuId("");
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setOpenMenuId("");
    }
    window.addEventListener("pointerdown", handlePointerDown);
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("pointerdown", handlePointerDown);
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [openMenuId]);

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const threadChanged = prevThreadIdRef.current !== threadId;
    const signalChanged = prevSignalRef.current !== scrollToBottomSignal;
    const addedMessages = messages.length > prevMessageCountRef.current;
    const countChanged = prevMessageCountRef.current !== messages.length;

    if (threadChanged || signalChanged || (countChanged && isNearBottomRef.current)) {
      el.scrollTop = el.scrollHeight;
      isNearBottomRef.current = true;
      setHasNewMessages(false);
    } else if (addedMessages && !isNearBottomRef.current) {
      setHasNewMessages(true);
    }

    prevThreadIdRef.current = threadId;
    prevSignalRef.current = scrollToBottomSignal;
    prevMessageCountRef.current = messages.length;
  }, [threadId, messages.length, scrollToBottomSignal]);

  function handleScroll() {
    const el = scrollRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const nearBottom = distanceFromBottom <= 72;
    isNearBottomRef.current = nearBottom;
    if (nearBottom) {
      setHasNewMessages(false);
    }
  }

  function jumpToLatest() {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    isNearBottomRef.current = true;
    setHasNewMessages(false);
  }

  return (
    <div className="fb-chat-wrap">
      <div
        className="fb-chat-scroll"
        ref={scrollRef}
        onScroll={handleScroll}
        aria-label="Chuỗi tin nhắn trao đổi"
      >
        <div className="fb-chat-stream">
          {groups.map((group) => {
            const isMine = group.sender === viewer;
            const opponentName =
              group.sender === "admin" ? "Quản trị viên MediPay" : "Người dùng ẩn danh";

            return (
              <section
                key={group.id}
                className={`fb-msg-group ${isMine ? "is-mine" : "is-other"}`}
              >
                {!isMine ? (
                  <span className="fb-group-sender">{opponentName}</span>
                ) : null}

                <div className="fb-group-stack">
                  {group.entries.map(({ msg, index }, entryIdx) => {
                    const isEditing = editingMessageId === msg.message_id;
                    const showUserMenu = viewer === "user" && isMine;
                    const unanswered = !hasAdminReplyAfter(messages, index);
                    const canEdit = showUserMenu && unanswered;
                    const canDeleteMsg = showUserMenu && index > 0 && unanswered && Boolean(onDeleteMessage);
                    const canDeleteThread = showUserMenu && index === 0 && Boolean(onRequestDelete);
                    const hasMenu = canEdit || canDeleteMsg || canDeleteThread;

                    const totalInGroup = group.entries.length;
                    const posClass =
                      totalInGroup === 1
                        ? "is-single"
                        : entryIdx === 0
                          ? "is-top"
                          : entryIdx === totalInGroup - 1
                            ? "is-bottom"
                            : "is-mid";

                    if (isEditing && renderEditForm) {
                      return (
                        <div className="fb-edit-card" key={msg.message_id}>
                          {renderEditForm(msg)}
                        </div>
                      );
                    }

                    const menuOpen = openMenuId === msg.message_id;
                    return (
                      <div
                        key={msg.message_id}
                        className={`fb-msg-unit ${isMine ? "is-mine" : "is-other"}`}
                      >
                        <div className={`fb-bubble-row ${isMine ? "is-mine" : "is-other"}`}>
                          {hasMenu ? (
                            <div
                              className={`fb-bubble-more${menuOpen ? " is-open" : ""}`}
                              data-fb-menu-root="true"
                            >
                              <button
                                type="button"
                                className="fb-more-trigger"
                                aria-label="Tùy chọn tin nhắn"
                                aria-expanded={menuOpen}
                                aria-haspopup="menu"
                                onClick={() =>
                                  setOpenMenuId((prev) =>
                                    prev === msg.message_id ? "" : msg.message_id,
                                  )
                                }
                              >
                                ⋮
                              </button>
                              {menuOpen ? (
                                <div className="fb-more-menu" role="menu">
                                  {canEdit ? (
                                    <button
                                      type="button"
                                      role="menuitem"
                                      onClick={() => {
                                        setOpenMenuId("");
                                        onStartEdit?.(msg);
                                      }}
                                    >
                                      Chỉnh sửa
                                    </button>
                                  ) : null}
                                  {canDeleteMsg ? (
                                    <button
                                      type="button"
                                      role="menuitem"
                                      className="is-danger"
                                      onClick={() => {
                                        setOpenMenuId("");
                                        onDeleteMessage?.(msg);
                                      }}
                                    >
                                      Xóa tin nhắn
                                    </button>
                                  ) : null}
                                  {canDeleteThread ? (
                                    <button
                                      type="button"
                                      role="menuitem"
                                      className="is-danger"
                                      onClick={() => {
                                        setOpenMenuId("");
                                        onRequestDelete?.();
                                      }}
                                    >
                                      Xóa cuộc trao đổi
                                    </button>
                                  ) : null}
                                </div>
                              ) : null}
                            </div>
                          ) : null}

                          <div
                            className={`fb-bubble ${isMine ? "is-mine" : "is-other"} ${
                              msg.sender === "admin" ? "is-admin-tone" : "is-user-tone"
                            } ${posClass}`}
                          >
                            <p className="fb-bubble-text">{msg.content}</p>
                            {msg.edited_at ? (
                              <span className="fb-bubble-edited">Đã chỉnh sửa</span>
                            ) : null}
                          </div>
                        </div>

                        {msg.attachments.length > 0 ? (
                          <div className={`fb-bubble-attachments ${isMine ? "is-mine" : "is-other"}`}>
                            <FeedbackAttachmentChips
                              attachments={msg.attachments}
                              isAdmin={viewer === "admin"}
                            />
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>

                <span
                  className="fb-group-time"
                  title={formatFeedbackDateTime(group.lastCreatedAt)}
                >
                  {formatGroupTimestamp(group.lastCreatedAt)}
                </span>
              </section>
            );
          })}
        </div>
      </div>

      {hasNewMessages ? (
        <button
          type="button"
          className="fb-new-messages-btn"
          onClick={jumpToLatest}
        >
          Tin nhắn mới ↓
        </button>
      ) : null}
    </div>
  );
}
