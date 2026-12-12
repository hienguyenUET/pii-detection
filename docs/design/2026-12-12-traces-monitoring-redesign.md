# Thiết kế lại tab Traces và Monitoring

Trạng thái: **đã duyệt và đã làm (12/12/2026)**. Hai câu hỏi ở mục 8 được người dùng trả lời "giữ như hiện tại". Phần
làm khác dự kiến ở mục "Khác với dự kiến (lúc làm)" cuối file.

Ngày 12/12/2026 người dùng yêu cầu thiết kế lại hai tab, chỉ giữ chức năng thật sự cần, tham khảo LangGraph Studio /
LangSmith, claude-tap và MLflow. Bản này thay phần UI tương ứng của [tab Traces](2026-12-10-admin-traces.md) và
[Traces + Monitoring](2026-12-11-admin-monitoring.md).

## 1. Hiện trạng và vấn đề

- **Traces chưa có toàn bộ request.** Request không có body và handshake WebSocket được phép không được ghi
  (`network/proxy/pipeline.py`, nhánh `nobody`). Vì vậy danh sách thiếu các giao dịch mà admin cần thấy.
- **Traffic tách riêng.** Lịch sử API (`endpoint_seen`, `hosts_seen`) nằm ở một tab khác, không cùng danh sách với
  trace.
- **Chi tiết có quá nhiều tab trùng nhau.** Tổng quan, Tool, Hội thoại, cURL và so sánh giữa các turn ít được dùng
  hoặc lặp thông tin đã có ở chỗ khác.
- **Monitoring có số p95 lặp lại** và hai tab Version, Hiệu năng ít dùng.
- **Lỗi 90 ngày khi chuyển sang Traces.** Bấm số liệu ở khoảng 90 ngày hiện đang ánh xạ thành `all`, nên cửa sổ
  Traces không khớp với cửa sổ metrics.
- **Che header theo danh sách tên cố định.** Header có tên không nằm trong danh sách cố định vẫn không được che.

### Quyết định đã chốt (12/12/2026)

1. **Response giữ.** Với endpoint `mask`, admin xem nội dung phản hồi provider theo chính sách đã duyệt. `Capture` giữ
   tối đa **512 KiB đầu** và **64 KiB đuôi** trong bộ nhớ (`network/proxy/interceptor.py:68`,
   `network/proxy/interceptor.py:86`). Phần đuôi dùng để đọc usage khi stream bị cắt. UI không nối đuôi vào đầu rồi
   trình bày như một phản hồi liên tục. Endpoint `pass` không lưu body hai chiều.
2. **Header: giữ denylist và thêm so khớp chuỗi con.** Che ngay trong hàm dùng chung trước khi ghi, áp dụng cho cả
   request và response. Giới hạn: bí mật đặt trong header có tên vô hại vẫn có thể lọt.
3. **Danh sách dùng `UNION ALL`, cursor, mặc định Tất cả.** Loại có ba lựa chọn: **Tất cả / Đã giải mã / Không giải
   mã**. Dùng cursor vì khi proxy đang ghi, một nhóm host cũ có thể nhảy lên đầu và làm `OFFSET` dịch hàng.
4. **Request không body và WebSocket: ghi, có cộng metrics.** Phải sửa ba nhánh (mục 3). Request hoàn tất bình thường
   có `result=passed`. Nếu gặp lỗi upstream hoặc client huỷ thì giữ `failed`.
5. **Monitoring giữ bảng nhỏ theo bản sửa.** Bảng trả lời "sau khi đổi rule, tỷ lệ che/chặn thay đổi bao nhiêu?".
   Vạch kích hoạt đã được vẽ trên cả biểu đồ kết quả và p95; giữ cả hai. Cột thời gian đặt tên **"Giờ có request"**,
   vì `first_hour` / `last_hour` chỉ phản ánh traffic quan sát được.
6. **Chi tiết: bỏ Tổng quan, Tool, Hội thoại, cURL và diff giữa các turn.** Giữ System / Messages / Tools / Parameters
   trong Request. Giữ câu trả lời, suy luận, tool call và SSE events trong Response khi provider thực sự trả các phần
   đó. Header cố định mang thông tin nhận dạng và kết quả.
7. **Traffic chuyển về Endpoint › Đã gặp.** Giữ cả hai bảng khám phá endpoint, tạo nháp và xoá lịch sử tại đó. Danh
   sách Traces mới đọc trực tiếp hai nguồn SQLite.
8. **Trace cũ không migrate.** Không backfill, không xoá, không thay cách trả chi tiết và export cũ. Quy tắc che header
   mới áp dụng từ lần ghi mới. **Giữ `traces.VERSION = 6`.**

