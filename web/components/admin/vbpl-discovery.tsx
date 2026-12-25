"use client";

import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchVbplDiscover,
  fetchVbplJob,
  fetchVbplJobs,
  fetchVbplSyncStatus,
  startVbplSync,
  triggerVbplAutoUpdate,
  type VbplDiscoveryEnvelope,
  type VbplDiscoveryItem,
  type VbplIngestJob,
  type VbplRefreshStatus,
} from "../../lib/api";

type Props = {
  onIngest: (docIds: string[]) => void;
  onOpenJob: (job: VbplIngestJob) => void;
  reloadToken?: number;
};

const EMPTY_ENVELOPE: VbplDiscoveryEnvelope = {
  items: [],
  last_synced_at: null,
  stale: true,
  refresh_status: "idle",
};

const BHYT_KEYWORDS = ["bảo hiểm y tế", "viện phí", "bhyt", "khám chữa bệnh", "bảo hiểm xã hội"];
const TERMINAL_SYNC_STATUSES: VbplRefreshStatus[] = ["succeeded", "failed"];

function isHealthRelated(item: VbplDiscoveryItem): boolean {
  if (item.is_health_related) return true;
  const searchable = `${item.title} ${item.summary}`.toLocaleLowerCase("vi");
  return BHYT_KEYWORDS.some((keyword) => searchable.includes(keyword));
}

