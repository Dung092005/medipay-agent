"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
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
};

type UsageSummary = {
  daily_used: number;
  daily_limit: number;
  active_keys: number;
  key_limit: number;
};

type SampleTab = "curl" | "python" | "js";

export default function DevelopersPage() {
  return (
    <AuthRoute>
      <DeveloperConsole />
    </AuthRoute>
  );
}

function DeveloperConsole() {
  const { user, authBypass, signInWithGoogle } = useAuth();
  const base = useMemo(() => getApiUrl(), []);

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
  const [needsReauth, setNeedsReauth] = useState(false);
  const [reauthing, setReauthing] = useState(false);
  const [notice, setNotice] = useState("");
  const [tab, setTab] = useState<SampleTab>("curl");
  const [confirm, setConfirm] = useState<KeyRecord | null>(null);

  const [testKey, setTestKey] = useState("");
  const [testPrompt, setTestPrompt] = useState("Quyền lợi BHYT khi khám trái tuyến được quy định như thế nào?");
  const [testing, setTesting] = useState(false);
  const [testOutput, setTestOutput] = useState("");
  const [testCitations, setTestCitations] = useState<ChatCitation[]>([]);

  const canManage = Boolean(user?.idToken || authBypass);

  const call = useCallback(
    async <T,>(path: string, init: RequestInit = {}): Promise<T> => {
      const execute = async (forceRefresh: boolean) => {
        const token =
          (await auth?.currentUser?.getIdToken(forceRefresh)) || user?.idToken || "";
        if (!token && !authBypass) {
          throw new Error("Vui lòng đăng nhập Google để quản lý API Key.");
        }
        const headers: Record<string, string> = { "Content-Type": "application/json" };
        if (token) {
          headers.Authorization = `Bearer ${token}`;
        }
        return fetch(`${base}/api/v1/developer${path}`, {
          ...init,
          cache: "no-store",
          headers,
        });
      };

      let response = await execute(false);
      if (response.status === 401 && auth?.currentUser) {
        response = await execute(true);
      }
      if (!response.ok) {
        const data = (await response.json().catch(() => null)) as { message?: string } | null;
        if (response.status === 401) {
          setNeedsReauth(true);
          throw new Error(
            "Phiên đăng nhập Google đã hết hạn hoặc không hợp lệ. Vui lòng bấm Đăng nhập lại bằng Google bên dưới.",
          );
        }
        setNeedsReauth(false);
        throw new Error(data?.message || `Lỗi máy chủ (HTTP ${response.status})`);
      }
      setNeedsReauth(false);
      if (response.status === 204) {
        return undefined as T;
      }
      return (await response.json()) as T;
    },
    [authBypass, base, user?.idToken],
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
      setTestKey(result.api_key);
      setName("");
      await refresh();
      setNotice("Đã tạo API Key mới. Hãy sao chép và lưu lại ngay — khóa đầy đủ chỉ hiển thị một lần.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tạo API Key.");
    } finally {
      setBusy(false);
    }
  }

  async function revoke(key: KeyRecord) {
    if (busy) return;
    setError("");
    setNotice("");
    setBusy(true);
    try {
      await call(`/keys/${encodeURIComponent(key.key_id)}`, { method: "DELETE" });
      setConfirm(null);
      await refresh();
      setNotice(`Đã thu hồi API Key "${key.name}".`);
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
      setError("Hãy tạo key mới hoặc dán mã sk_live_... vào ô thử nghiệm.");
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

  const samples: Record<SampleTab, string> = {
    curl: `# Hỗ trợ Authorization: Bearer <key> hoặc header X-API-Key: <key>\ncurl -X POST ${base}/api/v1/chat/completions \\\n  -H "Authorization: Bearer $MEDIPAY_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"medipay-agent","messages":[{"role":"user","content":"Quyền lợi BHYT là gì?"}]}'`,
    python: `from openai import OpenAI\nimport os\n\nclient = OpenAI(\n    base_url="${base}/api/v1",\n    api_key=os.environ["MEDIPAY_API_KEY"],\n)\nresponse = client.chat.completions.create(\n    model="medipay-agent",\n    messages=[{"role": "user", "content": "Quyền lợi BHYT là gì?"}],\n)\nprint(response.choices[0].message.content)`,
    js: `// Gọi từ server backend, không gắn API key trực tiếp ở trình duyệt.\nconst result = await fetch("${base}/api/v1/developer/chat", {\n  method: "POST",\n  headers: {\n    "X-API-Key": process.env.MEDIPAY_API_KEY,\n    "Content-Type": "application/json"\n  },\n  body: JSON.stringify({ message: "Quyền lợi BHYT là gì?" })\n});\nconsole.log(await result.json());`,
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
            <p>
              Tạo khóa bí mật để tích hợp trợ lý tra cứu BHYT &amp; viện phí MediPay vào dự án
              hoặc ứng dụng của bạn (tương thích chuẩn OpenAI SDK &amp; REST).
            </p>
          </div>
          <a className={styles.secondary} href="#quickstart">
            Hướng dẫn tích hợp ↓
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
          <div role="alert" className={styles.error}>
            <p style={{ margin: 0, color: "inherit" }}>{error}</p>
            {needsReauth ? (
              <div className={styles.actions} style={{ marginTop: 10 }}>
                <button
                  type="button"
                  className={styles.primary}
                  disabled={reauthing}
                  onClick={async () => {
                    setReauthing(true);
                    try {
                      const ok = await signInWithGoogle();
                      if (ok) {
                        setError("");
                        setNeedsReauth(false);
                      } else {
                        setNeedsReauth(true);
                        setError(
                          "Chưa nhận được phiên đăng nhập Google mới. Vui lòng thử bấm Đăng nhập lại bằng Google.",
                        );
                      }
                    } catch (err) {
                      setNeedsReauth(true);
                      setError(
                        err instanceof Error
                          ? err.message
                          : "Đăng nhập lại không thành công.",
                      );
                    } finally {
                      setReauthing(false);
                    }
                  }}
                >
                  {reauthing ? "Đang mở Google..." : "Đăng nhập lại bằng Google"}
                </button>
              </div>
            ) : null}
          </div>
        ) : null}
        {notice ? (
          <p role="status" className={styles.status}>
            {notice}
          </p>
        ) : null}

        <section className={styles.panel}>
          <h2>Tạo API Key</h2>
          <p>
            Giữ bí mật khóa API và không đưa lên mã nguồn công khai. Vì lý do bảo mật, hệ thống chỉ
            lưu mã băm một chiều và hiển thị đầy đủ key đúng một lần khi tạo.
          </p>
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
              disabled={
                busy || !name.trim() || active >= usage.key_limit || !canManage || needsReauth
              }
            >
              {busy ? "Đang tạo..." : "+ Tạo API Key"}
            </button>
          </form>

          {secret ? (
            <div className={styles.secret}>
              <strong>
                Lưu key ngay — bạn sẽ không thể xem lại mã đầy đủ sau khi đóng hộp này
              </strong>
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
          <p>Thu hồi key để vô hiệu hóa ngay lập tức mọi yêu cầu mới dùng mã đó.</p>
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
                  {keys.map((item) => (
                    <tr key={item.key_id}>
                      <td>
                        <strong>{item.name}</strong>
                        <code>{item.key_prefix}••••••••</code>
                      </td>
                      <td>
                        <span className={item.revoked_at ? styles.revoked : styles.active}>
                          {item.revoked_at ? "Đã thu hồi" : "Hoạt động"}
                        </span>
                      </td>
                      <td>{new Date(item.created_at).toLocaleDateString("vi-VN")}</td>
                      <td>{item.request_count}</td>
                      <td>
                        {item.last_used_at
                          ? new Date(item.last_used_at).toLocaleString("vi-VN")
                          : "Chưa dùng"}
                      </td>
                      <td>
                        {!item.revoked_at ? (
                          <button
                            type="button"
                            className={styles.danger}
                            onClick={() => setConfirm(item)}
                            disabled={busy}
                          >
                            Thu hồi
                          </button>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                  {keys.length === 0 ? (
                    <tr>
                      <td colSpan={6} className={styles.empty}>
                        Chưa có API Key nào. Hãy tạo khóa đầu tiên để tích hợp MediPay API.
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          )}

          {confirm ? (
            <div className={styles.confirm} role="dialog" aria-label="Xác nhận thu hồi key">
              <p>
                Thu hồi vĩnh viễn key <strong>{confirm.name}</strong> ({confirm.key_prefix}
                ••••••••)? Các ứng dụng đang dùng key này sẽ lập tức nhận lỗi 401.
              </p>
              <div className={styles.actions}>
                <button
                  type="button"
                  className={styles.danger}
                  onClick={() => void revoke(confirm)}
                  disabled={busy}
                >
                  Xác nhận thu hồi
                </button>
                <button type="button" className={styles.secondary} onClick={() => setConfirm(null)}>
                  Hủy
                </button>
              </div>
            </div>
          ) : null}
        </section>

        <section id="quickstart" className={styles.panel}>
          <h2>Quickstart — Tích hợp vào dự án</h2>
          <p>
            Hỗ trợ cả endpoint chuẩn OpenAI (<code>/api/v1/chat/completions</code>, model{" "}
            <code>medipay-agent</code>) và endpoint riêng của MediPay (
            <code>/api/v1/developer/chat</code>) với header <code>Authorization: Bearer</code>{" "}
            hoặc <code>X-API-Key</code>.
          </p>
          <div className={styles.endpoint}>
            <code>{base}/api/v1</code>
            <button type="button" className={styles.secondary} onClick={() => void copy(`${base}/api/v1`)}>
              Copy Base URL
            </button>
          </div>
          <div className={styles.tabs}>
            <button
              type="button"
              className={tab === "curl" ? styles.selected : styles.secondary}
              onClick={() => setTab("curl")}
            >
              cURL
            </button>
            <button
              type="button"
              className={tab === "python" ? styles.selected : styles.secondary}
              onClick={() => setTab("python")}
            >
              Python (OpenAI SDK)
            </button>
            <button
              type="button"
              className={tab === "js" ? styles.selected : styles.secondary}
              onClick={() => setTab("js")}
            >
              JavaScript
            </button>
            <button type="button" className={styles.secondary} onClick={() => void copy(samples[tab])}>
              Sao chép code
            </button>
          </div>
          <pre>
            <code>{samples[tab]}</code>
          </pre>
        </section>

        <section className={styles.panel}>
          <h2>Thử gọi API trực tiếp (Playground)</h2>
          <p>Dán mã API Key vừa tạo để kiểm tra nhanh luồng hỏi đáp GraphRAG và đếm quota.</p>
          <form className={styles.form} onSubmit={runPlayground}>
            <label className={styles.label}>
              API Key (<code>sk_live_...</code>)
              <input
                type="password"
                value={testKey}
                placeholder="Dán mã sk_live_... của bạn"
                onChange={(event) => setTestKey(event.target.value)}
                autoComplete="off"
              />
            </label>
            <label className={styles.label}>
              Câu hỏi BHYT
              <input
                value={testPrompt}
                maxLength={500}
                placeholder="Nhập câu hỏi BHYT..."
                onChange={(event) => setTestPrompt(event.target.value)}
              />
            </label>
            <button type="submit" className={styles.primary} disabled={testing}>
              {testing ? "Đang gọi API..." : "Gửi thử"}
            </button>
          </form>

          {testOutput ? (
            <div className={styles.playgroundResult}>
              <strong>Kết quả trả về từ MediPay API:</strong>
              <pre>{testOutput}</pre>
              {testCitations.length > 0 ? (
                <ul className={styles.citationsList}>
                  {testCitations.map((item, idx) => (
                    <li key={`${item.document_number}-${idx}`}>
                      <strong>{item.document_number || item.title}</strong>
                      {item.section_title ? ` — ${item.section_title}` : ""}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </section>

        <section id="hardware-showcase" className={styles.panel}>
          <h2>Ứng dụng thực tế — MediPay Voice Kiosk (ESP32)</h2>
          <p>
            Thiết bị phần cứng độc lập sử dụng chính API Key (<code>sk_live_...</code>) cấp trên cổng
            này để kết nối Wi-Fi qua <strong>AWS Voice Gateway</strong> và gọi{" "}
            <code>POST /api/v1/developer/chat</code>, sẵn sàng triển khai tại quầy tiếp đón bệnh viện
            và trạm y tế xã.
          </p>
          <div className={styles.kioskGrid}>
            <div className={styles.kioskVideoWrap}>
              <video
                className={styles.kioskVideo}
                controls
                playsInline
                preload="metadata"
                poster="/images/medipay-kiosk-poster.jpg"
              >
                <source src="/videos/medipay-kiosk-demo.mp4" type="video/mp4" />
              </video>
            </div>
            <div className={styles.kioskMeta}>
              <div className={styles.kioskSteps}>
                <span>ESP32 + Mic/Loa 5V</span>
                <span>→</span>
                <span>AWS Voice Gateway (STT/TTS)</span>
                <span>→</span>
                <span>POST /api/v1/developer/chat</span>
              </div>
              <ul className={styles.citationsList}>
                <li>
                  <strong>Độc lập không cần PC:</strong> Chạy trực tiếp bằng nguồn 5V / sạc dự phòng
                  qua Wi-Fi, không can thiệp vào hệ thống HIS hiện hữu.
                </li>
                <li>
                  <strong>Xác thực chuẩn API Key:</strong> Đính kèm header{" "}
                  <code>Authorization: Bearer sk_live_...</code> và theo dõi quota ngay tại bảng trên.
                </li>
                <li>
                  <strong>Thân thiện người cao tuổi:</strong> Bấm nút, hỏi tiếng Việt tự nhiên và nghe
                  phản hồi ngắn gọn từ lõi GraphRAG 319 văn bản pháp lý BHYT.
                </li>
              </ul>
              <div>
                <Link className={styles.secondary} href="/#hardware-kiosk">
                  Xem giới thiệu trên trang chủ ↗
                </Link>
              </div>
            </div>
          </div>
        </section>
      </section>
    </main>
  );
}