## 2. Phạm vi

**Traces** trả lời ba câu hỏi: proxy đã thấy gì, đã xử lý thế nào, và admin xem được phần nào của giao dịch.
**Monitoring** trả lời ba câu hỏi: bao nhiêu request được che / chặn, tỷ lệ thay đổi thế nào theo bản sửa rule, và dịch
vụ nào đang gặp sự cố.

"Toàn bộ" nghĩa là **mọi loại hoạt động proxy đã ghi nhận trong thời gian lưu**. Một dòng trace đại diện cho một HTTP
request đã giải mã và kết thúc. Một dòng `hosts_seen` đại diện cho một nhóm quan sát. Tunnel không cung cấp số HTTP
request bên trong.

**Trong phạm vi:** ghi đủ request (mục 1), API hợp nhất, danh sách và chi tiết trace, chuyển Traffic, thu gọn
Monitoring.

**Ngoài phạm vi:** lưu từng lượt tunnel, thu WebSocket frame, đổi chính sách che body / keyword `pass`, quét lại
response, thay retention, so sánh hai turn, thêm service hoặc thư viện UI. Giữ adapter mỏng, fail closed, CSP hiện tại,
React escape text và giới hạn viewer.

## 3. Proxy và dữ liệu

| File / hàm | Thay đổi bắt buộc |
|---|---|
| `network/proxy/pipeline.py:231`, `Inspection.run()` | Trong nhánh WebSocket, giữ nguyên kiểm tra chặn `mask/block`. Ngay trước `return d` của nhánh **được phép**, đặt `d.record=True` và `d.trace["body_note"]="Handshake WebSocket, không lưu nội dung."`. Giữ `rule_action` hiện tại và `store_response=False`. |
| `network/proxy/pipeline.py:238`, `Inspection.run()` | Nhánh `rule is None and not self.raw`: giữ `rule_action="nobody"`, đặt `record=True` và `body_note="Request không có body."`. Nhánh có body cho qua theo host giữ nguyên. |
| `network/proxy/pipeline.py:248`, `Inspection.run()` | Trong `if rule.action == "pass" or not self.raw`, đặt `record=True`. Có body thì giữ ghi chú pass hiện tại; rỗng thì dùng `"Request không có body."`. Giữ tên rule đã khớp, kể cả rule `mask` nhận GET rỗng. Không bật `store_response` tại đây. |
| `network/proxy/traces.py:486`, `redact_headers()` | So sánh `name.lower()` với `SECRET_HEADERS` và các chuỗi con `key`, `token`, `secret`, `auth`, `cookie`, `session`, `signature`, `password`. Khớp thì giá trị thành `***`. Riêng `Authorization` / `Proxy-Authorization` nhận diện `Bearer` hoặc `Basic` thì giữ `Bearer ***` / `Basic ***`; scheme khác che toàn bộ. Giữ tên, thứ tự và các cặp header đầu vào. Hàm chỉ tạo bản cho trace, không sửa header chuyển tiếp. |
| `network/proxy/inspection.py:203`, `finish()` | Dùng nguyên luồng ghi audit và trace hiện có. `record=True` làm các nhánh mới đi qua cùng đường ghi, không thêm writer thứ hai. `traces.record()` tiếp tục cộng metrics trong cùng transaction. `PROXY_TRACE_KEEP=0` tiếp tục tắt trace và metrics. |
| `network/proxy/interceptor.py:254` | Giữ `Capture`, `response_trace`, `response` và `error`. Ghi **một lần** khi kết thúc handshake HTTP hoặc request. Không thêm hook ghi lúc nhận header hay khi đóng WebSocket. Giữ byte gửi client, usage, giới hạn capture và xử lý nén / cắt hiện tại. |
| `network/proxy/traces.py` | Thêm `activity(params, path, full)` dùng `reader()` ở `:469`. Đọc `traces` và `hosts_seen`. Không đưa PostgreSQL `endpoint_seen` vào truy vấn. Không thêm bảng, index, cột hay lần ghi DB. |

**Hệ quả khi vận hành:** từ ngày triển khai, GET rỗng và handshake được phép làm tăng mẫu số Monitoring, tăng số dòng
audit và có thể làm trace cũ chạm `PROXY_TRACE_KEEP` sớm hơn. Dữ liệu trước ngày đó giữ nguyên.

## 4. API

### `GET /api/activity`

Cần đăng nhập. Route mới ở `network/admin/server.py`, cạnh `/api/traces`. Giữ nguyên các route cũ và định dạng cũ.

