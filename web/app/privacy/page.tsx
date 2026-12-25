import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "Chính sách bảo mật · MediPay Agent",
  description:
    "Thông tin minh bạch về dự án học thuật MediPay Agent — trợ lý tra cứu pháp luật BHYT và viện phí Việt Nam.",
};

export default function PrivacyPage() {
  return (
    <main
      style={{
        minHeight: "100vh",
        background: "#fbf6ef",
        color: "#1b2a24",
        padding: "48px 20px",
        fontFamily: "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif",
      }}
    >
      <article
        style={{
          maxWidth: 760,
          margin: "0 auto",
          background: "#ffffff",
          border: "1px solid #e4ddd1",
          borderRadius: 16,
          padding: "36px 32px",
          lineHeight: 1.65,
        }}
      >
        <p style={{ margin: 0, fontSize: 13, fontWeight: 600, color: "#0f766e" }}>
          MEDIPAY AGENT · CHÍNH SÁCH MINH BẠCH &amp; BẢO MẬT
        </p>
        <h1 style={{ margin: "8px 0 16px", fontSize: 28, lineHeight: 1.25 }}>
          Chính sách bảo mật &amp; Giới thiệu dự án
        </h1>

        <p>
          <strong>MediPay Agent</strong> là dự án nghiên cứu học thuật (mã nguồn mở tại{" "}
          <a
            href="https://github.com/Dung092005/medipay-agent"
            target="_blank"
            rel="noopener noreferrer"
            style={{ color: "#0f766e", textDecoration: "underline" }}
          >
            github.com/Dung092005/medipay-agent
          </a>
          ) hỗ trợ người dân và sinh viên tra cứu văn bản pháp luật về{" "}
          <strong>Bảo hiểm Y tế (BHYT)</strong> và quy định viện phí tại Việt Nam.
        </p>

        <h2 style={{ marginTop: 28, fontSize: 19 }}>
          1. Không xử lý thanh toán, không thu thông tin nhạy cảm
        </h2>
        <p>
          Mặc dù tên gọi là &ldquo;MediPay Agent&rdquo; (từ dự án phân tích viện phí BHYT),{" "}
          <strong>ứng dụng không phải cổng thanh toán hay dịch vụ tài chính thương mại</strong>.
          Hệ thống <strong>không bao giờ</strong> yêu cầu hoặc lưu trữ mật khẩu, mã OTP, số điện
          thoại, thông tin thẻ ngân hàng hay thẻ tín dụng.
        </p>

        <h2 style={{ marginTop: 24, fontSize: 19 }}>
          2. Dữ liệu đăng nhập Google OAuth được dùng như thế nào?
        </h2>
        <p>
          MediPay Agent chỉ sử dụng <strong>Google OAuth 2.0</strong> để xác thực người dùng và
          lưu lịch sử hội thoại tra cứu cá nhân. Dữ liệu tối thiểu được lưu gồm:
        </p>
        <ul style={{ paddingLeft: 20 }}>
          <li>Mã định danh Google (<code>sub</code>/<code>uid</code>), email và tên hiển thị.</li>
          <li>Ảnh đại diện công khai từ tài khoản Google (chỉ để hiển thị trong giao diện).</li>
          <li>Nội dung câu hỏi và câu trả lời tra cứu BHYT do bạn chủ động gửi.</li>
        </ul>

        <h2 style={{ marginTop: 24, fontSize: 19 }}>3. English Summary</h2>
        <p style={{ color: "#42524c", fontSize: 15 }}>
          MediPay Agent is a non-commercial university research project providing grounded Q&amp;A
          over Vietnamese public Health Insurance (BHYT) legal documents. Despite the name, it does{" "}
          <strong>not</strong> process payments and never collects passwords, phone numbers, OTPs, or
          credit card details. Google OAuth is used solely for sign-in (email, display name, profile
          photo) and saving user chat history. Source code:{" "}
          <a
            href="https://github.com/Dung092005/medipay-agent"
            target="_blank"
            rel="noopener noreferrer"
            style={{ color: "#0f766e", textDecoration: "underline" }}
          >
            github.com/Dung092005/medipay-agent
          </a>
          .
        </p>

        <div
          style={{
            marginTop: 32,
            paddingTop: 20,
            borderTop: "1px solid #ece6dc",
            display: "flex",
            gap: 16,
            flexWrap: "wrap",
          }}
        >
          <Link href="/" style={{ color: "#0f766e", fontWeight: 600, textDecoration: "none" }}>
            ← Về trang chủ
          </Link>
          <Link href="/chat" style={{ color: "#0f766e", fontWeight: 600, textDecoration: "none" }}>
            Mở trợ lý tra cứu BHYT →
          </Link>
        </div>
      </article>
    </main>
  );
}
