"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuth } from "../../lib/auth-context";

export default function LoginPage() {
  const router = useRouter();
  const { user, loading, roleSynced, signInWithGoogle } = useAuth();
  const [signingIn, setSigningIn] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [isModal, setIsModal] = useState(false);

  useEffect(() => {
    setIsModal(new URLSearchParams(window.location.search).get("modal") === "1");
  }, []);

  useEffect(() => {
    if (!loading && roleSynced && user) {
      const nextParam = new URLSearchParams(window.location.search).get("next") || "";
      const safeNext = nextParam.startsWith("/") && !nextParam.startsWith("//") ? nextParam : "";
      if (safeNext && (!safeNext.startsWith("/admin") || user.role === "admin")) {
        router.replace(safeNext);
      } else {
        router.replace(user.role === "admin" ? "/admin/review" : "/chat");
      }
    }
  }, [user, loading, roleSynced, router]);

  const pageClassName = `login-page${isModal ? " login-page--modal" : ""}`;
  const cardClassName = `login-card${isModal ? " login-card--modal" : ""}`;

  const handleGoogleLogin = async () => {
    try {
      setSigningIn(true);
      setErrorMsg("");
      await signInWithGoogle();
    } catch (err: any) {
      console.error("Sign in failed:", err);
      if (err?.message !== "Popup blocked") {
        setErrorMsg("Đăng nhập không thành công. Vui lòng thử lại.");
      }
    } finally {
      setSigningIn(false);
    }
  };

  if (loading || (Boolean(user) && !roleSynced)) {
    return (
      <main className={pageClassName}>
        <div className={cardClassName}>
          <div className="login-spinner" />
          <p>Đang kiểm tra phiên đăng nhập...</p>
        </div>
      </main>
    );
  }

  if (user) return null;

  return (
    <main className={pageClassName}>
      <section className={cardClassName} aria-labelledby="login-title">
        <div className={`login-brand${isModal ? " login-brand--modal" : ""}`}>
          <img className="login-brand-logo" src="/brand/medipay-wordmark.png" alt="MediPay" />
        </div>

        <div className="login-heading">
          <p>Chào mừng bạn đến với</p>
          <h1 id="login-title">Trợ lý Pháp luật BHYT</h1>
          <span>Đăng nhập bằng tài khoản Google để tra cứu thông tin quyền lợi, mức đóng và viện phí BHYT.</span>
        </div>

        {errorMsg && (
          <div className="login-error" role="alert">
            {errorMsg}
          </div>
        )}

        <button
          className={`login-google-btn ${signingIn ? "loading" : ""}`}
          type="button"
          onClick={handleGoogleLogin}
          disabled={signingIn}
        >
          {signingIn ? (
            <>
              <div className="login-btn-spinner" />
              Đang mở cửa sổ Google...
            </>
          ) : (
            <>
              <svg viewBox="0 0 24 24" width="20" height="20">
                <path d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z" fill="#4285F4" />
                <path d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" fill="#34A853" />
                <path d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" fill="#FBBC05" />
                <path d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" fill="#EA4335" />
              </svg>
              Đăng nhập bằng Google
            </>
          )}
        </button>

        <p className="login-notice">
          <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="12" cy="12" r="9" />
            <path d="M12 11v5M12 8h.01" />
          </svg>
          Bảo mật thông tin người dùng tra cứu.
        </p>

        <p style={{ margin: "4px 0 0", fontSize: 12, lineHeight: 1.5, color: "#62736d", textAlign: "center" }}>
          MediPay Agent là dự án học thuật tra cứu pháp luật BHYT (không thu mật khẩu hay thông tin thẻ thanh toán).{" "}
          <Link href="/" style={{ color: "#0f766e", textDecoration: "underline" }}>Trang chủ</Link>
          {" · "}
          <Link href="/privacy" style={{ color: "#0f766e", textDecoration: "underline" }}>Chính sách bảo mật</Link>
        </p>
      </section>
    </main>
  );
}
