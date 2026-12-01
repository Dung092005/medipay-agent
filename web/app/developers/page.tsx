"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { AuthRoute } from "../../components/auth-route";
import { getApiUrl } from "../../lib/api";
import { useAuth } from "../../lib/auth-context";
import { auth } from "../../lib/firebase";
import styles from "./developers.module.css";

type Key = {key_id:string; name:string; key_prefix:string; created_at:string; revoked_at:string|null; last_used_at:string|null; request_count:number};
const base = getApiUrl();
const docs = `${base}/docs`;

export default function DevelopersPage(){return <AuthRoute><DeveloperConsole/></AuthRoute>}
function DeveloperConsole(){
  const {user} = useAuth();
  const [keys,setKeys] = useState<Key[]>([]);
  const [name,setName] = useState("");
  const [secret,setSecret] = useState("");
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [notice,setNotice] = useState("");
  const [tab,setTab] = useState<"curl"|"python"|"js">("curl");
  const [confirm,setConfirm] = useState<Key|null>(null);
  const call = useCallback(async(path:string,init:RequestInit={})=>{
    const token = await auth?.currentUser?.getIdToken() || user?.idToken;
    if(!token) throw new Error("Vui lòng đăng nhập Google để quản lý API Key.");
    const r = await fetch(`${base}/api/v1/developer${path}`,{...init,cache:"no-store",headers:{"Content-Type":"application/json",Authorization:`Bearer ${token}`}});
    if(!r.ok){const data=await r.json().catch(()=>null);throw new Error(data?.message || `HTTP ${r.status}`)}
    return r.status===204?null:r.json();
  },[user?.idToken]);
  const refresh = useCallback(async()=>{setKeys(await call("/keys"))},[call]);
  useEffect(()=>{setSecret("");setKeys([]);setError("");if(user?.idToken) void refresh().catch(e=>setError(e.message));},[refresh,user?.idToken]);
  async function create(e:FormEvent){e.preventDefault();setError("");setNotice("");setBusy(true);try{const result=await call("/keys",{method:"POST",body:JSON.stringify({name:name.trim()})});setSecret(result.api_key);setName("");await refresh()}catch(e){setError(e instanceof Error?e.message:"Không thể tạo key")}finally{setBusy(false)}}
  async function revoke(){if(!confirm)return;setBusy(true);setError("");try{await call(`/keys/${encodeURIComponent(confirm.key_id)}`,{method:"DELETE"});setConfirm(null);setSecret("");await refresh();setNotice("Đã thu hồi API Key.")}catch(e){setError(e instanceof Error?e.message:"Không thể thu hồi key")}finally{setBusy(false)}}
  async function copy(value:string){try{await navigator.clipboard.writeText(value);setNotice("Đã sao chép.")}catch{setNotice("Không thể sao chép tự động. Hãy chọn và sao chép thủ công.")}}
  const samples = {
    curl:`curl -X POST ${base}/api/v1/chat/completions \\\n  -H "Authorization: Bearer $MEDIPAY_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model":"medipay-agent","messages":[{"role":"user","content":"Quyền lợi BHYT là gì?"}]}'`,
    python:`from openai import OpenAI\nimport os\n\nclient = OpenAI(\n    base_url="${base}/api/v1",\n    api_key=os.environ["MEDIPAY_API_KEY"],\n)\nresponse = client.chat.completions.create(\n    model="medipay-agent",\n    messages=[{"role": "user", "content": "Quyền lợi BHYT là gì?"}],\n)\nprint(response.choices[0].message.content)`,
    js:`// Chay tren server, khong de key trong frontend.\nconst result = await fetch("${base}/api/v1/developer/chat", {\n  method: "POST",\n  headers: {\n    "Authorization": \`Bearer \${process.env.MEDIPAY_API_KEY}\`,\n    "Content-Type": "application/json"\n  },\n  body: JSON.stringify({message: "Quyền lợi BHYT là gì?"})\n});\nconsole.log(await result.json());`
  };
  const active=keys.filter(k=>!k.revoked_at).length;
  return <main className={styles.shell}>
    <header className={styles.header}><Link href="/" className={styles.back}>← MediPay</Link><span className={styles.eyebrow}>DEVELOPER PLATFORM</span><span>{user?.displayName}</span></header>
    <section className={styles.content}><div className={styles.hero}><div><p className={styles.eyebrow}>MEDIPAY API</p><h1>API Keys</h1><p>Đưa trợ lý tra cứu BHYT và viện phí của MediPay vào ứng dụng của bạn.</p></div><a className={styles.secondary} href={docs} target="_blank" rel="noreferrer">API Reference ↗</a></div>
    <div className={styles.stats}><div><span>Key đang hoạt động</span><strong>{active} / 5</strong></div><div><span>Lượt gọi của các key hiển thị</span><strong>{keys.reduce((s,k)=>s+k.request_count,0)}</strong></div><div><span>Hạn mức mỗi tài khoản / ngày UTC</span><strong>100</strong></div></div>
    {error && <p role="alert" className={styles.error}>{error}</p>}{notice&&<p role="status">{notice}</p>}
    <section className={styles.panel}><h2>Tạo API Key</h2><p>Key chỉ được hiển thị một lần. Giữ bí mật và chỉ sử dụng từ máy chủ.</p><form className={styles.form} onSubmit={create}><label className={styles.label}>Tên key<input value={name} maxLength={80} placeholder="VD: Backend ứng dụng của tôi" onChange={e=>setName(e.target.value)} required/></label><button className={styles.primary} disabled={busy||!name.trim()||active>=5||!user?.idToken}>+ Tạo API Key</button></form>
    {secret&&<div className={styles.secret}><strong>Lưu key ngay — sẽ không thể xem lại</strong><code>{secret}</code><div className={styles.actions}><button onClick={()=>void copy(secret)} className={styles.primary}>Sao chép key</button><button className={styles.secondary} onClick={()=>setSecret("")}>Đã lưu</button></div></div>}</section>
    <section className={styles.panel}><h2>Key của bạn</h2><p>Thu hồi key để ngăn các request mới sử dụng key đó.</p><div className={styles.tableWrap}><table><thead><tr><th>Tên / Key</th><th>Trạng thái</th><th>Ngày tạo</th><th>Lượt gọi</th><th>Lần dùng cuối</th><th></th></tr></thead><tbody>{keys.map(k=><tr key={k.key_id}><td><strong>{k.name}</strong><code>{k.key_prefix}••••••••</code></td><td><span className={k.revoked_at?styles.revoked:styles.active}>{k.revoked_at?"Đã thu hồi":"Hoạt động"}</span></td><td>{new Date(k.created_at).toLocaleDateString("vi-VN")}</td><td>{k.request_count}</td><td>{k.last_used_at?new Date(k.last_used_at).toLocaleString("vi-VN"):"Chưa dùng"}</td><td>{!k.revoked_at&&<button disabled={busy} className={styles.danger} onClick={()=>setConfirm(k)}>Thu hồi</button>}</td></tr>)}</tbody></table>{!keys.length&&<p className={styles.empty}>Chưa có API Key. Tạo key đầu tiên để bắt đầu.</p>}</div>{confirm&&<div className={styles.confirm} role="alert"><strong>Thu hồi key {confirm.name}?</strong><p>Ứng dụng đang dùng key này sẽ không gọi được API nữa.</p><div className={styles.actions}><button className={styles.danger} disabled={busy} onClick={()=>void revoke()}>Xác nhận thu hồi</button><button className={styles.secondary} disabled={busy} onClick={()=>setConfirm(null)}>Hủy</button></div></div>}</section>
    <section className={styles.panel}><h2>Quickstart</h2><p>Base URL tương thích OpenAI SDK (non-streaming, một tin nhắn user).</p><div className={styles.endpoint}><code>{base}/api/v1</code><button className={styles.secondary} onClick={()=>void copy(`${base}/api/v1`)}>Copy</button></div><p>Model: <code>medipay-agent</code> · Authorization: <code>Bearer YOUR_API_KEY</code></p><div className={styles.tabs}>{(["curl","python","js"] as const).map(t=><button key={t} className={tab===t?styles.selected:styles.secondary} onClick={()=>setTab(t)}>{t==="js"?"JavaScript":t==="curl"?"cURL":"Python"}</button>)}<button className={styles.secondary} onClick={()=>void copy(samples[tab])}>Copy code</button></div><pre>{samples[tab]}</pre><p>Native REST API: <code>POST /api/v1/developer/chat</code> trả về câu trả lời và danh sách nguồn trích dẫn. Key không có quyền đọc hội thoại hoặc quản trị.</p></section>
    </section></main>
}
