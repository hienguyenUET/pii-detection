# Bộ lọc Traces và cách bắt request theo MLflow / claude-tap

Trạng thái: **đã duyệt và đã làm** (12/12/2026). Người dùng chốt: làm bộ lọc như mục 3 (kể cả so sánh); reverse
proxy cho `api.anthropic.com` và `api.openai.com`; ghi từng request HTTP thường, tắt mặc định. Chỗ làm khác bản
này ghi ở cuối.

Yêu cầu: thêm cho tab Traces các bộ lọc giống MLflow Tracing và claude-tap, và thêm cách bắt request như hai công cụ
này. Bản này dựa trên tài liệu chính thức của hai công cụ (đọc ngày 12/12/2026), không chạy thử chúng.

## 1. Hai công cụ làm gì

### MLflow Tracing

- **Bắt request**: SDK chạy trong ứng dụng (`mlflow.openai.autolog()`, `@mlflow.trace`, span tự tạo), hoặc nhận trace
  qua OpenTelemetry (`/v1/traces`, OTLP). Ứng dụng phải sửa code hoặc tự gửi trace; MLflow không đứng trên đường mạng.
- **Lọc** (ô tìm trên UI dùng chung cú pháp với `mlflow.search_traces()`, chỉ có AND, không có OR):
  - `trace.status` (OK / ERROR / IN_PROGRESS)
  - `trace.timestamp_ms`, `trace.execution_time_ms` với `= != > < >= <=`
  - `trace.name`, `span.name`, `span.type` với `= != LIKE ILIKE RLIKE`
  - `tag.<khoá>`, `metadata.<khoá>` (user, session...) với thêm `IS NULL` / `IS NOT NULL`
  - `feedback.<tên>`, `expectation.<tên>` (đánh giá của người dùng)
  - `trace.text LIKE '%...%'`: tìm trong toàn bộ nội dung
- **Bảng**: chọn cột (Request, Response, Session, User, Tokens, Execution time, State, Tags...); API sắp theo
  `timestamp_ms`, `execution_time_ms`, `status`; chọn nhiều dòng để xoá / gắn tag.

### claude-tap

- **Bắt request**: chạy `claude-tap` thay cho `claude`.
  - **Reverse proxy** (mặc định cho Claude Code, Codex...): đặt `ANTHROPIC_BASE_URL` (hoặc biến tương ứng) của tiến
    trình con trỏ vào proxy cục bộ. Không cần CA.
  - **Forward proxy**: đặt `HTTPS_PROXY` và CA cục bộ cho tiến trình con. Đây là cách dự án đang làm.
  - Mỗi cặp request / response là một bản ghi. SSE được dựng lại thành câu trả lời. Có số token (vào, ra, cache
    đọc, cache ghi) và độ trễ.
  - Header xác thực được thay bằng `***`; body không được che.
- **Lọc / xem**:
  - Lọc theo path (ví dụ chỉ `/v1/messages`); đây là bộ lọc duy nhất được nêu tên.
  - Nhóm request theo model ở thanh bên.
  - Tìm toàn văn trong message, tool, prompt, phản hồi.
  - So sánh với request liền trước (message thêm / bớt, system prompt đổi, tô màu từng ký tự).
  - Phím j / k; copy request dạng JSON hoặc lệnh cURL.

## 2. So với Traces hiện tại

