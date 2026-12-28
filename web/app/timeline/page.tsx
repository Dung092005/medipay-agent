"use client";

import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  fetchLegalTimeline,
  fetchTimelineDocumentPreview,
  fetchTimelineSuggestions,
  type LegalTier,
  type LegalTimelineResponse,
  type TimelineDocumentItem,
  type TimelineDocumentPreviewResponse,
  type TimelineRelationCategory,
  type TimelineState,
  type TimelineSuggestItem,
} from "../../lib/api";
import { useAuth } from "../../lib/auth-context";
import "./timeline.css";

const STATE_LABELS: Record<TimelineState, string> = {
  effective: "Đang có hiệu lực",
  not_yet_effective: "Chưa có hiệu lực",
  expired: "Đã hết hiệu lực",
  unknown: "Chưa rõ hiệu lực",
};

const TIER_LABELS: Record<LegalTier, string> = {
  law: "Luật",
  decree: "Nghị định",
  circular: "Thông tư",
  decision: "Quyết định",
  local: "Địa phương",
};

const DEMO_HUBS = [
  {
    doc: "Luật số 51/2024/QH15",
    badge: "40 liên kết",
    desc: "Luật BHYT sửa đổi 2024 — xem chuỗi nghị định, thông tư hướng dẫn có hiệu lực từ 01/07/2025.",
  },
  {
    doc: "188/2025/NĐ-CP",
    badge: "50 liên kết",
    desc: "Nghị định trung tâm hướng dẫn Luật BHYT — kết nối dày đặc nhất trong kho tri thức Neo4j.",
  },
  {
    doc: "19/2025/NQ-HĐND",
    badge: "Có sửa đổi 2026",
    desc: "Nghị quyết hỗ trợ BHYT Hà Nội — hiển thị cảnh báo sửa đổi bởi 17/2026/NQ-HĐND.",
  },
  {
    doc: "818/2025/NQ-HĐND",
    badge: "Tạm ngưng 3 NQ cũ",
    desc: "Thử đổi ngày đối chiếu từ 01/07/2025 sang hôm nay để thấy trạng thái hiệu lực thay đổi sống động.",
  },
];

const DATE_PRESETS = [
  { label: "Hôm nay", getValue: () => todayIso() },
  { label: "01/07/2025 · Luật mới", getValue: () => "2025-07-01" },
  { label: "01/01/2024 · Trước sửa đổi", getValue: () => "2024-01-01" },
];

type FilterKey = "core" | "all" | TimelineRelationCategory;

