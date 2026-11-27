"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  onAuthStateChanged,
  signInWithPopup,
  signOut as firebaseSignOut,
} from "firebase/auth";
import { AUTH_STORAGE_KEY, getApiUrl, isBackendReady } from "./api";
import { auth, authBypassEnabled, firebaseConfigured, googleProvider } from "./firebase";

export type UserRole = "admin" | "user";

export type AuthUser = {
  uid: string;
  email: string;
  displayName: string;
  photoURL: string | null;
  role: UserRole;
  idToken: string;
};

export type ServerStatus = "checking" | "waking" | "ready" | "error";

type AuthContextValue = {
  user: AuthUser | null;
  loading: boolean;
  serverStatus: ServerStatus;
  warmupStep: number;
  warmupMessage: string;
  signInWithGoogle: () => Promise<void>;
  signOut: () => Promise<void>;
  warmupServer: () => Promise<void>;
  isAdmin: boolean;
  authBypass: boolean;
};

const AuthContext = createContext<AuthContextValue | null>(null);

const API_URL = getApiUrl();
const GOOGLE_CLIENT_ID =
  process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID ||
  "419992923844-mfdcpr3l6bm4rs7bmd57m8lq7jr8lvgs.apps.googleusercontent.com";
const SERVER_UNAVAILABLE_MESSAGE = "Dịch vụ tra cứu đang tạm gián đoạn. Vui lòng thử lại.";

