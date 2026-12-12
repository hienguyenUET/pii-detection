# Tách Traces và Monitoring trong Admin UI

Trạng thái: **đã duyệt và đã làm (11/12/2026)**: theo đề xuất ở mục 5, làm đủ một lần; bảng `metrics` không tự xoá
(xoá bằng tay). Phần làm khác dự kiến ở mục 7. Ngày 11/12/2026 người dùng bỏ hai tab **Luồng** và **Phát hiện**
(Monitoring còn Tổng quan · Version · Hiệu năng · Service); API vẫn trả các số liệu đó nhưng UI không dùng.
Người dùng yêu cầu (11/12/2026), làm sớm phần của giai đoạn 2 như với
[tab Traces](2026-12-10-admin-traces.md):

Cập nhật 12/12/2026: phần giao diện Monitoring (tab Version, Hiệu năng, bảng so sánh) và phần giao diện Traces (tab con Request / Traffic) được thay bởi [Thiết kế lại tab Traces và Monitoring](2026-12-12-traces-monitoring-redesign.md).

- tách tab Traces hiện tại thành **Traces** (từng request) và **Monitoring** (số liệu tổng hợp, theo dõi version kiểu
  MLflow);
- trace cho biết ai gửi request, request nào bị chặn (block), request nào bị lọc (che rồi gửi đi);
- tô màu theo service đã che / chặn (dictionary, regex, rule tên, NER, OCR, VLM...);
- có đồ thị cho thấy request đã đi qua những bước nào.

## 1. Hiện trạng

- Tab Traces có 3 mục con. **Tổng quan** gồm số liệu, biểu đồ request theo thời gian, phát hiện theo nhãn × phương pháp
  và token. **Request** là danh sách, lọc, chi tiết. **Phát hiện** thống kê theo nhãn / rule. Chi tiết request có
  waterfall span, body đã che tô màu placeholder theo **phương pháp** (dictionary / regex / NER), hội thoại, so sánh,
  header.
- `traces.db` (proxy ghi, Admin UI đọc chỉ đọc) chỉ giữ **2000 request gần nhất**. Version policy của request có trong
  `detail.policy.version` nhưng không có cột riêng, nên không lọc / gom theo version được.
- Kết quả request có sẵn 4 loại: `clean` (qua, không có gì che), `detected` (đã che rồi gửi = **bị lọc**), `blocked`
  (chặn vì nhãn / ảnh), `rejected` (từ chối: endpoint chưa khai báo, lỗi lõi...). Lý do chặn chỉ có ở dạng câu chữ
  (`reason`), không phân loại được.
- Findings ghi `method` dictionary / regex / ner. Rule tên (names.py) ghi là `regex` với rule `name_*`. Chữ đọc từ ảnh
  chỉ phân biệt được qua hậu tố trường `#ocr` / `#vlm`.
- **Chưa có danh tính người dùng** trong proxy tầng mạng: cột `user`, `department` luôn là `default`. Danh tính người
  dùng / thiết bị thuộc giai đoạn 3 (ép cả mạng, MDM). Header `User-Agent` đã nằm trong trace (token / cookie đã ẩn).
  Địa chỉ IP của máy gửi thì chưa được ghi.
- Tab Version đã có danh sách version, người tạo, thời điểm, kích hoạt.

## 2. Cấu trúc trang mới

```
[Endpoint] [Đã gặp] [Version] [Traces] [Monitoring]

Traces:      danh sách request + chi tiết (như hiện nay, thêm cột / bộ lọc / màu / đồ thị luồng)
Monitoring:  Tổng quan · Version · Hiệu năng · Luồng · Phát hiện
```

Mục **Tổng quan** và **Phát hiện** chuyển từ Traces sang Monitoring. Traces chỉ còn danh sách và chi tiết từng request.

### 2.1 Traces (từng request)

- **Cột mới** của danh sách: *Người gửi*, *Kết quả* (Qua / Đã lọc / Bị chặn / Từ chối, mỗi loại một màu),
  *Chặn bởi*, *Version*, và các chấm màu cho những service đã tìm thấy dữ liệu trong request (xem 2.3).
