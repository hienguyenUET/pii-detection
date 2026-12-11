# Inspection service: tách lõi che dữ liệu khỏi mitmproxy

Trạng thái: **đã duyệt và triển khai (10/12/2026)**. Người dùng chọn "lõi thành service": inspector chứa policy, bảng
endpoint, dictionary / regex, quét ảnh; NER và vision vẫn là hai service model riêng phía sau inspector. Bản trước (tách
khỏi reverse proxy API-key) đã bỏ cùng proxy đó. Lộ trình chung ở [README.md](README.md); proxy tầng mạng ở
[2026-12-10-network-interception.md](2026-12-10-network-interception.md).

## 1. Mục tiêu

Hiện addon mitmproxy (`proxy/interceptor.py`) gọi thẳng lõi (`pipeline.py`) trong cùng process. Process này có đường ra
internet nhưng lại giữ credential Postgres và nói chuyện trực tiếp với NER / vision. Tách lõi thành service **inspector**:

- Thành phần ra internet (mitmproxy) không còn credential DB, không tới được NER / vision / Postgres; thành phần thấy dữ
  liệu chưa che (inspector, NER, vision) không ra được internet.
- Lối vào sau này (ICAP, gateway, browser extension) dùng chung một lõi, cùng policy, cùng kết quả.
- Khởi động lại proxy không phải nạp lại policy / dictionary; sửa lõi không làm rớt kết nối của client.

Client không thấy khác biệt: cùng cổng :8080, cùng mã lỗi và thông báo, cùng dòng audit và cột trace.

### Không thuộc bước này

mTLS giữa các service (giai đoạn 2), quét response của provider, trace sang Postgres, nhiều replica.

## 2. Kiến trúc

```mermaid
flowchart LR
    CLIENT["Client"] -->|"CONNECT :8080"| MITM["mitmproxy addon<br/>proxy/interceptor.py<br/>giải mã / tunnel, audit, trace"]
    MITM -->|"GET /v1/hosts (cache 2 s)<br/>POST /v1/inspect<br/>mạng internal 'inspect'"| INSP["Inspector :8092<br/>proxy/inspector.py<br/>policy · endpoint · dictionary · regex · ảnh"]
    INSP <--> NER["NER :8090"]
    INSP <--> VISION["Vision :8091"]
    INSP <--> PG[("Postgres policy<br/>version, endpoint_seen")]
    CSV[("data/ catalog + CSV")] --> INSP
    MITM -->|"body đã che, credential người dùng"| AI["Provider AI"]
    MITM --> LOG[("audit.jsonl + traces.db")]
```

1. CONNECT / ClientHello: addon hỏi danh sách host được giải mã (`GET /v1/hosts`, cache 2 giây như kho policy). Không
   lấy được → từ chối CONNECT (như khi policy lỗi hiện nay).
2. Request trên host được giải mã: addon gửi host, method, path, content-type, cờ WebSocket và body (đã giải nén) tới
   `POST /v1/inspect` **một lần**. Inspector chạy đúng logic `pipeline.inspect` hiện có, ghi endpoint đã gặp, trả quyết
   định + phần trace của mình.
3. `block` hoặc mọi lỗi khi gọi inspector → addon trả lỗi, không gửi gì đi. `forward` → addon gửi đúng byte inspector
   trả (hoặc body gốc với endpoint `pass` / request không có body).
4. Addon ghi audit + trace như hiện nay (ghép span của inspector vào đúng thời điểm gọi).

## 3. API

HTTP/1.1, JSON. Body request luôn base64 (có thể không phải UTF-8, có thể là ảnh).

`POST /v1/inspect`

```json
{"request_id": "3f9a1c2b7d10", "host": "api.anthropic.com", "method": "POST", "path": "/v1/messages?beta=true",
 "content_type": "application/json", "websocket": false, "body": "eyJtb2RlbCI6..."}
```

Trả `200`:

```json
{"request_id": "3f9a1c2b7d10", "decision": "forward", "status": 200, "kind": "", "reason": "",
 "style": "anthropic", "endpoint": "anthropic-messages", "rule_action": "mask", "record": true, "store_response": true,
 "body": "eyJtb2RlbCI6...(đã che)", "ctx": {"masked": {"CUSTOMER_NAME": 1}, "policy_version": 3, "...": "..."},
 "trace": {"spans": [{"name": "mask", "start_ms": 0.4, "end_ms": 12.1, "...": "..."}], "findings": [],
           "body": {"...": "bản đã che"}, "body_note": null, "policy": {}, "blocked_labels": null}}
```

- `decision`: `forward` / `block` / `ignore` (host không khai báo). `body`: base64 của body phải gửi, `null` = giữ
  nguyên (pass, không có body). Endpoint `mask` có body mà trả `body: null` là sai định dạng.
- `block`: `status`, `kind`, `reason`, `style` để addon dựng lỗi đúng kiểu API.
- `trace.spans`: thời gian tương đối (ms) từ lúc inspector nhận request; addon cộng độ lệch lúc gọi.
- Endpoint đã gặp do inspector ghi; `last_status` là status lúc quyết định (chặn: mã lỗi; cho qua: trống).

`GET /v1/hosts` → `{"version": 3, "hosts": [{"host": "api.anthropic.com", "unknown": "block"}]}`; policy lỗi → 503.

