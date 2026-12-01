import type { Metadata } from "next";
import { AuthProvider } from "../lib/auth-context";
import { OAuthCallbackBridge } from "../components/oauth-callback-bridge";
import "./globals.css";

export const metadata: Metadata = {
    title: "BHYT AI - Trợ lý y tế số",
    description: "Trợ lý tra cứu bảo hiểm y tế và viện phí Việt Nam.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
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