| Tham số | Hợp đồng |
|---|---|
| `type` | `all` mặc định, `decrypted`, `undecrypted`. Nhánh sau gồm `tunnel`, `http`, `refused`. |
| `range`, `from`, `to` | Mặc định `24h`. Nhận `1h`, `24h`, `7d`, `30d`, `90d`, `all`. `from` / `to` theo ISO 8601 có múi giờ được ưu tiên, chuẩn hoá UTC. API mới dùng quy ước `[from,to)`. So thời gian trace theo `ts`, dòng gộp theo `last_seen`. |
| `q` | Tối đa 200 ký tự. Tìm chuỗi con theo ID trace, host / path đã lưu và app. Escape `%`, `_` như `traces.filters()`. Không tìm trong body, header, IP, preview hoặc reason, cho cả hai role. |
| `result`, `version`, `blocked_by`, `endpoint`, `app` | `result` nhận `passed / filtered / blocked / failed`. `version` là số bản sửa `rN`. `result`, `version`, `blocked_by`, `endpoint` chỉ áp dụng cho trace và tự loại nhánh host. `app` áp dụng cho cả hai. UI chuyển Loại sang Đã giải mã khi chọn bộ lọc chỉ dành cho trace. |
| `limit`, `cursor` | `limit` mặc định 50, từ 1 đến 200. Cursor là base64url của mảng JSON `[timestamp_utc, kind, key]`. Thiếu hoặc sai kiểu / thành phần trả 400. Đổi bộ lọc thì bắt đầu lại từ trang đầu. |

**Truy vấn và phân trang**

1. Nhánh trace lấy các cột tóm tắt cần cho bảng. Tách `host` / `path` theo quy ước `hostPath` hiện có. Không đọc JSON
   `detail` để suy ra port; port chưa biết trả `null`.
2. Nhánh host của admin giữ từng khoá nhóm như trong DB. Nhánh viewer `GROUP BY kind, host, port, method, path,
   client_app`, dùng `SUM(count)`, `MIN(first_seen)`, `MAX(last_seen)`. **Gộp qua IP trước khi lọc thời gian** để tổng
   và lần đầu / cuối nhất quán. `count` là tổng của nhóm còn lưu, kể cả khi UI đang lọc 24 giờ.
   (`network/proxy/traces.py:733`)
3. Hai nhánh nối bằng `UNION ALL`, sắp `(ts DESC, kind DESC, key DESC)` với cùng kiểu và thứ tự so sánh ở truy vấn
   cursor. Trace dùng `traces.id` làm `key`. Host của admin dùng `rowid` chuyển thành chuỗi. Host của viewer dùng biểu
   diễn JSON ổn định của `[host, port, method, path, client_app]`; `kind` đã là phần riêng của cursor. Viewer không
   nhận IP trực tiếp hay trong khoá mã hoá.
4. Trang sau lấy tuple **nhỏ hơn** tuple cuối và đọc `limit+1` để quyết định `next`. Trả cửa sổ thời gian đã giải quyết
   ở trang đầu để client dùng lại khi tải thêm. Đây là danh sách trực tiếp: nhóm host vừa có lượt mới có thể chuyển lên
   trên cursor và sẽ hiện khi tải lại trang đầu. Không tạo snapshot phía server, không cam kết lịch sử từng lượt.
5. Không trả analytics, facets, body, header hay policy JSON. Preview (câu hỏi cuối đã che) chỉ trả cho admin. Không gọi `traces.search()` vì hàm này tính
   analytics ngay trang đầu (`network/proxy/traces.py:980`).

Ví dụ phản hồi cho admin:

```json
{
  "rows": [
    {
      "kind": "trace", "key": "aabbccddeeff", "ts": "2026-12-12T04:03:00+00:00",
      "host": "api.example.com", "port": null, "method": "POST", "path": "/v1/messages",
      "client_app": "claude-code", "client_addr": "192.0.2.10",
      "result": "filtered", "status": 200, "duration_ms": 184,
      "blocked_by": "", "endpoint": "messages", "policy_version": 18
    },
    {
      "kind": "tunnel", "key": "42", "ts": "2026-12-12T04:02:00+00:00",
      "host": "outside.example", "port": 443, "method": null, "path": null,
      "client_app": "browser", "client_addr": "192.0.2.10",
      "count": 12, "first_seen": "2026-12-08T09:00:00+00:00"
    }
  ],
  "next": null,
  "window": {
    "from": "2026-12-11T04:05:00+00:00",
    "to": "2026-12-12T04:05:00+00:00"
  }
}
```

`kind` có bốn giá trị: `trace`, `tunnel`, `http`, `refused`. Với `http`, trả method / path chuẩn hoá đã lưu. Với
`refused`, UI hiển thị "CONNECT bị từ chối". `ts` của ba loại host chính là `last_seen`. Viewer **không có trường**
`client_addr`. `range=all` cho phép biên thời gian `null`.