| Tính năng | MLflow | claude-tap | Hiện tại | Đề xuất |
|---|---|---|---|---|
| Lọc theo kết quả | status | không | Kết quả (qua / lọc / chặn / lỗi) | giữ |
| Khoảng thời gian | timestamp | không | 1h / 24h / 7d / 30d / tuỳ chọn | giữ |
| Thời gian xử lý | execution_time_ms | không | không | **thêm** (≥ N ms) |
| Path / endpoint | name, span.name | path | chip Endpoint, ô tìm khớp path | **thêm** Method, Path, Host |
| Model | metadata | nhóm theo model | không | **thêm** |
| Ứng dụng / người gửi | metadata.user | không | chip Ứng dụng | thêm vào menu (đang chỉ có khi bấm từ chỗ khác) |
| HTTP status | không | không | không | **thêm** (2xx / 4xx / 5xx / mã cụ thể) |
| Token | cột Tokens | thống kê | cột | **thêm** lọc ≥ N và sắp xếp |
| Nhãn / service phát hiện | span.type | không | không | **thêm** (riêng của dự án) |
| Bước chặn, version | tag | không | chip | thêm vào menu |
| Hội thoại | metadata.session | không | không | **thêm** (`conversation_id`) |
| Tìm trong nội dung | trace.text | tìm toàn văn | không (chỉ id / path / ứng dụng) | **thêm**, chỉ admin |
| Sắp xếp | thời gian, độ trễ, status | không | mới nhất | **thêm** độ trễ, token |
| So sánh với request trước | không | có | không | **thêm**, chỉ admin |
| Copy cURL / JSON | không | có | xuất file | **thêm**, chỉ admin |
| j / k | không | có | có | giữ |
| Cú pháp truy vấn | có (SQL-like) | không | không | **không làm** (xem 3.4) |

## 3. Bộ lọc

### 3.1 Giao diện

- Thanh lọc giữ: ô tìm, Loại, Kết quả, Thời gian.
- Thêm nút **Bộ lọc** mở menu chọn trường, giống filter dropdown của MLflow. Chọn trường rồi nhập / chọn giá trị
  thì thành một chip. Chip đang có (Endpoint, Ứng dụng, Bước chặn, Version) chuyển vào cùng cơ chế.
- Các trường: Host, Method, Path, Model, Ứng dụng, HTTP status, Thời gian xử lý ≥, Token ≥, Nhãn, Service, Bước chặn,
  Version, Endpoint, Hội thoại.
- Giá trị dạng danh sách (Host, Model, Ứng dụng, Nhãn...) lấy từ dữ liệu đang có kèm số lượng
  (`GET /api/activity/facets`). Đây là cách thay cho "nhóm theo model" của claude-tap.
- Các chip AND với nhau. Một trường chọn nhiều giá trị thì OR trong trường đó (ví dụ Model = A hoặc B).
- Chip được ghi vào hash URL như bộ lọc hiện tại, nên chép link là giữ được bộ lọc.
- **Sắp xếp**: Mới nhất (mặc định), Chậm nhất, Nhiều token nhất. Khi sắp khác "mới nhất" chỉ hiện trace đã giải mã
  (dòng gộp không có độ trễ / token).

### 3.2 Dòng nào bị lọc

- Host, Ứng dụng, Method, Path áp được cho cả dòng gộp (tunnel / HTTP / CONNECT bị từ chối). Method / Path với tunnel
  thì không khớp (tunnel không có path).
- Các trường còn lại chỉ có ở trace: khi có, nhánh `hosts_seen` bị bỏ khỏi truy vấn, như `trace_only` hiện tại.
- Path: khớp tiền tố (`/v1/messages` khớp cả `/v1/messages/count_tokens`), có tuỳ chọn khớp chính xác.

### 3.3 Tìm trong nội dung (chỉ admin)

- Ô tìm có thêm lựa chọn "Tìm cả nội dung". Khi bật, tìm thêm trong `preview` và `detail` (body request / phản hồi
  đã che, header đã che). Bảng `traces` không có bản chưa che nên tìm không lộ thêm gì.
- Viewer không có lựa chọn này; server từ chối tham số nếu không phải admin (CLAUDE.md: viewer không tìm trong nội dung).
- `traces` giữ tối đa `PROXY_TRACE_KEEP` dòng nên `LIKE` trên `detail` chạy được. Nếu chậm thì thêm FTS5 sau, không
  làm ngay.

### 3.4 Không làm cú pháp truy vấn kiểu MLflow

Cú pháp kiểu SQL mạnh hơn nhưng khó dùng cho admin không phải dev, và phải tự viết bộ phân tích (dễ lỗi, dễ thành chỗ
tiêm SQL). Chip trong 3.1 phủ hết các trường ở bảng trên. Nếu cần thì làm sau, dịch sang cùng các chip.

### 3.5 Trong panel chi tiết (chỉ admin)

