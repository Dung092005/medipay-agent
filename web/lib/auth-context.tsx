"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  onAuthStateChanged,
  signInWithPopup,
  signOut as firebaseSignOut,
} from "firebase/auth";
import { auth, authBypassEnabled, firebaseConfigured, googleProvider } from "./firebase";
import { getApiUrl } from "./api";

export type UserRole = "admin" | "user";
export type DevPersona = "user-a" | "user-b" | "admin";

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
  signInWithGoogle: () => Promise<boolean>;
  signOut: () => Promise<void>;
  warmupServer: () => Promise<void>;
  isAdmin: boolean;
  roleSynced: boolean;
  authBypass: boolean;
  devPersona: DevPersona;
  setDevPersona: (persona: DevPersona) => void;
};

const AuthContext = createContext<AuthContextValue | null>(null);

const GOOGLE_CLIENT_ID =
  process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID ||
  "419992923844-mfdcpr3l6bm4rs7bmd57m8lq7jr8lvgs.apps.googleusercontent.com";

const LOCAL_STORAGE_KEY = "bhyt_auth_user";
export const AUTH_EXPIRED_EVENT = "medipay:auth-expired";
const OAUTH_CHANNEL = "medipay-google-oauth";
const OAUTH_CALLBACK_KEY = "medipay_google_oauth_callback";
const OAUTH_RETURN_KEY = "medipay_oauth_return_to";
const OAUTH_PENDING_MAX_AGE_MS = 5 * 60 * 1000;

type RoleSyncResult =
  | { status: "ok"; role: UserRole }
  | { status: "unauthorized" }
  | { status: "error" };

function decodeJwtPayload(token: string): Record<string, any> | null {
  try {
    const parts = token.split(".");
    if (parts.length < 2) return null;
    let b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    while (b64.length % 4) b64 += "=";
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) {
      bytes[i] = bin.charCodeAt(i);
    }
    const jsonStr =
      typeof TextDecoder === "function"
        ? new TextDecoder("utf-8").decode(bytes)
        : decodeURIComponent(escape(bin));
    return JSON.parse(jsonStr) as Record<string, any>;
  } catch {
    return null;
  }
}

function isJwtExpired(token: string, skewSeconds = 30): boolean {
  const payload = decodeJwtPayload(token);
  if (typeof payload?.exp !== "number") return false;
  return payload.exp * 1000 <= Date.now() + skewSeconds * 1000;
}

function clearStoredAuthUser(): void {
  try {
    localStorage.removeItem(LOCAL_STORAGE_KEY);
  } catch {
    // ignore storage errors
  }
}