const LOCAL_GUEST: AuthUser = {
  uid: "dev-anonymous",
  email: "dev@localhost",
  displayName: "Khách trải nghiệm",
  photoURL: null,
  role: "user",
  idToken: "",
};

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [serverStatus, setServerStatus] = useState<ServerStatus>("checking");
  const [warmupStep, setWarmupStep] = useState(1);
  const [warmupMessage, setWarmupMessage] = useState("Đang kết nối máy chủ dịch vụ...");
  const warmupActiveRef = useRef(false);

  // 1. Initialize user from localStorage or Firebase
  useEffect(() => {
    // Check localStorage cache first
    try {
      const cached = localStorage.getItem(AUTH_STORAGE_KEY);
      if (cached) {
        const parsed = JSON.parse(cached) as AuthUser;
        if (parsed?.uid && parsed?.email) {
          setUser(parsed);
          setLoading(false);
        }
      }
    } catch {
      // Ignore localStorage errors
    }

    if (authBypassEnabled) {
      setUser((prev) => prev || LOCAL_GUEST);
      setLoading(false);
      return;
    }

    if (firebaseConfigured && auth) {
      const unsubscribe = onAuthStateChanged(auth, async (firebaseUser) => {
        if (firebaseUser) {
          const idToken = await firebaseUser.getIdToken();
          const role = await fetchUserRole(firebaseUser.uid, idToken);
          const authUser: AuthUser = {
            uid: firebaseUser.uid,
            email: firebaseUser.email || "",
            displayName: firebaseUser.displayName || "Người dùng",
            photoURL: firebaseUser.photoURL,
            role,
            idToken,
          };
          setUser(authUser);
          try {
            localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(authUser));
          } catch {
            // ignore
          }
        } else {
          // If no cached user, clear
          if (!localStorage.getItem(AUTH_STORAGE_KEY)) {
            setUser(null);
          }
        }
        setLoading(false);
      });
      return () => unsubscribe();
    } else {
      setLoading(false);
    }
  }, []);

  // 2. Server Warmup Background Poller
  const warmupServer = useCallback(async () => {
    if (warmupActiveRef.current) return;
    warmupActiveRef.current = true;

    setServerStatus("waking");
    setWarmupStep(1);
    setWarmupMessage("Đang đánh thức máy chủ đám mây (Render Instance)...");

    const start = Date.now();
    const deadline = start + 80_000;
    try {
      while (Date.now() < deadline) {
        const elapsed = Date.now() - start;
        if (elapsed >= 6_000) {
          setWarmupStep(2);
          setWarmupMessage("Đang chờ máy chủ kết nối dữ liệu BHYT...");
        }
        if (await probeBackend(Math.min(4_000, Math.max(1, deadline - Date.now())))) {
          setWarmupStep(3);
          setWarmupMessage("Máy chủ và cơ sở tri thức đã sẵn sàng!");
          setServerStatus("ready");
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, Math.min(2_000, Math.max(0, deadline - Date.now()))));
      }
      setWarmupMessage(SERVER_UNAVAILABLE_MESSAGE);
      setServerStatus("error");
    } finally {
      warmupActiveRef.current = false;
    }
  }, []);

  // Automatically trigger warmup on initial mount
  useEffect(() => {
    warmupServer();
  }, [warmupServer]);

  useEffect(() => {
    if (serverStatus !== "ready" && serverStatus !== "error") return;
    let active = true;
    const timer = window.setInterval(async () => {
      if (document.visibilityState !== "visible" || warmupActiveRef.current) return;
      const ready = await probeBackend(4_000);
      if (!active || warmupActiveRef.current) return;
      if (!ready) setWarmupMessage(SERVER_UNAVAILABLE_MESSAGE);
      setServerStatus(ready ? "ready" : "error");
    }, 30_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [serverStatus]);

  // 3. Google Sign In Handler (Supports GIS popup and Firebase popup)
  const signInWithGoogle = useCallback(async () => {
    if (authBypassEnabled) {
      setUser(LOCAL_GUEST);
      try {
        localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(LOCAL_GUEST));
      } catch {}
      return;
    }

    // Try Firebase first if fully configured
    if (firebaseConfigured && auth && googleProvider) {
      try {
        const result = await signInWithPopup(auth, googleProvider);
        const fbUser = result.user;
        const idToken = await fbUser.getIdToken();
        const role = await fetchUserRole(fbUser.uid, idToken);
        const authUser: AuthUser = {
          uid: fbUser.uid,
          email: fbUser.email || "",
          displayName: fbUser.displayName || "Người dùng",
          photoURL: fbUser.photoURL,
          role,
          idToken,
        };
        setUser(authUser);
        localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(authUser));
        return;
      } catch (err: any) {
        console.warn("Firebase popup failed or not set up, falling back to Google OAuth popup:", err);
      }
    }

    // Direct Google OAuth 2.0 Popup Flow.
    // The popup redirects back to our origin with tokens in the URL hash;
    // OAuthCallbackBridge (mounted in the root layout) forwards that hash to us
    // via postMessage and closes the popup. We only need to listen for it here,
    // instead of polling popup.location (which is fragile and blocked by COOP).
    return new Promise<void>((resolve, reject) => {
      const redirectUri = typeof window !== "undefined" ? window.location.origin : "http://localhost:3000";
      const oauthUrl = `https://accounts.google.com/o/oauth2/v2/auth?` +
        `client_id=${encodeURIComponent(GOOGLE_CLIENT_ID)}` +
        `&redirect_uri=${encodeURIComponent(redirectUri)}` +
        `&response_type=token%20id_token` +
        `&scope=${encodeURIComponent("openid email profile")}` +
        `&nonce=${crypto.randomUUID()}` +
        `&prompt=select_account`;

      const width = 500;
      const height = 600;
      const left = window.screenX + (window.outerWidth - width) / 2;
      const top = window.screenY + (window.outerHeight - height) / 2;

      const popup = window.open(
        oauthUrl,
        "GoogleSignIn",
        `width=${width},height=${height},left=${left},top=${top},status=no,toolbar=no,menubar=no`
      );

      if (!popup) {
        alert("Vui lòng cho phép popup để đăng nhập bằng Google.");
        reject(new Error("Popup blocked"));
        return;
      }

      let settled = false;

      const cleanup = () => {
        window.removeEventListener("message", onMessage);
        clearInterval(closeWatcher);
      };

      const completeSignIn = async (hash: string) => {
        if (settled) return;
        settled = true;
        cleanup();
        try {
          popup.close();
        } catch {}

        const params = new URLSearchParams(hash.replace(/^#/, ""));
        const idToken = params.get("id_token") || "";
        const accessToken = params.get("access_token") || "";
        if (!idToken) {
          reject(new Error("Google did not return an ID token"));
          return;
        }

        // Fetch Google User Profile using accessToken or decode idToken
        let profile: any = {};
        if (accessToken) {
          try {
            const userRes = await fetch("https://www.googleapis.com/oauth2/v3/userinfo", {
              headers: { Authorization: `Bearer ${accessToken}` },
            });
            if (userRes.ok) {
              profile = await userRes.json();
            }
          } catch {
            // ignore
          }
        }

        if (!profile.email && idToken) {
          try {
            const payloadBase64 = idToken.split(".")[1];
            profile = JSON.parse(atob(payloadBase64));
          } catch {
            // ignore
          }
        }

        const authUser: AuthUser = {
          uid: profile.sub || profile.id || `google-${Date.now()}`,
          email: profile.email || "user@google.com",
          displayName: profile.name || profile.given_name || "Người dùng Google",
          photoURL: profile.picture || null,
          role: "user",
          idToken,
        };

        setUser(authUser);
        try {
          localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(authUser));
        } catch {}

        // Also notify backend in background
        fetchUserRole(authUser.uid, authUser.idToken).catch(() => {});
        resolve();
      };

      const onMessage = (event: MessageEvent) => {
        if (event.origin !== redirectUri) return;
        if (!event.data || event.data.type !== "google-oauth-callback") return;
        const hash: string = event.data.hash || "";
        if (!/[#&]?(access_token|id_token)=/.test(hash)) return;
        void completeSignIn(hash);
      };

      window.addEventListener("message", onMessage);

      // Watchdog: user closed the popup without finishing.
      const closeWatcher = setInterval(() => {
        if (popup.closed && !settled) {
          settled = true;
          cleanup();
          resolve();
        }
      }, 500);
    });
  }, []);

  const signOut = useCallback(async () => {
    try {
      localStorage.removeItem(AUTH_STORAGE_KEY);
    } catch {}

    if (firebaseConfigured && auth) {
      try {
        await firebaseSignOut(auth);
      } catch {}
    }

    setUser(authBypassEnabled ? LOCAL_GUEST : null);
  }, []);

  const isAdmin = user?.role === "admin";

  const value = useMemo(
    () => ({
      user,
      loading,
      serverStatus,
      warmupStep,
      warmupMessage,
      signInWithGoogle,
      signOut,
      warmupServer,
      isAdmin,
      authBypass: authBypassEnabled,
    }),
    [user, loading, serverStatus, warmupStep, warmupMessage, signInWithGoogle, signOut, warmupServer, isAdmin]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used inside AuthProvider");
  return context;
}

async function probeBackend(timeoutMs: number): Promise<boolean> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await isBackendReady(controller.signal);
  } catch {
    return false;
  } finally {
    clearTimeout(timeout);
  }
}

async function fetchUserRole(uid: string, idToken: string): Promise<UserRole> {
  if (!idToken) return "user";
  try {
    const res = await fetch(`${API_URL}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${idToken}` },
    });
    if (res.ok) {
      const data = await res.json();
      return data.role || "user";
    }
    if (res.status === 404) {
      const createRes = await fetch(`${API_URL}/api/v1/auth/register`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${idToken}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ uid }),
      });
      if (createRes.ok) {
        const data = await createRes.json();
        return data.role || "user";
      }
    }
    return "user";
  } catch {
    return "user";
  }
}