### Quyền và lỗi các route

| Route | Quyền và lỗi |
|---|---|
| `GET /api/activity` | Admin và viewer. Chưa đăng nhập `401`. Sai enum, thời gian, giới hạn hoặc cursor `400`. Chưa có DB thì trả `200` với `rows: []`, `next: null`, không tạo file. DB cũ chưa được proxy nâng cấp, hoặc SQLite không đọc được, trả `503`. |
| `GET /api/traces/{id}`, `GET /api/traces/export` | Giữ API hiện tại. Admin xem chi tiết và xuất. Viewer nhận `403`, kể cả khi biết ID. ID sai hoặc trace đã hết retention trả `404` cho admin. Không thêm route chi tiết cho host, vì dữ liệu cần cho panel đã có trong dòng. |
| `GET /api/monitoring`, `GET /api/services/health`, `GET /api/seen` | Giữ API và quyền đọc hiện tại. UI mới không gọi `/api/monitoring/compare`; backend giữ route này để bảo toàn caller cũ. |
| `POST /api/seen/clear`, `POST /api/services/{name}/restart` | Chỉ admin, giữ kiểm tra CSRF. Restart giữ `202` / `409` / `429` và xử lý lỗi control hiện tại. Xoá chỉ tác động `endpoint_seen` và `hosts_seen`. |

## 5. Giao diện

### Traces và điều hướng

| File trong `network/admin/ui/src/` | Trách nhiệm |
|---|---|
| `App.jsx` | Quản lý hash và chuyển hướng cũ. `#traces` là danh sách. `#traces/<12 ký tự hex>` mở chi tiết admin, kể cả khi trace ngoài trang đầu. Viewer vào link này thì trở về `#traces` mà không fetch chi tiết. `#traces/requests` → `#traces`. `#seen` và `#traces/traffic` → `#endpoints/seen`. Hỗ trợ mở link trực tiếp và Back / Forward. Logout huỷ request và bỏ ID chi tiết. |
| `TracesPage.jsx`, `Traces.jsx` | Bỏ wrapper hai tab trong `TracesPage.jsx`; `App.jsx` dùng `Traces.jsx` trực tiếp, rồi xoá wrapper. `Traces.jsx` sở hữu bộ lọc, phân trang, dòng được chọn và khung chi tiết. Gọi `/api/activity` cho danh sách, `/api/traces/{id}` chỉ cho trace mà admin đang mở. |
| `TraceViews.jsx`, `traceData.js`, `TraceSteps.jsx` | Tái sử dụng `RequestView`, `ResponseView`, `BodyModes`, `Conversation`, `highlighted`, `readResponse`, `toolsOf`, `serviceByPlaceholder`, `maskingPanel` và `TraceSteps`. Bỏ `detailChat`, giao diện summary cũ và `curlOf` sau khi bỏ mọi caller liên quan. Không viết lại parser SSE hay engine vẽ graph. |
| `Endpoints.jsx`, `Traffic.jsx` | Endpoint có hai mục **Cấu hình / Đã gặp**. Mount `Traffic.jsx` ở mục Đã gặp, tái sử dụng hai bảng và API hiện tại. "Thêm vào bảng Endpoint" chuyển về Cấu hình rồi mở nháp đúng host / sub-endpoint, không tự lưu. Giữ form cấu hình khi đổi mục để không mất thay đổi chưa áp dụng. |
| `Monitoring.jsx`, `ServiceHealth.jsx`, `styles.css` | Thu Monitoring còn hai mục. Giữ `ServiceHealth` và các hàm vẽ biểu đồ đang dùng. Sửa CSS split-pane trong file nguồn, không sửa `admin/static/`. |

**Bố cục danh sách.** Khi chưa chọn dòng, bảng dùng toàn chiều rộng. Desktop từ 1000 px chia **45% danh sách / 55% chi
tiết** khi đã mở dòng. Dưới 1000 px dùng Drawer toàn màn hình. Cột theo thứ tự **Thời điểm · Loại · Đích · Ứng dụng ·
Kết quả · Thời lượng**. Cột Đích hiện `host[:port]`, dòng dưới là method / path khi có. Dòng gộp hiện ngay trong cột
Loại, ví dụ `Tunnel · 12 kết nối` hoặc `HTTP · 12 request`. Dùng `—` cho thời lượng / status chưa đo. Không gán
`passed` cho tunnel.

