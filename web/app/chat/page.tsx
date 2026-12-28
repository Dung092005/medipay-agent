"use client";

import { FormEvent, MouseEvent, useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import Image from "next/image";
import Link from "next/link";
import { useGSAP } from "@gsap/react";
import gsap from "gsap";

import {
  ChatCitation,
  ConversationSummary,
  deleteConversation,
  fetchConversations,
  fetchConversationTurns,
  sendChatMessageStream,
} from "../../lib/api";
import { useAuth } from "../../lib/auth-context";
import { AuthRoute } from "../../components/auth-route";

type ChatMessage = { role: "user" | "assistant"; content: string; id: string; citations?: ChatCitation[] };
type IconName = "arrow" | "book" | "chat" | "check" | "chevron" | "close" | "document" | "feedback" | "help" | "history" | "home" | "key" | "logout" | "menu" | "new" | "review" | "search" | "shield" | "sidebar" | "spark" | "trash" | "user";

const MAX_CACHED_CONVERSATIONS = 50;

function conversationsCacheKey(uid: string): string {
  return `medipay_conversations_v1:${uid}`;
}

function activeConversationKey(uid: string): string {
  return `medipay_active_conversation_v1:${uid}`;
}

function readCachedConversations(uid: string): ConversationSummary[] {
  if (typeof window === "undefined" || !uid) return [];
  try {
    const raw = window.localStorage.getItem(conversationsCacheKey(uid));
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (item): item is ConversationSummary =>
          Boolean(
            item &&
              typeof item === "object" &&
              typeof (item as ConversationSummary).conversation_id === "string" &&
              (item as ConversationSummary).conversation_id.length > 0,
          ),
      )
      .slice(0, MAX_CACHED_CONVERSATIONS);
  } catch {
    return [];
  }
}

function writeCachedConversations(uid: string, items: ConversationSummary[]): void {
  if (typeof window === "undefined" || !uid) return;
  try {
    window.localStorage.setItem(
      conversationsCacheKey(uid),
      JSON.stringify(items.slice(0, MAX_CACHED_CONVERSATIONS)),
    );
  } catch {
    // Ignore storage quota errors
  }
}

function readActiveConversationId(uid: string): string {
  if (typeof window === "undefined" || !uid) return "";
  try {
    return window.sessionStorage.getItem(activeConversationKey(uid)) ?? "";
  } catch {
    return "";
  }
}

function writeActiveConversationId(uid: string, conversationId: string): void {
  if (typeof window === "undefined" || !uid) return;
  try {
    if (conversationId) {
      window.sessionStorage.setItem(activeConversationKey(uid), conversationId);
    } else {
      window.sessionStorage.removeItem(activeConversationKey(uid));
    }
  } catch {
    // Ignore sessionStorage errors
  }
}

const topicCards = [
  {
    eyebrow: "Quyền lợi dài hạn",
    title: "BHYT 5 năm liên tục",
    description: "Điều kiện đủ 5 năm, vượt 6 tháng lương cơ sở và thủ tục miễn cùng chi trả.",
    question: "Quyền lợi BHYT 5 năm liên tục và điều kiện miễn cùng chi trả được tính như thế nào?",
    icon: "shield" as const,
    tone: "mint",
  },
  {
    eyebrow: "Mức đóng & hỗ trợ",
    title: "Mức đóng hộ gia đình",
    description: "Công thức giảm trừ thành viên hộ gia đình, HSSV và mức hỗ trợ ngân sách.",
    question: "Mức đóng BHYT hộ gia đình hiện nay và mức hỗ trợ từ ngân sách theo từng nhóm là bao nhiêu?",
    icon: "document" as const,
    tone: "sky",
  },
  {
    eyebrow: "Quy định mới 2026",
    title: "Thông tuyến & khám trái tuyến",
    description: "Mức hưởng nội trú, ngoại trú theo cấp KCB mới của Luật 51/2024/QH15.",
    question: "Mức hưởng BHYT khi đi khám trái tuyến theo Luật BHYT sửa đổi 51/2024/QH15 năm 2026 như thế nào?",
    icon: "arrow" as const,
    tone: "blue",
  },
  {
    eyebrow: "Địa phương · 63 tỉnh",
    title: "Chính sách BHYT Hà Nội",
    description: "Nghị quyết HĐND hỗ trợ mức đóng BHYT đặc thù và biểu giá dịch vụ tại Hà Nội.",
    question: "Chính sách hỗ trợ mức đóng BHYT của thành phố Hà Nội hiện hành áp dụng cho những đối tượng nào?",
    icon: "book" as const,
    tone: "amber",
  },
];

