"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { useAuth } from "../../lib/auth-context";
import { DevPersonaSwitcher } from "../dev-persona-switcher";
import { useAdminFeedback } from "./feedback-context";
import { useReviewQueue } from "./review-context";

type AdminIconName = "archive" | "chevron" | "feedback" | "graph" | "logout" | "queue" | "settings" | "shield" | "user";

const unavailableModules: { label: string; description: string; icon: AdminIconName }[] = [
  { label: "Cài đặt hệ thống", description: "Đang phát triển", icon: "settings" },
];

export function AdminShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, signOut, authBypass } = useAuth();
  const { pendingCount, selectedReview } = useReviewQueue();
  const { pendingCount: feedbackPendingCount } = useAdminFeedback();

  function handleLogout() {
    signOut();
    router.replace("/login");
  }

  const isVbpl = pathname.startsWith("/admin/vbpl");
  const isGraph = pathname.startsWith("/admin/graph");
  const isFeedback = pathname.startsWith("/admin/feedback");
  const recordLabel = selectedReview?.domain === "hospital_fee_ocr"
    ? `Bảng kê #${selectedReview.title.match(/\d+/)?.[0] ?? selectedReview.id}`
    : selectedReview?.sourceName ?? "Bản ghi";

  const initials = (user?.displayName || user?.email || "A")
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() || "")
    .join("");

  return (
    <div className="admin-portal">
      <aside className="admin-shell-sidebar" aria-label="Điều hướng quản trị">
        <Link className="admin-shell-brand" href="/admin/review" aria-label="BHYT Knowledge Engine">
          <span className="admin-shell-brand-mark"><AdminIcon name="shield" /></span>
          <span><strong>BHYT Knowledge</strong><small>Engine Administration</small></span>
        </Link>

        <nav className="admin-shell-nav">
          <p>Không gian làm việc</p>
          <Link className={`admin-shell-nav-item${pathname === "/admin/review" ? " is-active" : ""}`} href="/admin/review">
            <AdminIcon name="queue" />
            <span><strong>Hàng đợi duyệt</strong><small>Review Queue</small></span>
            <em aria-label={`${pendingCount} bản chờ duyệt`}>{pendingCount}</em>
          </Link>
          <Link className={`admin-shell-nav-item${isVbpl ? " is-active" : ""}`} href="/admin/vbpl">
            <AdminIcon name="archive" />
            <span><strong>Kho văn bản nguồn</strong><small>VBPL Auto-Update</small></span>
          </Link>
          <Link className={`admin-shell-nav-item${isGraph ? " is-active" : ""}`} href="/admin/graph">
            <AdminIcon name="graph" />
            <span><strong>Đồ thị tri thức</strong><small>Neo4j &amp; Tra cứu văn bản</small></span>
          </Link>
          <Link className={`admin-shell-nav-item${isFeedback ? " is-active" : ""}`} href="/admin/feedback">
            <AdminIcon name="feedback" />
            <span><strong>Hỏi đáp &amp; góp ý</strong><small>Trao đổi ẩn danh</small></span>
            {feedbackPendingCount > 0 ? (
              <em aria-label={`${feedbackPendingCount} trao đổi chờ trả lời`}>{feedbackPendingCount}</em>
            ) : null}
          </Link>
          {unavailableModules.map((module) => (
            <button className="admin-shell-nav-item" key={module.label} type="button" disabled aria-disabled="true" title={`${module.label}: ${module.description}`}>
              <AdminIcon name={module.icon} />
              <span><strong>{module.label}</strong><small>{module.description}</small></span>
            </button>
          ))}
        </nav>

        <div className="admin-shell-sidebar-footer">
          <Link className="admin-shell-chat-link" href="/chat"><AdminIcon name="chevron" /><span>Về trợ lý Chat</span></Link>
          <div className="admin-shell-security"><AdminIcon name="shield" /><span><strong>Phiên quản trị nội bộ</strong><small>Google OAuth · Neon RBAC</small></span></div>
          <button type="button" onClick={handleLogout}><AdminIcon name="logout" /><span>Đăng xuất</span></button>
        </div>
      </aside>

      <div className="admin-shell-main">
        <header className="admin-shell-header">
          <nav className="admin-shell-breadcrumb" aria-label="Breadcrumb">
            <span>Admin</span><AdminIcon name="chevron" /><span>{isFeedback ? "Hỏi đáp & góp ý" : isGraph ? "Đồ thị tri thức" : isVbpl ? "Kho văn bản nguồn" : "Duyệt tri thức"}</span><AdminIcon name="chevron" /><strong>{isFeedback ? "Hỗ trợ người dùng ẩn danh" : isGraph ? "Neo4j GraphRAG" : isVbpl ? "VBPL Auto-Update" : recordLabel}</strong>
          </nav>
          <div className="admin-shell-header-actions">
            <span className="admin-dataset-tag"><i className="admin-live-dot" aria-hidden="true" />{isFeedback ? "Anonymous Feedback" : isGraph ? "Neo4j Live Graph" : isVbpl ? "VBPL Live Sync" : "Active Release"}</span>
            <div className="admin-profile"><span>{initials || <AdminIcon name="user" />}</span><div><strong>{user?.displayName || "Quản trị viên"}</strong><small>{user?.email || "Admin"}</small></div></div>
            <button className="admin-header-logout" type="button" onClick={handleLogout}><AdminIcon name="logout" /><span>Đăng xuất</span></button>
          </div>
        </header>
        <div className="admin-shell-content">
          {authBypass ? (
            <div style={{ padding: "12px 26px 0" }}>
              <DevPersonaSwitcher />
            </div>
          ) : null}
          {children}
        </div>
      </div>
    </div>
  );
}

function AdminIcon({ name }: { name: AdminIconName }) {
  const paths: Record<AdminIconName, ReactNode> = {
    archive: <><path d="M4 7h16v13H4z"/><path d="M3 4h18v3H3zM9 11h6"/></>,
    chevron: <path d="m9 18 6-6-6-6"/>,
    feedback: <><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><path d="M9 10h6M12 7v6"/></>,
    graph: <><circle cx="5" cy="12" r="2"/><circle cx="18" cy="6" r="2"/><circle cx="18" cy="18" r="2"/><path d="m7 11 9-4M7 13l9 4"/></>,
    logout: <><path d="M10 5H5v14h5M14 8l4 4-4 4M8 12h10"/></>,
    queue: <><path d="M5 4h14v16H5z"/><path d="M8 8h8M8 12h8M8 16h5"/></>,
    settings: <><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-2.8 2.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.6v.2h-4V21a1.7 1.7 0 0 0-1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1L4.2 17l.1-.1a1.7 1.7 0 0 0 .3-1.9A1.7 1.7 0 0 0 3 14H2.8v-4H3a1.7 1.7 0 0 0 1.6-1 1.7 1.7 0 0 0-.3-1.9L4.2 7 7 4.2l.1.1A1.7 1.7 0 0 0 9 4.6 1.7 1.7 0 0 0 10 3V2.8h4V3a1.7 1.7 0 0 0 1 1.6 1.7 1.7 0 0 0 1.9-.3l.1-.1L19.8 7l-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.6 1h.2v4H21a1.7 1.7 0 0 0-1.6 1Z"/></>,
    shield: <><path d="M12 2 20 5v6c0 5-3.4 9-8 11-4.6-2-8-6-8-11V5z"/><path d="m9 12 2 2 4-5"/></>,
    user: <><circle cx="12" cy="8" r="3"/><path d="M5 21a7 7 0 0 1 14 0"/></>,
  };
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{paths[name]}</svg>;
}
