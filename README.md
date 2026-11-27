# MediPay Agent

Trợ lý AI tra cứu **BHYT / viện phí** trên corpus văn bản pháp lý đã kiểm chứng.
Trả lời theo luồng GraphRAG: tìm bằng chứng → xếp hạng → mới sinh câu trả lời.

## Chạy nhanh (local)

```powershell
# API
.\.venv\Scripts\python.exe -m uvicorn src.main:app --host 0.0.0.0 --port 8000 --reload

# Web
cd web
npm run dev
```

## Tích hợp API chat

Mở `/docs` trên URL backend để xem Swagger. Client gửi Firebase ID token trong
header `Authorization: Bearer <token>`.
Nếu dùng đăng nhập Google trực tiếp, gửi Google ID token được cấp cho client ID
đã cấu hình. Đặt `GOOGLE_CLIENT_ID` ở backend và `NEXT_PUBLIC_GOOGLE_CLIENT_ID`
ở web cùng giá trị khi dùng OAuth client riêng.

```http
POST /api/v1/chat
Content-Type: application/json
Authorization: Bearer <token>

{"message":"Tôi có thể tra cứu quyền lợi BHYT ở đâu?"}
```

API trả JSON với `response` và `citations`. Với `POST /api/v1/chat/stream`,
gửi cùng payload và đọc luồng `text/event-stream` từ phản hồi POST. Luồng thành
công kết thúc bằng `final` rồi `done`. Nếu lỗi xảy ra sau khi mở luồng, API
gửi sự kiện `error`.

Gọi `GET /ready` để kiểm tra backend có thể phục vụ. Khi một phụ thuộc bắt buộc
gián đoạn, API trả `503` và `status: degraded`. `GET /api/v1/status` trả cùng
trạng thái với payload ngắn gọn.

Lỗi HTTP trả `code`, `message` và `request_id`. Khi nhận `429`, đọc
`Retry-After` để biết số giây cần chờ. Dùng `X-Request-ID` để tra log. Nếu
client web chạy ở domain khác, thêm origin của nó vào `CORS_ORIGINS` trên backend.

## Cấu trúc chính

```text
src/            FastAPI + GraphRAG + agents
web/            Next.js chat UI
database/       Postgres / Qdrant / Neo4j / pipeline / release tools
data/clean/     Corpus serving (CSV)
docs/           Hướng dẫn thuyết trình + corpus + Qdrant
presentation/   Pitch deck / demo
```

## Đọc trước khi thuyết trình

1. **`docs/HUONG_DAN_THUYET_TRINH.md`** — hiểu 3 DB, loại search, infra, tối ưu câu trả lời  
2. `docs/SERVING_CORPUS.md` — số liệu release đang chạy  
3. `ARCHITECTURE.md` — bản kiến trúc đầy đủ (tham chiếu kỹ thuật)

## Release hiện tại

- Dataset: `snapshot-5dfc6bb64d046a1c`
- ~318 documents · Qdrant alias `medical_legal_active`