- **Lọc thêm** theo: kết quả, chặn bởi, service, version, người gửi (ứng dụng / máy).
- **Người gửi** (xem câu hỏi 1): trước giai đoạn 3 chỉ có **ứng dụng** (Claude Code, Codex, trình duyệt... lấy từ
  User-Agent) và **máy** (IP trong mạng nội bộ). Giao diện ghi rõ "máy", không gọi là người. Khi có danh tính ở giai
  đoạn 3, cột này hiện thêm tên người dùng.
- **Chi tiết** giữ các tab hiện có, thêm:
  - **Đồ thị luồng** của request này (xem 2.4);
  - **Chặn bởi**: một dòng nói rõ bước nào đã chặn và vì sao (nhãn, endpoint, ảnh không che được, service lỗi...);
  - **Màu theo service** trên body đã che và trong danh sách giá trị phát hiện.

### 2.2 Monitoring (tổng hợp, kiểu MLflow)

So với MLflow: mỗi **version policy** là một "run". *Params* là nội dung của version đó (ngưỡng detection,
block_labels, allow_labels, bảng endpoint, model NER / OCR / VLM đã dùng). *Metrics* là số liệu đo được từ các request
chạy trên version đó.

- **Tổng quan**: KPI (request, tỉ lệ lọc, tỉ lệ chặn, tỉ lệ từ chối, giá trị đã che, token). Biểu đồ theo thời gian có
  **vạch đánh dấu lúc kích hoạt version mới**, để thấy số liệu thay đổi sau khi đổi policy.
- **Version**: bảng mỗi version một dòng: thời gian chạy, số request, tỉ lệ lọc / chặn / từ chối, phát hiện theo
  service, độ trễ p50 / p95. Chọn 2–4 version để **so sánh**: metrics đặt cạnh nhau, biểu đồ chồng, và **diff params**
  (ngưỡng nào đổi, nhãn nào thêm vào block_labels, endpoint nào thêm / bỏ). Diff lấy từ kho policy (Postgres) mà Admin
  UI đã đọc được.
- **Hiệu năng**: độ trễ p50 / p95 theo từng bước (inspector, dictionary + regex, NER, resize / OCR / VLM / redact,
  upstream), tỉ lệ lỗi và cache hit của NER / vision, theo thời gian và theo version.
- **Luồng**: đồ thị tổng hợp: bao nhiêu request đi từ ứng dụng → endpoint (mask / pass / block / unknown) → các service
  → kết quả (xem 2.4).
- **Phát hiện**: như mục Phát hiện hiện nay (theo nhãn / rule), thêm tách theo service và theo version.

### 2.3 Màu theo service

Mỗi phát hiện và mỗi lý do chặn thuộc một **service**, tính lúc ghi trace:

| Service | Lấy từ |
|---|---|
| Dictionary | `method: dictionary`, chữ của body |
| Regex | `method: regex`, rule không phải `name_*` |
| Rule tên | `method: regex`, rule `name_*` |
| NER | `method: ner` |
| OCR | phát hiện trên chữ OCR của ảnh (trường `#ocr`) |
| VLM | phát hiện trên chữ VLM chép lại (trường `#vlm`) |

Phát hiện trên ảnh mang cả service của ảnh và lớp đã bắt được nó (ví dụ OCR + Regex). Màu chính theo service của ảnh,
lớp phát hiện hiện ở nhãn phụ.

**Chặn bởi** là một trong: `endpoint` (chưa khai báo / dòng block / unknown host), `label` (nhãn trong block_labels),
`image` (ảnh không che được), `file` (tệp chưa quét mà policy không cho), `ner_error`, `vision_error`, `policy_error`,
`inspector_error`, `other`. Pipeline / adapter ghi giá trị này ngay lúc quyết định, không đoán lại từ câu chữ `reason`.

Bảng màu: mỗi service một màu cố định dùng chung cho body, chú thích, chấm trong danh sách và biểu đồ. Màu được kiểm
tra độ tương phản ở cả nền sáng và tối, và không chỉ dựa vào màu: luôn kèm nhãn chữ.