- **So sánh với request trước**: request trước là trace liền trước cùng `conversation_id`. Nếu không có hội thoại thì
  lấy trace liền trước cùng ứng dụng, cùng máy gửi, cùng endpoint. So sánh từng message (thêm / bớt / đổi), system
  prompt và danh sách tool; tô màu phần khác. Chỉ so bản đã che.
- **Copy JSON / cURL**: copy body đã che và header đã che. cURL thêm một dòng chú thích là header xác thực đã bị che,
  không chạy lại được nguyên văn.

### 3.6 Dữ liệu

- `traces` thêm cột `host` (VERSION 7, thêm qua `ADDED_COLUMNS`). Dòng cũ để NULL, không khớp bộ lọc Host.
- Thêm index cho `ts`, `duration_ms`, `model`, `client_app`, `host`.
- `activity()` nhận thêm tham số; tham số lạ hoặc sai kiểu thì `ValueError` như hiện tại.
- Cursor mã hoá thêm khoá sắp xếp để phân trang đúng khi sắp theo độ trễ / token.

## 4. Cách bắt request

### 4.1 Thêm: reverse proxy theo base URL (như claude-tap)

Cho Claude Code, Codex và SDK có biến base URL. Không cần cài CA trên máy.

- mitmproxy mở thêm listener `reverse:https://<upstream>@127.0.0.1:<cổng>`, mỗi upstream một cổng, cấu hình trong
  `.env` (ví dụ `PROXY_REVERSE=api.anthropic.com:8081,api.openai.com:8082`).
- Máy dùng: `ANTHROPIC_BASE_URL=http://127.0.0.1:8081 claude`. Credential (API key / OAuth) của người dùng đi
  nguyên qua proxy như hiện tại.
- Flow đi qua đúng các hook hiện có của `interceptor.py`, gọi inspector, ghi trace. Không có đường xử lý riêng.
- Thêm trường `capture` (`forward` / `reverse`) vào trace để lọc và hiện trong panel.

Ràng buộc an toàn:

- Upstream phải có trong bảng endpoint. Nếu không có (hoặc không hỏi được inspector) thì từ chối mọi request trên
  listener đó (fail closed). Reverse không có tunnel.
- Listener reverse **chỉ nghe loopback**, kể cả khi proxy đang nghe thêm địa chỉ VM. Client nói HTTP thường với
  proxy, nên nếu nghe trên mạng thì token người dùng đi qua mạng không mã hoá. Muốn dùng qua mạng thì phải có TLS
  cho listener (để sau, cần thiết kế riêng).
- mitmproxy reverse ghi lại Host header thành upstream (`keep_host_header` tắt). Kiểm tra domain fronting hiện tại
  phải vẫn đúng với chế độ này: có test.
- `stack.py` mở các listener này cùng proxy; Docker thêm cổng tương ứng chỉ map ra `127.0.0.1`.

### 4.2 Tuỳ chọn: ghi từng request HTTP thường tới host chưa khai báo

claude-tap ghi từng request vì chỉ thấy traffic của một tiến trình. Proxy của dự án thấy traffic của cả máy, nên ghi
từng request chưa khai báo là ghi lại lịch sử duyệt web của nhân viên. Đề xuất: **không bật mặc định**. Nếu cần thì
có biến `PROXY_HOSTS_SEEN_DETAIL=1`; khi bật, mỗi request HTTP thường thành một dòng riêng (vẫn không query / header /
body), giữ tối đa `PROXY_HOSTS_SEEN_KEEP` dòng. Tunnel vẫn ghi theo kết nối, vì không có cách nào thấy từng request
bên trong.

Muốn xem từng request của một host thì cách đúng vẫn là thêm host vào bảng endpoint (action pass nếu chỉ cần
metadata).

### 4.3 Không làm: nhận trace qua SDK / OTLP (như MLflow)

Trace từ SDK được gửi sau khi ứng dụng đã gọi AI, nên dữ liệu đã đi ra ngoài; không che được. Ngoài ra, Admin hay
inspector sẽ nhận nội dung chưa che từ ứng dụng, trái quy tắc chỉ inspector / NER / vision được xử lý dữ liệu chưa che
qua đường đã kiểm soát. Nếu sau này cần thì làm ở giai đoạn gateway, với thiết kế riêng.