**Thanh lọc** gồm **Tìm kiếm, Thời gian, Loại, Kết quả, Bỏ lọc**. Preset từ Monitoring hiện thành chip có thể gỡ. Giữ
nút Tải thêm, Tải lại và tự tải 5 giây trên trang đầu. Tạm dừng tự tải khi đang mở chi tiết hoặc đã tải thêm. Enter mở
dòng, Esc đóng và trả focus. Nút Trước / Sau đi theo **thứ tự dòng đang hiển thị**, không dùng `previous_id` / `next_id`
của API cũ. Link trực tiếp ngoài danh sách thì vô hiệu hai nút này. Request trả về muộn không được ghi đè dòng mới chọn.

**Header chi tiết trace.** Hiện method / đích, kết quả proxy, HTTP status riêng, thời điểm, thời lượng, app / IP nếu
có, ID có nút sao chép, endpoint, `rN` và `blocked_by` nếu có. Phân biệt `Đã gửi · HTTP 500` với `Proxy chặn · HTTP 403`.
Admin tải được JSON của trace đang mở. Giữ API xuất JSONL cũ. Không đặt nút "Xuất tất cả hoạt động" trên danh sách hỗn
hợp, vì API đó chỉ xuất trace.

**Năm tab chi tiết, theo thứ tự cố định:**

| Tab | Nội dung và hành vi |
|---|---|
| **Luồng xử lý** *(mặc định)* | `TraceSteps`, mặc định chế độ **Step**: cây theo `depth` và waterfall theo `start_ms` / `duration_ms`. **Graph** nối cha–con từ đúng tập span đó. Đổi chế độ giữ bước đang chọn. Hiện trạng thái, lỗi, thuộc tính đã ghi. Không có span thì hiện trạng thái trống. |
| **Request** | Ba chế độ **Dễ đọc / JSON / Thô**. Dễ đọc giữ System, Messages theo vai trò, Tools và Parameters. Body bị cắt có cảnh báo. Pass hiện ghi chú không lưu. Request rỗng hiện "Request không có body.". Body `unsent` ghi rõ là chưa gửi provider. |
| **Response** | Giữ ba chế độ. Dễ đọc hiện câu trả lời, suy luận provider đã trả, tool call và SSE events; JSON của SSE là các event đã parse, Thô là phần thực sự lưu. Giữ cảnh báo cắt / nén. Pass và handshake hiện "Không lưu body phản hồi" dù metadata có `body:""`. Request bị chặn hiện "Không gửi provider". Phân biệt các trạng thái này với response thật có body rỗng. |
| **Header** | Hai nhóm: **Request nhận tại proxy** và **Response nhận từ provider**. Render cặp tên–giá trị bằng React text. Với pass vẫn xem được header đã che nếu có. Khi proxy chặn trước upstream, nhóm response ghi rõ không có phản hồi provider. |
| **Che dữ liệu** | Chuyển `maskingPanel` từ dưới Request sang đây. Giữ parser / rule, đếm theo nhãn, nguồn, xử lý, placeholder, vị trí trên body đã che. Bấm placeholder trong Request thì chuyển sang tab này và mở đúng phát hiện; bấm ngược lại thì Request cuộn đúng placeholder sau khi panel mount. Lựa chọn placeholder đặt ở cha chung của hai tab, reset khi đổi trace. Pass hiện "Không quét". |

**Panel dòng gộp** chỉ có **Thông tin kết nối**: loại, host / cổng, app / IP, lần đầu / cuối và tổng số lần còn lưu.
HTTP thường thêm method / path. Không có tab payload, header hay graph; không có request ID giả hay hash chi tiết.
Viewer chỉ xem danh sách. Toàn bộ khung giữ CSP hiện có, CSS động gán qua CSSOM, không dùng `dangerouslySetInnerHTML`.

### Endpoint › Đã gặp

Mục Đã gặp nằm trong Endpoint (xem bảng file ở trên). Hai bảng khám phá endpoint, nút tạo nháp và xoá lịch sử giữ
nguyên hành vi. Viewer không thấy IP.

### Monitoring

- **Tổng quan** mặc định 7 ngày. Giữ lọc thời gian và bản sửa `rN`. Năm KPI gồm **Request đã ghi nhận, Đã che rồi gửi,
  Bị chặn, Lỗi / huỷ, p95 tổng**. Mẫu số lấy từ `metrics`, gồm cả các trace metadata mới. Không cộng `hosts_seen`.
- Giữ **request theo thời gian** dạng cột chồng bốn kết quả, **p95 tổng / inspector** và **nguyên nhân chặn**. Tái sử
  dụng `versionMarks()` cho hai biểu đồ thời gian. Tooltip ghi `Kích hoạt rN`, thời điểm và người kích hoạt nếu có.
  `policy=null` vẫn vẽ metrics. API đang lọc activation từ 500 sự kiện gần nhất, nên không diễn giải việc thiếu vạch
  là "không đổi rule" (`network/admin/server.py:213`).