### 2.4 Đồ thị luồng

- **Một request** (tab chi tiết): các nút cố định gồm Client → Proxy → Inspector → Endpoint → Dictionary → Regex →
  Rule tên → NER → [Ảnh: Resize → OCR → VLM → Redact → Kiểm tra lại] → Provider. Nút đã chạy thì tô màu và ghi
  thời gian. Nút chặn có viền đỏ. Nút không chạy thì mờ. Dựng từ span đã có trong trace. SVG tự vẽ, không thêm thư
  viện (CSP giữ như cũ).
- **Tổng hợp** (Monitoring → Luồng): cùng các nút, độ dày cạnh theo số request, lọc theo khoảng thời gian / version.

```mermaid
flowchart LR
    C["Claude Code<br/>máy 10.0.0.12"] --> P["Proxy"] --> I["Inspector"] --> E["Endpoint<br/>mask"]
    E --> D["Dictionary · 2"] --> R["Regex · 1"] --> N["Rule tên"] --> NER["NER · 1"]
    NER --> IMG["Ảnh: OCR · 1 → VLM → Redact"] --> UP["Provider 200"]
```

## 3. Dữ liệu và kiến trúc

Không thêm service. Proxy vẫn là bên duy nhất ghi `traces.db`, Admin UI vẫn đọc chỉ đọc.

1. **Cột mới trong `traces`** (`VERSION` 5, trace cũ được điền từ `detail` khi nâng cấp):
   `policy_version`, `blocked_by`, `services` (`,dictionary,ner,ocr,`), `client_app`, `client_addr` (xem câu hỏi 1).
2. **Bảng tổng hợp `metrics`** trong `traces.db` (xem câu hỏi 2): mỗi dòng là một (giờ, version, endpoint, kết quả,
   chặn bởi, ứng dụng) với số request, số giá trị che theo service / nhãn, token, và histogram độ trễ theo bước. Proxy
   cộng vào bảng này cùng lúc ghi trace. Bảng chỉ có số, **không có body, giá trị hay placeholder**, và **không tự
   xoá** (người dùng quyết định: xoá bằng tay khi cần). Monitoring đọc bảng này. Traces đọc bảng `traces` như cũ.
3. **Phân loại lúc quyết định**: `pipeline.py` / `inspection.py` ghi `blocked_by` vào `ctx` ở từng nhánh chặn. Findings
   thêm `source` (`text` / `ocr` / `vlm`). Adapter vẫn mỏng: chỉ chép các trường này từ quyết định của inspector, không
   tự phân loại.
4. **Người gửi**: adapter lấy IP của kết nối client (`flow.client_conn.peername`) và tên ứng dụng từ `User-Agent` theo
   một bảng mẫu nhỏ (`claude-cli` → Claude Code, `codex` → Codex, trình duyệt → Web). Không lưu thêm header nào khác.
5. **API mới** (GET, cần đăng nhập): `/api/monitoring/overview`, `/api/monitoring/versions`,
   `/api/monitoring/compare?v=3,4`, `/api/monitoring/latency`, `/api/monitoring/flow`. Diff params lấy từ
   `policy_store` (đã có quyền đọc schema `policy`).

## 4. Quyền và an toàn

- Monitoring chỉ có số liệu tổng hợp: **viewer xem được toàn bộ** Monitoring.
- Traces: giữ như hiện nay, viewer chỉ xem danh sách (không preview, không chi tiết). Cột người gửi (ứng dụng / IP)
  hiện cho cả viewer, hay chỉ admin? Xem câu hỏi 3.
- Dữ liệu trace vẫn coi là không tin cậy: chỉ `textContent` / `createElement`, style qua CSSOM. Tên ứng dụng lấy từ
  bảng mẫu, không hiện nguyên chuỗi User-Agent trong danh sách.
- Bảng `metrics` không chứa giá trị gốc, body hay placeholder. Test kiểm tra điều này.

## 5. Quyết định (11/12/2026)

