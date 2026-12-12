# Trang Traces trong Admin UI

Trạng thái: **đã duyệt (10/12/2026): làm đủ phạm vi; viewer chỉ xem số liệu + danh sách**. Người dùng yêu cầu làm sớm (10/12/2026) phần "trace" của giai đoạn 2 trong
[lộ trình](README.md): đưa các tính năng của trang trace cũ (`legacy/frontend/src/Traces.jsx`, `TraceDetail.jsx`) vào
Admin UI hiện tại (`network/admin/`). Không khôi phục code React cũ: viết mới bằng HTML/JS thuần như phần còn lại của
Admin UI.

Cập nhật 12/12/2026: phần giao diện tab Traces (tab con Request / Traffic, chi tiết nhiều tab, cURL) được thay bởi [Thiết kế lại tab Traces và Monitoring](2026-12-12-traces-monitoring-redesign.md).

## 1. Hiện trạng

- Proxy (addon mitmproxy) ghi mỗi request có body hoặc bị chặn vào `network/logs/traces.db` (SQLite, giữ 2000 request
  gần nhất): body request **đã che**, header đã thay token/cookie bằng `***`, findings không có giá trị gốc, span, policy
  đã áp dụng, phản hồi (chỉ endpoint `mask`, phần đầu/đuôi), token.
- `network/proxy/traces.py` vẫn có sẵn phần đọc: `search` (lọc, phân trang, số liệu biểu đồ), `get` (một trace, kèm
  request trước/sau), `export` (JSONL), `sessions`. Chưa có ai gọi các hàm này.
- Admin UI có 3 tab: Endpoint, Đã gặp, Version. Role `viewer` chỉ xem, `admin` được sửa.

## 2. Tính năng của bản cũ và quyết định

| Bản cũ | Bản mới |
|---|---|
| Tổng quan: số request, đã che, bị chặn, số giá trị che / cho qua; biểu đồ request theo thời gian (sạch / có phát hiện / bị từ chối / bị chặn), phát hiện theo nhãn × phương pháp, token vào/ra, token cache | **Giữ**. Biểu đồ vẽ bằng SVG tự dựng (không thêm thư viện) |
| Token theo nhóm model / phòng ban / người dùng | **Chỉ theo model và theo endpoint**: chưa có danh tính, mọi request là `default` |
| Danh sách request: tìm kiếm (cả tìm sâu trong body), lọc khoảng thời gian (có tuỳ chọn từ–đến), action, kết quả, phương pháp, nhãn, model; tự tải lại 5 giây; tải thêm; xuất JSONL | **Giữ**. Bỏ lọc phòng ban / nguồn; thêm lọc host, endpoint (cột `endpoint` mới) |
| Gom phiên theo hội thoại web / người gửi | **Bỏ** ở bản này: chưa có `conversation_id` và danh tính trong proxy tầng mạng |
| Chi tiết: tóm tắt (status, thời gian, model, provider), span dạng danh sách + đồ thị luồng có zoom/kéo | **Graph / Step** (cập nhật 11/12): cùng các span đã ghi; Graph nối bước cha–con, Step có thứ tự và thanh thời gian. Bấm xem trạng thái, thời gian, lỗi, thuộc tính; giữ lựa chọn khi đổi chế độ. Không thêm zoom/kéo |
| Body request tô màu placeholder theo phương pháp (dictionary / regex / NER); xem thô / đẹp | **Giữ** |
| Phản hồi: ghép luồng SSE thành câu trả lời, xem thô | **Giữ** |
| Tab phát hiện (nhãn, phương pháp, rule, che / cho qua / chặn), policy đã áp dụng, tệp chưa quét | **Giữ** |
| Tab tool (danh sách tool và schema trong body) | **Giữ** |
| Xem dạng hội thoại (system / user / assistant / tool) | **Giữ** |
| So sánh với request trước (cùng người gửi + path): diff messages, diff tham số | **Giữ**, "request trước" = cùng host + path |
| Header client / header gửi upstream (đã ẩn token) | **Giữ** |
| Sao chép curl, sao chép body, tải trace JSON, request trước / sau, phím tắt | **Giữ** |

## 3. Kiến trúc

Không thêm service. Admin UI đọc thẳng `traces.db` bằng các hàm có sẵn của `traces.py`:

- Kết nối SQLite **chỉ đọc** (`file:...?mode=ro`): Admin UI không sửa / xoá được trace. Đường dẫn theo `PROXY_TRACE_DB`
  như proxy. Chưa có file (proxy chưa ghi gì) → trang báo trống, không lỗi.
- API mới (đều cần đăng nhập, GET):
  - `/api/traces?…` → `traces.search` (danh sách + số liệu biểu đồ)
  - `/api/traces/<id>` → `traces.get`
  - `/api/traces/export?…` → `traces.export` (JSONL, `content-disposition: attachment`)
- Docker Compose: mount `./network/logs` vào container `admin` (kết nối SQLite chỉ đọc, xem mục 7).
- Sơ đồ `overview.mmd` thêm mũi tên Admin UI → `traces.db` (chỉ đọc).

