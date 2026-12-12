# API History ghi mọi traffic đi qua proxy

Trạng thái: **đã duyệt và đã làm (11/12/2026)**, theo các quyết định ở mục 4. Cùng ngày, tab API History được gộp
vào Traces › Traffic và nút "Cấu hình" đổi thành "Thêm vào Endpoint config"
([thiết kế](2026-12-11-endpoint-exceptions-traces-traffic.md)); dữ liệu và cách ghi giữ nguyên. Ngày 11/12/2026 người dùng yêu cầu API History bắt mọi request đi qua proxy, không chỉ
host được giải mã. Lý do: máy ảo đã trỏ vào proxy nhưng các trang nó mở không hiện trong API History.

Cập nhật 12/12/2026: phần giao diện API History trong Traces › Traffic (chuyển sang Endpoint › Đã gặp) được thay bởi [Thiết kế lại tab Traces và Monitoring](2026-12-12-traces-monitoring-redesign.md). Dữ liệu `endpoint_seen` và `hosts_seen` giữ nguyên.

## 1. Hiện trạng

- API History (`Seen` trong `admin/ui/src/PolicyPages.jsx`, API `/api/seen`) đọc bảng `policy.endpoint_seen`.
  Inspector ghi bảng này qua `seen.SeenRecorder`: gom trong RAM rồi ghi theo lô mỗi 5 giây.
- Inspector chỉ ghi request mà proxy gửi sang. Proxy chỉ gửi request của **host có trong bảng endpoint**, hiện gồm
  `api.anthropic.com`, `api.openai.com`, `chatgpt.com` và `claude.ai`. Host không có trong bảng thì inspector trả
  `ignore` và không ghi gì (`pipeline.py`, `inspector.py`).
- Với host không khai báo, proxy xử lý như sau:
  - HTTPS (CONNECT + TLS): `tls_clienthello` đặt `ignore_connection`, và proxy chỉ chuyển byte đã mã hoá đi. Proxy
    chỉ biết **tên host** (SNI hoặc host của CONNECT) và cổng. Không biết path, method hay số request bên trong.
  - HTTP thường: `inspect()` trả về sớm, có comment "không xem, không ghi, không gửi inspector". Proxy đọc được
    method và path nhưng bỏ qua.
- Proxy (adapter) không được dùng Postgres, nên không tự ghi vào `policy.endpoint_seen`.

Vì vậy "mọi request" chỉ có thể hiểu là **mọi kết nối / request mà proxy thấy được**. Với HTTPS đi tunnel, proxy chỉ
thấy host, trừ khi giải mã. Giải mã mọi domain thì trái nguyên tắc của dự án (chỉ giải mã domain AI đã khai báo), nên
bản này không làm.

## 2. Đề xuất

### 2.1 Proxy ghi các host không giải mã vào `traces.db`

Proxy đã sở hữu `traces.db` (bảng `traces`, `metrics`), và Admin đã đọc file này ở chế độ chỉ đọc. Thêm bảng
`hosts_seen`, nâng `VERSION` từ 5 lên 6:

| Cột | Ý nghĩa |
|---|---|
| `kind` | `tunnel` (HTTPS không giải mã) / `http` (HTTP thường) / `refused` (CONNECT bị từ chối vì không hỏi được inspector) |
| `host` | tên host (chữ thường, bỏ dấu `.` cuối, tối đa 253 ký tự) |
| `port` | cổng đích |
| `method`, `path` | chỉ với `http`: path đã chuẩn hoá như `endpoint_seen` (đoạn giống id thành `{id}`), bỏ query |
| `client_addr` | IP của máy gửi |
| `client_app` | ứng dụng, đoán từ User-Agent (của CONNECT với `tunnel` / `refused`) |
| `count` | số kết nối (`tunnel`, `refused`) hoặc số request (`http`) |
| `first_seen`, `last_seen` | thời điểm (UTC, tới giây) |

Khoá gồm mọi cột trừ `count` và thời điểm. Không có header, query hay body. Proxy gom trong RAM và ghi theo
lô mỗi 5 giây, giống `SeenRecorder`. Lỗi khi ghi chỉ in cảnh báo, không làm hỏng kết nối. Bảng giữ tối đa
`PROXY_HOSTS_SEEN_KEEP` dòng (mặc định 5000); vượt quá thì xoá các dòng có `last_seen` cũ nhất.
`PROXY_TRACE_KEEP=0` tắt cả bảng này, giống `metrics`.

