# Log riêng theo service (NER, OCR, VLM) và tab Logs tổng hợp

Trạng thái: **đã duyệt và đã làm (11/12/2026)** theo các đề xuất ở mục 5. Phần làm khác dự kiến ở mục 7. Người dùng yêu cầu ngày 11/12/2026: tách log theo service (ner, ocr, vlm), sau đó Admin UI
đọc gộp các file log đó và hiển thị ở một chỗ (centralized logs).

## 1. Hiện trạng

- Hiện chỉ có **`logs/audit.jsonl`**. File này do adapter (proxy) ghi, mỗi request đã xong một dòng
  (`inspection.audit`): action, status, endpoint, masked, `prompt_preview` (đã che), `client_ip`...
  Admin UI **không đọc** file này. Tab Traces / Monitoring đọc `traces.db`.
- **NER** (`ner/server.py`) và **vision** (`vision/server.py`, gồm `/ocr`, `/vlm`, `/resize`, `/redact`) chỉ `print`
  ra stdout. Mỗi lần gọi in một dòng chữ tự do, ví dụ "3 đoạn, 812 ký tự, 2 span, 140 ms". Các dòng này không có
  request_id nên không biết thuộc request nào, không được lưu, và trên Docker chỉ xem được bằng `docker logs`.
- **Inspector** cũng chỉ in một dòng stdout cho mỗi request.
- Trace (`traces.db`) đã có span `ner` / `images` (OCR, VLM...) nhìn **từ phía inspector**: thời gian chờ, cache hit,
  model. Trace không có những gì xảy ra **bên trong** service: nạp model, lỗi model, thời gian chạy model thật, request
  bị service từ chối (400 / 413).
- Inspector có cache cho NER và vision. Lần gọi trúng cache không tới service, nên service không có dòng log nào cho
  lần đó.

## 2. Đề xuất

### 2.1 Mỗi service tự ghi file log JSONL của mình

| File | Ghi bởi | Nội dung |
|---|---|---|
| `logs/audit.jsonl` | proxy (adapter) | giữ nguyên như hiện nay |
| `logs/ner/ner.jsonl` | service NER | mỗi lần gọi `/entities`, nạp model, lỗi |
| `logs/vision/ocr.jsonl` | service vision | mỗi lần gọi `/ocr` |
| `logs/vision/vlm.jsonl` | service vision | mỗi lần gọi `/vlm` |
| `logs/vision/vision.jsonl` | service vision | `/resize`, `/redact`, nạp model, khởi động / dừng (xem câu hỏi 2) |
| `logs/inspector/inspector.jsonl` | inspector | tuỳ chọn, xem câu hỏi 2 |

Lý do service **tự ghi** thay vì để inspector ghi hộ: log cần có cả những gì inspector không thấy, như nạp model, lỗi
bên trong model, request bị service từ chối và thời gian chạy model thật. Mỗi service ghi vào thư mục riêng. Trong
Docker, NER chỉ được mount `logs/ner/`, vision chỉ được mount `logs/vision/`. Như vậy service không đọc được
`audit.jsonl` hay `traces.db`.

### 2.2 Dạng một dòng log: danh sách trường cố định, không có chữ hay ảnh

NER và vision nhận dữ liệu **chưa che**, nên log chỉ được có các trường trong danh sách cho phép. Writer bỏ mọi khoá
ngoài danh sách, và giá trị chỉ được là số, bool hoặc chuỗi lấy từ một tập cố định. Không ghi chữ, ảnh, toạ độ box hay
`str(exception)`.

```json
{"ts": "2026-12-11T09:12:03.412Z", "service": "ner", "level": "info", "event": "call",
 "request_id": "a1b2c3d4e5f6", "status": 200, "duration_ms": 142, "model": "fastino/gliner2.5-multi-v1",
 "texts": 1, "chars": 812, "spans": 2, "labels": {"PERSON_NAME": 1, "ADDRESS": 1}}
```

| Trường | Ở đâu | Ghi chú |
|---|---|---|
| `ts`, `service`, `level` (`info` / `warn` / `error`), `event` | mọi dòng | `event`: `start`, `ready`, `call`, `reject`, `error`, `stop` |
| `request_id` | `call` / `reject` / `error` | lấy từ header `X-Request-Id` do inspector gửi. Phải khớp `[A-Za-z0-9_-]{1,64}`, sai thì bỏ |
| `status`, `duration_ms`, `model` | `call` / `reject` / `error` | `model` lấy từ cấu hình service, không lấy từ request |
| `error` | `reject` / `error` | mã cố định (`badRequest`, `tooLarge`, `modelError`, `vlmDisabled`...) và tên lớp exception, không có message |
| NER: `texts`, `chars`, `spans`, `labels` | `call` | `labels` là số span theo nhãn (`PERSON_NAME`, `ADDRESS`) |
| OCR: `width`, `height`, `regions`, `chars`, `empty_regions` | `call` | `empty_regions` là số vùng không đọc ra chữ (proxy sẽ gọi VLM) |
| VLM: `width`, `height`, `chars`, `legible`, `sensitive` | `call` | |
| resize / redact: `endpoint`, `width`, `height`, `out_width`, `out_height`, `resized`, `boxes` | `call` | |
| `start` / `ready`: `device`, `load_ms` | khởi động | |

