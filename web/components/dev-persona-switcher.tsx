"use client";

import { usePathname, useRouter } from "next/navigation";
import { useAuth, type DevPersona } from "../lib/auth-context";

const PERSONA_OPTIONS: { id: DevPersona; label: string }[] = [
  { id: "user-a", label: "User A" },
  { id: "user-b", label: "User B" },
  { id: "admin", label: "Admin" },
];

export function DevPersonaSwitcher() {
  const { authBypass, devPersona, setDevPersona } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  if (!authBypass) return null;

  function choose(next: DevPersona) {
    setDevPersona(next);
    if (next === "admin") {
      if (!pathname.startsWith("/admin")) {
        router.push("/admin/feedback");
      }
    } else if (pathname.startsWith("/admin")) {
      router.push("/feedback");
    }
  }

  return (
    <div
      style={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        gap: 8,
        padding: "8px 14px",
        marginBottom: 14,
        border: "1px dashed #176b67",
        borderRadius: 12,
        background: "#eef8f4",
        fontSize: 12.5,
      }}
      aria-label="Chế độ test local"
    >
      <strong style={{ color: "#104e4b" }}>Local Dev Mode:</strong>
      {PERSONA_OPTIONS.map((opt) => {
        const active = devPersona === opt.id;
        return (
          <button
            key={opt.id}
            type="button"
            onClick={() => choose(opt.id)}
            style={{
              padding: "4px 11px",
              borderRadius: 8,
              border: active ? "1px solid #176b67" : "1px solid rgba(13,13,12,0.16)",
              background: active ? "#176b67" : "#ffffff",
              color: active ? "#ffffff" : "#152e30",
              fontWeight: 700,
              cursor: "pointer",
            }}
          >
            {opt.label}
          </button>
        );
      })}
      <span style={{ color: "#567073", marginLeft: "auto" }}>
        Đổi vai trò để test ẩn danh / phân quyền không cần .env
      </span>
    </div>
  );
}