function formatDate(value: string | null): string {
  if (!value) return "Chưa đồng bộ lần nào";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("vi-VN", { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function formatIssueDate(value: string | null | undefined): string {
  const match = value?.trim().match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!match) return "—";
  const [, year, month, day] = match;
  return `${day}/${month}/${year}`;
}

function statusLabel(status: VbplRefreshStatus): string {
  switch (status) {
    case "queued": return "Đang xếp hàng";
    case "running": return "Đang đồng bộ";
    case "succeeded": return "Đã cập nhật";
    case "failed": return "Đồng bộ lỗi";
    default: return "Sẵn sàng";
  }
}

function ingestionLabel(status: VbplDiscoveryItem["ingestion_status"]): string {
  switch (status) {
    case "queued": return "Đang chờ nạp";
    case "running": return "Đang nạp";
    case "succeeded": return "Đã có trong kho";
    case "partial": return "Nạp một phần";
    case "failed": return "Nạp lỗi";
    default: return "Chưa nạp";
  }
}

export function VbplDiscovery({ onIngest, onOpenJob, reloadToken = 0 }: Props) {
  const [envelope, setEnvelope] = useState<VbplDiscoveryEnvelope>(EMPTY_ENVELOPE);
  const [recentJobs, setRecentJobs] = useState<VbplIngestJob[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [autoUpdating, setAutoUpdating] = useState(false);
  const [searchingLive, setSearchingLive] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [healthOnly, setHealthOnly] = useState(false);
  const [syncStatus, setSyncStatus] = useState<VbplRefreshStatus>("idle");
  const syncTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const syncRun = useRef(0);

  const loadJobs = useCallback(async () => {
    try {
      const jobs = await fetchVbplJobs(8);
      setRecentJobs(jobs);
    } catch {
      // Non-blocking history list
    }
  }, []);

  const loadDocuments = useCallback(async (liveQuery = "") => {
    setLoading(true);
    setError(null);
    try {
      const nextEnvelope = await fetchVbplDiscover(liveQuery, false);
      setEnvelope(nextEnvelope);
      setSyncStatus(nextEnvelope.refresh_status);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể tải danh sách văn bản mới");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadDocuments();
    void loadJobs();
  }, [loadDocuments, loadJobs, reloadToken]);

  useEffect(() => () => {
    syncRun.current += 1;
    if (syncTimer.current) clearTimeout(syncTimer.current);
  }, []);

  async function pollSync(pollUrl: string, runId: number): Promise<void> {
    try {
      const result = await fetchVbplSyncStatus(pollUrl);
      if (runId !== syncRun.current) return;
      setSyncStatus(result.status);
      if (TERMINAL_SYNC_STATUSES.includes(result.status)) {
        setSyncing(false);
        if (result.status === "succeeded") {
          setNotice(`Đã đồng bộ ${result.items_count} văn bản mới nhất từ VBPL.`);
          await loadDocuments();
        } else {
          setError(result.error || "Nguồn VBPL không hoàn tất đồng bộ.");
        }
        return;
      }
      syncTimer.current = setTimeout(() => void pollSync(result.poll_url || pollUrl, runId), 1600);
    } catch (reason) {
      if (runId !== syncRun.current) return;
      setSyncing(false);
      setSyncStatus("failed");
      setError(reason instanceof Error ? reason.message : "Không thể kiểm tra tiến trình đồng bộ");
    }
  }

  const filteredItems = useMemo(() => {
    const normalizedQuery = query.trim().toLocaleLowerCase("vi");
    return envelope.items.filter((item) => {
      if (healthOnly && !isHealthRelated(item)) return false;
      if (envelope.query) return true;
      if (!normalizedQuery) return true;
      return `${item.title} ${item.so_ky_hieu} ${item.issuing_body} ${item.summary}`
        .toLocaleLowerCase("vi")
        .includes(normalizedQuery);
    });
  }, [envelope.items, envelope.query, healthOnly, query]);

  const selectableFilteredIds = filteredItems
    .filter((item) => item.ingestion_status !== "succeeded")
    .map((item) => item.doc_id);
  const selectedVisibleCount = selectableFilteredIds.filter((id) => selected.has(id)).length;

  const toggleSelect = (docId: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(docId)) next.delete(docId);
      else if (next.size < 10) next.add(docId);
      return next;
    });
  };

  const selectVisible = () => {
    setSelected((current) => {
      const next = new Set(current);
      for (const docId of selectableFilteredIds) {
        if (next.size >= 10) break;
        next.add(docId);
      }
      return next;
    });
  };

  const clearSelection = () => setSelected(new Set());

  const handleSync = async () => {
    if (syncing) return;
    if (syncTimer.current) clearTimeout(syncTimer.current);
    const runId = syncRun.current + 1;
    syncRun.current = runId;
    setSyncing(true);
    setSyncStatus("queued");
    setError(null);
    setNotice(null);
    try {
      const accepted = await startVbplSync();
      setSyncStatus(accepted.status);
      void pollSync(accepted.poll_url || accepted.refresh_id, runId);
    } catch (reason) {
      setSyncing(false);
      setSyncStatus("failed");
      setError(reason instanceof Error ? reason.message : "Không thể bắt đầu đồng bộ VBPL");
    }
  };

  const handleAutoUpdate = async () => {
    if (autoUpdating) return;
    setAutoUpdating(true);
    setError(null);
    setNotice(null);
    try {
      const result = await triggerVbplAutoUpdate();
      if (result.status === "failed") {
        setError(result.message || "Tự động cập nhật BHYT thất bại");
        return;
      }
      setNotice(result.message);
      if (result.status === "queued" && result.job_id) {
        const job = await fetchVbplJob(result.poll_url || result.job_id);
        onOpenJob(job);
        void loadJobs();
      } else {
        await loadDocuments();
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Không thể chạy tự động cập nhật BHYT");
    } finally {
      setAutoUpdating(false);
    }
  };

  const handleLiveSearch = async (event: FormEvent) => {
    event.preventDefault();
    const cleaned = query.trim();
    setSearchingLive(true);
    try {
      await loadDocuments(cleaned);
    } finally {
      setSearchingLive(false);
    }
  };

  const handleIngest = () => {
    if (selected.size === 0) return;
    onIngest(Array.from(selected));
  };

  const allVisibleSelected = selectableFilteredIds.length > 0 && selectedVisibleCount === selectableFilteredIds.length;
  const displayStatus = syncing ? syncStatus : envelope.refresh_status;

  return (
    <section className="vbpl-discovery" aria-labelledby="vbpl-page-title">
      <header className="vbpl-hero">
        <div className="vbpl-hero-copy">
          <p className="vbpl-kicker"><span className="vbpl-kicker-rule" />Kho văn bản pháp quy</p>
          <h1 id="vbpl-page-title">Tự động cập nhật VBPL</h1>
          <p>Danh sách văn bản mới được đồng bộ từ IP Việt Nam qua <code>scripts/vbpl_sync_from_vn.py</code> (vì <code>vbpl.vn</code> giới hạn IP máy chủ nước ngoài). Bạn có thể lọc, kiểm tra trạng thái nạp và theo dõi lịch sử job tại đây.</p>
        </div>
        <div className="vbpl-sync-card" aria-live="polite">
          <div className="vbpl-sync-card-topline"><span className={`vbpl-sync-dot is-${displayStatus}`} aria-hidden="true" /><span>{statusLabel(displayStatus)}</span></div>
          <strong>{formatDate(envelope.last_synced_at)}</strong>
          <div className="vbpl-sync-actions">
            <button className="vbpl-sync-button" type="button" onClick={() => void handleSync()} disabled={syncing || autoUpdating}>
              <SyncIcon spinning={syncing} />{syncing ? "Đang đồng bộ..." : "Đồng bộ danh sách"}
            </button>
            <button className="vbpl-primary-button" type="button" onClick={() => void handleAutoUpdate()} disabled={autoUpdating || syncing}>
              {autoUpdating ? "Đang quét BHYT..." : "Tự động cập nhật BHYT"}
            </button>
          </div>
        </div>
      </header>

      {notice ? (
        <div className="vbpl-notice" role="status">
          <span>✓</span>
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)}>Đóng</button>
        </div>
      ) : null}
      {envelope.stale ? <div className="vbpl-stale-note" role="status"><span aria-hidden="true">!</span><div><strong>Danh sách có thể đã cũ.</strong> Bấm &ldquo;Đồng bộ danh sách&rdquo; để lấy văn bản mới nhất từ VBPL.</div></div> : null}
      {error ? <div className="vbpl-error" role="alert"><span aria-hidden="true">!</span><div><strong>Không thể hoàn tất thao tác</strong><p>{error}</p></div><button type="button" onClick={() => void loadDocuments()}>Thử lại</button></div> : null}

      <div className="vbpl-toolbar">
        <div className="vbpl-toolbar-heading">
          <span className="vbpl-eyebrow">{envelope.query ? `Kết quả VBPL: "${envelope.query}"` : "Danh mục phát hiện"}</span>
          <strong>{filteredItems.length} văn bản</strong>
        </div>
        <form className="vbpl-toolbar-controls" onSubmit={(event) => void handleLiveSearch(event)}>
          <label className="vbpl-search">
            <SearchIcon />
            <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Tìm tên, số hiệu, cơ quan..." />
          </label>
          <button className="vbpl-sync-button" type="submit" disabled={searchingLive || loading}>
            {searchingLive ? "Đang tìm..." : "Tìm trên VBPL"}
          </button>
          {envelope.query ? (
            <button className="vbpl-text-button is-quiet" type="button" onClick={() => { setQuery(""); void loadDocuments(""); }}>
              Xóa lọc
            </button>
          ) : null}
          <label className="vbpl-check-filter">
            <input type="checkbox" checked={healthOnly} onChange={(event) => setHealthOnly(event.target.checked)} />
            <span>Chỉ BHYT</span>
          </label>
        </form>
      </div>

      <div className="vbpl-selection-tools">
        <div>
          <button className="vbpl-text-button" type="button" onClick={selectVisible} disabled={selectableFilteredIds.length === 0 || allVisibleSelected}>Chọn danh sách chưa nạp</button>
          <button className="vbpl-text-button is-quiet" type="button" onClick={clearSelection} disabled={selected.size === 0}>Bỏ chọn</button>
        </div>
        <span>{selected.size}/10 đã chọn</span>
      </div>

      <div className="vbpl-table-shell">
        {loading && envelope.items.length === 0 ? <div className="vbpl-loading" role="status"><span className="vbpl-loader" aria-hidden="true" /><p>Đang kết nối VBPL...</p></div> : null}
        {!loading && filteredItems.length === 0 ? <div className="vbpl-empty"><span className="vbpl-empty-mark" aria-hidden="true">§</span><h2>Chưa có văn bản phù hợp</h2><p>Thử từ khóa khác rồi bấm &ldquo;Tìm trên VBPL&rdquo; hoặc đồng bộ nguồn.</p></div> : null}
        {filteredItems.length > 0 ? (
          <div className="vbpl-table-scroll">
            <table className="vbpl-table">
              <thead>
                <tr>
                  <th scope="col" className="vbpl-table-select">
                    <input aria-label="Chọn tất cả văn bản chưa nạp" type="checkbox" checked={allVisibleSelected} onChange={allVisibleSelected ? clearSelection : selectVisible} />
                  </th>
                  <th scope="col">Văn bản</th>
                  <th scope="col">Ngày ban hành</th>
                  <th scope="col">Cơ quan</th>
                  <th scope="col">Trạng thái kho</th>
                </tr>
              </thead>
              <tbody>
                {filteredItems.map((item) => {
                  const imported = item.ingestion_status === "succeeded";
                  return (
                    <tr key={item.doc_id} className={`${isHealthRelated(item) ? "is-health" : ""}${selected.has(item.doc_id) ? " is-selected" : ""}`}>
                      <td className="vbpl-table-select">
                        <input aria-label={`Chọn ${item.title}`} type="checkbox" checked={selected.has(item.doc_id)} disabled={imported} onChange={() => toggleSelect(item.doc_id)} />
                      </td>
                      <td>
                        <div className="vbpl-document-cell">
                          <span className={`vbpl-document-mark${isHealthRelated(item) ? " is-health" : ""}`} aria-hidden="true">§</span>
                          <div>
                            <strong>{item.title || "Chưa có tiêu đề"}</strong>
                            <span className="vbpl-document-meta">
                              <code>{item.so_ky_hieu || item.doc_id}</code>
                              {isHealthRelated(item) ? <em>BHYT</em> : null}
                            </span>
                            {item.summary ? <small>{item.summary}</small> : null}
                          </div>
                        </div>
                      </td>
                      <td className="vbpl-date">{formatIssueDate(item.issue_date)}</td>
                      <td className="vbpl-agency">{item.issuing_body || "—"}</td>
                      <td><span className={`vbpl-ingestion-badge is-${item.ingestion_status ?? "not_imported"}`}><span aria-hidden="true" />{ingestionLabel(item.ingestion_status)}</span></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : null}
      </div>

      <footer className="vbpl-batch-bar" aria-live="polite">
        <div>
          <span className="vbpl-batch-count">{selected.size}</span>
          <div>
            <strong>{selected.size > 0 ? "Văn bản sẵn sàng để nạp" : "Chưa chọn văn bản"}</strong>
            <span>{selected.size > 0 ? "Dữ liệu sẽ nạp qua Neon PostgreSQL, Qdrant Cloud và Neo4j." : "Chọn tối đa 10 văn bản hoặc dùng nút Tự động cập nhật BHYT."}</span>
          </div>
        </div>
        <button className="vbpl-primary-button" type="button" onClick={handleIngest} disabled={selected.size === 0}>
          Mở quy trình nạp →
        </button>
      </footer>

      {recentJobs.length > 0 ? (
        <section className="vbpl-jobs-panel" aria-labelledby="vbpl-jobs-title">
          <div className="vbpl-jobs-panel-header">
            <h2 className="vbpl-eyebrow" id="vbpl-jobs-title">Lịch sử cập nhật gần đây</h2>
            <button className="vbpl-text-button" type="button" onClick={() => void loadJobs()}>Làm mới</button>
          </div>
          <div className="vbpl-jobs-list">
            {recentJobs.map((job) => (
              <button className="vbpl-job-row" key={job.job_id} type="button" onClick={() => onOpenJob(job)}>
                <div>
                  <strong>{job.total_items} văn bản · {job.trigger === "daily" ? "Tự động hằng ngày" : job.trigger === "retry" ? "Thử lại" : "Thủ công"}</strong>
                  <br />
                  <small>{formatDate(job.created_at)} · {job.succeeded_items}/{job.total_items} hoàn tất</small>
                </div>
                <span className={`vbpl-ingestion-badge is-${job.status}`}><span aria-hidden="true" />{ingestionLabel(job.status)}</span>
              </button>
            ))}
          </div>
        </section>
      ) : null}
    </section>
  );
}

function SyncIcon({ spinning }: { spinning: boolean }) {
  return <svg className={spinning ? "is-spinning" : ""} aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M20 11a8.1 8.1 0 0 0-14.4-4.9L4 8" /><path d="M4 4v4h4" /><path d="M4 13a8.1 8.1 0 0 0 14.4 4.9L20 16" /><path d="M20 20v-4h-4" /></svg>;
}

function SearchIcon() {
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="10.8" cy="10.8" r="6.8" /><path d="m16 16 5 5" /></svg>;
}
