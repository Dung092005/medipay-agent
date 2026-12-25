"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "../lib/auth-context";
import { ServerWarmupOverlay } from "./server-warmup";

export function AuthRoute({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const { user, loading } = useAuth();

  useEffect(() => {
    if (!loading && !user) {
      const next =
        typeof window !== "undefined"
          ? `${window.location.pathname}${window.location.search}`
          : "";
      const isSafeInternal =
        next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/login");
      router.replace(isSafeInternal ? `/login?next=${encodeURIComponent(next)}` : "/login");
    }
  }, [user, loading, router]);

  if (loading) {
    return (
      <main className="auth-loading" aria-live="polite">
        <div className="login-spinner" />
        <p>Đang kiểm tra phiên đăng nhập...</p>
      </main>
    );
  }

  if (!user) return null;

  return (
    <>
      <ServerWarmupOverlay />
      {children}
    </>
  );
}
