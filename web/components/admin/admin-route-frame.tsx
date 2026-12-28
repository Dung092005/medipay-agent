"use client";

import { useEffect } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useAuth } from "../../lib/auth-context";
import { useAdminAuth } from "./auth-context";
import { AdminShell } from "./admin-shell";

export function AdminRouteFrame({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { authBypass, setDevPersona } = useAuth();
  const { isAuthenticated, isReady, isAdmin } = useAdminAuth();
  const isLoginRoute = pathname === "/admin/login";

  useEffect(() => {
    if (isReady && !isLoginRoute && !isAuthenticated) {
      const next = encodeURIComponent(pathname || "/admin/review");
      router.replace(`/admin/login?next=${next}`);
    }
    if (isReady && isAuthenticated && !isAdmin && !isLoginRoute && !authBypass) {
      router.replace("/");
    }
  }, [authBypass, isAuthenticated, isAdmin, isLoginRoute, isReady, pathname, router]);

  if (isLoginRoute) return children;

  if (isReady && isAuthenticated && !isAdmin && authBypass) {
    return (
      <main className="admin-auth-loading" aria-live="polite">
        <p>Đang ở vai trò User trong Local Dev Mode.</p>
        <button
          type="button"
          className="admin-button admin-button-primary"
          onClick={() => setDevPersona("admin")}
        >
          Chuyển sang Admin (Local Dev)
        </button>
      </main>
    );
  }

  if (!isReady || !isAuthenticated || !isAdmin) {
    return <main className="admin-auth-loading" aria-live="polite"><span className="admin-loading-mark" aria-hidden="true" /><p>Đang kiểm tra phiên quản trị...</p></main>;
  }

  return <AdminShell>{children}</AdminShell>;
}
