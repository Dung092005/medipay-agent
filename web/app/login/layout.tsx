import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Đăng nhập · MediPay Agent",
  description: "Đăng nhập Google cho trợ lý tra cứu BHYT MediPay Agent.",
  robots: { index: false, follow: false },
};

export default function LoginLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return children;
}
