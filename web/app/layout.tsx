import type { Metadata } from "next";
import { AuthProvider } from "../lib/auth-context";
import { OAuthCallbackBridge } from "../components/oauth-callback-bridge";
import "./globals.css";

export const metadata: Metadata = {
  metadataBase: new URL("https://medipay.tech"),
  applicationName: "MediPay Agent",
  title: "MediPay Agent — Trợ lý tra cứu BHYT có căn cứ",
  description:
    "Dự án học thuật hỗ trợ tra cứu văn bản pháp luật Bảo hiểm Y tế (BHYT) và quy định viện phí Việt Nam có trích dẫn nguồn.",
  icons: {
    icon: [
      { url: "/favicon.ico", sizes: "any" },
      { url: "/favicon-32x32.png", sizes: "32x32", type: "image/png" },
      { url: "/favicon-192x192.png", sizes: "192x192", type: "image/png" },
    ],
    shortcut: "/favicon.ico",
    apple: [{ url: "/apple-touch-icon.png", sizes: "180x180", type: "image/png" }],
  },
  verification: process.env.NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION
    ? { google: process.env.NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION }
    : undefined,
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="vi">
      <body>
        <OAuthCallbackBridge>
          <AuthProvider>{children}</AuthProvider>
        </OAuthCallbackBridge>
      </body>
    </html>
  );
}