## 5. Quyền và an toàn

- Viewer: dùng được mọi chip trừ tìm nội dung; không có so sánh / copy; facets không trả IP.
- Admin: thêm tìm nội dung, so sánh, copy. Tất cả chỉ trên bản đã che.
- Giá trị chip là dữ liệu không tin cậy: chỉ đưa vào SQL qua tham số `?`; tên trường lấy từ danh sách cố định.
- Reverse proxy: chỉ loopback, upstream phải khai báo, mọi lỗi đều chặn.

## 6. Các bước và nghiệm thu

1. `traces.py`: cột `host`, index, tham số lọc / sắp xếp mới, facets, tìm nội dung chỉ khi `full=True`. Test: từng
   trường, nhiều giá trị, kết hợp với `hosts_seen`, cursor khi sắp xếp, viewer không tìm được nội dung, tham số lạ.
2. `admin/server.py`: `/api/activity` nhận tham số mới, `/api/activity/facets`. Test quyền.
3. UI: menu Bộ lọc + chip, sắp xếp, "Tìm cả nội dung", so sánh, copy. Test Playwright cho chip / hash URL / quyền.
4. Reverse proxy: `interceptor.py` + `stack.py` + compose. Test với mitmproxy thật, upstream HTTPS giả trên
   `localhost`: request đi qua inspector, upstream chưa khai báo bị từ chối, inspector lỗi thì chặn, Host header,
   listener chỉ loopback.
5. (Nếu duyệt 4.2) `PROXY_HOSTS_SEEN_DETAIL`.
6. Cập nhật `diagrams/proxy.mmd`, `README.md` (cách dùng base URL), CLAUDE.md.

## 7. Câu hỏi cho chủ sản phẩm (đã trả lời 12/12/2026)

1. Có làm reverse proxy (4.1) không? Có, `api.anthropic.com` và `api.openai.com`.
2. Có cần 4.2 (ghi từng request chưa khai báo) không? Có, tắt mặc định (`PROXY_HOSTS_SEEN_DETAIL=1` mới bật).
3. So sánh với request trước có làm đợt này không? Có.

## Khác với dự kiến (lúc làm)

- **Không thêm cột `host` và index.** Cột `path` của `traces` đã lưu `host/path`, nên lọc Host dùng
  `path = host OR path LIKE 'host/%'` và lọc Path dùng phần sau dấu `/` đầu tiên. `traces` giữ tối đa
  `PROXY_TRACE_KEEP` dòng nên không cần index. VERSION 7 chỉ thêm cột `capture` (dòng cũ `''` = forward) và bảng
  `http_seen`.
- **Bộ lọc không nằm trong hash URL.** Bản trên viết "như bộ lọc hiện tại", nhưng bộ lọc cũ cũng không nằm trong
  URL (hash chỉ có `#traces/<id>`). Chưa làm; nếu cần thì làm riêng.
- **Cổng reverse là 8081 (Anthropic) và 8082 (OpenAI).** 8091 trùng vision, 8093 trùng control.
  Trong compose, proxy nghe `0.0.0.0` trong container (`PROXY_REVERSE_HOST`), cổng chỉ map ra `127.0.0.1`.
  `PROXY_REVERSE_HOST` chỉ nhận `127.0.0.1` hoặc `0.0.0.0`.
- **Request trước để so sánh** dùng `previous_id` có sẵn của `traces.get()`, thêm điều kiện cùng ứng dụng và cùng máy
  gửi (traffic network không có username / device). Tab So sánh chỉ hiện khi có request trước. Bản thiết kế lại
  12/12 đã bỏ tab so sánh và cURL vì ít dùng; bản này đưa lại theo yêu cầu, cURL / JSON nằm trong menu Thao tác,
  không thành tab.
