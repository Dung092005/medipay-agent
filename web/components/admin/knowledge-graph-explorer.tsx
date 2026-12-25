"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  fetchAdminDocumentDetail,
  fetchAdminGraphOverview,
  searchAdminDocuments,
  type CorpusDocumentDetailResponse,
  type CorpusDocumentItem,
  type GraphOverviewResponse,
  type LegalTier,
} from "../../lib/api";
import { KnowledgeGraphCanvas } from "./knowledge-graph-canvas";

const TIER_NAMES: Record<LegalTier, string> = {
  law: "Luật",
  decree: "Nghị định",
  circular: "Thông tư",
  decision: "Quyết định / NQ",
  local: "Địa phương",
};

type ScopeOption = "all" | "central" | "hanoi" | "local";
type ReaderTab = "overview" | "chunks" | "fulltext";

function highlightText(content: string, keyword: string): React.ReactNode {
  const needle = keyword.trim();
  if (!needle) return content;
  const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const parts = content.split(new RegExp(`(${escaped})`, "gi"));
  if (parts.length <= 1) return content;
  return parts.map((part, idx) =>
    part.toLowerCase() === needle.toLowerCase() ? (
      <mark className="kg-mark" key={idx}>{part}</mark>
    ) : (
      part
    ),
  );
}

