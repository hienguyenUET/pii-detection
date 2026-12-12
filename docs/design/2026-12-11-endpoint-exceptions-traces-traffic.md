# Endpoint config: endpoint + sub-endpoint trong một bảng, API History gộp vào Traces

Trạng thái: **người dùng chốt yêu cầu (11/12/2026), đã làm**. Cách hiểu "endpoint = host, sub-endpoint = method +
path" là của Claude, cần người dùng xác nhận. Thay một phần
[API History ghi mọi traffic](2026-12-11-api-history-all-traffic.md) (phần giao diện) và mục 7 của
[proxy tầng mạng](2026-12-10-network-interception.md) (hành vi khi request không khớp endpoint).

Cập nhật 12/12/2026: phần giao diện Traces › Traffic (chuyển sang Endpoint › Đã gặp) và cách hiển thị dòng trong Traces được thay bởi [Thiết kế lại tab Traces và Monitoring](2026-12-12-traces-monitoring-redesign.md).

## 1. Yêu cầu (người dùng, 11/12/2026)

1. API History gần giống Traces, nên bỏ tab này. Mọi lịch sử API nằm ở tab **Traces**.
2. Endpoint config dùng để thêm endpoint cần **Chặn** hoặc **Che PII**. Mặc định là **cho qua**.
3. Endpoint config chỉ có **một bảng** để thêm / sửa / xoá endpoint. Mỗi endpoint có nhiều **sub-endpoint**, và
   sub-endpoint được ưu tiên. Ví dụ: endpoint xxx bị chặn nhưng sub-endpoint xxx.yyy cho qua thì request khớp
   xxx.yyy vẫn được cho qua.

## 2. Hiện trạng

- Có hai bảng: host được giải mã (kèm `unknown`) và quy tắc endpoint (method + path).
- Request có body trên host được giải mã mà không khớp dòng nào thì theo `unknown` của host. Mặc định là `block`
  (fail closed).
- Traces chỉ ghi request có body hoặc request bị chặn. GET không body và traffic không giải mã chỉ có ở API History
  (`policy.endpoint_seen` và `traces.db` › `hosts_seen`).

## 3. Thay đổi

### 3.1 Endpoint và sub-endpoint (lõi, `endpoints.py` / `pipeline.py`)

Ở đây hiểu **endpoint** là một host, còn **sub-endpoint** là method + path trên host đó. Định dạng version giữ nguyên
khung `hosts` + `endpoints`, nên version cũ vẫn đọc được:

- `hosts[]` = endpoint: `host` (`*.example.com` = mọi tên miền con), `action` (`pass` mặc định / `block` / `mask` +
  `parser`), `note`. Chỉ host trong bảng mới bị giải mã. Host khác đi tunnel, nghĩa là cho qua.
- `endpoints[]` = sub-endpoint: `id`, `app`, `host` (thuộc một endpoint), `method`, `path` (regex khớp toàn bộ path),
  `action` (`pass` / `block` / `mask` + `parser`), `note` (`enabled` chỉ còn ở version cũ).
- Thứ tự quyết định cho một request trên host được giải mã:
  1. Sub-endpoint bật đầu tiên khớp (host, method, path) thắng.
  2. Không khớp sub-endpoint nào thì theo `action` của endpoint cha.
  3. `pass`: gửi nguyên văn, không quét. Request có body vẫn ghi trace, nhưng không lưu body.
  4. `block`: chặn mọi request, kể cả request không có body.
  5. `mask`: request có body đi qua parser. Parser không nhận path thì chặn. Request không có body thì cho qua.
- Endpoint cha có `block` hoặc `mask` thì trace ghi `endpoint` = tên host. Thông báo chặn ghi "Host … bị chặn".
- WebSocket gặp `block` hoặc `mask` (ở sub-endpoint hay endpoint cha) thì bị chặn, vì proxy không quét được nội dung
  WebSocket. Gặp `pass` thì cho qua.
- Khoá `unknown` cũ được kiểm tra giá trị rồi bỏ qua. Admin UI bỏ khoá này khi lưu.
- Các đường lỗi khác vẫn chặn: policy lỗi, parser lỗi, detector / NER / vision lỗi trên `mask`, inspector không trả lời.

**Hệ quả cần biết:** `claude.ai` và `chatgpt.com` chưa có parser. Trước đây request có body tới hai host này bị chặn.
Giờ endpoint cha mặc định là `pass`, nên chúng được gửi **nguyên văn, không che**, cho tới khi admin đặt endpoint cha
là Chặn hoặc thêm sub-endpoint. Version đang kích hoạt cũng đổi hành vi ngay khi inspector chạy code mới.

### 3.2 Admin UI: một bảng

- Bảng **Endpoint** là treetable (`role="treegrid"`, dòng có `aria-level`). Cột: Endpoint, Method, Hành động, Ghi chú,
  Thao tác (không có cột trạng thái, không hiện parser, không ghi số sub-endpoint). Dòng cha là host; sub-endpoint thụt
  lề ngay dưới cha, có đường nối về cha, cột Endpoint ghi path.