function readStoredAuthUser(): AuthUser | null {
  try {
    const raw = localStorage.getItem(LOCAL_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AuthUser;
    if (parsed?.idToken && isJwtExpired(parsed.idToken)) {
      clearStoredAuthUser();
      return null;
    }
    if (parsed?.uid && parsed?.email) {
      return parsed;
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

const DEV_PERSONA_STORAGE_KEY = "medipay_dev_persona";

function readDevPersona(): DevPersona {
  if (typeof window === "undefined") return "user-a";
  try {
    const raw = localStorage.getItem(DEV_PERSONA_STORAGE_KEY);
    return raw === "user-b" || raw === "admin" ? raw : "user-a";
  } catch {
    return "user-a";
  }
}

function buildDevUser(persona: DevPersona): AuthUser {
  if (persona === "admin") {
    return {
      uid: "local-admin",
      email: "admin@local.dev",
      displayName: "Quản trị viên (Local)",
      photoURL: null,
      role: "admin",
      idToken: "",
    };
  }
  if (persona === "user-b") {
    return {
      uid: "local-user-b",
      email: "user-b@local.dev",
      displayName: "Người dùng B (Local)",
      photoURL: null,
      role: "user",
      idToken: "",
    };
  }
  return {
    uid: "local-user-a",
    email: "user-a@local.dev",
    displayName: "Người dùng A (Local)",
    photoURL: null,
    role: "user",
    idToken: "",
  };
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [devPersona, setDevPersonaState] = useState<DevPersona>("user-a");
  const [loading, setLoading] = useState(true);
  const [roleSynced, setRoleSynced] = useState(false);
  const [serverStatus, setServerStatus] = useState<ServerStatus>("checking");
  const [warmupStep, setWarmupStep] = useState(1);
  const [warmupMessage, setWarmupMessage] = useState("Đang kết nối máy chủ dịch vụ...");
  const warmupActiveRef = useRef(false);
  const lastSyncedRoleKeyRef = useRef<string>("");

  // 1. Initialize user from localStorage or Firebase
  useEffect(() => {
    // Check localStorage cache first (automatically evicts expired JWTs)
    const cached = readStoredAuthUser();
    if (cached) {
      setUser(cached);
      setLoading(false);
    }

    if (authBypassEnabled) {
      const initialPersona = readDevPersona();
      setDevPersonaState(initialPersona);
      setUser(buildDevUser(initialPersona));
      setRoleSynced(true);
      setLoading(false);
      return;
    }

    if (firebaseConfigured && auth) {
      const unsubscribe = onAuthStateChanged(auth, async (firebaseUser) => {
        if (firebaseUser) {
          const idToken = await firebaseUser.getIdToken();
          const roleRes = await fetchUserRole(firebaseUser.uid, idToken);
          const role: UserRole = roleRes.status === "ok" ? roleRes.role : "user";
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
            localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(authUser));
          } catch {
            // ignore
          }
        } else {
          // If no valid cached user, clear
          if (!readStoredAuthUser()) {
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

  // 1b. Always sync authoritative role from /api/v1/auth/me once per (uid, token) session
  useEffect(() => {
    if (authBypassEnabled) return;
    const uid = user?.uid ?? "";
    const idToken = user?.idToken ?? "";
    if (!uid || !idToken) {
      lastSyncedRoleKeyRef.current = "";
      setRoleSynced(true);
      return;
    }
    const syncKey = `${uid}:${idToken}`;
    if (lastSyncedRoleKeyRef.current === syncKey) {
      setRoleSynced(true);
      return;
    }

    let cancelled = false;
    setRoleSynced(false);
    void fetchUserRole(uid, idToken)
      .then((result) => {
        if (cancelled) return;
        if (result.status === "unauthorized") {
          clearStoredAuthUser();
          lastSyncedRoleKeyRef.current = "";
          setUser((prev) => (prev && prev.idToken === idToken ? null : prev));
          return;
        }
        if (result.status === "ok") {
          lastSyncedRoleKeyRef.current = syncKey;
          setUser((prev) => {
            if (!prev || prev.uid !== uid || prev.idToken !== idToken) return prev;
            if (prev.role === result.role) return prev;
            const updated: AuthUser = { ...prev, role: result.role };
            try {
              localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(updated));
            } catch {}
            return updated;
          });
        }
        // On transient "error", keep existing prev.role instead of downgrading admin to "user".
      })
      .finally(() => {
        if (!cancelled) {
          setRoleSynced(true);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [user?.uid, user?.idToken]);

  // 1c. Listen for API-reported 401 session expiration events
  useEffect(() => {
    if (authBypassEnabled || typeof window === "undefined") return;
    const onAuthExpired = () => {
      clearStoredAuthUser();
      lastSyncedRoleKeyRef.current = "";
      setUser(null);
      setRoleSynced(true);
    };
    window.addEventListener(AUTH_EXPIRED_EVENT, onAuthExpired);
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, onAuthExpired);
  }, []);

  // 1d. Proactively evict expired direct Google OAuth JWTs (Firebase refreshes its own tokens)
  useEffect(() => {
    if (authBypassEnabled || typeof window === "undefined") return;
    const token = user?.idToken ?? "";
    if (!token) return;
    if (firebaseConfigured && auth?.currentUser) return;

    const payload = decodeJwtPayload(token);
    if (typeof payload?.exp !== "number") return;

    const delayMs = payload.exp * 1000 - Date.now() - 15_000;
    const evictExpired = () => {
      clearStoredAuthUser();
      lastSyncedRoleKeyRef.current = "";
      setUser((prev) => (prev && prev.idToken === token ? null : prev));
      setRoleSynced(true);
    };

    if (delayMs <= 0) {
      evictExpired();
      return;
    }

    const timer = window.setTimeout(evictExpired, Math.min(delayMs, 2_147_483_647));
    return () => window.clearTimeout(timer);
  }, [user?.idToken]);

  // 2. Server Warmup Background Poller
  const warmupServer = useCallback(async () => {
    if (warmupActiveRef.current) return;
    warmupActiveRef.current = true;

    setServerStatus("waking");
    setWarmupStep(1);
    setWarmupMessage("Đang kết nối máy chủ MediPay...");

    const maxAttempts = 40; // up to 80s for cold start
    let attempt = 0;

    const poll = async () => {
      const apiBase = getApiUrl();
      while (attempt < maxAttempts) {
        attempt++;
        try {
          if (attempt > 3) {
            setWarmupStep(2);
            setWarmupMessage("Đang làm ấm bộ nhớ Vector & Kết nối dữ liệu BHYT...");
          }
          const controller = new AbortController();
          const timeoutId = setTimeout(() => controller.abort(), 4000);

          const res = await fetch(`${apiBase}/health`, {
            signal: controller.signal,
            cache: "no-store",
          }).catch(() => null);

          clearTimeout(timeoutId);

          if (res && (res.ok || res.status === 200)) {
            // Optionally pre-warm ready probe in background
            fetch(`${apiBase}/ready`, { cache: "no-store" }).catch(() => {});
            setWarmupStep(3);
            setWarmupMessage("Máy chủ và cơ sở tri thức đã sẵn sàng!");
            setServerStatus("ready");
            warmupActiveRef.current = false;
            return;
          }
        } catch {
          // continue polling
        }
        await new Promise((r) => setTimeout(r, 2000));
      }
      // If reached max attempts, mark ready anyway so user is not permanently blocked
      setServerStatus("ready");
      warmupActiveRef.current = false;
    };

    poll();
  }, []);

  // Automatically trigger warmup on initial mount
  useEffect(() => {
    warmupServer();
  }, [warmupServer]);

  const lastAppliedTokenRef = useRef<string>("");

  const applyOAuthHash = useCallback(async (hash: string): Promise<AuthUser | null> => {
    if (!/[#&]?(access_token|id_token)=/.test(hash)) return null;

    const params = new URLSearchParams(hash.replace(/^#/, ""));
    const idToken = params.get("id_token") || "";
    const accessToken = params.get("access_token") || "";
    const tokenToStore = idToken || accessToken;
    if (!tokenToStore) return null;

    try {
      localStorage.removeItem(OAUTH_CALLBACK_KEY);
    } catch {}

    if (lastAppliedTokenRef.current === tokenToStore) {
      const existingSame = readStoredAuthUser();
      if (existingSame?.idToken === tokenToStore) {
        setUser(existingSame);
        return existingSame;
      }
    }
    lastAppliedTokenRef.current = tokenToStore;

    let profile: Record<string, any> = (idToken ? decodeJwtPayload(idToken) : null) || {};
    const existing = readStoredAuthUser();
    const uidFromJwt = typeof profile.sub === "string" ? profile.sub : "";
    let role: UserRole =
      uidFromJwt && existing?.uid === uidFromJwt && existing?.role === "admin" ? "admin" : "user";

    let authUser: AuthUser = {
      uid: profile.sub || profile.id || `google-${Date.now()}`,
      email: profile.email || "user@google.com",
      displayName: profile.name || profile.given_name || "Người dùng Google",
      photoURL: profile.picture || null,
      role,
      idToken: tokenToStore,
    };

    setUser(authUser);
    setRoleSynced(false);
    setLoading(false);
    try {
      localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(authUser));
    } catch {}

    if (accessToken && (!profile.email || !profile.name || !profile.picture)) {
      try {
        const userRes = await fetch("https://www.googleapis.com/oauth2/v3/userinfo", {
          headers: { Authorization: `Bearer ${accessToken}` },
        });
        if (userRes.ok) {
          const userInfo = (await userRes.json()) as Record<string, any>;
          profile = { ...profile, ...userInfo };
          authUser = {
            ...authUser,
            uid: profile.sub || profile.id || authUser.uid,
            email: profile.email || authUser.email,
            displayName: profile.name || profile.given_name || authUser.displayName,
            photoURL: profile.picture || authUser.photoURL,
          };
          setUser(authUser);
          try {
            localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(authUser));
          } catch {}
        }
      } catch {
        // ignore network hiccup; JWT claims already populated
      }
    }

    const roleRes = await fetchUserRole(authUser.uid, authUser.idToken);
    if (roleRes.status === "unauthorized") {
      clearStoredAuthUser();
      lastSyncedRoleKeyRef.current = "";
      setUser(null);
      setRoleSynced(true);
      return null;
    }
    if (roleRes.status === "ok") {
      lastSyncedRoleKeyRef.current = `${authUser.uid}:${authUser.idToken}`;
      if (roleRes.role !== authUser.role) {
        authUser = { ...authUser, role: roleRes.role };
        setUser(authUser);
        try {
          localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(authUser));
        } catch {}
      }
    }
    setRoleSynced(true);

    return authUser;
  }, []);

  // Permanent OAuth callback & cross-tab storage synchronization
  useEffect(() => {
    if (authBypassEnabled || typeof window === "undefined") return;

    try {
      const pendingRaw = localStorage.getItem(OAUTH_CALLBACK_KEY);
      if (pendingRaw) {
        const parsed = JSON.parse(pendingRaw) as { hash?: string; ts?: number };
        const ageMs = Date.now() - Number(parsed?.ts || 0);
        if (parsed?.hash && ageMs >= 0 && ageMs < OAUTH_PENDING_MAX_AGE_MS) {
          void applyOAuthHash(String(parsed.hash));
        } else {
          localStorage.removeItem(OAUTH_CALLBACK_KEY);
        }
      }
    } catch {}

    const origin = window.location.origin;

    const onMessage = (event: MessageEvent) => {
      if (event.origin !== origin) return;
      if (!event.data || event.data.type !== "google-oauth-callback") return;
      void applyOAuthHash(String(event.data.hash || ""));
    };

    const onStorage = (event: StorageEvent) => {
      if (event.key === OAUTH_CALLBACK_KEY && event.newValue) {
        try {
          const parsed = JSON.parse(event.newValue) as { hash?: string };
          if (parsed?.hash) {
            void applyOAuthHash(String(parsed.hash));
          }
        } catch {}
        return;
      }
      if (event.key === LOCAL_STORAGE_KEY) {
        if (!event.newValue) {
          setUser(null);
          return;
        }
        try {
          const parsed = JSON.parse(event.newValue) as AuthUser;
          if (parsed?.idToken && isJwtExpired(parsed.idToken)) {
            clearStoredAuthUser();
            lastSyncedRoleKeyRef.current = "";
            setUser(null);
            setRoleSynced(true);
            return;
          }
          if (parsed?.uid && parsed?.email) {
            setUser(parsed);
            setLoading(false);
          }
        } catch {}
      }
    };

    window.addEventListener("message", onMessage);
    window.addEventListener("storage", onStorage);

    let channel: BroadcastChannel | null = null;
    try {
      if (typeof BroadcastChannel === "function") {
        channel = new BroadcastChannel(OAUTH_CHANNEL);
        channel.onmessage = (event: MessageEvent) => {
          if (!event.data || event.data.type !== "google-oauth-callback") return;
          try {
            channel?.postMessage({ type: "google-oauth-ack" });
          } catch {}
          void applyOAuthHash(String(event.data.hash || ""));
        };
      }
    } catch {}

    return () => {
      window.removeEventListener("message", onMessage);
      window.removeEventListener("storage", onStorage);
      try {
        channel?.close();
      } catch {}
    };
  }, [applyOAuthHash]);

  // 3. Google Sign In Handler (Supports same-tab redirect for top-level windows & hardened popup for iframes)
  const setDevPersona = useCallback((next: DevPersona) => {
    if (!authBypassEnabled) return;
    try {
      localStorage.setItem(DEV_PERSONA_STORAGE_KEY, next);
    } catch {
      // ignore storage errors
    }
    setDevPersonaState(next);
    setUser(buildDevUser(next));
    setRoleSynced(true);
  }, []);

  const signInWithGoogle = useCallback(async (): Promise<boolean> => {
    if (authBypassEnabled) {
      const persona = readDevPersona();
      const devUser = buildDevUser(persona);
      setDevPersonaState(persona);
      setUser(devUser);
      try {
        localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(devUser));
      } catch {}
      return true;
    }

    // Try Firebase first if fully configured
    if (firebaseConfigured && auth && googleProvider) {
      try {
        const result = await signInWithPopup(auth, googleProvider);
        const fbUser = result.user;
        const idToken = await fbUser.getIdToken();
        const roleRes = await fetchUserRole(fbUser.uid, idToken);
        const role: UserRole = roleRes.status === "ok" ? roleRes.role : "user";
        const authUser: AuthUser = {
          uid: fbUser.uid,
          email: fbUser.email || "",
          displayName: fbUser.displayName || "Người dùng",
          photoURL: fbUser.photoURL,
          role,
          idToken,
        };
        setUser(authUser);
        localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(authUser));
        return true;
      } catch (err: any) {
        console.warn("Firebase popup failed or not set up, falling back to Google OAuth:", err);
      }
    }

    const redirectUri = typeof window !== "undefined" ? window.location.origin : "http://localhost:3000";
    const oauthUrl =
      `https://accounts.google.com/o/oauth2/v2/auth?` +
      `client_id=${encodeURIComponent(GOOGLE_CLIENT_ID)}` +
      `&redirect_uri=${encodeURIComponent(redirectUri)}` +
      `&response_type=token%20id_token` +
      `&scope=${encodeURIComponent("openid email profile")}` +
      `&nonce=${crypto.randomUUID()}` +
      `&prompt=select_account`;

    const isEmbeddedIframe = typeof window !== "undefined" && window.self !== window.top;

    // Top-level pages (/developers, /login, /admin/login): use same-tab OAuth redirect.
    // This completely avoids popup blockers and Chrome COOP severing window.opener/popup.closed.
    if (!isEmbeddedIframe && typeof window !== "undefined") {
      const pathname = window.location.pathname || "/chat";
      const search = window.location.search || "";
      const nextParam = new URLSearchParams(search).get("next") || "";
      const safeNext = nextParam.startsWith("/") && !nextParam.startsWith("//") ? nextParam : "";
      const returnPath =
        pathname === "/admin/login"
          ? safeNext && safeNext.startsWith("/admin")
            ? safeNext
            : "/admin/review"
          : pathname === "/login"
            ? safeNext || "/chat"
            : `${pathname}${search}`;

      try {
        localStorage.removeItem(OAUTH_CALLBACK_KEY);
        localStorage.setItem(OAUTH_RETURN_KEY, JSON.stringify({ path: returnPath, ts: Date.now() }));
      } catch {}

      window.location.assign(oauthUrl);
      return new Promise<boolean>((resolve) => {
        setTimeout(() => resolve(false), 15000);
      });
    }

    // Embedded iframe (e.g. landing page /login?modal=1 dialog): hardened popup flow.
    return new Promise<boolean>((resolve, reject) => {
      try {
        localStorage.removeItem(OAUTH_RETURN_KEY);
        localStorage.removeItem(OAUTH_CALLBACK_KEY);
      } catch {}

      const previousToken = readStoredAuthUser()?.idToken || "";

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
      let channel: BroadcastChannel | null = null;
      let closeWatcher: ReturnType<typeof setInterval> | null = null;
      let graceTimer: ReturnType<typeof setTimeout> | null = null;

      const cleanup = () => {
        window.removeEventListener("message", onMessage);
        window.removeEventListener("storage", onStorage);
        try {
          channel?.close();
        } catch {}
        if (closeWatcher) {
          clearInterval(closeWatcher);
          closeWatcher = null;
        }
        if (graceTimer) {
          clearTimeout(graceTimer);
          graceTimer = null;
        }
      };

      const completeWithHash = async (hash: string) => {
        if (settled) return;
        settled = true;
        cleanup();
        try {
          popup.close();
        } catch {}
        const updated = await applyOAuthHash(hash);
        resolve(Boolean(updated?.idToken));
      };

      const completeWithStoredUser = async (stored: AuthUser) => {
        if (settled) return;
        settled = true;
        cleanup();
        try {
          popup.close();
        } catch {}
        if (stored.idToken) {
          setRoleSynced(false);
          const roleRes = await fetchUserRole(stored.uid, stored.idToken);
          if (roleRes.status === "unauthorized") {
            clearStoredAuthUser();
            lastSyncedRoleKeyRef.current = "";
            setUser(null);
            setRoleSynced(true);
            setLoading(false);
            resolve(false);
            return;
          }
          const updated: AuthUser =
            roleRes.status === "ok" ? { ...stored, role: roleRes.role } : stored;
          if (roleRes.status === "ok") {
            lastSyncedRoleKeyRef.current = `${updated.uid}:${updated.idToken}`;
          }
          setUser(updated);
          try {
            localStorage.setItem(LOCAL_STORAGE_KEY, JSON.stringify(updated));
          } catch {}
          setRoleSynced(true);
          setLoading(false);
          resolve(true);
          return;
        }
        setUser(stored);
        setLoading(false);
        resolve(true);
      };

      const checkStorageFallback = (): boolean => {
        try {
          const pendingRaw = localStorage.getItem(OAUTH_CALLBACK_KEY);
          if (pendingRaw) {
            const parsed = JSON.parse(pendingRaw) as { hash?: string };
            if (parsed?.hash && /[#&]?(access_token|id_token)=/.test(parsed.hash)) {
              void completeWithHash(String(parsed.hash));
              return true;
            }
          }
        } catch {}
        const fresh = readStoredAuthUser();
        if (fresh?.idToken && fresh.idToken !== previousToken) {
          completeWithStoredUser(fresh);
          return true;
        }
        return false;
      };

      const onMessage = (event: MessageEvent) => {
        if (event.origin !== redirectUri) return;
        if (!event.data || event.data.type !== "google-oauth-callback") return;
        const hash = String(event.data.hash || "");
        if (!/[#&]?(access_token|id_token)=/.test(hash)) return;
        void completeWithHash(hash);
      };

      const onStorage = (event: StorageEvent) => {
        if (event.key === OAUTH_CALLBACK_KEY && event.newValue) {
          try {
            const parsed = JSON.parse(event.newValue) as { hash?: string };
            const hash = String(parsed?.hash || "");
            if (/[#&]?(access_token|id_token)=/.test(hash)) {
              void completeWithHash(hash);
            }
          } catch {}
          return;
        }
        if (event.key === LOCAL_STORAGE_KEY && event.newValue) {
          try {
            const parsed = JSON.parse(event.newValue) as AuthUser;
            if (parsed?.idToken && parsed.idToken !== previousToken) {
              completeWithStoredUser(parsed);
            }
          } catch {}
        }
      };

      window.addEventListener("message", onMessage);
      window.addEventListener("storage", onStorage);
      try {
        if (typeof BroadcastChannel === "function") {
          channel = new BroadcastChannel(OAUTH_CHANNEL);
          channel.onmessage = (event: MessageEvent) => {
            if (!event.data || event.data.type !== "google-oauth-callback") return;
            try {
              channel?.postMessage({ type: "google-oauth-ack" });
            } catch {}
            const hash = String(event.data.hash || "");
            if (/[#&]?(access_token|id_token)=/.test(hash)) {
              void completeWithHash(hash);
            }
          };
        }
      } catch {}

      closeWatcher = setInterval(() => {
        if (!popup.closed || settled) return;
        if (closeWatcher) {
          clearInterval(closeWatcher);
          closeWatcher = null;
        }
        if (checkStorageFallback()) return;
        graceTimer = setTimeout(() => {
          if (settled || checkStorageFallback()) return;
          settled = true;
          cleanup();
          resolve(false);
        }, 1000);
      }, 400);
    });
  }, [applyOAuthHash]);

  const signOut = useCallback(async () => {
    try {
      localStorage.removeItem(LOCAL_STORAGE_KEY);
    } catch {}

    if (firebaseConfigured && auth) {
      try {
        await firebaseSignOut(auth);
      } catch {}
    }

    setUser(authBypassEnabled ? buildDevUser(readDevPersona()) : null);
    lastSyncedRoleKeyRef.current = "";
    setRoleSynced(authBypassEnabled);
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
      roleSynced: authBypassEnabled || roleSynced,
      authBypass: authBypassEnabled,
      devPersona,
      setDevPersona,
    }),
    [user, loading, serverStatus, warmupStep, warmupMessage, signInWithGoogle, signOut, warmupServer, isAdmin, roleSynced, devPersona, setDevPersona]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used inside AuthProvider");
  return context;
}

async function fetchUserRole(uid: string, idToken: string): Promise<RoleSyncResult> {
  if (!idToken || isJwtExpired(idToken)) return { status: "unauthorized" };
  const apiBase = getApiUrl();
  try {
    const res = await fetch(`${apiBase}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${idToken}` },
    });
    if (res.ok) {
      const data = await res.json();
      return { status: "ok", role: data.role === "admin" ? "admin" : "user" };
    }
    if (res.status === 401) {
      return { status: "unauthorized" };
    }
    if (res.status === 404) {
      const createRes = await fetch(`${apiBase}/api/v1/auth/register`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${idToken}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ uid }),
      });
      if (createRes.ok) {
        const data = await createRes.json();
        return { status: "ok", role: data.role === "admin" ? "admin" : "user" };
      }
      if (createRes.status === 401) {
        return { status: "unauthorized" };
      }
      return { status: "error" };
    }
    return { status: "error" };
  } catch {
    return { status: "error" };
  }
}