## 4. Quyền và an toàn

- Trace có body đã che nhưng **phản hồi của provider** và giá trị policy cho phép gửi nguyên văn thì không che. Đề xuất:
  - `admin`: xem đủ (danh sách, chi tiết, xuất).
  - `viewer`: chỉ Tổng quan (số liệu, biểu đồ) và danh sách (thời gian, endpoint, kết quả, số giá trị che, token),
    **không** xem chi tiết / body / phản hồi / xuất. API trả 403 cho viewer ở `/api/traces/<id>` và `export`; danh sách
    trả cho viewer bỏ trường `preview`.
- Body trong trace do người dùng và provider viết, nên coi là dữ liệu không tin cậy: chỉ dựng DOM bằng
  `textContent` / `createElement`, không `innerHTML`; CSP giữ như cũ (không script inline). Test có body chứa
  `<script>` / `<img onerror>`.
- Không ghi log nội dung trace phía server; lỗi chỉ báo loại lỗi.
- Tìm sâu (trong body) giới hạn trên 2000 trace đã lưu, có sẵn trong `traces.search`.

## 5. Giao diện

Tab mới **Traces** trong Admin UI, có 3 mục con: **Tổng quan**, **Request**, **Phát hiện** (phát hiện theo nhãn / rule,
giống mục "sensitive" cũ). Chi tiết một trace mở ở khung bên phải (đóng bằng Esc), có các tab: Tổng quan · Request ·
Phản hồi · Tool · Hội thoại · So sánh · Header. Nút giữ kích thước cố định (như các tab khác).

Tab Request (cập nhật 11/12/2026 theo MLflow và claude-tap): khối **Request** có ba chế độ **Mặc định / JSON / Thô**.
Mặc định tách System prompt, Messages theo vai trò, Tools và Parameters thành các khối mở/đóng; giữ màu và liên kết
placeholder, sao chép body và cURL. Response dùng cùng ba chế độ, hiện câu trả lời, suy luận, tool call và SSE Events;
JSON của SSE là danh sách event đã parse. Tab Hội thoại gồm cả request và response. Bên dưới Request vẫn có
khối **Thông tin che dữ liệu** gồm trạng thái, endpoint, parser,
chế độ, phương pháp, policy, tóm tắt theo nhãn (`EMAIL: 2`, nhãn cho qua, nhãn cấm) và danh sách giá trị phát hiện,
mỗi giá trị một mục mở được (nhãn, placeholder, phương pháp + rule, xử lý, độ tin cậy, bản ghi, số lần, vị trí).
Bấm placeholder trong body thì mở mục của nó; bấm placeholder trong mục thì cuộn về chỗ đó trong body; rê chuột
lên mục thì tô placeholder trong body. Tab **Phát hiện** riêng của khung chi tiết gộp vào đây.

- Độ tin cậy chỉ có với NER (điểm cao nhất của model); dictionary / regex ghi là khớp chính xác / khớp mẫu, không
  bịa điểm 1.00.
- Vị trí = trường JSON (`messages[0].content[0].text`) + khoảng ký tự của placeholder **trong body đã che**. Trace
  không lưu giá trị gốc nên không có vị trí trong văn bản gốc.

## 6. Test

- `admin/test_admin.py`: trace giả trong `traces.db` tạm (ghi bằng `traces.record`); kiểm tra danh sách, lọc, chi tiết,
  xuất; viewer bị 403 ở chi tiết / xuất và không có `preview`; file không tồn tại → danh sách trống; kết nối chỉ đọc
  (thử ghi → lỗi).
- Kiểm tra giao diện bằng trình duyệt headless với dữ liệu giả, gồm body có mã HTML.

## 7. Các bước

- [x] API đọc trace trong `admin/server.py` (chỉ đọc, phân quyền) + test.
- [x] Tab Traces: Tổng quan, Request (lọc, tìm, tự tải lại, xuất), Phát hiện.
- [x] Khung chi tiết với các tab ở mục 5.
- [x] Compose, README, CLAUDE.md, sơ đồ, lộ trình.

Khác với dự kiến khi làm:

- Compose mount `logs` **ghi được** vào container admin: SQLite ở chế độ WAL không mở được khi cả thư mục chỉ đọc (cần
  file `-shm`). Tính chỉ đọc nằm ở kết nối (`mode=ro` + `PRAGMA query_only`), có test thử ghi phải lỗi.
- Thêm cột `endpoint` vào `traces` (`VERSION` 4): proxy ghi id dòng endpoint; trace cũ được điền từ span đầu khi proxy
  nâng cấp DB. `traces.db` chưa nâng cấp thì Admin UI báo 503 tới lần proxy ghi trace kế tiếp.
- Lọc host dùng cột `path` (host + path); facets thêm `hosts`, `endpoints`.
- Đăng xuất xoá dữ liệu trace trong trang, để tài khoản đăng nhập sau trên cùng tab không thấy dữ liệu của phiên trước.