`GET /healthz` → `{"ready": true, "policy": {"version": 3, "sha256": "..."}, "ner": "enabled", "vision": "disabled"}`;
`ready: false` (503) khi không đọc được version đang kích hoạt.

Lỗi của inspector: 400 (JSON hỏng, thiếu trường, base64 sai), 404, 413 (body vượt `INSPECTOR_MAX_BYTES`, mặc định
64 MiB), 500 (không kèm chi tiết có thể chứa nội dung). Inspector không log body, chỉ một dòng số liệu mỗi request.

## 4. Addon gọi inspector: fail closed

| Tình huống | Addon trả client | Gửi provider? |
|---|---|---|
| `forward` hợp lệ | như hiện nay | Có |
| `block` | `status` + lỗi theo kiểu API | Không |
| Không kết nối được, timeout (`PROXY_INSPECT_TIMEOUT`, mặc định 300 s vì ảnh có thể qua VLM) | 503 "Không kiểm tra được dữ liệu, request bị chặn" | Không |
| HTTP khác 200, JSON hỏng, `request_id` lệch, `decision` lạ, base64 sai, `mask` có body mà thiếu `body` | 503 như trên | Không |
| `/v1/hosts` lỗi | từ chối CONNECT (503) | Không |
| `PROXY_INSPECTOR_URL` phân giải ra địa chỉ công khai | từ chối gọi (503) | Không |

## 5. Code

Giữ trong package `network/proxy/` (không đổi đường dẫn module, Dockerfile, test hiện có):

- `inspection.py` (mới, thuần): `Decision`, chuyển sang / từ JSON, `audit`, `finish` (ghi audit + trace). Addon và
  inspector dùng chung.
- `pipeline.py`: lõi như hiện nay, dùng `Decision` từ `inspection.py`.
- `inspector.py` (mới): HTTP server (stdlib), `load_policy` (chuyển từ interceptor), `SeenRecorder`, `/healthz`.
- `inspector_client.py` (mới): gọi `/v1/inspect`, `/v1/hosts` (cache), kiểm tra response chặt; mọi lỗi →
  `InspectorUnavailable`.
- `interceptor.py`: chỉ import `inspection`, `inspector_client`, `traces`, `parsers`. Không còn import `pipeline`,
  `detector`, `database`, `images`, `policy_store`.

`stack.py` mở theo thứ tự NER, vision, inspector, Admin UI rồi mitmproxy; inspector đang chạy sẵn thì dùng lại.

## 6. Cấu hình và triển khai

| Biến | Ai đọc | Mặc định |
|---|---|---|
| `PROXY_INSPECTOR_URL` | addon, launcher | `http://127.0.0.1:8092`; phải là địa chỉ nội bộ |
| `PROXY_INSPECT_TIMEOUT` | addon | 300 giây |
| `INSPECTOR_HOST` / `INSPECTOR_PORT` | inspector | `127.0.0.1` / `8092` (launcher đặt theo URL) |
| `INSPECTOR_MAX_BYTES` | inspector | 67108864 |
| `PROXY_NER_URL`, `PROXY_VISION_URL`, `PROXY_DATA_DIR`, `PROXY_DATABASE_URL`... | inspector | giữ tên cũ |
| `PROXY_MAX_BODY_BYTES`, `PROXY_CONFDIR`, `PROXY_AUDIT_LOG`, `PROXY_TRACE_*` | addon | như hiện nay |

Docker Compose: service `inspector` (mạng `inspect`, `ner`, `vision`, `db`; mount data, policy, rules, models.json,
`database.url`; không publish cổng). Service `proxy` chỉ còn mạng `egress` + `inspect`, bỏ mount data / rules /
`database.url`. Mạng mới `inspect` là `internal: true`.

## 7. Kiểm thử

- Test end-to-end hiện có (`test_interceptor.py`) chạy qua inspector thật trong thread, assertion giữ nguyên.
- `test_inspector.py`: API 400 / 404 / 413, `/healthz`, `/v1/hosts`; client fail closed với inspector tắt, trả 500, JSON
  hỏng, `request_id` lệch, `decision` lạ, `mask` thiếu body, URL công khai → lỗi; end-to-end: inspector tắt → CONNECT
  bị từ chối, upstream giả không nhận gì.
- Addon không import lõi: test kiểm tra `sys.modules` sau khi import `interceptor` trong process sạch.

## 8. Các bước

- [x] `inspection.py`, `inspector.py`, `inspector_client.py`; `interceptor.py` gọi qua client.
- [x] `stack.py` mở inspector; test.
- [x] Docker Compose, `.env.example`, README, CLAUDE.md, sơ đồ, skill `restart-services`.
- [x] Đo thời gian thêm của một vòng gọi inspector với request chỉ có chữ: body 1,8 KB (60 giá trị bị che, NER / vision
  tắt), 50 lần trên máy dev qua loopback: trung vị **1,23 ms**, p95 1,28 ms cho cả vòng gọi (base64 + JSON + HTTP);
  phần xử lý trong inspector dưới 1 ms. Với NER / VLM bật, thời gian chủ yếu nằm ở model, phần thêm do tách service
  không đáng kể.

Chưa làm: chạy compose thật (máy dev không có Docker), thử với client thật (Claude Code, Codex).
