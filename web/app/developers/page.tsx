"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { AuthRoute } from "../../components/auth-route";
import { ChatCitation, getApiUrl } from "../../lib/api";
import { useAuth } from "../../lib/auth-context";
import { auth } from "../../lib/firebase";
import styles from "./developers.module.css";

type KeyRecord = {
  key_id: string;
  name: string;
  key_prefix: string;
  created_at: string;
  revoked_at: string | null;
  last_used_at: string | null;
  request_count: number;
  can_copy?: boolean;
};

type UsageSummary = {
  daily_used: number;
  daily_limit: number;
  active_keys: number;
  key_limit: number;
};

type SampleTab = "curl" | "python" | "js";

const base = getApiUrl();
const docs = `${base}/docs`;

export default function DevelopersPage() {
  return (
    <AuthRoute>
      <DeveloperConsole />
    </AuthRoute>
  );
}

function DeveloperConsole() {
  const { user, authBypass } = useAuth();
  const [keys, setKeys] = useState<KeyRecord[]>([]);
  const [usage, setUsage] = useState<UsageSummary>({
    daily_used: 0,
    daily_limit: 100,
    active_keys: 0,
    key_limit: 5,
  });
  const [loadingList, setLoadingList] = useState(true);
  const [name, setName] = useState("");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [tab, setTab] = useState<SampleTab>("curl");
  const [confirm, setConfirm] = useState<KeyRecord | null>(null);
  const [knownSecrets, setKnownSecrets] = useState<Record<string, string>>({});
  const [copyingKeyId, setCopyingKeyId] = useState("");
  const [copiedKeyId, setCopiedKeyId] = useState("");

  const [testKey, setTestKey] = useState("");
  const [testPrompt, setTestPrompt] = useState("Xin chào");
  const [testing, setTesting] = useState(false);
  const [testOutput, setTestOutput] = useState("");
  const [testCitations, setTestCitations] = useState<ChatCitation[]>([]);

  const canManage = Boolean(user?.idToken || authBypass);

  const call = useCallback(
    async <T,>(path: string, init: RequestInit = {}): Promise<T> => {
      const token = (await auth?.currentUser?.getIdToken()) || user?.idToken || "";
      if (!token && !authBypass) {
        throw new Error("Vui lòng đăng nhập Google để quản lý API Key.");
      }
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (token) {
        headers.Authorization = `Bearer ${token}`;
      }
      const response = await fetch(`${base}/api/v1/developer${path}`, {
        ...init,
        cache: "no-store",
        headers,
      });
      if (!response.ok) {
        const data = (await response.json().catch(() => null)) as { message?: string } | null;
        throw new Error(data?.message || `Lỗi máy chủ (HTTP ${response.status})`);
      }
      if (response.status === 204) {
        return undefined as T;
      }
      return (await response.json()) as T;
    },
    [authBypass, user?.idToken],
  );

  const refresh = useCallback(async () => {
    const [nextKeys, nextUsage] = await Promise.all([
      call<KeyRecord[]>("/keys"),
      call<UsageSummary>("/usage"),
    ]);
    setKeys(nextKeys);
    setUsage(nextUsage);
  }, [call]);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      if (!canManage) {
        setLoadingList(false);
        return;
      }
      try {
        const [nextKeys, nextUsage] = await Promise.all([
          call<KeyRecord[]>("/keys"),
          call<UsageSummary>("/usage"),
        ]);
        if (!cancelled) {
          setKeys(nextKeys);
          setUsage(nextUsage);
          setError("");
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Không thể tải danh sách API Key.");
        }
      } finally {
        if (!cancelled) {
          setLoadingList(false);
        }
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [call, canManage]);

  async function create(event: FormEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setError("Vui lòng nhập tên gợi nhớ cho API Key.");
      return;
    }
    if (busy) return;
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const result = await call<KeyRecord & { api_key: string }>("/keys", {
        method: "POST",
        body: JSON.stringify({ name: trimmed }),
      });
      setSecret(result.api_key);
      setKnownSecrets((prev) => ({ ...prev, [result.key_id]: result.api_key }));
      setTestKey(result.api_key);
      setName("");
      await refresh();
      setNotice("Đã tạo API Key mới. Bạn có thể sao chép ngay hoặc dùng nút Sao chép ở bảng bên dưới.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tạo API Key.");
    } finally {
      setBusy(false);
    }
  }

  async function revoke() {
    if (!confirm || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await call<void>(`/keys/${encodeURIComponent(confirm.key_id)}`, {
        method: "DELETE",
      });
      const revokedId = confirm.key_id;
      setKnownSecrets((prev) => {
        const next = { ...prev };
        delete next[revokedId];
        return next;
      });
      setConfirm(null);
      setSecret("");
      await refresh();
      setNotice("Đã thu hồi API Key.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể thu hồi API Key.");
    } finally {
      setBusy(false);
    }
  }

  async function runPlayground(event: FormEvent) {
    event.preventDefault();
    const key = testKey.trim();
    const message = testPrompt.trim();
    if (!key) {
      setError("Hãy tạo key hoặc dán mã sk_live_... vào ô thử nghiệm.");
      return;
    }
    if (!message) {
      setError("Vui lòng nhập câu hỏi để thử gọi API.");
      return;
    }
    if (testing) return;
    setTesting(true);
    setError("");
    setTestOutput("");
    setTestCitations([]);
    try {
      const response = await fetch(`${base}/api/v1/developer/chat`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${key}`,
        },
        body: JSON.stringify({ message }),
      });
      const payload = (await response.json().catch(() => null)) as {
        response?: string;
        citations?: ChatCitation[];
        message?: string;
      } | null;
      if (!response.ok) {
        throw new Error(payload?.message || `API trả về HTTP ${response.status}`);
      }
      setTestOutput(payload?.response || "");
      setTestCitations(payload?.citations || []);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gọi thử API thất bại.");
    } finally {
      setTesting(false);
    }
  }

  async function copy(value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setNotice("Đã sao chép vào clipboard.");
    } catch {
      setNotice("Không thể tự động sao chép. Vui lòng chọn đoạn mã và bấm Ctrl+C.");
    }
  }

  async function copyRowKey(item: KeyRecord) {
    if (copyingKeyId) return;
    setError("");
    if (!(item.can_copy || knownSecrets[item.key_id])) {
      setError(
        "Key cũ này được tạo trước khi bật tính năng sao chép lại. Hãy tạo key sk_live_ mới để sao chép nhanh bất kỳ lúc nào.",
      );
      return;
    }
    setCopyingKeyId(item.key_id);
    try {
      let fullKey = knownSecrets[item.key_id];
      if (!fullKey) {
        const res = await call<{ key_id: string; api_key: string }>(
          `/keys/${encodeURIComponent(item.key_id)}/secret`,
        );
        fullKey = res.api_key;
        setKnownSecrets((prev) => ({ ...prev, [item.key_id]: fullKey }));
      }
      await copy(fullKey);
      setSecret(fullKey);
      if (!testKey.trim()) {
        setTestKey(fullKey);
      }
      setCopiedKeyId(item.key_id);
      window.setTimeout(() => {
        setCopiedKeyId((current) => (current === item.key_id ? "" : current));
      }, 2000);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể lấy mã API Key để sao chép.");
    } finally {
      setCopyingKeyId("");
    }
  }

  const samples: Record<SampleTab, string> = {
    curl: `curl -X POST ${base}/api/v1/chat/completions \\\n  -H "Authorization: Bearer $MEDIPAY_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"medipay-agent","messages":[{"role":"user","content":"Quyền lợi BHYT là gì?"}]}'`,
    python: `from openai import OpenAI\nimport os\n\nclient = OpenAI(\n    base_url="${base}/api/v1",\n    api_key=os.environ["MEDIPAY_API_KEY"],\n)\nresponse = client.chat.completions.create(\n    model="medipay-agent",\n    messages=[{"role": "user", "content": "Quyền lợi BHYT là gì?"}],\n)\nprint(response.choices[0].message.content)`,
    js: `// Gọi từ server backend, không gắn API key trực tiếp ở trình duyệt.\nconst result = await fetch("${base}/api/v1/developer/chat", {\n  method: "POST",\n  headers: {\n    "Authorization": \`Bearer \${process.env.MEDIPAY_API_KEY}\`,\n    "Content-Type": "application/json"\n  },\n  body: JSON.stringify({ message: "Quyền lợi BHYT là gì?" })\n});\nconsole.log(await result.json());`,
  };

  const active = keys.filter((k) => !k.revoked_at).length;

  return (
    <main className={styles.shell}>
      <header className={styles.header}>
        <Link href="/chat" className={styles.back}>
          ← Quay lại Chat
        </Link>
        <span className={styles.eyebrow}>MEDIPAY DEVELOPER PLATFORM</span>
        <span>{user?.displayName || user?.email || "Developer"}</span>
      </header>

      <section className={styles.content}>
        <div className={styles.hero}>
          <div>
            <p className={styles.eyebrow}>MEDIPAY API</p>
            <h1>API Keys</h1>
            <p>Tạo khóa bí mật để tích hợp trợ lý tra cứu BHYT &amp; viện phí MediPay vào ứng dụng của bạn.</p>
          </div>
          <a className={styles.secondary} href={docs} target="_blank" rel="noreferrer">
            API Reference ↗
          </a>
        </div>

        <div className={styles.stats}>
          <div>
            <span>Key đang hoạt động</span>
            <strong>
              {active} / {usage.key_limit}
            </strong>
          </div>
          <div>
            <span>Lượt gọi hôm nay (UTC)</span>
            <strong>
              {usage.daily_used} / {usage.daily_limit}
            </strong>
          </div>
          <div>
            <span>Tổng lượt gọi tất cả key</span>
            <strong>{keys.reduce((sum, item) => sum + item.request_count, 0)}</strong>
          </div>
        </div>

        {error ? (
          <p role="alert" className={styles.error}>
            {error}
          </p>
        ) : null}
        {notice ? (
          <p role="status" className={styles.status}>
            {notice}
          </p>
        ) : null}

        <section className={styles.panel}>
          <h2>Tạo API Key</h2>
          <p>Giữ bí mật khóa API và không đưa lên mã nguồn công khai. Key đang hoạt động có thể sao chép lại nhanh trong bảng bên dưới.</p>
          <form className={styles.form} onSubmit={create}>
            <label className={styles.label}>
              Tên key
              <input
                value={name}
                maxLength={80}
                placeholder="VD: Backend ứng dụng của tôi"
                onChange={(event) => setName(event.target.value)}
                required
              />
            </label>
            <button
              type="submit"
              className={styles.primary}
              disabled={busy || !name.trim() || active >= usage.key_limit || !canManage}
            >
              {busy ? "Đang tạo..." : "+ Tạo API Key"}
            </button>
          </form>

          {secret ? (
            <div className={styles.secret}>
              <strong>Lưu key ngay — bạn sẽ không thể xem lại mã đầy đủ sau khi đóng hộp này</strong>
              <code>{secret}</code>
              <div className={styles.actions}>
                <button type="button" onClick={() => void copy(secret)} className={styles.primary}>
                  Sao chép key
                </button>
                <button type="button" className={styles.secondary} onClick={() => setSecret("")}>
                  Đã lưu
                </button>
              </div>
            </div>
          ) : null}
        </section>

        <section className={styles.panel}>
          <h2>Key của bạn</h2>
          <p>Thu hồi key để vô hiệu hóa ngay lập tức các yêu cầu mới dùng mã đó.</p>
          {loadingList ? (
            <p className={styles.empty}>Đang tải danh sách API Key...</p>
          ) : (
            <div className={styles.tableWrap}>
              <table>
                <thead>
                  <tr>
                    <th>Tên / Key</th>
                    <th>Trạng thái</th>
                    <th>Ngày tạo</th>
                    <th>Lượt gọi</th>
                    <th>Lần dùng cuối</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {keys.map((item) => {
                    const copyable = Boolean(item.can_copy || knownSecrets[item.key_id]);
                    const isCopied = copiedKeyId === item.key_id;
                    const isCopying = copyingKeyId === item.key_id;
                    return (
                      <tr key={item.key_id}>
                        <td>
                          <strong>{item.name}</strong>
                          <div className={styles.keyRow}>
                            <code>{item.key_prefix}••••••••</code>
                            {!item.revoked_at ? (
                              <button
                                type="button"
                                disabled={isCopying}
                                className={`${styles.copyIconBtn}${isCopied ? ` ${styles.isCopied}` : ""}${!copyable ? ` ${styles.isLegacy}` : ""}`}
                                aria-label={`Sao chép key ${item.name}`}
                                title={
                                  copyable
                                    ? isCopied
                                      ? "Đã sao chép!"
                                      : "Sao chép đầy đủ API Key"
                                    : "Key cũ chưa lưu bản mã hóa — bấm để xem hướng dẫn"
                                }
                                onClick={() => void copyRowKey(item)}
                              >
                                {isCopied ? <CheckIcon /> : <CopyIcon />}
                              </button>
                            ) : null}
                          </div>
                        </td>
                        <td>
                          <span className={item.revoked_at ? styles.revoked : styles.active}>
                            {item.revoked_at ? "Đã thu hồi" : "Hoạt động"}
                          </span>
                        </td>
                        <td>{new Date(item.created_at).toLocaleDateString("vi-VN")}</td>
                        <td>{item.request_count}</td>
                        <td>
                          {item.last_used_at ? new Date(item.last_used_at).toLocaleString("vi-VN") : "Chưa dùng"}
                        </td>
                        <td>
                          {!item.revoked_at ? (
                            <button
                              type="button"
                              disabled={busy}
                              className={styles.danger}
                              onClick={() => setConfirm(item)}
                            >
                              Thu hồi
                            </button>
                          ) : null}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {!keys.length ? (
                <p className={styles.empty}>Bạn chưa có API Key nào. Hãy tạo key đầu tiên ở khung phía trên để bắt đầu tích hợp.</p>
              ) : null}
            </div>
          )}

          {confirm ? (
            <div className={styles.confirm} role="alert">
              <strong>Thu hồi key &ldquo;{confirm.name}&rdquo;?</strong>
              <p>Mọi ứng dụng đang sử dụng key này sẽ lập tức bị từ chối truy cập (HTTP 401).</p>
              <div className={styles.actions}>
                <button type="button" className={styles.danger} disabled={busy} onClick={() => void revoke()}>
                  {busy ? "Đang xử lý..." : "Xác nhận thu hồi"}
                </button>
                <button type="button" className={styles.secondary} disabled={busy} onClick={() => setConfirm(null)}>
                  Hủy
                </button>
              </div>
            </div>
          ) : null}
        </section>

        <section className={styles.panel}>
          <h2>Thử gọi API trực tiếp</h2>
          <p>Dán key vừa tạo (<code>sk_live_...</code>) và gửi thử một câu hỏi tới <code>POST /api/v1/developer/chat</code>.</p>
          <form className={styles.form} onSubmit={runPlayground}>
            <label className={styles.label}>
              API Key
              <input
                type="password"
                value={testKey}
                placeholder="sk_live_..."
                onChange={(event) => setTestKey(event.target.value)}
              />
            </label>
            <label className={styles.label}>
              Câu hỏi thử nghiệm
              <input
                value={testPrompt}
                maxLength={500}
                placeholder="VD: Xin chào hoặc Quyền lợi BHYT 5 năm liên tục?"
                onChange={(event) => setTestPrompt(event.target.value)}
              />
            </label>
            <button type="submit" className={styles.primary} disabled={testing}>
              {testing ? "Đang gọi API..." : "Gửi thử"}
            </button>
          </form>

          {testOutput ? (
            <div className={styles.playgroundResult}>
              <strong>Phản hồi từ MediPay API:</strong>
              <pre>{testOutput}</pre>
              {testCitations.length ? (
                <ul className={styles.citationsList}>
                  {testCitations.map((citation, index) => (
                    <li key={`${citation.document_number}-${index}`}>
                      {citation.document_number || citation.title} — {citation.section_title}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </section>

        <section className={styles.panel}>
          <h2>Quickstart</h2>
          <p>Base URL tương thích OpenAI SDK (non-streaming, một tin nhắn user).</p>
          <div className={styles.endpoint}>
            <code>{base}/api/v1</code>
            <button type="button" className={styles.secondary} onClick={() => void copy(`${base}/api/v1`)}>
              Copy
            </button>
          </div>
          <p>
            Model: <code>medipay-agent</code> · Authorization: <code>Bearer YOUR_API_KEY</code>
          </p>
          <div className={styles.tabs}>
            {(["curl", "python", "js"] as const).map((item) => (
              <button
                type="button"
                key={item}
                className={tab === item ? styles.selected : styles.secondary}
                onClick={() => setTab(item)}
              >
                {item === "js" ? "JavaScript" : item === "curl" ? "cURL" : "Python"}
              </button>
            ))}
            <button type="button" className={styles.secondary} onClick={() => void copy(samples[tab])}>
              Copy code
            </button>
          </div>
          <pre>{samples[tab]}</pre>
          <p>
            Native REST API: <code>POST /api/v1/developer/chat</code> trả về câu trả lời và danh sách nguồn trích dẫn. API Key không có quyền đọc lịch sử hội thoại cá nhân hay cổng quản trị.
          </p>
        </section>
      </section>
    </main>
  );
}

function CopyIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="9" y="9" width="13" height="13" rx="2" />
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="m5 12 5 5L20 7" />
    </svg>
  );
}