function splitAnswer(value: string) {
  const lines = value.trim().split(/\n+/).map((line) => line.trim()).filter(Boolean);
  const isDebugLine = (line: string) => {
    const normalized = line.replace(/[*_`]/g, "").trim();
    return /^(?:nguồn(?:\s+trích dẫn)?|sources?|citations?)\s*:/i.test(normalized)
      || /^evidence\s+(?:hiện\s+có|available)\b/i.test(normalized)
      || /^(?:căn cứ pháp lý|nguồn tham khảo|nguồn trích dẫn):?$/i.test(normalized);
  };
  const cleanLine = (line: string) => line
    .replace(/^#{1,4}\s+/, "")
    .replace(/^(?:[-*•]|\d+[.)])\s+/, "")
    .replace(/^\*\*(.+)\*\*:?$/, "$1")
    .trim();
  const contentLines = lines.map(cleanLine).filter((line) => line && !isDebugLine(line));
  return {
    summary: contentLines[0] ?? "",
    details: contentLines.slice(1).filter((line) => !/^(?:nội dung|chi tiết|điều kiện|quy định):?$/i.test(line)),
  };
}

function formatInlineMarkdown(value: string) {
  return value.split(/(\*\*[^*]+\*\*)/g).map((part, index) => part.startsWith("**") && part.endsWith("**") ? <strong key={`${part}-${index}`}>{part.slice(2, -2)}</strong> : part);
}

export default function HomePage() {
  const { user, signOut } = useAuth();
  const [question, setQuestion] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeConversationId, setActiveConversationId] = useState("");
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [loadingConversationId, setLoadingConversationId] = useState<string | null>(null);
  const [deletingConversationId, setDeletingConversationId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [streamStage, setStreamStage] = useState("started");
  const [error, setError] = useState("");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [logoutConfirmOpen, setLogoutConfirmOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [expandedCitationIds, setExpandedCitationIds] = useState<string[]>([]);
  const [activeMessageId, setActiveMessageId] = useState<string | null>(null);
  const streamRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const drawerRef = useRef<HTMLElement>(null);
  const drawerCloseRef = useRef<HTMLButtonElement>(null);
  const logoutDialogRef = useRef<HTMLDialogElement>(null);
  const drawerReturnFocusRef = useRef<HTMLElement | null>(null);
  const streamAbortRef = useRef<AbortController | null>(null);
  const historyAbortRef = useRef<AbortController | null>(null);
  const userInteractedRef = useRef(false);
  const restoredForUidRef = useRef("");
  const conversationIdRef = useRef("");
  const currentUid = user?.uid ?? "";
  const currentToken = user?.idToken ?? "";

  useEffect(() => {
    if (!conversationIdRef.current) {
      const initialId = crypto.randomUUID();
      conversationIdRef.current = initialId;
      setActiveConversationId(initialId);
    }
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const prefilled = params.get("q")?.trim();
    if (!prefilled) return;
    setQuestion(prefilled);
    window.history.replaceState(null, "", "/chat");
    window.setTimeout(() => inputRef.current?.focus(), 60);
  }, []);

  function toggleSidebar() {
    if (window.matchMedia("(max-width: 820px)").matches) {
      setSidebarCollapsed(false);
      setMobileMenuOpen((current) => !current);
    } else {
      setSidebarCollapsed((current) => !current);
    }
  }

  const activeMessage = messages.find((message) => message.id === activeMessageId && message.role === "assistant");
  const activeEvidence = (activeMessage?.citations ?? []).map((citation, index) => ({ ...citation, evidenceId: `${activeMessage?.id ?? "active"}-${index}` }));
  const latestCitationCount =
    (activeMessage ?? [...messages].reverse().find((message) => message.role === "assistant" && message.citations?.length))?.citations?.length ?? 0;

  const openConversation = useCallback(async (conversationId: string, uidOverride?: string) => {
    const uid = uidOverride ?? currentUid;
    if (!conversationId) return;
    userInteractedRef.current = true;
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    historyAbortRef.current?.abort();
    const controller = new AbortController();
    historyAbortRef.current = controller;

    conversationIdRef.current = conversationId;
    setActiveConversationId(conversationId);
    if (uid) writeActiveConversationId(uid, conversationId);
    setLoading(false);
    setLoadingConversationId(conversationId);
    setError("");
    setMessages([]);
    setActiveMessageId(null);
    setExpandedCitationIds([]);
    setEvidenceOpen(false);
    setMobileMenuOpen(false);

    try {
      const turns = await fetchConversationTurns(conversationId, 100, controller.signal);
      if (controller.signal.aborted || conversationIdRef.current !== conversationId) return;
      const hydrated: ChatMessage[] = [];
      for (const turn of turns) {
        if (turn.user_message) {
          hydrated.push({
            id: `user-${turn.turn_id}`,
            role: "user",
            content: turn.user_message,
          });
        }
        if (turn.assistant_response) {
          hydrated.push({
            id: `assistant-${turn.turn_id}`,
            role: "assistant",
            content: turn.assistant_response,
            citations: Array.isArray(turn.citations) ? turn.citations : [],
          });
        }
      }
      setMessages(hydrated);
    } catch (loadError) {
      if (controller.signal.aborted || (loadError instanceof DOMException && loadError.name === "AbortError")) return;
      if (conversationIdRef.current === conversationId) {
        setError(loadError instanceof Error ? loadError.message : "Không thể tải lại cuộc trò chuyện");
      }
    } finally {
      if (historyAbortRef.current === controller) {
        historyAbortRef.current = null;
      }
      setLoadingConversationId((current) => (current === conversationId ? null : current));
    }
  }, [currentUid]);

  useEffect(() => {
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    historyAbortRef.current?.abort();
    historyAbortRef.current = null;
    setLoading(false);
    setLoadingConversationId(null);
    setError("");
    setActiveMessageId(null);
    setExpandedCitationIds([]);
    setEvidenceOpen(false);

    if (!currentUid || !currentToken) {
      restoredForUidRef.current = "";
      userInteractedRef.current = false;
      setConversations([]);
      setHistoryLoaded(Boolean(currentUid));
      setMessages([]);
      const freshId = crypto.randomUUID();
      conversationIdRef.current = freshId;
      setActiveConversationId(freshId);
      return;
    }

    const uidChanged = restoredForUidRef.current !== currentUid;
    if (uidChanged) {
      userInteractedRef.current = false;
      setMessages([]);
      const cached = readCachedConversations(currentUid);
      setConversations(cached);
      setHistoryLoaded(cached.length > 0);
      const freshId = crypto.randomUUID();
      conversationIdRef.current = freshId;
      setActiveConversationId(freshId);
    }

    const controller = new AbortController();
    let cancelled = false;

    void fetchConversations(50, controller.signal)
      .then((serverItems) => {
        if (cancelled) return;
        setConversations(serverItems);
        setHistoryLoaded(true);
        writeCachedConversations(currentUid, serverItems);

        if (uidChanged) {
          restoredForUidRef.current = currentUid;
          const savedActiveId = readActiveConversationId(currentUid);
          if (
            savedActiveId &&
            !userInteractedRef.current &&
            serverItems.some((item) => item.conversation_id === savedActiveId)
          ) {
            void openConversation(savedActiveId, currentUid);
          } else if (savedActiveId && !serverItems.some((item) => item.conversation_id === savedActiveId)) {
            writeActiveConversationId(currentUid, "");
          }
        }
      })
      .catch((fetchError) => {
        if (cancelled || (fetchError instanceof DOMException && fetchError.name === "AbortError")) return;
        setHistoryLoaded(true);
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [currentUid, currentToken, openConversation]);

  function createNewChat() {
    userInteractedRef.current = true;
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    historyAbortRef.current?.abort();
    historyAbortRef.current = null;
    const nextId = crypto.randomUUID();
    conversationIdRef.current = nextId;
    setActiveConversationId(nextId);
    if (currentUid) writeActiveConversationId(currentUid, "");
    setLoading(false);
    setLoadingConversationId(null);
    setMessages([]);
    setQuestion("");
    setError("");
    setActiveMessageId(null);
    setExpandedCitationIds([]);
    setEvidenceOpen(false);
    setMobileMenuOpen(false);
    window.setTimeout(() => inputRef.current?.focus(), 40);
  }

  async function handleDeleteConversation(event: MouseEvent<HTMLButtonElement>, conversationId: string) {
    event.stopPropagation();
    if (!conversationId || deletingConversationId === conversationId) return;
    userInteractedRef.current = true;
    const previousList = conversations;
    const nextList = previousList.filter((item) => item.conversation_id !== conversationId);
    setDeletingConversationId(conversationId);
    setConversations(nextList);
    if (currentUid) writeCachedConversations(currentUid, nextList);

    if (conversationIdRef.current === conversationId) {
      createNewChat();
    }

    try {
      await deleteConversation(conversationId);
    } catch (deleteError) {
      setConversations(previousList);
      if (currentUid) writeCachedConversations(currentUid, previousList);
      setError(deleteError instanceof Error ? deleteError.message : "Không thể xóa đoạn chat");
    } finally {
      setDeletingConversationId((current) => (current === conversationId ? null : current));
    }
  }

  function openSources() {
    const sourceMessage = activeMessage ?? [...messages].reverse().find((message) => message.role === "assistant" && message.citations?.length);
    if (sourceMessage) setActiveMessageId(sourceMessage.id);
    setExpandedCitationIds([]);
    setEvidenceOpen(true);
  }

  useEffect(() => {
    streamRef.current?.scrollTo({ top: streamRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, loading]);

  useEffect(() => {
    const dialog = logoutDialogRef.current;
    if (!dialog) return;
    if (logoutConfirmOpen && !dialog.open) dialog.showModal();
    if (!logoutConfirmOpen && dialog.open) dialog.close();
  }, [logoutConfirmOpen]);

  useEffect(() => {
    if (!evidenceOpen) return;
    const previousOverflow = document.body.style.overflow;
    drawerReturnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    document.body.style.overflow = "hidden";
    drawerCloseRef.current?.focus();
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setEvidenceOpen(false);
      if (event.key !== "Tab") return;
      const focusable = drawerRef.current?.querySelectorAll<HTMLElement>('button:not([disabled]), a[href], input:not([disabled]), [tabindex]:not([tabindex="-1"])');
      if (!focusable?.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", closeOnEscape);
      drawerReturnFocusRef.current?.focus();
    };
  }, [evidenceOpen]);

  function chooseTopic(value: string) {
    setQuestion(value);
    setMobileMenuOpen(false);
    window.setTimeout(() => inputRef.current?.focus(), 40);
  }

  function toggleEvidenceDrawer(message: ChatMessage) {
    if (evidenceOpen && activeMessageId === message.id) {
      setEvidenceOpen(false);
      return;
    }
    setActiveMessageId(message.id);
    setExpandedCitationIds([]);
    setEvidenceOpen(true);
    if (evidenceOpen) window.setTimeout(() => drawerCloseRef.current?.focus(), 0);
  }

  async function submitQuestion(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const message = question.trim();
    if (!message || loading || loadingConversationId) return;
    userInteractedRef.current = true;
    const targetConversationId = conversationIdRef.current || crypto.randomUUID();
    conversationIdRef.current = targetConversationId;
    setActiveConversationId(targetConversationId);
    if (currentUid) writeActiveConversationId(currentUid, targetConversationId);

    const nowIso = new Date().toISOString();
    setConversations((current) => {
      const existing = current.find((item) => item.conversation_id === targetConversationId);
      const nextItem: ConversationSummary = existing
        ? { ...existing, updated_at: nowIso }
        : {
            conversation_id: targetConversationId,
            title: message.slice(0, 240),
            active_dataset_id: "",
            updated_at: nowIso,
          };
      const updated = [nextItem, ...current.filter((item) => item.conversation_id !== targetConversationId)].slice(
        0,
        MAX_CACHED_CONVERSATIONS,
      );
      if (currentUid) writeCachedConversations(currentUid, updated);
      return updated;
    });
    setHistoryLoaded(true);

    const userMessage: ChatMessage = { id: `user-${Date.now()}`, role: "user", content: message };
    setMessages((current) => [...current, userMessage]);
    setQuestion("");
    setError("");
    setLoading(true);
    setStreamStage("started");
    setActiveMessageId(null);
    setExpandedCitationIds([]);
    setEvidenceOpen(false);
    const controller = new AbortController();
    streamAbortRef.current = controller;
    try {
      const result = await sendChatMessageStream(
        message,
        (streamEvent) => {
          if (streamEvent.type === "status") setStreamStage(streamEvent.stage);
          if (streamEvent.type === "final") setStreamStage("verified");
        },
        {
          conversationId: targetConversationId,
          turnId: crypto.randomUUID(),
        },
        controller.signal,
      );
      if (conversationIdRef.current === targetConversationId) {
        setMessages((current) => [
          ...current,
          { id: `assistant-${Date.now()}`, role: "assistant", content: result.response, citations: result.citations },
        ]);
      }
      if (currentUid && currentToken) {
        void fetchConversations(50)
          .then((serverItems) => {
            setConversations(serverItems);
            writeCachedConversations(currentUid, serverItems);
          })
          .catch(() => {
            // Keep optimistic list if silent background refresh fails
          });
      }
    } catch (requestError) {
      if (!(requestError instanceof DOMException && requestError.name === "AbortError")) {
        if (conversationIdRef.current === targetConversationId) {
          setError(requestError instanceof Error ? requestError.message : "Không thể gửi câu hỏi");
        }
      }
    } finally {
      if (streamAbortRef.current === controller) {
        streamAbortRef.current = null;
        setLoading(false);
      }
    }
  }

  function cancelRequest() {
    streamAbortRef.current?.abort();
    setStreamStage("cancelled");
  }

  return (
    <AuthRoute>
    <main className={`bhyt-app${sidebarCollapsed ? " is-sidebar-collapsed" : ""}${mobileMenuOpen ? " is-mobile-sidebar-open" : ""}`}>
      <button className={`bhyt-mobile-backdrop${mobileMenuOpen ? " is-visible" : ""}`} type="button" aria-label="Đóng menu" tabIndex={mobileMenuOpen ? 0 : -1} onClick={() => setMobileMenuOpen(false)} />
      <button
        className="bhyt-mobile-menu-toggle"
        type="button"
        aria-label={mobileMenuOpen ? "Đóng thanh điều hướng" : "Mở thanh điều hướng"}
        aria-controls="bhyt-sidebar"
        aria-expanded={mobileMenuOpen}
        onClick={toggleSidebar}
      >
        <Icon name={mobileMenuOpen ? "close" : "sidebar"} />
      </button>

      <aside className="bhyt-app-rail" aria-label="Điều hướng ứng dụng">
        <nav>
          <Link className="bhyt-rail-item" href="/" aria-label="Trang giới thiệu" title="Trang giới thiệu"><Icon name="home" /></Link>
          <a className="bhyt-rail-item is-active" href="#main-chat" aria-label="Trợ lý tra cứu" title="Trợ lý tra cứu"><Icon name="chat" /></a>
          <Link className="bhyt-rail-item" href="/timeline" aria-label="Dòng thời gian pháp lý" title="Dòng thời gian pháp lý"><Icon name="history" /></Link>
          <Link className="bhyt-rail-item" href="/developers" aria-label="Lấy API Key" title="Lấy API Key"><Icon name="key" /></Link>
          <Link className="bhyt-rail-item" href="/feedback" aria-label="Hỏi đáp & góp ý" title="Hỏi đáp & góp ý"><Icon name="feedback" /></Link>
          {user?.role === "admin" ? (
            <Link className="bhyt-rail-item" href="/admin/review" aria-label="Cổng quản trị" title="Cổng quản trị"><Icon name="shield" /></Link>
          ) : null}
        </nav>
        <div className="bhyt-rail-account">
          <button
            className="bhyt-account-trigger"
            type="button"
            aria-label="Tài khoản"
            aria-haspopup="dialog"
            onClick={() => setLogoutConfirmOpen(true)}
          >
            {user?.photoURL ? (
              <Image src={user.photoURL} alt="" width={34} height={34} unoptimized className="bhyt-account-avatar" />
            ) : (
              <Image src="/brand/facebook-default-avatar.svg" alt="" width={34} height={34} className="bhyt-account-avatar" />
            )}
          </button>
        </div>
      </aside>

      <dialog
        ref={logoutDialogRef}
        className="bhyt-logout-dialog"
        aria-labelledby="logout-confirm-title"
        onClose={() => setLogoutConfirmOpen(false)}
        onClick={(event) => { if (event.target === event.currentTarget) event.currentTarget.close(); }}
      >
        <div className="bhyt-logout-dialog__content">
          <h2 id="logout-confirm-title">Bạn có muốn đăng xuất?</h2>
          <div className="bhyt-logout-dialog__actions">
            <button className="bhyt-logout-dialog__cancel" type="button" onClick={() => logoutDialogRef.current?.close()}>Hủy</button>
            <button className="bhyt-logout-dialog__confirm" type="button" onClick={() => { logoutDialogRef.current?.close(); void signOut(); }}>Đăng xuất</button>
          </div>
        </div>
      </dialog>

      <aside id="bhyt-sidebar" className={`bhyt-sidebar${mobileMenuOpen ? " is-mobile-open" : ""}`} aria-label="Điều hướng chính" aria-hidden={sidebarCollapsed}>
        <div className="bhyt-brand-row">
          <Link className="bhyt-brand" href="/" aria-label="MediPay - Về trang chủ">
            <img className="bhyt-brand-wordmark" src="/brand/medipay-wordmark.png" alt="" />
            <img className="bhyt-brand-mark-logo" src="/brand/medipay-mark.png" alt="" />
          </Link>
        </div>

        <button className="bhyt-new-chat-sidebar" type="button" onClick={createNewChat} disabled={loading}>
          <Icon name="new" />
          <span>Đoạn chat mới</span>
        </button>

        <div className="bhyt-sidebar-scroll">
          <section className="bhyt-sidebar-section" id="bhyt-sidebar-topics" aria-labelledby="bhyt-sidebar-topics-title">
            <h2 id="bhyt-sidebar-topics-title">Chủ đề BHYT</h2>
            <nav className="bhyt-sidebar-list" aria-label="Chủ đề tra cứu">
              {topicCards.map((item) => (
                <button className="bhyt-sidebar-list-item" key={item.title} type="button" title={item.title} onClick={() => chooseTopic(item.question)}>
                  <Icon name={item.icon} /><span>{item.title}</span>
                </button>
              ))}
            </nav>
          </section>

          <section className="bhyt-sidebar-section bhyt-sidebar-recents" id="bhyt-sidebar-recents" aria-labelledby="bhyt-sidebar-recents-title">
            <h2 id="bhyt-sidebar-recents-title">Gần đây</h2>
            {conversations.length ? (
              <nav className="bhyt-sidebar-list" aria-label="Cuộc trò chuyện gần đây">
                {conversations.map((item) => {
                  const title = item.title || "Cuộc trò chuyện";
                  const isActive = item.conversation_id === activeConversationId;
                  return (
                    <div className="bhyt-sidebar-history-row" key={item.conversation_id}>
                      <button
                        className={`bhyt-sidebar-list-item${isActive ? " is-active" : ""}`}
                        type="button"
                        title={title}
                        aria-current={isActive ? "page" : undefined}
                        onClick={() => void openConversation(item.conversation_id)}
                      >
                        <Icon name="chat" />
                        <span>{title}</span>
                      </button>
                      <button
                        className="bhyt-sidebar-delete-btn"
                        type="button"
                        aria-label={`Xóa đoạn chat: ${title}`}
                        title="Xóa đoạn chat"
                        disabled={deletingConversationId === item.conversation_id}
                        onClick={(event) => void handleDeleteConversation(event, item.conversation_id)}
                      >
                        <Icon name="trash" />
                      </button>
                    </div>
                  );
                })}
              </nav>
            ) : !historyLoaded ? (
              <p className="bhyt-sidebar-empty">Đang tải lịch sử...</p>
            ) : (
              <p className="bhyt-sidebar-empty">Câu hỏi đã tra cứu sẽ hiện ở đây.</p>
            )}
          </section>

          <section className="bhyt-sidebar-section" id="bhyt-sidebar-api" aria-labelledby="bhyt-sidebar-api-title">
            <h2 id="bhyt-sidebar-api-title">Công cụ</h2>
            <nav className="bhyt-sidebar-list" aria-label="Công cụ tra cứu và API">
              <Link className="bhyt-sidebar-list-item" href="/timeline" title="Tra cứu lịch sử sửa đổi và hiệu lực văn bản BHYT">
                <Icon name="history" /><span>Dòng thời gian pháp lý</span>
              </Link>
              <Link className="bhyt-sidebar-list-item" href="/developers" title="Tạo và quản lý API Key MediPay">
                <Icon name="key" /><span>Lấy API Key</span>
              </Link>
              <Link className="bhyt-sidebar-list-item" href="/feedback" title="Gửi câu hỏi hoặc góp ý ẩn danh tới quản trị viên">
                <Icon name="feedback" /><span>Hỏi đáp &amp; góp ý</span>
              </Link>
            </nav>
          </section>
        </div>

        <div className="bhyt-sidebar-footer">
          {user ? (
            <div className="bhyt-user-info">
              {user.photoURL ? <Image src={user.photoURL} alt="" width={32} height={32} unoptimized className="bhyt-user-avatar" /> : <Icon name="user" />}
              <span><strong>{user.displayName || user.email}</strong><small>{user.role === "admin" ? "Quản trị viên" : "Người dùng"}</small></span>
              <button type="button" className="bhyt-logout-btn" onClick={() => signOut()} title="Đăng xuất"><Icon name="logout" /></button>
            </div>
          ) : null}
          {user?.role === "admin" ? <Link className="bhyt-admin-link" href="/admin/review"><Icon name="shield" /><span>Cổng quản trị viên</span></Link> : null}
        </div>
      </aside>

      <button className="bhyt-sidebar-toggle" type="button" aria-label={sidebarCollapsed ? "Mở thanh điều hướng" : "Thu gọn thanh điều hướng"} aria-controls="bhyt-sidebar" onClick={toggleSidebar}>
        <Icon name="chevron" />
      </button>

      <section className="bhyt-workspace" id="main-chat">
        <header className="bhyt-chat-header">
          <div className="bhyt-mode-tabs" role="group" aria-label="Chế độ xem">
            <button className={!evidenceOpen ? "is-active" : ""} type="button" aria-pressed={!evidenceOpen} onClick={() => setEvidenceOpen(false)}>Chat</button>
            <button className={evidenceOpen ? "is-active" : ""} type="button" aria-pressed={evidenceOpen} onClick={openSources}>
              Nguồn
              {latestCitationCount > 0 ? <span className="bhyt-tab-count">{latestCitationCount}</span> : null}
            </button>
          </div>
          <span className="bhyt-header-badge" aria-label="Kho dữ liệu hoạt động">
            <i aria-hidden="true" />
            319 văn bản · GraphRAG
          </span>
        </header>

        <div className="bhyt-chat-viewport" ref={streamRef} aria-live="polite">
          {loadingConversationId ? (
            <div className="bhyt-empty-state">
              <div className="bhyt-history-loading">
                <div className="login-btn-spinner" />
                <span>Đang tải lại cuộc trò chuyện...</span>
              </div>
            </div>
          ) : messages.length || loading ? (
            <div className="bhyt-message-stream">
              {messages.map((message) => message.role === "user" ? (
                <div className="bhyt-message-row is-user" key={message.id}>
                  <div className="bhyt-user-bubble">{message.content}</div>
                </div>
              ) : (
                <AssistantMessage key={message.id} message={message} evidenceDrawerOpen={evidenceOpen && activeMessageId === message.id} onEvidenceToggle={toggleEvidenceDrawer} />
              ))}
              {loading ? <LoadingMessage stage={streamStage} onCancel={cancelRequest} /> : null}
              {error ? <div className="bhyt-error" role="alert">{error}</div> : null}
              {!loading && messages.some((message) => message.role === "assistant") ? (
                <section className="bhyt-follow-up" aria-labelledby="follow-up-title">
                  <div><p>Tiếp tục tìm hiểu</p><h3 id="follow-up-title">Một số câu hỏi liên quan</h3></div>
                  <div>{topicCards.slice(0, 3).map((item) => <button key={item.title} type="button" onClick={() => chooseTopic(item.question)}>{item.title}<Icon name="arrow" /></button>)}</div>
                </section>
              ) : null}
            </div>
          ) : (
            <div className="bhyt-empty-state">
              <div className="bhyt-empty-welcome">
                <span className="bhyt-welcome-pill">
                  <Icon name="shield" />
                  Hybrid GraphRAG · 319 văn bản BHYT hiện hành
                </span>
                <h1>Bạn muốn tra cứu quyền lợi BHYT nào?</h1>
                <p className="bhyt-welcome-subtitle">
                  Đặt câu hỏi bằng ngôn ngữ đời thường — mọi câu trả lời đều bám văn bản còn hiệu lực và cho phép mở nguồn gốc đối chiếu ngay.
                </p>
                {error ? <div className="bhyt-error" role="alert">{error}</div> : null}
                <div className="bhyt-empty-prompts">
                  {topicCards.map((item) => (
                    <button className="bhyt-prompt-card" key={item.title} type="button" onClick={() => chooseTopic(item.question)}>
                      <span className="bhyt-prompt-icon" aria-hidden="true"><Icon name={item.icon} /></span>
                      <span className="bhyt-prompt-copy">
                        <small>{item.eyebrow}</small>
                        <strong>{item.title}</strong>
                        <span>{item.description}</span>
                      </span>
                      <span className="bhyt-prompt-arrow" aria-hidden="true">↗</span>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          )}
        </div>

        <div className="bhyt-composer-dock">
          <form className="bhyt-composer" onSubmit={submitQuestion}>
            <Icon name="search" />
            <input ref={inputRef} aria-label="Nhập câu hỏi về bảo hiểm y tế" value={question} onChange={(event) => setQuestion(event.target.value)} placeholder="Hỏi về quyền lợi, mức đóng hoặc thủ tục BHYT..." disabled={loading} />
            <span className="bhyt-composer-hint">Enter</span>
            <button type={loading ? "button" : "submit"} aria-label={loading ? "Hủy tra cứu" : "Gửi câu hỏi"} onClick={loading ? cancelRequest : undefined} disabled={!loading && !question.trim()}>{loading ? "Hủy" : "Gửi câu hỏi"}<Icon name={loading ? "close" : "arrow"} /></button>
          </form>
          <p className="bhyt-composer-note">
            Thông tin tham khảo pháp luật BHYT · Bấm <strong>Nguồn</strong> dưới mỗi câu trả lời để đối chiếu văn bản gốc.
          </p>
        </div>
      </section>

      <button className={`bhyt-drawer-backdrop${evidenceOpen ? " is-visible" : ""}`} type="button" aria-label="Đóng nguồn trích dẫn" tabIndex={evidenceOpen ? 0 : -1} onClick={() => setEvidenceOpen(false)} />
      <aside ref={drawerRef} className={`bhyt-evidence-drawer${evidenceOpen ? " is-open" : ""}`} id="evidence-drawer" role="dialog" aria-modal="true" aria-hidden={!evidenceOpen} aria-labelledby="evidence-title">
        {evidenceOpen ? <>
          <div className="bhyt-drawer-header">
            <div><p>Nguồn kiểm chứng</p><h2 id="evidence-title">Văn bản liên quan</h2></div>
            <button ref={drawerCloseRef} type="button" aria-label="Đóng nguồn trích dẫn" onClick={() => setEvidenceOpen(false)}><Icon name="close" /></button>
          </div>
          <div className="bhyt-drawer-context"><Icon name="shield" /><p>{activeMessage ? `Có ${activeEvidence.length} nguồn được dùng cho câu trả lời đang chọn.` : "Nguồn trích dẫn sẽ xuất hiện sau khi bạn mở nguồn từ một câu trả lời."}</p></div>
          <div className="bhyt-evidence-list">
            {activeEvidence.length ? activeEvidence.map((citation) => (
              <CitationCard key={citation.evidenceId} citation={citation} expanded={expandedCitationIds.includes(citation.evidenceId)} onToggle={() => setExpandedCitationIds((current) => current.includes(citation.evidenceId) ? current.filter((id) => id !== citation.evidenceId) : [...current, citation.evidenceId])} />
            )) : <div className="bhyt-empty-evidence"><Icon name="document" /><p>Chưa có nguồn nào được chọn.</p><span>Mở nguồn ngay dưới câu trả lời của trợ lý để kiểm tra căn cứ.</span></div>}
          </div>
        </> : null}
      </aside>
    </main>
    </AuthRoute>
  );
}

function AssistantMessage({ message, evidenceDrawerOpen, onEvidenceToggle }: { message: ChatMessage; evidenceDrawerOpen: boolean; onEvidenceToggle: (message: ChatMessage) => void }) {
  const parsed = splitAnswer(message.content);
  const messageRef = useRef<HTMLDivElement>(null);

  useGSAP(() => {
    const media = gsap.matchMedia();
    media.add("(prefers-reduced-motion: no-preference)", () => {
      gsap.from(".bhyt-answer-tier", { opacity: 0, y: 22, duration: .55, stagger: .09, ease: "power3.out" });
    });
    return () => media.revert();
  }, { scope: messageRef });

  return (
    <div className="bhyt-message-row is-assistant" ref={messageRef}>
      <span className="bhyt-assistant-avatar" aria-hidden="true"><Icon name="spark" /></span>
      <div className="bhyt-assistant-message">
        <div className="bhyt-message-meta"><strong>Trợ lý BHYT</strong><span>Bảo hiểm y tế Việt Nam</span>{message.citations?.length ? <em><Icon name="shield" />Đã kiểm chứng</em> : null}</div>
        <div className="bhyt-assistant-content">
          <section className="bhyt-answer-tier bhyt-answer-callout" aria-label="Kết luận">
            <div className="bhyt-tier-heading"><span><Icon name="spark" /></span><p>Kết luận</p></div>
            <div>{formatInlineMarkdown(parsed.summary)}</div>
          </section>

          {parsed.details.length ? <section className="bhyt-answer-tier bhyt-rule-section" aria-label="Điều kiện và quy định">
            <div className="bhyt-tier-heading"><span><Icon name="book" /></span><p>Điều kiện và quy định</p></div>
            <ul>{parsed.details.map((detail, index) => <li key={`${detail}-${index}`}><span><Icon name="check" /></span><p>{formatInlineMarkdown(detail)}</p></li>)}</ul>
          </section> : null}

          {message.citations?.length ? <section className="bhyt-answer-tier bhyt-legal-section" aria-label="Căn cứ pháp lý">
            <div className="bhyt-tier-heading"><span><Icon name="document" /></span><p>Căn cứ pháp lý</p></div>
            <button className="bhyt-evidence-summary-button" type="button" aria-expanded={evidenceDrawerOpen} aria-controls="evidence-drawer" onClick={() => onEvidenceToggle(message)}><Icon name="book" /><span><strong>{message.citations.length}</strong> căn cứ pháp lý trích dẫn</span><Icon name="chevron" /></button>
          </section> : null}
        </div>
      </div>
    </div>
  );
}

function LoadingMessage({ stage, onCancel }: { stage: string; onCancel: () => void }) {
  const labels: Record<string, string> = {
    started: "Đang khởi động truy vấn...",
    retrieve_vectors: "Đang tìm văn bản liên quan...",
    expand_graph: "Đang duyệt đồ thị quan hệ Neo4j...",
    rerank: "Đang xếp hạng theo thứ bậc hiệu lực...",
    assemble_context: "Đang tổng hợp căn cứ...",
    verify_evidence: "Đang kiểm tra nguồn...",
    generate: "Đang soạn câu trả lời...",
    guardrail: "Đang kiểm tra độ chính xác...",
    verified: "Đã kiểm chứng câu trả lời.",
    cancelled: "Đã hủy truy vấn.",
  };
  return <div className="bhyt-message-row is-assistant"><span className="bhyt-assistant-avatar" aria-hidden="true"><Icon name="spark" /></span><div className="bhyt-assistant-message"><div className="bhyt-message-meta"><strong>Trợ lý BHYT</strong><span>Đang tra cứu</span></div><div className="bhyt-typing"><span /><span /><span /><p>{labels[stage] ?? labels.started}</p><button type="button" onClick={onCancel}>Hủy</button></div></div></div>;
}

function CitationCard({ citation, expanded, onToggle }: { citation: ChatCitation & { evidenceId: string }; expanded: boolean; onToggle: () => void }) {
  return (
    <article className={`bhyt-evidence-card${expanded ? " is-expanded" : ""}`}>
      <button type="button" onClick={onToggle} aria-expanded={expanded} aria-controls={`evidence-${citation.evidenceId}`}>
        <span className="bhyt-evidence-icon"><Icon name="document" /></span>
        <span className="bhyt-evidence-copy"><small>{citation.document_number || "Nguồn pháp lý"}</small><strong>{citation.title || "Văn bản nguồn"}</strong><span>{citation.quote}</span></span>
        <span className="bhyt-evidence-chevron"><Icon name="chevron" /></span>
      </button>
      {expanded ? <div className="bhyt-evidence-content" id={`evidence-${citation.evidenceId}`}><p>{citation.quote}</p>{citation.section_title ? <strong>{citation.section_title}</strong> : null}{citation.source_url ? <a href={citation.source_url} target="_blank" rel="noreferrer">Mở nguồn chính thức</a> : null}</div> : null}
    </article>
  );
}

function Icon({ name }: { name: IconName }) {
  const paths: Record<IconName, ReactNode> = {
    arrow: <><path d="M5 12h14"/><path d="m13 6 6 6-6 6"/></>,
    book: <><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H11v16H6.5A2.5 2.5 0 0 0 4 21.5z"/><path d="M20 5.5A2.5 2.5 0 0 0 17.5 3H13v16h4.5a2.5 2.5 0 0 1 2.5 2.5z"/></>,
    chat: <><path d="M21 12a8 8 0 0 1-8 8H6l-4 2 1.5-4A9 9 0 1 1 21 12Z"/><path d="M8 12h.01M12 12h.01M16 12h.01"/></>,
    check: <path d="m5 12 4 4L19 6"/>,
    chevron: <path d="m9 18 6-6-6-6"/>,
    close: <><path d="m6 6 12 12"/><path d="M18 6 6 18"/></>,
    document: <><path d="M6 2h8l4 4v16H6z"/><path d="M14 2v5h5M9 12h6M9 16h6"/></>,
    feedback: <><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><path d="M9 10h6M12 7v6"/></>,
    help: <><circle cx="12" cy="12" r="9"/><path d="M9.7 9a2.5 2.5 0 1 1 3.4 2.3c-.8.4-1.1.9-1.1 1.7M12 17h.01"/></>,
    history: <><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/></>,
    home: <><path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/></>,
    key: <><circle cx="8" cy="15" r="4"/><path d="m11 12 9-9m-3 3 3 3m-6 0 3 3"/></>,
    logout: <><path d="M10 5H5v14h5M14 8l4 4-4 4M8 12h10"/></>,
    menu: <><path d="M4 7h16M4 12h16M4 17h16"/></>,
    new: <><path d="M12 5v14M5 12h14"/></>,
    review: <><path d="M5 3h14v18H5z"/><path d="M9 8h6M9 12h6M9 16h4"/></>,
    search: <><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></>,
    shield: <><path d="M12 2 20 5v6c0 5-3.4 9-8 11-4.6-2-8-6-8-11V5z"/><path d="m9 12 2 2 4-5"/></>,
    sidebar: <><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/></>,
    spark: <><path d="M12 2c.6 5 2 7.4 7 8-5 .6-6.4 3-7 8-.6-5-2-7.4-7-8 5-.6 6.4-3 7-8Z"/><path d="M19 16c.2 1.7.8 2.8 2.5 3-1.7.2-2.3 1.3-2.5 3-.2-1.7-.8-2.8-2.5-3 1.7-.2 2.3-1.3 2.5-3Z"/></>,
    trash: <><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6M14 11v6"/></>,
    user: <><circle cx="12" cy="8" r="3"/><path d="M5 21a7 7 0 0 1 14 0"/></>,
  };
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{paths[name]}</svg>;
}