1. Người gửi: ghi **IP máy + ứng dụng** ngay. Danh tính thật để giai đoạn 3.
2. Thêm bảng `metrics`, **không tự xoá**: xoá bằng tay khi cần.
3. Viewer chỉ thấy ứng dụng. IP chỉ admin thấy (API bỏ trường IP với viewer).
4. Làm đủ mục 2 trong một lần.

## 6. Test

- `proxy/test_*`: `blocked_by` đúng cho từng nhánh chặn (endpoint, nhãn, ảnh, tệp, NER lỗi, vision lỗi, policy lỗi);
  `services` / `source` đúng cho chữ, OCR, VLM; nâng cấp `traces.db` từ VERSION 4 điền cột mới; bảng `metrics` cộng
  đúng, không chứa chữ của body (test bằng giá trị đánh dấu).
- `admin/test_admin.py`: API monitoring cho admin và viewer, so sánh version + diff params, viewer không thấy IP (nếu
  câu 3 được duyệt).
- Trình duyệt headless với dữ liệu giả: hai tab, màu, đồ thị luồng, body chứa HTML độc.

## 7. Khác với dự kiến (lúc làm)

- **API gộp**: chỉ hai endpoint `/api/monitoring` (tổng quan, theo thời gian, bảng version, độ trễ, luồng, phát hiện,
  thông tin version và các lần kích hoạt) và `/api/monitoring/compare?v=3,4` (số liệu từng version + params + diff),
  thay cho năm endpoint ở mục 3.5. Trang tải một lần rồi chuyển tab con không cần gọi lại.
- **Chặn bởi** thêm `format` (request không hợp lệ: không phải JSON, quá lớn, Host lệch, không giải nén được),
  `detection_error` (detector lỗi) và `proxy_error` (lỗi trong hook của proxy) thay cho `other`. Inspector cũ không gửi
  `blocked_by` thì proxy ghi `proxy_error` (vẫn chặn). Trace cũ được đoán lại từ `reason` khi nâng cấp.
- **Service của phát hiện** tính trong `traces.py` từ hậu tố `#ocr` / `#vlm` của `fields`, không thêm trường `source`
  vào detector. Một giá trị có cả trong chữ của body và trong ảnh thì tính cho lớp detector (màu chính); cột "Service
  phát hiện" của request vẫn liệt kê cả OCR / VLM.
- **Params của version** (`admin/monitoring.py`): tóm tắt (ngưỡng, nhãn cho qua / cấm, số host / endpoint / rule) và
  diff theo đường dẫn khoá. Giá trị từ điển (`dictionary.terms[].values`) chỉ hiện số lượng vì viewer cũng xem
  Monitoring.
- `PROXY_TRACE_KEEP=0` (không ghi trace) thì cũng không ghi metrics.
- Đồ thị luồng tổng hợp dùng cùng bố cục với luồng một request (số request qua từng bước, số bị chặn tại bước), và thêm
  sơ đồ Sankey ứng dụng → quy tắc endpoint → kết quả / bước chặn.
- Màu service lấy 6 ô đầu của bảng màu phân loại đã kiểm tra mù màu (`--s-*` trong `app.css`). Admin UI chưa có giao
  diện tối nên chỉ kiểm tra nền sáng. Màu luôn đi kèm tên service; kết quả đi kèm biểu tượng và chữ.

## 8. Việc cần làm

- [x] Phân loại `blocked_by` trong pipeline / inspection, người gửi trong adapter
- [x] `traces.py`: VERSION 5, cột mới, bảng `metrics`, hàm đọc cho monitoring
- [x] API monitoring trong `admin/server.py` (+ `admin/monitoring.py`)
- [x] UI: tách tab, cột / lọc mới, màu theo service, đồ thị luồng (một request + tổng hợp), Monitoring
- [x] Test mục 6 (`proxy/test_monitoring.py`, `proxy/test_interceptor.py`, `admin/test_admin.py`; trình duyệt headless
  với dữ liệu giả và body chứa HTML độc)
- [x] `diagrams/`, CLAUDE.md, README, `docs/design/README.md`
