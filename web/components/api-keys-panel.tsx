"use client";

import { FormEvent, KeyboardEvent as ReactKeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";

import {
  ApiKeyExpiryDays,
  ApiKeyItem,
  CreatedApiKey,
  createApiKey,
  getApiUrl,
  listApiKeys,
  revokeApiKey,
} from "../lib/api";
import { AuthUser } from "../lib/auth-context";

type ApiKeysPanelProps = {
  user: AuthUser | null;
  authBypass: boolean;
};

type UsageTab = "curl" | "python";

function formatDateTime(value: string | null): string {
  if (!value) return "";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(parsed);
}

function statusLabel(status: ApiKeyItem["status"]): string {
  if (status === "active") return "Đang hoạt động";
  if (status === "revoked") return "Đã thu hồi";
  return "Đã hết hạn";
}

function trapDialogTab(event: ReactKeyboardEvent<HTMLDialogElement>, dialog: HTMLDialogElement | null) {
  if (event.key !== "Tab" || !dialog) return;
  const focusable = dialog.querySelectorAll<HTMLElement>(
    'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  );
  if (!focusable.length) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

export function ApiKeysPanel({ user, authBypass }: ApiKeysPanelProps) {
  const isGuest =
    authBypass ||
    !user ||
    !user.uid ||
    user.uid === "dev-anonymous" ||
    user.uid === "guest-anonymous";
  const emailVerified = Boolean(user?.emailVerified);

  const [keys, setKeys] = useState<ApiKeyItem[]>([]);
  const [loading, setLoading] = useState(!isGuest);
  const [error, setError] = useState("");
  const [liveNotice, setLiveNotice] = useState("");

  const [createOpen, setCreateOpen] = useState(false);
  const [keyName, setKeyName] = useState("");
  const [expiryDays, setExpiryDays] = useState<string>("");
  const [submittingCreate, setSubmittingCreate] = useState(false);
  const [createError, setCreateError] = useState("");
  const [createdKey, setCreatedKey] = useState<CreatedApiKey | null>(null);
  const [savedConfirmed, setSavedConfirmed] = useState(false);

  const [revokeTarget, setRevokeTarget] = useState<ApiKeyItem | null>(null);
  const [submittingRevoke, setSubmittingRevoke] = useState(false);
  const [revokeError, setRevokeError] = useState("");

  const [usageTab, setUsageTab] = useState<UsageTab>("curl");

  const createDialogRef = useRef<HTMLDialogElement>(null);
  const revokeDialogRef = useRef<HTMLDialogElement>(null);
  const nameInputRef = useRef<HTMLInputElement>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);

  const baseUrl = useMemo(() => getApiUrl(), []);

  const curlSnippet = useMemo(
    () =>
      `curl -X POST "${baseUrl}/api/v1/chat" \\\n` +
      `  -H "Content-Type: application/json" \\\n` +
      `  -H "Authorization: Bearer <MEDIPAY_API_KEY>" \\\n` +
      `  -d '{"message": "Mức hưởng BHYT khi khám trái tuyến là bao nhiêu?"}'`,
    [baseUrl],
  );

  const pythonSnippet = useMemo(
    () =>
      `import os\n` +
      `import httpx\n\n` +
      `api_key = os.environ["MEDIPAY_API_KEY"]\n` +
      `resp = httpx.post(\n` +
      `    "${baseUrl}/api/v1/chat",\n` +
      `    headers={"Authorization": f"Bearer {api_key}"},\n` +
      `    json={"message": "Mức hưởng BHYT khi khám trái tuyến là bao nhiêu?"},\n` +
      `    timeout=60.0,\n` +
      `)\n` +
      `resp.raise_for_status()\n` +
      `print(resp.json())`,
    [baseUrl],
  );

  const announce = useCallback((message: string) => {
    setLiveNotice("");
    window.setTimeout(() => setLiveNotice(message), 20);
  }, []);

  const loadKeys = useCallback(async () => {
    if (isGuest) return;
    setLoading(true);
    setError("");
    try {
      const items = await listApiKeys();
      setKeys(items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tải danh sách API key");
    } finally {
      setLoading(false);
    }
  }, [isGuest]);

  useEffect(() => {
    if (isGuest) return;
    let active = true;
    listApiKeys()
      .then((items) => {
        if (!active) return;
        setKeys(items);
        setError("");
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Không thể tải danh sách API key");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [isGuest]);

  useEffect(() => {
    const dialog = createDialogRef.current;
    if (!dialog) return;
    if (createOpen && !dialog.open) {
      returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      dialog.showModal();
      window.setTimeout(() => nameInputRef.current?.focus(), 0);
    }
    if (!createOpen && dialog.open) {
      dialog.close();
      returnFocusRef.current?.focus();
    }
  }, [createOpen]);

  useEffect(() => {
    const dialog = revokeDialogRef.current;
    if (!dialog) return;
    if (revokeTarget && !dialog.open) {
      returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      dialog.showModal();
    }
    if (!revokeTarget && dialog.open) {
      dialog.close();
      returnFocusRef.current?.focus();
    }
  }, [revokeTarget]);

  function openCreateDialog() {
    setKeyName("");
    setExpiryDays("");
    setCreateError("");
    setCreatedKey(null);
    setSavedConfirmed(false);
    setCreateOpen(true);
  }

  function closeCreateDialog() {
    if (createdKey && !savedConfirmed) return;
    setCreateOpen(false);
    setCreatedKey(null);
    setSavedConfirmed(false);
    setCreateError("");
  }

  async function handleCreateSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = keyName.trim();
    if (!trimmed || trimmed.length > 60) {
      setCreateError("Tên gợi nhớ cần từ 1 đến 60 ký tự.");
      return;
    }
    const parsedExpiry: ApiKeyExpiryDays =
      expiryDays === "30" ? 30 : expiryDays === "90" ? 90 : expiryDays === "365" ? 365 : null;

    setSubmittingCreate(true);
    setCreateError("");
    try {
      const created = await createApiKey(trimmed, parsedExpiry);
      setCreatedKey(created);
      setSavedConfirmed(false);
      setKeys((current) => [
        {
          key_id: created.key_id,
          name: created.name,
          key_prefix: created.key_prefix,
          key_last4: created.key_last4,
          created_at: created.created_at,
          last_used_at: created.last_used_at,
          revoked_at: created.revoked_at,
          expires_at: created.expires_at,
          status: created.status,
        },
        ...current,
      ]);
      announce("Đã tạo API key mới.");
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "Không thể tạo API key");
    } finally {
      setSubmittingCreate(false);
    }
  }

  async function handleConfirmRevoke() {
    if (!revokeTarget || submittingRevoke) return;
    setSubmittingRevoke(true);
    setRevokeError("");
    try {
      await revokeApiKey(revokeTarget.key_id);
      const revokedId = revokeTarget.key_id;
      const nowIso = new Date().toISOString();
      setKeys((current) =>
        current.map((item) =>
          item.key_id === revokedId ? { ...item, status: "revoked", revoked_at: nowIso } : item,
        ),
      );
      setRevokeTarget(null);
      announce("Đã thu hồi API key.");
    } catch (err) {
      setRevokeError(err instanceof Error ? err.message : "Không thể thu hồi API key");
    } finally {
      setSubmittingRevoke(false);
    }
  }

  async function copyText(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value);
      announce(`Đã sao chép ${label}`);
    } catch {
      announce("Không thể tự động sao chép, vui lòng chọn và sao chép thủ công.");
    }
  }

  return (
    <div className="bhyt-apikey-panel">
      <div className="bhyt-apikey-sr" role="status" aria-live="polite">
        {liveNotice}
      </div>

      <header className="bhyt-apikey-header">
        <div className="bhyt-apikey-intro">
          <h1>API Key</h1>
          <p>
            Tạo MediPay API key để gọi trực tiếp trợ lý BHYT (<code>/api/v1/chat</code> và{" "}
            <code>/api/v1/chat/stream</code>) từ ứng dụng hoặc script phía server của bạn.
          </p>
          <ul className="bhyt-apikey-notes">
            <li>Giữ bí mật API key như mật khẩu; tuyệt đối không nhúng vào mã frontend hoặc ứng dụng di động công khai.</li>
            <li>Hạn mức tốc độ và hạn mức chi phí được tính gộp cho toàn bộ tài khoản, không tách riêng theo từng key.</li>
            <li>Các yêu cầu gửi bằng API key không lưu vào lịch sử hội thoại trên giao diện web.</li>
          </ul>
        </div>
        {!isGuest ? (
          <div className="bhyt-apikey-header-actions">
            <button
              type="button"
              className="bhyt-apikey-primary-btn"
              onClick={openCreateDialog}
              disabled={!emailVerified || loading}
            >
              Tạo API key
            </button>
          </div>
        ) : null}
      </header>

      {isGuest ? (
        <section className="bhyt-apikey-banner is-warning" aria-live="polite">
          <div>
            <strong>Cần đăng nhập bằng tài khoản thật</strong>
            <p>
              Bạn đang sử dụng chế độ khách trải nghiệm. Vui lòng đăng nhập bằng tài khoản Google đã xác thực email để tạo và quản lý API key.
            </p>
          </div>
          <Link className="bhyt-apikey-secondary-btn" href="/login">
            Đăng nhập
          </Link>
        </section>
      ) : null}

      {!isGuest && !emailVerified ? (
        <section className="bhyt-apikey-banner is-warning" role="alert">
          <div>
            <strong>Email chưa được xác thực</strong>
            <p>
              Tài khoản của bạn cần xác thực email trước khi tạo API key mới. Bạn vẫn có thể xem hoặc thu hồi các key hiện có.
            </p>
          </div>
        </section>
      ) : null}

      {!isGuest ? (
        <section className="bhyt-apikey-section" aria-labelledby="apikey-list-heading">
          <div className="bhyt-apikey-section-head">
            <h2 id="apikey-list-heading">Danh sách API key</h2>
            {!loading ? (
              <button type="button" className="bhyt-apikey-ghost-btn" onClick={() => void loadKeys()}>
                Làm mới
              </button>
            ) : null}
          </div>

          {error ? (
            <div className="bhyt-error" role="alert">
              {error}
            </div>
          ) : null}

          {loading ? (
            <div className="bhyt-apikey-state" role="status" aria-live="polite">
              Đang tải danh sách API key...
            </div>
          ) : keys.length === 0 ? (
            <div className="bhyt-apikey-state">
              <strong>Chưa có API key nào</strong>
              <p>Nhấn &ldquo;Tạo API key&rdquo; để khởi tạo khóa truy cập đầu tiên cho ứng dụng của bạn.</p>
            </div>
          ) : (
            <div className="bhyt-apikey-table-wrap">
              <table className="bhyt-apikey-table">
                <thead>
                  <tr>
                    <th scope="col">Tên</th>
                    <th scope="col">Key</th>
                    <th scope="col">Ngày tạo</th>
                    <th scope="col">Lần dùng gần nhất</th>
                    <th scope="col">Hạn dùng</th>
                    <th scope="col">Trạng thái</th>
                    <th scope="col">Thao tác</th>
                  </tr>
                </thead>
                <tbody>
                  {keys.map((item) => (
                    <tr key={item.key_id}>
                      <td data-label="Tên">
                        <span className="bhyt-apikey-name">{item.name}</span>
                      </td>
                      <td data-label="Key">
                        <code className="bhyt-apikey-mask">
                          {item.key_prefix}…{item.key_last4}
                        </code>
                      </td>
                      <td data-label="Ngày tạo">{formatDateTime(item.created_at)}</td>
                      <td data-label="Lần dùng gần nhất">
                        {item.last_used_at ? formatDateTime(item.last_used_at) : "Chưa sử dụng"}
                      </td>
                      <td data-label="Hạn dùng">
                        {item.expires_at ? formatDateTime(item.expires_at) : "Không hết hạn"}
                      </td>
                      <td data-label="Trạng thái">
                        <span className={`bhyt-apikey-status is-${item.status}`}>
                          {statusLabel(item.status)}
                        </span>
                      </td>
                      <td data-label="Thao tác">
                        {item.status === "active" ? (
                          <button
                            type="button"
                            className="bhyt-apikey-danger-btn"
                            onClick={() => {
                              setRevokeError("");
                              setRevokeTarget(item);
                            }}
                          >
                            Thu hồi
                          </button>
                        ) : (
                          <span className="bhyt-apikey-muted">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : null}

      <section className="bhyt-apikey-section" aria-labelledby="apikey-usage-heading">
        <div className="bhyt-apikey-section-head">
          <h2 id="apikey-usage-heading">Cách sử dụng</h2>
          <div className="bhyt-apikey-usage-tabs" role="tablist" aria-label="Ngôn ngữ ví dụ">
            <button
              type="button"
              role="tab"
              aria-selected={usageTab === "curl"}
              className={usageTab === "curl" ? "is-active" : ""}
              onClick={() => setUsageTab("curl")}
            >
              curl
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={usageTab === "python"}
              className={usageTab === "python" ? "is-active" : ""}
              onClick={() => setUsageTab("python")}
            >
              Python
            </button>
          </div>
        </div>

        <div className="bhyt-apikey-code-card">
          <div className="bhyt-apikey-code-bar">
            <span>{usageTab === "curl" ? "POST /api/v1/chat (cURL)" : "POST /api/v1/chat (Python httpx)"}</span>
            <button
              type="button"
              className="bhyt-apikey-ghost-btn"
              onClick={() =>
                void copyText(
                  usageTab === "curl" ? curlSnippet : pythonSnippet,
                  usageTab === "curl" ? "ví dụ curl" : "ví dụ Python",
                )
              }
            >
              Sao chép
            </button>
          </div>
          <pre className="bhyt-apikey-pre">
            <code>{usageTab === "curl" ? curlSnippet : pythonSnippet}</code>
          </pre>
        </div>

        <p className="bhyt-apikey-hint">
          Cần nhận phản hồi theo luồng tiến trình (SSE)? Thay đường dẫn bằng{" "}
          <code>/api/v1/chat/stream</code> và giữ nguyên header{" "}
          <code>Authorization: Bearer &lt;MEDIPAY_API_KEY&gt;</code>. Khuyến nghị xoay vòng key định kỳ và thu hồi các key không còn sử dụng.
        </p>
      </section>

      <dialog
        ref={createDialogRef}
        className="bhyt-logout-dialog bhyt-apikey-dialog"
        aria-labelledby="create-apikey-title"
        onKeyDown={(event) => trapDialogTab(event, createDialogRef.current)}
        onCancel={(event) => {
          if (createdKey && !savedConfirmed) {
            event.preventDefault();
          } else {
            setCreateOpen(false);
          }
        }}
        onClick={(event) => {
          if (createdKey) return;
          if (event.target === event.currentTarget) closeCreateDialog();
        }}
      >
        <div className="bhyt-logout-dialog__content">
          {!createdKey ? (
            <form onSubmit={handleCreateSubmit} className="bhyt-apikey-form">
              <h2 id="create-apikey-title">Tạo API key mới</h2>
              <div className="bhyt-apikey-field">
                <label htmlFor="apikey-name-input">Tên gợi nhớ</label>
                <input
                  id="apikey-name-input"
                  ref={nameInputRef}
                  type="text"
                  maxLength={60}
                  value={keyName}
                  onChange={(event) => setKeyName(event.target.value)}
                  placeholder="Ví dụ: Backend sản phẩm, Script đồng bộ..."
                  disabled={submittingCreate}
                  required
                />
                <small>Từ 1 đến 60 ký tự.</small>
              </div>
              <div className="bhyt-apikey-field">
                <label htmlFor="apikey-expiry-select">Hạn dùng</label>
                <select
                  id="apikey-expiry-select"
                  value={expiryDays}
                  onChange={(event) => setExpiryDays(event.target.value)}
                  disabled={submittingCreate}
                >
                  <option value="">Không hết hạn (mặc định)</option>
                  <option value="30">30 ngày</option>
                  <option value="90">90 ngày</option>
                  <option value="365">365 ngày</option>
                </select>
              </div>
              {createError ? (
                <div className="bhyt-error" role="alert">
                  {createError}
                </div>
              ) : null}
              <div className="bhyt-logout-dialog__actions">
                <button
                  type="button"
                  className="bhyt-logout-dialog__cancel"
                  onClick={closeCreateDialog}
                  disabled={submittingCreate}
                >
                  Hủy
                </button>
                <button
                  type="submit"
                  className="bhyt-logout-dialog__confirm"
                  disabled={submittingCreate || !keyName.trim()}
                >
                  {submittingCreate ? "Đang tạo..." : "Tạo key"}
                </button>
              </div>
            </form>
          ) : (
            <div className="bhyt-apikey-reveal">
              <h2 id="create-apikey-title">Lưu API key của bạn</h2>
              <p className="bhyt-apikey-warning">
                Key này chỉ hiển thị đúng một lần và không thể xem lại sau khi bạn đóng hộp thoại.
              </p>
              <div className="bhyt-apikey-secret-box">
                <code>{createdKey.api_key}</code>
                <button
                  type="button"
                  className="bhyt-apikey-secondary-btn"
                  onClick={() => void copyText(createdKey.api_key, "API key")}
                >
                  Sao chép
                </button>
              </div>
              <label className="bhyt-apikey-checkbox">
                <input
                  type="checkbox"
                  checked={savedConfirmed}
                  onChange={(event) => setSavedConfirmed(event.target.checked)}
                />
                <span>Tôi đã lưu key ở nơi an toàn</span>
              </label>
              <div className="bhyt-logout-dialog__actions">
                <button
                  type="button"
                  className="bhyt-logout-dialog__confirm"
                  onClick={closeCreateDialog}
                  disabled={!savedConfirmed}
                >
                  Đóng
                </button>
              </div>
            </div>
          )}
        </div>
      </dialog>

      <dialog
        ref={revokeDialogRef}
        className="bhyt-logout-dialog"
        aria-labelledby="revoke-apikey-title"
        onKeyDown={(event) => trapDialogTab(event, revokeDialogRef.current)}
        onClose={() => {
          setRevokeTarget(null);
          setRevokeError("");
        }}
        onClick={(event) => {
          if (event.target === event.currentTarget && !submittingRevoke) {
            setRevokeTarget(null);
          }
        }}
      >
        <div className="bhyt-logout-dialog__content">
          <h2 id="revoke-apikey-title">
            Thu hồi API key &ldquo;{revokeTarget?.name ?? ""}&rdquo;?
          </h2>
          <p className="bhyt-apikey-dialog-desc">
            Key này sẽ ngừng hoạt động trong vòng tối đa 60 giây và không thể khôi phục. Mọi ứng dụng đang dùng key này sẽ nhận lỗi 401.
          </p>
          {revokeError ? (
            <div className="bhyt-error" role="alert">
              {revokeError}
            </div>
          ) : null}
          <div className="bhyt-logout-dialog__actions">
            <button
              type="button"
              className="bhyt-logout-dialog__cancel"
              onClick={() => setRevokeTarget(null)}
              disabled={submittingRevoke}
            >
              Hủy
            </button>
            <button
              type="button"
              className="bhyt-logout-dialog__confirm bhyt-apikey-confirm-danger"
              onClick={() => void handleConfirmRevoke()}
              disabled={submittingRevoke}
            >
              {submittingRevoke ? "Đang thu hồi..." : "Thu hồi key"}
            </button>
          </div>
        </div>
      </dialog>
    </div>
  );
}