- **Giữ bảng "Theo bản sửa"** dưới biểu đồ. Một dòng cho mỗi phần tử `data.versions`, sắp `rN` giảm dần. Cột: **Bản
  sửa · Giờ có request đầu–cuối · Request · % đã che rồi gửi · % bị chặn · p95 tổng**. Dùng `first_hour`, `last_hour`,
  `requests`, `rates.filtered`, `rates.blocked`, `latency.total.p95`. Tỷ lệ là tỷ lệ **request**, không phải tỷ lệ giá
  trị PII. `version=0` hiện "Không rõ". Khi lọc một `rN`, biểu đồ và KPI đổi, bảng vẫn giữ mọi bản sửa trong cửa sổ và
  đánh dấu dòng đang chọn. Không suy ra thời gian chạy liên tục hay quan hệ nhân quả.
- **Bấm KPI** kết quả hoặc nguyên nhân chặn sẽ mở Traces với `type=decrypted`, đúng `rN`, kết quả / nguyên nhân và
  **cửa sổ metrics thực dùng**. Làm tròn đầu xuống đầu giờ như `metric_filters()`; giữ cận cuối theo dữ liệu API và quy
  đổi nhất quán sang biên trên loại trừ của `/api/activity`. Với "Tất cả" giữ cửa sổ mở. Bỏ cách ánh xạ `90d` thành
  `all`. Khi metrics còn nhưng trace đã hết retention, báo "Không còn trace chi tiết khớp trong thời gian lưu".
- **Dịch vụ** giữ 5 panel, uptime, downtime, thiếu mẫu, sự cố và nút restart hiện có. OCR / VLM tiếp tục cùng đích
  `vision`. `#monitoring/versions` và `#monitoring/latency` chuyển về `#monitoring/overview`; `#monitoring/services`
  giữ nguyên.

## 6. Quyền và an toàn

- **Admin** xem đủ: danh sách (kể cả preview), chi tiết, xuất, xoá `hosts_seen` và `endpoint_seen`, restart service.
- **Viewer** chỉ xem danh sách và Monitoring. Không thấy preview, IP máy gửi (kể cả trong cursor), chi tiết, xuất,
  hay nút restart.
- **Monitoring** chỉ có số liệu tổng hợp, mọi tài khoản xem được.
- **Pass không lưu body** hai chiều. Endpoint `pass` và handshake chỉ ghi metadata.
- **Dữ liệu trace là không tin cậy.** React escape text; không dùng `dangerouslySetInnerHTML`; style động gán qua
  CSSOM. CSP hiện tại giữ nguyên, không có script inline.
- **Không lưu dữ liệu chưa che.** Trace chỉ chứa bản đã che. Adapter không giữ body sau khi request kết thúc.
- **Header:** quy tắc che mới áp dụng từ lần ghi mới. Trace cũ giữ theo chính sách cũ.
- Bảng `metrics` không chứa body, giá trị hay placeholder. Test kiểm tra điều này.

## 7. Các bước triển khai và nghiệm thu

Đường dẫn Python tính từ `network/`. Lệnh npm chạy từ gốc repo. Test proxy dùng upstream giả và Postgres tạm như hướng
dẫn trong `README.md` (mục chạy test proxy).

