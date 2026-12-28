"use client";

import { createContext, useCallback, useContext, useMemo, useState } from "react";
import { fetchAdminFeedbackPendingCount } from "../../lib/api";
import { useAuth } from "../../lib/auth-context";
import { useVisibilityPolling } from "../feedback-shared";

type FeedbackContextValue = {
  pendingCount: number;
  refreshPendingCount: () => Promise<void>;
  setPendingCount: (value: number) => void;
};

const FeedbackContext = createContext<FeedbackContextValue | null>(null);
const POLL_INTERVAL_MS = 30_000;

export function FeedbackProvider({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();
  const [pendingCount, setPendingCount] = useState(0);

  const refreshPendingCount = useCallback(async () => {
    if (user?.role !== "admin") return;
    try {
      const count = await fetchAdminFeedbackPendingCount();
      setPendingCount(count);
    } catch {
      // Keep last known count on transient polling failure
    }
  }, [user?.role]);

  useVisibilityPolling(refreshPendingCount, POLL_INTERVAL_MS, user?.role === "admin", true);

  const effectivePendingCount = user?.role === "admin" ? pendingCount : 0;

  const value = useMemo<FeedbackContextValue>(
    () => ({ pendingCount: effectivePendingCount, refreshPendingCount, setPendingCount }),
    [effectivePendingCount, refreshPendingCount],
  );

  return <FeedbackContext.Provider value={value}>{children}</FeedbackContext.Provider>;
}

export function useAdminFeedback() {
  const context = useContext(FeedbackContext);
  if (!context) throw new Error("useAdminFeedback phải được dùng bên trong FeedbackProvider.");
  return context;
}