Dòng stdout hiện nay vẫn giữ (để `docker logs` / Herdr vẫn đọc được), nhưng in ra từ cùng một bản ghi đó.

### 2.3 Nối log với request: `X-Request-Id`

- Inspector đã có `request_id` của request (do proxy tạo, trùng với `audit.jsonl` và `traces.db`). `NerClient` và
  `VisionClient` sẽ gửi giá trị này trong header `X-Request-Id` mỗi khi gọi service.
- Chỉ những lần gọi thật mới có dòng log ở service. Lần trúng cache không có dòng log (trace đã ghi `cached`). Cache
  dùng chung cho mọi request, nên một kết quả cache có thể đến từ lần gọi của một request khác. Tab Logs ghi rõ điều
  này khi xem log theo một request.

### 2.4 Ghi file: xoay vòng theo kích thước

- Mỗi service có một module nhỏ `servicelog.py`, khoảng 60 dòng, chỉ dùng thư viện chuẩn. Module này kiểm tra danh sách
  trường, ghi một dòng JSON, dùng lock giữa các thread và xoay vòng file.
- NER và vision là hai uv project / image riêng với build context riêng, nên module được chép vào cả hai thư mục. Có
  test kiểm tra hai bản giống hệt nhau.
- Biến môi trường: `NER_LOG_DIR` / `VISION_LOG_DIR`, mặc định là `network/logs/ner` / `network/logs/vision`. Để rỗng
  thì không ghi file, chỉ in stdout. `*_LOG_MAX_BYTES` mặc định 10 MB, `*_LOG_KEEP` mặc định 5. Khi đầy:
  `ner.jsonl` → `ner.jsonl.1` → … → `ner.jsonl.5`, bản cũ nhất bị xoá (xem câu hỏi 3).
- Ghi file lỗi (đĩa đầy, không có quyền) chỉ in cảnh báo ra stdout và **không làm hỏng request**. Đây là log vận hành,
  không phải đường quyết định che / chặn, nên fail closed không áp dụng ở đây.
- `audit.jsonl` hiện không xoay vòng. Đề xuất cho adapter dùng cùng cách xoay vòng (xem câu hỏi 3).

### 2.5 Admin UI: tab **Logs**

```
[Endpoint] [Đã gặp] [Version] [Traces] [Monitoring] [Logs]
```

- **Đọc**: module mới `admin/logs.py`. Module này đọc file đang ghi và các bản đã xoay vòng của từng service, đọc
  ngược từ cuối file nên không phải nạp cả file. Sau đó gộp theo `ts` và trả theo trang (cursor). Dòng JSON hỏng thì bỏ
  qua và đếm số dòng bị bỏ.
  Admin UI cũng lọc lại theo danh sách trường của từng service, để không hiện thêm gì kể cả khi một service ghi sai.
  Dòng của `audit.jsonl` được chuyển sang cùng dạng: `service: proxy`, `event` lấy từ `action`.
- **API** (GET, cần đăng nhập): `/api/logs?service=ner,ocr&level=error&request_id=…&before=<cursor>&limit=200` và
  `/api/logs/sources` (danh sách file, kích thước, dòng cuối, số dòng hỏng).
- **Giao diện**:
  - Bảng gồm Thời gian, Service, Mức, Sự kiện, Request, Tóm tắt. Service là chip có màu `--s-*`, luôn kèm tên. Dùng
    lại màu của `ner` / `ocr` / `vlm` và thêm màu cho `proxy`, `inspector`, `vision`. Tóm tắt được dựng từ các trường
    số, ví dụ "812 ký tự · 2 span · 142 ms".
  - Bộ lọc: service, mức, request_id, khoảng thời gian. Nút **Theo dõi** tự tải dòng mới mỗi 5 giây.
  - Bấm vào request_id thì lọc ra mọi dòng của request đó trên tất cả service, xếp theo thời gian từ proxy →
    inspector → NER / OCR / VLM. Có link sang chi tiết trong tab Traces (chỉ admin).
  - Bấm vào một dòng thì xem đủ các trường của dòng đó.
- Trên Docker, Admin UI đã mount `./network/logs`. Đổi mount này sang **chỉ đọc** cho các thư mục log mới. Riêng
  `traces.db` vẫn cần thư mục ghi được cho file `-shm`.

### 2.6 Quyền

- Log của NER / OCR / VLM / vision / inspector chỉ có số liệu, nên **mọi tài khoản xem được**, giống Monitoring.
- Dòng của `audit.jsonl` có `prompt_preview` và `client_ip`. Với viewer, API bỏ hai trường này, giống quy tắc ở tab
  Traces. Admin thấy đủ.
- `audit.jsonl` còn dòng cũ từ demo gateway (có `user`, `department`). Danh sách trường của `proxy` chỉ gồm các trường
  của proxy hiện nay, nên các trường cũ đó không hiện.
- Đăng xuất thì xoá trạng thái tab Logs trong trang, giống Traces / Monitoring.

