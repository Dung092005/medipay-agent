"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "../lib/auth-context";
import { ServerWarmupOverlay } from "./server-warmup";

export function AuthRoute({ children }: { children: React.ReactNode }) {
    const router = useRouter();
    const { user, loading } = useAuth();

    useEffect(() => {
        // Chỉ đá về /login KHI đã kiểm tra xong (loading === false) mà vẫn không có user
        if (!loading && !user) {
            router.replace("/login");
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
            {/* Có thể tạm ẩn dòng dưới nếu đang dev UI mà chưa bật Backend */}
            {/* <ServerWarmupOverlay /> */}
            {children}
        </>
    );
}