- **Xuất JSONL** (`/api/traces/export`, hàm `search()` cũ) chỉ áp được một giá trị cho Host, Model, Endpoint, Ứng
  dụng, Nhãn, Service, Bước chặn, Version, Kết quả, Hội thoại và tìm nội dung. Bộ lọc khác (Path, Method, HTTP status,
  ngưỡng, nhiều giá trị, sắp xếp) không áp vào file; UI báo tên các bộ lọc bị bỏ sau khi tải.
- **Từng request HTTP thường** nằm ở bảng riêng `http_seen` (khoá chính tự tăng), không đổi khoá chính của
  `hosts_seen`. Endpoint › Đã gặp gộp hai bảng lại; nút Xoá lịch sử xoá cả hai.
- **Trường lọc luôn hiện** (người dùng yêu cầu 13/12/2026: trường Monitoring mở sang phải có sẵn, không chỉ hiện
  khi bấm từ Monitoring). Ứng dụng, Model, Endpoint, Service, Nhãn, Chặn bởi luôn hiện thành chip trên thanh lọc
  ("Ứng dụng: Tất cả" khi chưa lọc, bấm để chọn, có nút bỏ khi đang lọc); chip giữ kích thước cố định. Các trường còn
  lại (Host, Method, Path, HTTP status, ngưỡng, Bản sửa, Cách bắt, Hội thoại) ở nút **Thêm bộ lọc**, đang lọc thì
  thành chip ở cùng hàng. Không đổi API.
- Reverse tới upstream chưa khai báo trả 403 (`blocked_by` endpoint), có trace; inspector không trả lời thì 503 như
  forward.

## Traces chỉ còn trace (người dùng chốt 12/12/2026, sau khi làm)

Người dùng thấy Traces "không giống mitmproxy traces vì tự dưng có cả tunnel và http". Đã hỏi thêm Codex
(`gpt-6-astra`, suy luận medium, chỉ đọc code); Codex cũng chọn phương án này. Đảo lại quyết định số 3 của
[bản thiết kế lại 12/12](2026-12-12-traces-monitoring-redesign.md) (danh sách hợp nhất, mặc định Tất cả):

- Traces giống mitmweb / MLflow: mỗi request proxy đã xử lý qua inspector (trace) một dòng. Bỏ ô **Loại**, bỏ panel
  "Thông tin kết nối" của dòng gộp. Cột Loại đổi thành **Status** (mã HTTP).
- Tunnel, HTTP thường và CONNECT bị từ chối chỉ xem ở **Endpoint › Đã gặp** (đã có sẵn, kèm nút thêm vào bảng
  Endpoint). Proxy vẫn ghi `hosts_seen` / `http_seen` như cũ; không đổi cách ghi, không đổi `traces.VERSION`.
- `GET /api/activity` chỉ đọc bảng `traces` (bỏ `UNION ALL` và tham số `type`; `type` gửi lên bị bỏ qua). Cursor cũ
  của dòng gộp bị từ chối (400). Gợi ý của menu Bộ lọc (`/api/activity/facets`) chỉ lấy từ trace.
- Danh sách rỗng nhắc traffic không giải mã nằm ở Endpoint › Đã gặp. Preset từ Monitoring bỏ khoá `type` cũ.

Lý do: dòng gộp ("Tunnel · 12 kết nối") không phải request, không có status, thời lượng hay chi tiết, và làm sắp xếp,
so sánh, bộ lọc theo request khó hiểu; Traces dùng để điều tra quyết định che / chặn, còn Đã gặp dùng để phát hiện host
AI chưa khai báo. Để không bỏ sót host AI mới đang đi tunnel, admin xem Đã gặp định kỳ.

Rủi ro Codex chỉ ra, chưa sửa (ngoài phạm vi thay đổi này):
- Đã gặp lọc theo `last_seen` nhưng `count` là tổng tích luỹ, nên chọn 24 giờ vẫn có thể thấy số của nhiều ngày.
- Path chuẩn hoá (`proxy/seen.py`) chỉ thay đoạn giống id (số, uuid, hex, mã dài), nên path như
  `/users/lan@example.com` vẫn giữ nguyên email và viewer thấy được ở Đã gặp / gợi ý Path. Nên cân nhắc thay đoạn có
  `@` hoặc khoảng trắng bằng `{id}`.