- Popup có đúng các trường như cột của bảng. Endpoint: Endpoint (host), Method (ALL, khoá), Hành động, Ghi chú.
  Sub-endpoint: Path, Method, Hành động, Ghi chú. Riêng **Parser** chỉ hiện khi Hành động là Che PII, vì `mask` bắt
  buộc có parser và chưa có quy tắc tự chọn parser theo host.
- ID sub-endpoint không nhập tay: dòng mới được sinh ID từ host + method + path (không trùng, đúng mẫu của server);
  dòng đang sửa giữ ID cũ để trace cũ vẫn khớp. App không còn trên UI; giá trị cũ được giữ, dòng mới không có (lõi
  ghi "khác"). Endpoint cha của sub-endpoint cố định theo dòng cha nơi bấm "Thêm sub-endpoint".
- Method hiện bằng chip, mỗi method một màu cố định và luôn kèm chữ: ALL (= `*`, cũng là method của dòng cha), GET,
  POST, PUT, PATCH, DELETE. Form cũng ghi `*` là ALL.
- Dòng cha có sub-endpoint thì có nút đóng / mở cỡ cố định (`aria-expanded`). Mặc định mở hết. Trạng thái đóng / mở
  chỉ nằm trong trang, không lưu vào version. Thêm sub-endpoint vào cha đang đóng thì cha tự mở.
- Nút **Thêm endpoint** nằm ở đầu bảng. Menu của endpoint có Sửa, Thêm sub-endpoint, Xoá; xoá endpoint thì xoá luôn
  các sub-endpoint của nó. Menu của sub-endpoint có Sửa, Xoá.
- Hành động của cả hai cấp: Cho qua / Chặn / Che PII.
- Sub-endpoint của version cũ không thuộc endpoint nào hiện ở nhóm "Host chưa khai báo". Server không cho lưu nhóm này.
- Bỏ ô "Thử với bảng đang soạn" và API `/api/check` theo yêu cầu người dùng. Cột "Hiện tại" của Traces › Traffic vẫn
  ghi "(theo host)" khi quyết định đến từ endpoint cha.
- Tiêu đề cột đầu là "Endpoint". Dòng cha có nền đậm hơn dòng sub-endpoint.
- Sub-endpoint không còn bật / tắt: bảng và popup không có trạng thái, nhãn path chỉ ghi "Path" (giá trị vẫn là
  regex). Sub-endpoint `enabled: false` của version cũ vốn không có tác dụng: Admin UI bỏ chúng khỏi bản nháp, báo số
  dòng bị bỏ, và lần lưu sau không còn chúng. Lõi vẫn đọc được khoá `enabled` của version / file cũ.

### 3.3 API History thành tab con "Traffic" của Traces (chỉ Admin UI)

- Bỏ mục **API History** khỏi menu. Link cũ `#seen` mở Traces › Traffic.
- Traces có hai tab con: **Request** (danh sách trace như hiện nay) và **Traffic**. Traffic gồm hai bảng cũ của API
  History: endpoint đã gặp trên host được giải mã, và traffic không giải mã.
- Dữ liệu và cách ghi giữ nguyên: `endpoint_seen` (inspector), `hosts_seen` (proxy), API `/api/seen` và
  `/api/seen/clear`. Quyền giữ nguyên: viewer không thấy IP, chỉ admin xoá.
- Cột "Hiện tại" của bảng endpoint hiện quyết định theo bảng mới: Che PII / Chặn / Cho qua, kèm "(theo host)" nếu
  quyết định đến từ endpoint cha. Dòng tô vàng là request có body được cho qua mà không quét. Admin có nút **Thêm vào
  Endpoint config** trên các dòng chưa khớp sub-endpoint: tạo sub-endpoint nháp `Chặn`. Bộ lọc "Chưa có trong Endpoint config" giữ nguyên.
- Nút **Thêm vào Endpoint config** của traffic không giải mã tạo endpoint nháp `Cho qua` (proxy bắt đầu giải mã host).

Không gộp thành một danh sách trace duy nhất. Lý do: GET không body và từng kết nối tunnel sẽ đẩy trace AI ra khỏi
`PROXY_TRACE_KEEP`, và phải đổi schema `traces.db`.

## 4. Kiểm thử

- `test_endpoints`: sub-endpoint thắng endpoint cha (cha chặn, sub cho qua); cha `mask` dùng parser của cha; cha không
  ghi action thì cho qua; action / parser sai ở host bị từ chối; khoá `unknown` cũ đọc được và bị bỏ qua.
- `test_interceptor` (mitmproxy thật): POST tới path lạ trên host cho qua được gửi nguyên văn tới upstream, có trace
  nhưng không lưu body; sub-endpoint `block` vẫn chặn; WebSocket khớp `mask` bị chặn.
- `test_admin`: `describe_rule` trả `block` theo host và `pass` theo sub-endpoint; `/api/check` không còn; Traffic trả `default` cho request có
  body không khớp gì.
- Playwright: Endpoint config chỉ có một bảng (treegrid), đóng / mở dòng cha ẩn / hiện sub-endpoint và giữ cỡ nút; thêm endpoint Chặn và sub-endpoint Cho qua; không còn ô
  "Thử"; xoá endpoint xoá cả sub-endpoint; menu không còn API History; `#seen` mở Traces › Traffic.