| Bước | File và việc | Test, lệnh và điều kiện đạt |
|---|---|---|
| **1. Ghi đủ trace và che header mới** | `proxy/pipeline.py`, `proxy/traces.py`. Áp dụng đúng ba nhánh và matcher header ở mục 3. | Sửa `proxy/test_interceptor.py`. Chạy `uv run python -m unittest proxy.test_interceptor`. Kiểm tra: GET rỗng trên host mặc định và trên rule khớp; handshake pass trả 101; handshake mask vẫn bị chặn; pass có body; stream mask bị cắt; client huỷ. Mỗi request kết thúc có đúng một trace và một metric tương ứng. Pass không lưu body hai chiều. Header request / response khớp mẫu bị che trong DB; header chuyển qua mạng giữ đúng giá trị. |
| **2. Truy vấn và API hợp nhất** | `proxy/traces.py`, `admin/server.py`. Thêm `activity()` và `/api/activity`. | Sửa `proxy/test_monitoring.py`, `admin/test_admin.py`. Chạy `uv run python -m unittest proxy.test_monitoring admin.test_admin`. Fixture có hai IP cùng host / app, hai kind trong cùng một giây, và nhiều trang. Kiểm tra: cursor không trùng trên tập tĩnh; chèn trace mới giữa hai trang không lặp dòng; nhóm vừa cập nhật xuất hiện khi tải lại; lọc theo `last_seen` giữ tổng nhóm; viewer không lộ IP kể cả khi giải mã cursor. Kiểm tra 400 / 401 / 403 / 404 / 503; DB thiếu không được tạo; chi tiết và export trace cũ giữ nguyên. |
| **3. Danh sách, phân quyền và chuyển Traffic** | `App.jsx`, `Traces.jsx`, `Endpoints.jsx`, `Traffic.jsx`, `styles.css`. Bỏ `TracesPage.jsx`. Cập nhật fixture `network/admin/ui/tests/serve.py` với cả bốn kind. | Sửa `tests/admin.spec.js`. Chạy `npm --prefix network/admin/ui run build`, rồi `npm --prefix network/admin/ui run test:e2e -- admin.spec.js`. Kiểm tra: mặc định Tất cả; ba bộ lọc Loại; panel dòng gộp; desktop / mobile; deep link; Back / Forward; viewer không gọi chi tiết; logout lúc đang tải; alias `#seen`; nút thêm host / API tạo đúng nháp. |
| **4. Chi tiết trace** | `TraceViews.jsx`, `Traces.jsx`, `traceData.js`; tái dùng `TraceSteps.jsx`. Bỏ caller và test cURL riêng. | Sửa `tests/tracePayload.spec.js`, `tests/traceSteps.spec.js`, `tests/data.test.js`. Chạy `npm --prefix network/admin/ui test`, build lại, rồi `npm --prefix network/admin/ui run test:e2e -- tracePayload.spec.js traceSteps.spec.js`. Đạt khi đủ năm tab; SSE và tool call đọc được; phân biệt pass / rỗng / chặn / cắt; placeholder đi và về đúng vị trí; Graph và Step giữ lựa chọn; HTML trong payload không thực thi. |
| **5. Thu gọn Monitoring và kiểm tra xuyên trang** | `Monitoring.jsx`, `App.jsx`; giữ API compare và `ServiceHealth`. Cập nhật tài liệu mô tả UI sau khi triển khai. | Sửa `tests/admin.spec.js`; giữ `tests/services.spec.js`, `tests/logs.spec.js`. Fixture có hai bản sửa, ít nhất một activation và trường hợp `policy=null`. Chạy build, `npm --prefix network/admin/ui run test:e2e`, rồi `uv run python -m unittest admin.test_admin admin.test_logs proxy.test_monitoring` từ `network/`. Đạt khi: bảng tỷ lệ đúng; hai biểu đồ có vạch; thiếu policy vẫn có metrics; drill-down 90 ngày đúng cận; viewer không restart; OCR / VLM cùng đích; Logs vẫn mở đúng trace. |

Checklist:

- [x] Bước 1: ghi đủ trace (ba nhánh) và che header mới, test `proxy.test_interceptor`
- [x] Bước 2: `activity()` và `/api/activity`, test `proxy.test_monitoring` và `admin.test_admin`
- [x] Bước 3: danh sách Traces, phân quyền, chuyển Traffic sang Endpoint › Đã gặp, test e2e `admin.spec.js`
- [x] Bước 4: năm tab chi tiết, bỏ cURL và tab cũ, test `tracePayload` / `traceSteps`
- [x] Bước 5: thu gọn Monitoring, vạch và bảng theo bản sửa, drill-down, test e2e và unittest tổng hợp
- [x] Cập nhật `diagrams/` nếu luồng đổi, và `docs/design/README.md` khi đã duyệt và làm xong

## 8. Câu hỏi cho chủ sản phẩm

1. Doanh nghiệp có cần **thời hạn lưu riêng cho body phản hồi provider** không? Provider có thể tự sinh dữ liệu nhạy
   cảm dù đầu vào đã được che. Bản này giữ chính sách hiện tại và quyền xem của admin.
   **Quyết định (12/12/2026): giữ như hiện tại.** Không thêm thời hạn lưu riêng cho body phản hồi.
2. Có tên header nội bộ nào mang credential nhưng **không chứa tám chuỗi nhận diện** (`key`, `token`, `secret`, `auth`,
   `cookie`, `session`, `signature`, `password`) cần bổ sung vào `SECRET_HEADERS` không?
   **Quyết định (12/12/2026): giữ như hiện tại.** Không thêm tên header nào vào `SECRET_HEADERS` lúc này.

## Khác với dự kiến (lúc làm)