function todayIso(): string {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function formatDisplayDate(raw: string): string {
  const cleaned = (raw || "").trim();
  if (!cleaned) return "Chưa cập nhật";
  const isoMatch = /^(\d{4})-(\d{2})-(\d{2})/.exec(cleaned);
  if (isoMatch) return `${isoMatch[3]}/${isoMatch[2]}/${isoMatch[1]}`;
  return cleaned;
}

function extractYear(effectiveFrom: string, issueDate: string): string {
  for (const val of [effectiveFrom, issueDate]) {
    const cleaned = (val || "").trim();
    const iso = /^(\d{4})/.exec(cleaned);
    if (iso) return iso[1];
    const vn = /(\d{4})$/.exec(cleaned);
    if (vn) return vn[1];
  }
  return "—";
}

function askAiUrl(docNumber: string, title: string, extraPrompt?: string): string {
  const label = docNumber || title || "văn bản BHYT này";
  const q = extraPrompt || `Tóm tắt điểm chính và hiệu lực hiện hành của ${label}.`;
  return `/chat?q=${encodeURIComponent(q)}`;
}

export default function TimelinePage() {
  const { user } = useAuth();
  const [query, setQuery] = useState("");
  const [activeDocQuery, setActiveDocQuery] = useState("");
  const [asOf, setAsOf] = useState(todayIso);
  const [hops, setHops] = useState<1 | 2>(1);
  const [suggestions, setSuggestions] = useState<TimelineSuggestItem[]>([]);
  const [suggestOpen, setSuggestOpen] = useState(false);
  const [timeline, setTimeline] = useState<LegalTimelineResponse | null>(null);
  const [filterCat, setFilterCat] = useState<FilterKey>("all");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [previewDocId, setPreviewDocId] = useState<string | null>(null);
  const [previewData, setPreviewData] = useState<TimelineDocumentPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");

  const suggestBoxRef = useRef<HTMLDivElement>(null);
  const timelineAbortRef = useRef<AbortController | null>(null);
  const previewAbortRef = useRef<AbortController | null>(null);

  const loadTimeline = useCallback(
    async (docInput: string, targetDate: string, targetHops: 1 | 2) => {
      const cleaned = docInput.trim();
      if (!cleaned) return;
      timelineAbortRef.current?.abort();
      const controller = new AbortController();
      timelineAbortRef.current = controller;

      setLoading(true);
      setError("");
      setSuggestOpen(false);
      setActiveDocQuery(cleaned);
      setFilterCat("core");

      try {
        const result = await fetchLegalTimeline(cleaned, targetDate || undefined, targetHops, controller.signal);
        if (controller.signal.aborted) return;
        setTimeline(result);
        setQuery(result.query_document.so_ky_hieu || result.query_document.title || cleaned);
        const hasCoreChanges = result.documents.some(
          (d) =>
            !d.is_query &&
            (d.relation_category === "amend" ||
              d.relation_category === "repeal" ||
              d.relation_category === "guide"),
        );
        setFilterCat(hasCoreChanges ? "core" : "all");
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setTimeline(null);
        setError(err instanceof Error ? err.message : "Không thể dựng dòng thời gian pháp lý");
      } finally {
        if (timelineAbortRef.current === controller) {
          setLoading(false);
        }
      }
    },
    [],
  );

  const openPreview = useCallback(async (docId: string) => {
    if (!docId) return;
    previewAbortRef.current?.abort();
    const controller = new AbortController();
    previewAbortRef.current = controller;

    setPreviewDocId(docId);
    setPreviewData(null);
    setPreviewError("");
    setPreviewLoading(true);

    try {
      const data = await fetchTimelineDocumentPreview(docId, controller.signal);
      if (controller.signal.aborted) return;
      setPreviewData(data);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setPreviewError(err instanceof Error ? err.message : "Không thể đọc trích đoạn văn bản");
    } finally {
      if (previewAbortRef.current === controller) {
        setPreviewLoading(false);
      }
    }
  }, []);

  const closePreview = useCallback(() => {
    previewAbortRef.current?.abort();
    setPreviewDocId(null);
    setPreviewData(null);
    setPreviewError("");
    setPreviewLoading(false);
  }, []);

  // Read optional ?doc= & ?as_of= from URL on mount (safe for static prerender).
  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const urlDoc = params.get("doc")?.trim();
    const urlAsOf = params.get("as_of")?.trim();
    const nextDate = urlAsOf && /^\d{4}-\d{2}-\d{2}$/.test(urlAsOf) ? urlAsOf : todayIso();
    if (urlAsOf && /^\d{4}-\d{2}-\d{2}$/.test(urlAsOf)) setAsOf(urlAsOf);
    if (urlDoc) {
      setQuery(urlDoc);
      void loadTimeline(urlDoc, nextDate, 1);
    }
  }, [loadTimeline]);

  // Debounced autocomplete suggestions.
  useEffect(() => {
    if (!suggestOpen) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void fetchTimelineSuggestions(query, 10, controller.signal)
        .then((res) => {
          if (!controller.signal.aborted) setSuggestions(res.items);
        })
        .catch(() => {
          if (!controller.signal.aborted) setSuggestions([]);
        });
    }, 220);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, suggestOpen]);

  // Close autocomplete dropdown on outside click.
  useEffect(() => {
    const onPointerDown = (event: MouseEvent) => {
      if (suggestBoxRef.current && !suggestBoxRef.current.contains(event.target as Node)) {
        setSuggestOpen(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    return () => window.removeEventListener("mousedown", onPointerDown);
  }, []);

  // Escape closes preview drawer.
  useEffect(() => {
    if (!previewDocId) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") closePreview();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [previewDocId, closePreview]);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void loadTimeline(query, asOf, hops);
  }

  function handleDateChange(nextDate: string) {
    setAsOf(nextDate);
    if (activeDocQuery && nextDate) {
      void loadTimeline(activeDocQuery, nextDate, hops);
    }
  }

  function handleHopsChange(nextHops: 1 | 2) {
    setHops(nextHops);
    if (activeDocQuery) {
      void loadTimeline(activeDocQuery, asOf, nextHops);
    }
  }

  const docCounts = useMemo(() => {
    if (!timeline) {
      return { core: 0, all: 0, amend: 0, repeal: 0, guide: 0, reference: 0 };
    }
    const docs = timeline.documents;
    return {
      core: docs.filter(
        (d) =>
          d.is_query ||
          d.relation_category === "amend" ||
          d.relation_category === "repeal" ||
          d.relation_category === "guide",
      ).length,
      all: docs.length,
      amend: docs.filter((d) => d.relation_category === "amend").length,
      repeal: docs.filter((d) => d.relation_category === "repeal").length,
      guide: docs.filter((d) => d.relation_category === "guide").length,
      reference: docs.filter((d) => d.relation_category === "reference").length,
    };
  }, [timeline]);

  const filteredDocuments = useMemo<TimelineDocumentItem[]>(() => {
    if (!timeline) return [];
    if (filterCat === "all") return timeline.documents;
    if (filterCat === "core") {
      return timeline.documents.filter(
        (d) =>
          d.is_query ||
          d.relation_category === "amend" ||
          d.relation_category === "repeal" ||
          d.relation_category === "guide",
      );
    }
    return timeline.documents.filter((d) => d.is_query || d.relation_category === filterCat);
  }, [timeline, filterCat]);

  const hasRepealAlert = Boolean(timeline?.alerts.some((a) => a.category === "repeal"));

  return (
    <div className="tl-shell">
      <aside className="tl-rail" aria-label="Điều hướng ứng dụng">
        <nav>
          <Link className="tl-rail-item" href="/" aria-label="Trang chủ" title="Trang chủ">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" /></svg>
          </Link>
          <Link className="tl-rail-item" href="/chat" aria-label="Trợ lý Chat" title="Trợ lý Chat">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M21 12a8 8 0 0 1-8 8H6l-4 2 1.5-4A9 9 0 1 1 21 12Z" /><path d="M8 12h.01M12 12h.01M16 12h.01" /></svg>
          </Link>
          <Link className="tl-rail-item is-active" href="/timeline" aria-label="Dòng thời gian pháp lý" title="Dòng thời gian pháp lý">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5M12 7v5l3 2" /></svg>
          </Link>
          <Link className="tl-rail-item" href="/developers" aria-label="Lấy API Key" title="Lấy API Key">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="8" cy="15" r="4" /><path d="m11 12 9-9m-3 3 3 3m-6 0 3 3" /></svg>
          </Link>
          <Link className="tl-rail-item" href="/feedback" aria-label="Hỏi đáp & góp ý" title="Hỏi đáp & góp ý">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /><path d="M9 10h6M12 7v6" /></svg>
          </Link>
          {user?.role === "admin" ? (
            <Link className="tl-rail-item" href="/admin/review" aria-label="Cổng quản trị" title="Cổng quản trị">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 2 20 5v6c0 5-3.4 9-8 11-4.6-2-8-6-8-11V5z" /><path d="m9 12 2 2 4-5" /></svg>
            </Link>
          ) : null}
        </nav>
      </aside>

      <div>
        <div className="tl-mobile-bar">
          <Link href="/">← Trang chủ</Link>
          <Link href="/chat">Trợ lý Chat →</Link>
        </div>

        <main className="tl-main">
          <header className="tl-header">
            <div>
              <p className="tl-eyebrow">Tra cứu hiệu lực &amp; Đồ thị pháp lý</p>
              <h1>Dòng thời gian pháp lý BHYT</h1>
              <p className="tl-subtitle">
                Nhập số hiệu hoặc tên văn bản để kiểm tra trạng thái hiệu lực tại bất kỳ ngày nào, theo dõi lịch sử sửa đổi / tạm ngưng và đối chiếu chuỗi quan hệ trên Neo4j.
              </p>
            </div>
            <Link className="tl-header-cta" href="/chat">Mở trợ lý Chat →</Link>
          </header>

          <section className="tl-search-card" aria-label="Tìm kiếm dòng thời gian văn bản">
            <form className="tl-search-form" onSubmit={handleSubmit}>
              <div className="tl-field" ref={suggestBoxRef}>
                <label htmlFor="tl-doc-input">Số hiệu hoặc tên văn bản</label>
                <div className="tl-input-wrap">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></svg>
                  <input
                    id="tl-doc-input"
                    type="text"
                    autoComplete="off"
                    value={query}
                    onFocus={() => setSuggestOpen(true)}
                    onChange={(event) => {
                      setQuery(event.target.value);
                      setSuggestOpen(true);
                    }}
                    placeholder="Ví dụ: 51/2024/QH15, 188/2025/NĐ-CP, Hà Nội..."
                  />
                </div>
                {suggestOpen && suggestions.length > 0 ? (
                  <ul className="tl-suggest-menu" role="listbox" aria-label="Gợi ý văn bản">
                    {suggestions.map((item) => (
                      <li key={item.doc_id}>
                        <button
                          className="tl-suggest-item"
                          type="button"
                          onClick={() => void loadTimeline(item.doc_id, asOf, hops)}
                        >
                          <span className="tl-suggest-top">
                            <strong>{item.so_ky_hieu || item.doc_id}</strong>
                            <span className={`tl-tier-tag ${item.tier}`}>{TIER_LABELS[item.tier]}</span>
                            <span className="tl-suggest-meta">
                              {item.effective_from ? `HL: ${formatDisplayDate(item.effective_from)}` : ""}
                              {item.degree > 0 ? ` · ${item.degree} liên kết` : ""}
                            </span>
                          </span>
                          <span className="tl-suggest-title">{item.title}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>

              <div className="tl-field">
                <label htmlFor="tl-date-input">Ngày đối chiếu</label>
                <input
                  id="tl-date-input"
                  className="tl-date-input"
                  type="date"
                  value={asOf}
                  onChange={(event) => handleDateChange(event.target.value)}
                />
              </div>

              <div className="tl-field">
                <label>Độ sâu đồ thị</label>
                <div className="tl-hops-toggle" role="group" aria-label="Độ sâu liên kết">
                  <button type="button" className={hops === 1 ? "is-active" : ""} onClick={() => handleHopsChange(1)}>1 cấp</button>
                  <button type="button" className={hops === 2 ? "is-active" : ""} onClick={() => handleHopsChange(2)}>2 cấp</button>
                </div>
              </div>

              <button className="tl-submit-btn" type="submit" disabled={loading || !query.trim()}>
                {loading ? "Đang tải..." : "Xem dòng thời gian →"}
              </button>
            </form>

            <div className="tl-controls-row">
              <div className="tl-chip-group">
                <span className="tl-chip-label">Gợi ý nhanh:</span>
                {DEMO_HUBS.map((hub) => (
                  <button
                    key={hub.doc}
                    type="button"
                    className={`tl-chip${activeDocQuery === hub.doc ? " is-active" : ""}`}
                    onClick={() => void loadTimeline(hub.doc, asOf, hops)}
                  >
                    {hub.doc}
                  </button>
                ))}
              </div>

              <div className="tl-chip-group">
                <span className="tl-chip-label">Mốc ngày:</span>
                {DATE_PRESETS.map((preset) => {
                  const val = preset.getValue();
                  return (
                    <button
                      key={preset.label}
                      type="button"
                      className={`tl-chip${asOf === val ? " is-active" : ""}`}
                      onClick={() => handleDateChange(val)}
                    >
                      {preset.label}
                    </button>
                  );
                })}
              </div>
            </div>
          </section>

          {error ? <p className="tl-error" role="alert">{error}</p> : null}

          {loading ? (
            <div className="tl-loading" role="status">
              <span className="tl-spinner" aria-hidden="true" />
              Đang đối chiếu hiệu lực trên PostgreSQL và quan hệ Neo4j...
            </div>
          ) : null}

          {!loading && !timeline ? (
            <section className="tl-start-section" aria-label="Văn bản trọng tâm gợi ý">
              <p className="tl-start-heading">Chọn nhanh một văn bản trọng tâm để khám phá dòng thời gian pháp lý:</p>
              <div className="tl-hub-grid">
                {DEMO_HUBS.map((hub) => (
                  <button
                    key={hub.doc}
                    type="button"
                    className="tl-hub-card"
                    onClick={() => void loadTimeline(hub.doc, asOf, hops)}
                  >
                    <span className="tl-hub-top">
                      <strong>{hub.doc}</strong>
                      <span className="tl-hub-badge">{hub.badge}</span>
                    </span>
                    <p>{hub.desc}</p>
                  </button>
                ))}
              </div>
            </section>
          ) : null}

          {!loading && timeline ? (
            <div className="tl-result">
              {timeline.degraded ? (
                <p className="tl-warning" role="status">
                  Đồ thị quan hệ Neo4j đang tạm gián đoạn. Metadata chính thức từ PostgreSQL vẫn được hiển thị đầy đủ.
                </p>
              ) : null}

              {timeline.alerts.length > 0 ? (
                <section className={`tl-alert-banner${hasRepealAlert ? " has-repeal" : ""}`} aria-label="Cảnh báo thay đổi hiệu lực">
                  <h2>
                    {hasRepealAlert ? "Cảnh báo tạm ngưng / thay thế hiệu lực" : "Văn bản này đã có quy định sửa đổi, bổ sung"}
                  </h2>
                  <div className="tl-alert-list">
                    {timeline.alerts.map((alert, idx) => (
                      <div className="tl-alert-item" key={`${alert.actor_doc_id}-${alert.relation}-${idx}`}>
                        <div className="tl-alert-copy">
                          <strong>{alert.actor_number || alert.actor_doc_id}</strong>{" "}
                          <span className={`tl-rel-pill ${alert.category}`}>{alert.relation}</span>{" "}
                          <span className={`tl-state-pill ${alert.state_at_date}`}>{STATE_LABELS[alert.state_at_date]}</span>
                          <p>
                            {alert.actor_title}
                            {alert.effective_from ? ` · Hiệu lực: ${formatDisplayDate(alert.effective_from)}` : ""}
                          </p>
                        </div>
                        <div className="tl-alert-actions">
                          <button
                            type="button"
                            className="tl-mini-btn"
                            onClick={() => void loadTimeline(alert.actor_doc_id, asOf, hops)}
                          >
                            Xem văn bản mới →
                          </button>
                          <Link
                            className="tl-mini-btn"
                            href={askAiUrl(
                              alert.actor_number,
                              alert.actor_title,
                              `So sánh và nêu điểm mới khi ${alert.actor_number || alert.actor_title} ${alert.relation.toLowerCase()} ${timeline.query_document.so_ky_hieu || timeline.query_document.title}.`,
                            )}
                          >
                            Hỏi AI điểm thay đổi ↗
                          </Link>
                        </div>
                      </div>
                    ))}
                  </div>
                </section>
              ) : null}

              <section className="tl-hero-doc" aria-label="Văn bản đang đối chiếu">
                <div className="tl-hero-top">
                  <div>
                    <div className="tl-hero-badges">
                      <span className={`tl-tier-tag ${timeline.query_document.tier}`}>{TIER_LABELS[timeline.query_document.tier]}</span>
                      <span className="tl-rel-pill self">Văn bản đang xem</span>
                      <span className="tl-suggest-meta">{timeline.query_document.degree} liên kết đã duyệt</span>
                    </div>
                    <h2>{timeline.query_document.so_ky_hieu || timeline.query_document.doc_id}</h2>
                    <p className="tl-hero-title">{timeline.query_document.title}</p>
                  </div>
                  <span className={`tl-state-pill ${timeline.query_document.state_at_date}`}>
                    {STATE_LABELS[timeline.query_document.state_at_date]}
                  </span>
                </div>

                <dl className="tl-meta-grid">
                  <div className="tl-meta-cell">
                    <dt>Ban hành</dt>
                    <dd>{formatDisplayDate(timeline.query_document.issue_date)}</dd>
                  </div>
                  <div className="tl-meta-cell">
                    <dt>Có hiệu lực từ</dt>
                    <dd>{formatDisplayDate(timeline.query_document.effective_from)}</dd>
                  </div>
                  <div className="tl-meta-cell">
                    <dt>Hết hiệu lực</dt>
                    <dd>{timeline.query_document.effective_to ? formatDisplayDate(timeline.query_document.effective_to) : "Không thời hạn"}</dd>
                  </div>
                  <div className="tl-meta-cell">
                    <dt>Cơ quan · Phạm vi</dt>
                    <dd>{timeline.query_document.issuing_body || timeline.query_document.pham_vi || "Chưa cập nhật"}</dd>
                  </div>
                </dl>

                <div className="tl-action-row">
                  <Link
                    className="tl-btn-teal"
                    href={askAiUrl(timeline.query_document.so_ky_hieu, timeline.query_document.title)}
                  >
                    Hỏi AI phân tích văn bản này ↗
                  </Link>
                  <button
                    type="button"
                    className="tl-btn-soft"
                    onClick={() => void openPreview(timeline.query_document.doc_id)}
                  >
                    Đọc trích đoạn
                  </button>
                  {timeline.query_document.source_url ? (
                    <a
                      className="tl-btn-soft"
                      href={timeline.query_document.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      Mở nguồn VBPL ↗
                    </a>
                  ) : null}
                </div>
              </section>

              <section className="tl-section-card" aria-label="Trục dòng thời gian pháp lý">
                <div className="tl-section-head">
                  <div>
                    <h3>Chuỗi văn bản liên quan &amp; lịch sử thay đổi ({filteredDocuments.length}/{docCounts.all})</h3>
                    <p>Đối chiếu tại ngày {formatDisplayDate(timeline.as_of)} · Mặc định ưu tiên văn bản sửa đổi, tạm ngưng và hướng dẫn trực tiếp; chọn «Tất cả» để xem thêm văn bản viện dẫn / căn cứ.</p>
                  </div>
                  <div className="tl-filter-row" role="group" aria-label="Lọc loại quan hệ">
                    {(
                      [
                        ["core", `Trọng tâm · Sửa đổi & Hướng dẫn (${docCounts.core})`],
                        ["amend", `Sửa đổi (${docCounts.amend})`],
                        ["repeal", `Tạm ngưng / Thay thế (${docCounts.repeal})`],
                        ["guide", `Hướng dẫn (${docCounts.guide})`],
                        ["reference", `Căn cứ / Dẫn chiếu (${docCounts.reference})`],
                        ["all", `Tất cả (${docCounts.all})`],
                      ] as Array<[FilterKey, string]>
                    ).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        className={`tl-chip${filterCat === key ? " is-active" : ""}`}
                        onClick={() => setFilterCat(key)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>

                {filteredDocuments.length > 0 ? (
                  <ol className="tl-track">
                    {filteredDocuments.map((doc) => (
                      <li className="tl-node" key={doc.doc_id}>
                        <span className="tl-node-year">{extractYear(doc.effective_from, doc.issue_date)}</span>
                        <span className="tl-node-dot-wrap" aria-hidden="true">
                          <span className={`tl-node-dot ${doc.relation_category}`} />
                        </span>
                        <article className={`tl-node-card${doc.is_query ? " is-query" : ""}`}>
                          <div className="tl-node-top">
                            <div className="tl-node-id">
                              <strong>{doc.so_ky_hieu || doc.doc_id}</strong>
                              <span className={`tl-tier-tag ${doc.tier}`}>{TIER_LABELS[doc.tier]}</span>
                              <span className={`tl-rel-pill ${doc.relation_category}`}>
                                {doc.is_query ? "Văn bản đang xem" : doc.relation_to_query}
                              </span>
                            </div>
                            <span className={`tl-state-pill ${doc.state_at_date}`}>{STATE_LABELS[doc.state_at_date]}</span>
                          </div>
                          <p className="tl-node-title">{doc.title}</p>
                          <div className="tl-node-meta">
                            <span>Ban hành: {formatDisplayDate(doc.issue_date)}</span>
                            <span>
                              Hiệu lực: {formatDisplayDate(doc.effective_from)}
                              {doc.effective_to ? ` → ${formatDisplayDate(doc.effective_to)}` : ""}
                            </span>
                            {doc.issuing_body ? <span>{doc.issuing_body}</span> : null}
                          </div>
                          <div className="tl-node-actions">
                            {!doc.is_query ? (
                              <button
                                type="button"
                                className="tl-mini-btn"
                                onClick={() => void loadTimeline(doc.doc_id, asOf, hops)}
                              >
                                Chọn làm văn bản chính
                              </button>
                            ) : null}
                            <button
                              type="button"
                              className="tl-mini-btn"
                              onClick={() => void openPreview(doc.doc_id)}
                            >
                              Xem trích đoạn
                            </button>
                            <Link
                              className="tl-mini-btn"
                              href={askAiUrl(doc.so_ky_hieu, doc.title)}
                            >
                              Hỏi AI ↗
                            </Link>
                          </div>
                        </article>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="tl-empty-muted">Không có văn bản nào thuộc bộ lọc đã chọn.</p>
                )}
              </section>

              <section className="tl-section-card" aria-label="Bảng quan hệ pháp lý">
                <div className="tl-section-head">
                  <div>
                    <h3>Chi tiết quan hệ pháp lý ({timeline.stats.total_events})</h3>
                    <p>Bấm vào số hiệu bất kỳ để chuyển tâm dòng thời gian sang văn bản đó.</p>
                  </div>
                </div>
                {timeline.events.length > 0 ? (
                  <div className="tl-event-list">
                    {timeline.events.map((ev) => (
                      <div className="tl-event-row" key={ev.id}>
                        <button
                          type="button"
                          className="tl-event-doc"
                          onClick={() => void loadTimeline(ev.source_doc_id, asOf, hops)}
                        >
                          <strong>{ev.source_number || ev.source_doc_id}</strong>
                          <span>{ev.source_title}</span>
                        </button>
                        <div className="tl-event-rel">
                          <span className={`tl-rel-pill ${ev.category}`}>{ev.relation}</span>
                          <span className="tl-event-arrow" aria-hidden="true">→</span>
                        </div>
                        <button
                          type="button"
                          className="tl-event-doc"
                          onClick={() => void loadTimeline(ev.target_doc_id, asOf, hops)}
                        >
                          <strong>{ev.target_number || ev.target_doc_id}</strong>
                          <span>{ev.target_title}</span>
                        </button>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="tl-empty-muted">Chưa có cạnh quan hệ đã duyệt nào cho văn bản này.</p>
                )}
              </section>
            </div>
          ) : null}
        </main>
      </div>

      {previewDocId ? (
        <>
          <button
            type="button"
            className="tl-drawer-backdrop"
            aria-label="Đóng khung đọc trích đoạn"
            onClick={closePreview}
          />
          <aside className="tl-drawer" role="dialog" aria-modal="true" aria-label="Đọc nhanh trích đoạn văn bản">
            <div className="tl-drawer-head">
              <div>
                <p className="tl-eyebrow">Trích đoạn từ Neon PostgreSQL</p>
                <h2>{previewData?.so_ky_hieu || previewDocId}</h2>
              </div>
              <button type="button" className="tl-drawer-close" aria-label="Đóng" onClick={closePreview}>×</button>
            </div>

            {previewLoading ? (
              <div className="tl-loading" role="status">
                <span className="tl-spinner" aria-hidden="true" />
                Đang tải trích đoạn...
              </div>
            ) : null}

            {previewError ? <p className="tl-error" role="alert">{previewError}</p> : null}

            {previewData ? (
              <>
                <p className="tl-drawer-title">{previewData.title}</p>
                <div className="tl-action-row">
                  <Link
                    className="tl-btn-teal"
                    href={askAiUrl(previewData.so_ky_hieu, previewData.title)}
                  >
                    Hỏi AI về văn bản này ↗
                  </Link>
                  {previewData.source_url ? (
                    <a
                      className="tl-btn-soft"
                      href={previewData.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      Mở nguồn VBPL ↗
                    </a>
                  ) : null}
                </div>
                <div className="tl-chunk-list">
                  {previewData.chunks.length > 0 ? (
                    previewData.chunks.map((chunk) => (
                      <article className="tl-chunk-card" key={chunk.chunk_id}>
                        <strong>{chunk.section_title || `Đoạn #${chunk.chunk_order + 1}`}</strong>
                        <p>{chunk.text}</p>
                      </article>
                    ))
                  ) : (
                    <p className="tl-empty-muted">Văn bản chưa có trích đoạn công khai.</p>
                  )}
                </div>
              </>
            ) : null}
          </aside>
        </>
      ) : null}
    </div>
  );
}
