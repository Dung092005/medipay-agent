# Hướng dẫn gắn Redis (Caching & Rate Limiting)

Mục tiêu: dùng **Redis** làm bộ nhớ đệm dùng chung (shared cache) và giới hạn tốc độ (distributed rate limit / cost quota) cho Backend FastAPI mà vẫn đảm bảo nguyên tắc **Fail-open / Graceful Fallback** (nếu Redis mất kết nối, hệ thống tự lùi về RAM mà không sập API).

---

## 1. Redis đang làm gì trong MediPay Agent?

| Thành phần | File liên quan | Vai trò |
| :--- | :--- | :--- |
| **RAG Cache (L2/L3/L4)** | `src/integrations/redis_cache.py`, `src/services/chat.py` | Lưu cache cho **Query Embedding**, **RetrievalBundle** (Postgres + Qdrant + Neo4j) và **Câu trả lời an toàn (low-risk)** theo từng `release_id` + TTL (`REDIS_CACHE_TTL_SECONDS`). |
| **Rate Limit & Cost Quota** | `src/api/limits.py`, `src/main.py` | Chặn spam theo sliding-window (`RedisRateLimiter`) và giới hạn quota chi phí ngày (`RedisCostQuota`), tự fallback sang `InMemory` nếu mạng Redis gián đoạn. |
| **Cấu hình gộp URL** | `src/config.py` | `effective_redis_url` đọc ưu tiên `REDIS_URL`, nếu trống tự dùng `RATE_LIMIT_REDIS_URL` → chỉ cần 1 Redis instance duy nhất cho toàn bộ backend. |

---

## 2. Tạo Redis miễn phí trên Cloud (Upstash — khuyên dùng)

1. Vào [https://upstash.com](https://upstash.com) → đăng nhập bằng GitHub / Google (gói Free không yêu cầu thẻ tín dụng).
2. Bấm **Create Database**:
   - **Name:** `medipay-redis`
   - **Region:** chọn `ap-southeast-1` (Singapore — gần Việt Nam và cùng vùng Neon Postgres của nhóm).
3. Mở tab **Connect** → copy đường link **Redis URL** có dạng:
   ```text
   rediss://default:<password>@<endpoint>.upstash.io:6379
   ```
   *(Lưu ý giao thức `rediss://` có 2 chữ `s` để bật mã hóa TLS).*

*(Nếu chạy offline bằng Docker Compose: dùng `redis://localhost:6379/0` với service `redis` đã định nghĩa sẵn trong `docker-compose.yml`).*

---

## 3. Cấu hình biến môi trường

### Trên máy local (`.env` — tuyệt đối KHÔNG commit lên GitHub)

```env
REDIS_URL=rediss://default:<password>@<endpoint>.upstash.io:6379
RATE_LIMIT_REDIS_URL=rediss://default:<password>@<endpoint>.upstash.io:6379
REDIS_CACHE_TTL_SECONDS=300
REDIS_SOCKET_TIMEOUT_SECONDS=1.5
```

### Trên Render (Production)

Vào Render Dashboard → Service `medipay-api` → **Environment** → thêm hoặc cập nhật:
- `RATE_LIMIT_REDIS_URL` = `rediss://default:<password>@<endpoint>.upstash.io:6379`
- *(Tùy chọn)* `REDIS_CACHE_TTL_SECONDS` = `300`

---

## 4. Kiểm tra kết nối & chạy Unit Test

```powershell
.\.venv\Scripts\Activate.ps1

# 1. Smoke-test kết nối thật tới Upstash/Redis (ping + set/get/delete)
python scripts/verify_redis_connection.py

# 2. Chạy toàn bộ Unit Test cho Redis Cache, Fallback Rate Limit và Chat Runtime
pytest tests/test_integrations/test_redis.py tests/test_services/test_limits.py tests/test_services/test_chat.py -v
```

Kết quả đạt yêu cầu khi:
- `verify_redis_connection.py` in JSON có `"ok": true`, `"ping": true`, `"roundtrip_ok": true`.
- `pytest` báo **`19 passed`**.