Lý do không gửi sang inspector để ghi vào Postgres: cách đó cần thêm một API proxy → inspector chỉ để làm thống kê, và
đưa danh sách trang mọi người mở vào service lõi. Ghi tại proxy thì không thêm đường gọi mới nào. Process mitmproxy
vẫn không nạp lõi và không chạm Postgres; test hiện có vẫn kiểm tra điều đó.

Điểm ghi trong `interceptor.py`:

- `tls_clienthello`: khi `ignore_connection = True` → `tunnel`. Host lấy theo SNI; không có SNI thì lấy host của CONNECT. Ứng dụng lấy từ User-Agent của CONNECT (giữ theo id kết nối client tới lúc có ClientHello).
- `http_connect`: khi trả 503 vì không hỏi được inspector → `refused`.
- `inspect()`: nhánh `declared is False` (HTTP thường tới host không khai báo) → `http`. Bỏ comment "không ghi".

Request của host được giải mã vẫn đi đường cũ (inspector → `policy.endpoint_seen`), không đổi.

### 2.2 API History hiển thị hai nguồn

- `/api/seen` trả thêm `hosts`, đọc `hosts_seen` qua `traces.reader` (`mode=ro`). Thiếu file thì trả danh sách
  rỗng; `traces.db` bản cũ hoặc lỗi đọc thì trả rỗng kèm `hosts_error`, phần endpoint vẫn hiện.
- Dưới bảng endpoint có thêm bảng **Traffic không giải mã** (luôn hiện, lọc theo loại): Loại, Host, Cổng, Method,
  Path, Máy (chỉ admin), Ứng dụng, Số lần, Lần đầu, Lần cuối. Bộ lọc cũ của bảng endpoint giữ nguyên.
- Admin có nút **Thêm vào Endpoint config** trên mỗi dòng. Nút này mở tab Endpoint config với một dòng host nháp
  (`unknown: block`), để admin quyết định có giải mã host đó hay không (ví dụ khi thấy `gemini.google.com`). Chỉ lưu
  khi admin bấm lưu, như hiện nay.
- **Xoá danh sách** (chỉ admin) xoá cả `endpoint_seen` lẫn `hosts_seen`. Đây là thao tác ghi duy nhất của Admin vào
  `traces.db` (`traces.clear_hosts`: mở `mode=rw`, không tạo file, chỉ `DELETE FROM hosts_seen`).
- Viewer xem danh sách host đã gộp theo máy: không có cột IP, số lần cộng dồn các máy.

### 2.3 Tài liệu và sơ đồ

Cập nhật `CLAUDE.md` (mục interceptor và traces), README (API History, `traces.db`), mục 7 của
`2026-12-10-network-interception.md` và sơ đồ proxy trong `diagrams/`.

## 3. Quyền riêng tư

Bảng này là **lịch sử duyệt web theo từng máy** (IP + host + path của HTTP thường). Chỉ admin thấy IP; viewer thấy
bản gộp. Path của HTTP thường có thể chứa tên hoặc mã người dùng (`{id}` chỉ thay đoạn giống id). Trước khi dùng với
nhân viên thật cần đánh giá pháp lý (đã ghi trong lộ trình) và quy định ai được xem.

## 4. Quyết định (người dùng, 11/12/2026)

1. Ghi đầy đủ theo máy: IP và ứng dụng.
2. HTTP thường ghi cả method và path (đã chuẩn hoá, bỏ query).
3. Nút Xoá xoá cả `hosts_seen`.
4. Giữ tối đa 5000 dòng.

## 5. Kiểm thử

- `proxy/test_interceptor.py`: mitmproxy thật, upstream HTTPS giả trên `localhost`. Host không khai báo có dòng
  `tunnel` (host, cổng, IP, ứng dụng theo User-Agent của CONNECT). HTTP thường tới host không khai báo có dòng `http`
  với path đã chuẩn hoá; query và body không nằm trong DB. Inspector tắt thì có dòng `refused`. Host khai báo không
  vào `hosts_seen`.
- `proxy/test_monitoring.py`: gom và cộng dồn, cắt theo `HOSTS_KEEP`, xoá; bảng chỉ có các cột đã khai báo (không có
  header / body / query); `PROXY_TRACE_KEEP=0` thì không ghi.
- `admin.test_admin`: `/api/seen` trả `hosts`, admin thấy IP, viewer thấy bản gộp không có IP; Xoá xoá cả host mà không
  đụng trace; thiếu `traces.db` thì trả rỗng và không tạo file.
- Playwright: bảng Traffic không giải mã, lọc theo loại, nút "Thêm vào Endpoint config" tạo dòng host nháp.