### 2.7 Chưa làm ở bản này

Đưa log sang Loki / OpenSearch / SIEM thuộc giai đoạn 4. File JSONL theo dòng đọc được bằng Vector / Promtail, nên sau
này không phải đổi dạng. Tab Logs cũng không thay Monitoring: số liệu tổng hợp vẫn lấy từ bảng `metrics`.

## 3. Sơ đồ

```mermaid
flowchart LR
    P["proxy"] -->|"audit.jsonl"| L[("network/logs/")]
    I["inspector"] -->|"X-Request-Id"| N["NER"]
    I -->|"X-Request-Id"| V["vision"]
    I -.->|"inspector.jsonl (tuỳ chọn)"| L
    N -->|"ner/ner.jsonl<br/>chỉ số, không chữ"| L
    V -->|"vision/ocr.jsonl · vlm.jsonl · vision.jsonl<br/>chỉ số, không ảnh / chữ"| L
    L -->|"chỉ đọc"| A["Admin UI · tab Logs<br/>gộp theo thời gian, lọc theo service / request"]
```

Khi làm sẽ cập nhật `diagrams/overview.mmd`, `ner.mmd` và `vision.mmd`.

## 4. Test

- `ner/` và `vision/`: mỗi endpoint ghi đúng một dòng với đúng các trường trong danh sách. Gửi chữ / ảnh có chứa chuỗi
  đánh dấu thì chuỗi đó **không xuất hiện** trong file log, kể cả khi model lỗi (exception có message chứa chữ của
  request). `X-Request-Id` sai định dạng thì bị bỏ. Xoay vòng đúng số file. Ghi file lỗi thì request vẫn trả 200.
  Model được thay bằng bản giả, không tải model thật.
- Hai bản `servicelog.py` giống hệt nhau.
- `proxy/test_*`: `NerClient` / `VisionClient` gửi `X-Request-Id`, lần trúng cache không gọi service.
- `admin/test_admin`: gộp nhiều file và bản đã xoay vòng theo thời gian. Bỏ qua dòng hỏng. Lọc theo service, mức,
  request_id. Cursor phân trang. Viewer không thấy `prompt_preview` / `client_ip`. Trường ngoài danh sách không hiện.
  Dòng demo cũ trong `audit.jsonl` không làm lỗi.
- Playwright (`admin/ui/tests/`): tab Logs, bộ lọc, lọc theo request, nút Theo dõi, không có `innerHTML` từ dữ liệu
  log.

## 5. Câu hỏi cần quyết định

1. **Ai ghi log?** Đề xuất: mỗi service tự ghi (mục 2.1). Cách khác là inspector ghi hộ `ner.jsonl` / `ocr.jsonl` /
   `vlm.jsonl` từ phía client. Cách đó không phải mount thư mục cho NER / vision, nhưng không có nạp model, lỗi bên
   trong model hay request bị service từ chối.
2. **Phạm vi file:** chỉ `ner` / `ocr` / `vlm` theo yêu cầu, hay thêm `vision.jsonl` (resize, redact, khởi động) và
   `inspector.jsonl`? Đề xuất thêm cả hai, để tab Logs nối đủ luồng của một request từ proxy tới service.
3. **Giữ log bao lâu:** đề xuất xoay vòng 10 MB × 5 bản cho mỗi file, áp dụng cho cả `audit.jsonl`. Hay giữ mãi và xoá
   bằng tay, như bảng `metrics`?
4. **Quyền viewer:** đề xuất viewer xem mọi log service; với dòng audit thì viewer không thấy preview / IP (mục 2.6).

## 6. Quyết định (11/12/2026)

1. Service tự ghi log của mình. Inspector gửi `X-Request-Id`.
2. Ghi thêm `vision.jsonl` và `inspector.jsonl`.
3. Xoay vòng 10 MB × 5 bản cho mọi file, kể cả `audit.jsonl`.
4. Viewer xem mọi log; ở dòng audit, viewer không thấy `prompt_preview` / `client_ip`.

## 7. Đã làm (11/12/2026)

- `servicelog.py` (ba bản giống nhau), NER / vision / inspector ghi log, `audit.jsonl` xoay vòng, `X-Request-Id`
  (`proxy/request_id.py`, ContextVar do inspector đặt cho từng request), `admin/logs.py` + `/api/logs`,
  `/api/logs/sources`, tab Logs (`Logs.jsx`, `logData.js`, `logs.css`), mount Docker theo service, sơ đồ.
- Khác dự kiến: VLM không ghi số token (service không có sẵn số này). Admin UI vẫn mount `./network/logs` ghi được
  (SQLite cần file `-shm`), còn các thư mục `inspector/`, `ner/`, `vision/` được mount đè ở chế độ chỉ đọc. Khi xem
  một request, các dòng vẫn xếp mới nhất ở trên như danh sách chung.
- Test: `proxy/test_servicelog.py`, `proxy/test_inspector.py` (log + header), `ner/test_server.py`,
  `vision/test_server.py`, `admin/test_logs.py`, `admin/ui/tests/logData.test.js`, `admin/ui/tests/logs.spec.js`.