- `type=undecrypted` đi cùng bộ lọc chỉ-trace (`result`, `version`, `blocked_by`, `endpoint`) trả `400`. UI tự xoá
  các bộ lọc đó khi người dùng chọn Không giải mã.
- Range được giải quyết thành `[now−span, now)` ở trang đầu và trả về `window` để client dùng lại.
- Cùng một thời điểm thì `tunnel` đứng trước `trace` (thứ tự `kind DESC`).
- `version` chỉ nhận số nguyên. Server cắt tham số activity ở 4096 ký tự (cursor dài). `q` quá 200 ký tự trả `400`.
- Trước / Sau trong danh sách có phím ArrowUp / `k` và ArrowDown / `j`. Ô tìm áp dụng khi nhấn Enter.
- Bỏ hover liên kết Request ↔ Che dữ liệu. Hai tab không cùng hiện, chỉ còn bấm để chuyển.
- Viewer không mở được panel dòng gộp.
- UI chưa dùng phần đuôi (tail) của response bị cắt.
- Drill-down từ Monitoring: `from` làm tròn xuống đầu giờ, `to` = mốc đến + 1 giây. Chỉ KPI Đã che rồi gửi, Bị chặn,
  Lỗi / huỷ và cột Nguyên nhân chặn bấm được.
- Monitoring nghe `popstate` để đồng bộ tab theo hash.
- Khi mở chi tiết, danh sách ẩn cột Ứng dụng và Thời lượng để nhường chỗ cho split-pane.
- Nút "Xuất JSONL" và "Tải JSON" dùng nhãn ngắn.
- Chưa có test cho stream bị cắt và client huỷ ở bước 1. Hai đường này không đổi hành vi.

## Cập nhật 12/12/2026: giao diện Traces theo MLflow

Người dùng yêu cầu làm giao diện Traces giống MLflow Traces. Phần này thay mục 5 (bố cục split-pane, năm tab chi tiết)
và phần Traces của mục 6. Dữ liệu, API `/api/activity`, quyền và retention không đổi.

- **Danh sách.** Traces chỉ hiển thị lịch sử request. Biểu đồ nằm ở Monitoring.
  Bảng có cột Đích, Kết quả, Trace ID (rút gọn), Input (câu hỏi đã che, chỉ admin),
  Thời điểm, Loại, Token, Thời lượng. Không còn split-pane 45 / 55.
- **Panel chi tiết.** Panel trượt từ phải, rộng `min(1640px, 86vw)`. Dưới 1200 px panel chiếm toàn màn hình.
  Header có method và đích, nút Trước / Sau (↑ / ↓ hoặc `k` / `j`), menu ⋮ (Tải trace JSON, Sao chép Trace ID)
  và nút đóng (Esc). Dòng gộp (tunnel, HTTP, CONNECT bị từ chối) chỉ có Tóm tắt.
- **Bố cục chi tiết** có hai cột từ 900 px, xếp dọc trên màn hình hẹp. Chuyển giữa Flow và Graph giữ nguyên vị trí và kích thước vùng chi tiết.
  - **Bước xử lý** có hai nút cạnh nhau để chuyển giữa cây **Flow** (mặc định) và sơ đồ **Graph** trong cùng khung.
    Đường nối đi từ bước cha xuống các bước con theo `depth`. Cây và sơ đồ dùng chung bộ lọc và bước đang chọn.
    Bấm bước con mở **Attributes**. Phóng to, thu nhỏ và vừa khung chỉ tác động đến sơ đồ.
  - **Request** (mặc định) và **Response** là hai tab riêng. Mỗi tab có dòng đầu và hai khối thu gọn độc lập.
    **Headers** giữ thứ tự các cặp tên và giá trị, kể cả tên trùng. **Body** giữ chế độ xem khi chuyển tab.
    **Pretty** nhóm hội thoại theo vai trò. **Plain** hiển thị body đã lưu. **JSON** chuyển SSE thành danh sách event
    và giữ body dưới dạng chuỗi nếu không đọc được JSON. Nút sao chép trên dòng đầu lấy toàn bộ request hoặc response.
  - Cùng hàng tab có **Attributes**, **Events**, **Chat** (span gốc hoặc upstream), **Che dữ liệu** và **Tóm tắt**.
    Bấm placeholder mở phát hiện tương ứng trong **Che dữ liệu**, bấm lại để quay về request.
- **Không có** mục Assessments và Add new.
- **Quyền.** Viewer vẫn chỉ xem danh sách: không thấy Input, không mở chi tiết, không thấy IP.
- **API.** `GET /api/activity` thêm `preview` cho dòng trace (chỉ admin; viewer không nhận khoá này) và `tokens`
  (input + output, `null` nếu phản hồi không có usage; cả hai role nhận).