export function KnowledgeGraphExplorer() {
  const [overview, setOverview] = useState<GraphOverviewResponse | null>(null);
  const [docs, setDocs] = useState<CorpusDocumentItem[]>([]);
  const [docsTotal, setDocsTotal] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const [focusId, setFocusId] = useState("");
  const [hops, setHops] = useState(1);
  const [scope, setScope] = useState<ScopeOption>("all");
  const [relation, setRelation] = useState("all");
  const [connectedOnly, setConnectedOnly] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [detail, setDetail] = useState<CorpusDocumentDetailResponse | null>(null);
  const [readerTab, setReaderTab] = useState<ReaderTab>("overview");
  const [inDocFilter, setInDocFilter] = useState("");
  const [loadingGraph, setLoadingGraph] = useState(true);
  const [loadingDocs, setLoadingDocs] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadGraph = useCallback(async (opts?: { focus?: string; nextHops?: number; nextScope?: ScopeOption; nextRel?: string }) => {
    setLoadingGraph(true);
    setError(null);
    try {
      const data = await fetchAdminGraphOverview({
        focusId: opts?.focus ?? focusId,
        hops: opts?.nextHops ?? hops,
        scope: opts?.nextScope ?? scope,
        relation: opts?.nextRel ?? relation,
        limitNodes: 120,
      });
      setOverview(data);
      setSelectedId((prev) => {
        if (prev && data.nodes.some((n) => n.doc_id === prev)) return prev;
        return data.focus_id || data.nodes[0]?.doc_id || "";
      });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể tải đồ thị tri thức");
    } finally {
      setLoadingGraph(false);
    }
  }, [focusId, hops, scope, relation]);

  const loadDocuments = useCallback(async (opts?: { q?: string; nextScope?: ScopeOption; nextConnected?: boolean }) => {
    setLoadingDocs(true);
    try {
      const data = await searchAdminDocuments({
        q: opts?.q ?? activeQuery,
        scope: opts?.nextScope ?? scope,
        connectedOnly: opts?.nextConnected ?? connectedOnly,
        limit: 80,
      });
      setDocs(data.items);
      setDocsTotal(data.total);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể tra cứu văn bản");
    } finally {
      setLoadingDocs(false);
    }
  }, [activeQuery, scope, connectedOnly]);

  const loadDetail = useCallback(async (docId: string) => {
    if (!docId) {
      setDetail(null);
      return;
    }
    setLoadingDetail(true);
    try {
      const data = await fetchAdminDocumentDetail(docId);
      setDetail(data);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể tải chi tiết văn bản");
      setDetail(null);
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    void loadGraph();
  }, [loadGraph]);

  useEffect(() => {
    void loadDocuments();
  }, [loadDocuments]);

  useEffect(() => {
    if (selectedId) {
      void loadDetail(selectedId);
    }
  }, [selectedId, loadDetail]);

  const handleSearchSubmit = (event: FormEvent) => {
    event.preventDefault();
    const q = searchInput.trim();
    setActiveQuery(q);
    void loadDocuments({ q });
  };

  const handleSelectDoc = (docId: string) => {
    setSelectedId(docId);
    setInDocFilter("");
    if (overview && !overview.nodes.some((n) => n.doc_id === docId)) {
      setFocusId(docId);
      setHops(1);
    }
  };

  const handleFocusDoc = (docId: string) => {
    setSelectedId(docId);
    setFocusId(docId);
  };

  const outbound = useMemo(
    () => detail?.neighbors.filter((n) => n.direction === "outbound") ?? [],
    [detail],
  );
  const inbound = useMemo(
    () => detail?.neighbors.filter((n) => n.direction === "inbound") ?? [],
    [detail],
  );
  const filteredChunks = useMemo(() => {
    if (!detail) return [];
    const kw = inDocFilter.trim().toLowerCase();
    if (!kw) return detail.chunks;
    return detail.chunks.filter(
      (c) => c.text.toLowerCase().includes(kw) || c.section_title.toLowerCase().includes(kw),
    );
  }, [detail, inDocFilter]);

  const stats = overview?.stats;

  return (
    <main className="kg-page">
      <header className="kg-hero">
        <div className="kg-hero-copy">
          <p className="kg-kicker"><span className="kg-kicker-dot" />Neo4j GraphRAG · Neon Full-Text Search</p>
          <h1>Đồ thị tri thức &amp; Tra cứu văn bản</h1>
          <p>
            Trực quan hóa quan hệ pháp lý thật từ <strong>Neo4j</strong> và tra cứu toàn văn mọi văn bản BHYT trong kho <strong>Neon PostgreSQL</strong>. Chọn bất kỳ văn bản nào để xem điều khoản gốc và nhảy qua các văn bản liên quan.
          </p>
        </div>
        <div className="kg-stats">
          <div className="kg-stat-card">
            <strong>{stats?.total_documents ?? "—"}</strong>
            <span>Văn bản</span>
          </div>
          <div className="kg-stat-card">
            <strong>{stats?.total_edges ?? "—"}</strong>
            <span>Quan hệ pháp lý</span>
          </div>
          <div className="kg-stat-card">
            <strong>{stats ? stats.total_chunks.toLocaleString("vi-VN") : "—"}</strong>
            <span>Chunks chỉ mục</span>
          </div>
          <div className="kg-stat-card">
            <strong>{stats?.connected_nodes ?? "—"}</strong>
            <span>Nút có liên kết</span>
          </div>
        </div>
      </header>

      <section className="kg-controls" aria-label="Bộ lọc và tìm kiếm văn bản">
        <form className="kg-search-form" onSubmit={handleSearchSubmit}>
          <label className="kg-search-box">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="10.8" cy="10.8" r="6.8" />
              <path d="m16 16 5 5" />
            </svg>
            <input
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder="Tìm số hiệu (vd: 188/2025, 51/2024), tên văn bản, tỉnh/TP hoặc từ khóa nội dung..."
            />
          </label>
          <button className="kg-btn-primary" type="submit">Tra cứu</button>
          {activeQuery ? (
            <button
              className="kg-btn-quiet"
              type="button"
              onClick={() => {
                setSearchInput("");
                setActiveQuery("");
                void loadDocuments({ q: "" });
              }}
            >
              Xóa
            </button>
          ) : null}
        </form>

        <div className="kg-scope-pills" role="group" aria-label="Lọc phạm vi">
          {(
            [
              ["all", "Tất cả"],
              ["central", "Trung ương"],
              ["hanoi", "Hà Nội"],
              ["local", "Địa phương"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              className={`kg-pill${scope === value ? " is-active" : ""}`}
              onClick={() => {
                setScope(value);
                setFocusId("");
              }}
            >
              {label}
            </button>
          ))}
        </div>

        <select
          className="kg-select"
          aria-label="Lọc loại quan hệ"
          value={relation}
          onChange={(event) => setRelation(event.target.value)}
        >
          <option value="all">Mọi loại quan hệ</option>
          {(stats?.relation_types ?? []).map((item) => (
            <option key={item.label} value={item.label}>
              {item.label} ({item.count})
            </option>
          ))}
        </select>

        <label className="kg-toggle">
          <input
            type="checkbox"
            checked={connectedOnly}
            onChange={(event) => setConnectedOnly(event.target.checked)}
          />
          Chỉ có liên kết
        </label>
      </section>

      {error ? <div className="kg-error" role="alert">{error}</div> : null}

      <div className="kg-workspace">
        {/* Left: Document search list */}
        <section className="kg-panel" aria-label="Danh sách tra cứu văn bản">
          <div className="kg-panel-head">
            <strong>Tra cứu văn bản</strong>
            <small>{loadingDocs ? "Đang tìm..." : `${docs.length}/${docsTotal} kết quả`}</small>
          </div>
          <div className="kg-doc-list">
            {!loadingDocs && docs.length === 0 ? (
              <div className="kg-empty">Không tìm thấy văn bản khớp &ldquo;{activeQuery}&rdquo;.</div>
            ) : (
              docs.map((doc) => (
                <button
                  key={doc.doc_id}
                  type="button"
                  className={`kg-doc-card${doc.doc_id === selectedId ? " is-selected" : ""}`}
                  onClick={() => handleSelectDoc(doc.doc_id)}
                >
                  <div className="kg-doc-topline">
                    <span className={`kg-tier-badge kg-tier-${doc.tier}`}>{TIER_NAMES[doc.tier]}</span>
                    <span className="kg-doc-code">{doc.so_ky_hieu || doc.doc_id.slice(0, 12)}</span>
                  </div>
                  <h3>{doc.title || "Chưa có tiêu đề"}</h3>
                  <div className="kg-doc-meta">
                    <span>{doc.province || doc.pham_vi || "—"}</span>
                    <span>{doc.degree} liên kết</span>
                    <span>{doc.chunks_count} chunks</span>
                  </div>
                  {doc.snippet ? (
                    <p className="kg-doc-snippet">{highlightText(doc.snippet, activeQuery)}</p>
                  ) : null}
                </button>
              ))
            )}
          </div>
        </section>

        {/* Center: Interactive Neo4j graph */}
        <section className="kg-panel" aria-label="Sơ đồ đồ thị tri thức Neo4j">
          <div className="kg-panel-head">
            <strong>{focusId ? "Đồ thị lân cận (Ego Graph)" : "Đồ thị tri thức Neo4j"}</strong>
            <small>
              {stats ? `Đang vẽ ${stats.displayed_nodes} nút · ${stats.displayed_edges} cạnh` : "—"}
            </small>
          </div>
          <KnowledgeGraphCanvas
            nodes={overview?.nodes ?? []}
            edges={overview?.edges ?? []}
            selectedId={selectedId}
            focusId={focusId}
            hops={hops}
            loading={loadingGraph}
            onSelectNode={(docId) => setSelectedId(docId)}
            onFocusNode={handleFocusDoc}
            onResetFocus={() => setFocusId("")}
            onChangeHops={setHops}
          />
        </section>

        {/* Right: Document reader & relationships */}
        <section className="kg-panel" aria-label="Chi tiết và toàn văn văn bản">
          <div className="kg-reader-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={readerTab === "overview"}
              className={readerTab === "overview" ? "is-active" : ""}
              onClick={() => setReaderTab("overview")}
            >
              Tổng quan &amp; Quan hệ
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={readerTab === "chunks"}
              className={readerTab === "chunks" ? "is-active" : ""}
              onClick={() => setReaderTab("chunks")}
            >
              Chunks ({detail?.chunks.length ?? 0})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={readerTab === "fulltext"}
              className={readerTab === "fulltext" ? "is-active" : ""}
              onClick={() => setReaderTab("fulltext")}
            >
              Toàn văn
            </button>
          </div>

          <div className="kg-reader-body">
            {loadingDetail ? (
              <div className="kg-empty">Đang tải nội dung văn bản...</div>
            ) : !detail ? (
              <div className="kg-empty">Chọn một văn bản từ danh sách bên trái hoặc click vào nút trên đồ thị.</div>
            ) : readerTab === "overview" ? (
              <>
                <div>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span className={`kg-tier-badge kg-tier-${detail.tier}`}>{TIER_NAMES[detail.tier]}</span>
                    <span className="kg-doc-code">{detail.so_ky_hieu || detail.doc_id}</span>
                  </div>
                  <h2 className="kg-detail-title">{detail.title}</h2>
                </div>

                <div className="kg-detail-actions">
                  <button
                    className={`kg-btn-quiet${focusId === detail.doc_id ? " is-active" : ""}`}
                    type="button"
                    onClick={() => setFocusId(focusId === detail.doc_id ? "" : detail.doc_id)}
                  >
                    {focusId === detail.doc_id ? "← Về toàn cục" : "Tập trung đồ thị"}
                  </button>
                  {detail.source_url ? (
                    <a
                      className="kg-btn-quiet"
                      href={detail.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      Mở nguồn VBPL ↗
                    </a>
                  ) : null}
                  <Link className="kg-btn-primary" href="/chat">
                    Hỏi trợ lý Chat →
                  </Link>
                </div>

                <div className="kg-meta-grid">
                  <div className="kg-meta-cell">
                    <span>Cơ quan ban hành</span>
                    <strong>{detail.issuing_body || "—"}</strong>
                  </div>
                  <div className="kg-meta-cell">
                    <span>Phạm vi / Tỉnh</span>
                    <strong>{detail.province || detail.pham_vi || "—"}</strong>
                  </div>
                  <div className="kg-meta-cell">
                    <span>Ngày ban hành</span>
                    <strong>{detail.issue_date ? detail.issue_date.slice(0, 10) : "—"}</strong>
                  </div>
                  <div className="kg-meta-cell">
                    <span>Tình trạng</span>
                    <strong>{detail.legal_status || "Còn hiệu lực"}</strong>
                  </div>
                  <div className="kg-meta-cell">
                    <span>Chỉ mục RAG</span>
                    <strong>{detail.chunks_count} chunks · {detail.content_length.toLocaleString("vi-VN")} ký tự</strong>
                  </div>
                  <div className="kg-meta-cell">
                    <span>Liên kết Neo4j</span>
                    <strong>{outbound.length} đi · {inbound.length} đến</strong>
                  </div>
                </div>

                {outbound.length > 0 ? (
                  <div className="kg-neighbor-group">
                    <h4>Văn bản dẫn chiếu / Căn cứ ({outbound.length})</h4>
                    {outbound.map((nb, idx) => (
                      <button
                        key={`out-${nb.doc_id}-${idx}`}
                        type="button"
                        className="kg-neighbor-btn"
                        onClick={() => handleSelectDoc(nb.doc_id)}
                      >
                        <span className="kg-neighbor-rel">{nb.label}</span>
                        <strong>{nb.so_ky_hieu || nb.doc_id}</strong>
                        <small>{nb.title}</small>
                      </button>
                    ))}
                  </div>
                ) : null}

                {inbound.length > 0 ? (
                  <div className="kg-neighbor-group">
                    <h4>Văn bản khác trỏ tới văn bản này ({inbound.length})</h4>
                    {inbound.map((nb, idx) => (
                      <button
                        key={`in-${nb.doc_id}-${idx}`}
                        type="button"
                        className="kg-neighbor-btn"
                        onClick={() => handleSelectDoc(nb.doc_id)}
                      >
                        <span className="kg-neighbor-rel is-inbound">{nb.label}</span>
                        <strong>{nb.so_ky_hieu || nb.doc_id}</strong>
                        <small>{nb.title}</small>
                      </button>
                    ))}
                  </div>
                ) : null}

                {outbound.length === 0 && inbound.length === 0 ? (
                  <p style={{ margin: 0, fontSize: 12, color: "#64748b" }}>
                    Văn bản này hiện chưa có cạnh liên kết nào trong đồ thị phục vụ (`approved_evidence`).
                  </p>
                ) : null}
              </>
            ) : readerTab === "chunks" ? (
              <>
                <label className="kg-search-box" style={{ flex: "0 0 auto" }}>
                  <input
                    value={inDocFilter}
                    onChange={(event) => setInDocFilter(event.target.value)}
                    placeholder="Tìm từ khóa bên trong các chunk..."
                  />
                </label>
                {filteredChunks.length === 0 ? (
                  <div className="kg-empty">Không có chunk khớp từ khóa.</div>
                ) : (
                  filteredChunks.map((chunk) => (
                    <article className="kg-chunk-card" key={chunk.chunk_id}>
                      <div className="kg-chunk-head">
                        <span>Chunk #{chunk.chunk_order + 1}{chunk.section_title ? ` · ${chunk.section_title}` : ""}</span>
                        <code>{chunk.chunk_id.slice(0, 8)}</code>
                      </div>
                      <p>{highlightText(chunk.text, inDocFilter)}</p>
                    </article>
                  ))
                )}
              </>
            ) : (
              <>
                <label className="kg-search-box" style={{ flex: "0 0 auto" }}>
                  <input
                    value={inDocFilter}
                    onChange={(event) => setInDocFilter(event.target.value)}
                    placeholder="Tô sáng từ khóa trong toàn văn..."
                  />
                </label>
                <div className="kg-fulltext">
                  {detail.content_text
                    ? highlightText(detail.content_text, inDocFilter)
                    : "Văn bản chưa có nội dung toàn văn."}
                </div>
              </>
            )}
          </div>
        </section>
      </div>
    </main>
  );
}
