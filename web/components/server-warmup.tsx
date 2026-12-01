"use client";

import { useAuth } from "../lib/auth-context";

export function ServerWarmupOverlay() {
    const { serverStatus, warmupStep } = useAuth();

    if (serverStatus === "ready") {
        return null;
    }

    const progressPercent = warmupStep === 1 ? 35 : warmupStep === 2 ? 75 : 100;

    return (
        <div className="server-warmup-overlay" aria-live="polite">
            <div className="server-warmup-card">
                <div className="warmup-glow" />

                <div className="warmup-logo-wrapper">
                    <img className="warmup-logo" src="/brand/medipay-wordmark.png" alt="MediPay" />
                </div>

                <div className="warmup-content">
                    <h2 className="warmup-title">Đang đánh thức máy chủ AI...</h2>
                </div>

                <div
                    className="warmup-progress-container"
                    role="progressbar"
                    aria-label="Đang khởi động hệ thống"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={progressPercent}
                >
                    <div className="warmup-progress-bar" style={{ width: `${progressPercent}%` }} />
                </div>
            </div>
        </div>
    );
}
