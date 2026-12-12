# Theo dõi uptime và restart service trong Monitoring

Trạng thái: **đã duyệt (11/12/2026)**, có sửa so với bản đề xuất: xem mục 7 (quyết định). Người dùng yêu cầu ngày 11/12/2026: trong Monitoring thêm phần theo dõi các service proxy,
NER, OCR, VLM; biểu đồ uptime / downtime trong N ngày (mặc định 7 ngày, chọn được khoảng thời gian); mỗi service một
panel; có action restart. Đây là trang "trạng thái service" của giai đoạn 2, được làm sớm theo yêu cầu như Traces và
Monitoring.

## 1. Hiện trạng và ràng buộc

- Service nào cũng có `/healthz` (`ready: true/false`). OCR và VLM chạy chung **một process** vision: `/healthz`
  trả `{"ocr": tên, "vlm": tên | null, "ready": ...}`. Nếu VLM đã tắt thì `vlm` là `null`. Muốn restart OCR thì phải
  restart cả vision, và ngược lại.
- Theo mạng trong compose: Admin chỉ ở `db` và `admin`. NER và vision là mạng internal, chỉ inspector vào được, vì
  chúng nhận dữ liệu chưa che. Proxy ở `egress` và `inspect`. **Admin không gọi thẳng được service nào.**
- Hiện chưa có lịch sử trạng thái: healthcheck của Docker chỉ giữ vài lần gần nhất. Log service có `start`, nhưng
  không ghi lúc tắt và không cho biết service bị treo.
- `uv run proxy` (`stack.py`) dừng cả nhóm khi một process dừng. Docker không có `restart:` policy.

## 2. Ghi lịch sử health

> Bản đề xuất dưới đây đã được **thay** khi duyệt (mục 7): bên giám sát (`stack.py` / service `control`) lấy mẫu mọi
> service, inspector và proxy không ghi gì. Giữ lại phần đề xuất để biết vì sao đổi.

- **Inspector lấy mẫu** mỗi 30 giây, từ một thread riêng: gọi `/healthz` của NER và vision (inspector đã có đường tới
  hai service này). Từ đó ghi trạng thái `ner`, `ocr`, `vlm` (`ocr` lên khi vision trả lời và đã nạp OCR; `vlm` là
  `disabled` khi `vlm: null`), kèm thời gian trả lời. Mỗi mẫu cũng ghi `inspector: up`.
- **Proxy tự ghi nhịp** (heartbeat) mỗi 30 giây từ addon. Inspector không gọi được proxy: proxy gọi inspector chứ
  không có chiều ngược lại.
- Lưu vào `logs/health/health.db` (SQLite). Bảng `samples(at, service, status, latency_ms)` chỉ có số và tên cố định
  (`up` / `down` / `disabled`), không có nội dung hay IP. Inspector và proxy được mount thư mục này (ghi), Admin mount
  chỉ đọc (`mode=ro`), giống `traces.db`.
- Down là khi gọi lỗi, quá 3 giây, hoặc `ready: false`. **Không có mẫu** (bên ghi đang tắt, vd. inspector chết thì
  không biết NER) thì hiện màu xám, ghi "không có dữ liệu", không tính là down. Như vậy panel không báo sai.
- Giữ 90 ngày, tự xoá mẫu cũ hơn. Khác bảng `metrics` (không tự xoá) vì đây là dữ liệu vận hành. Câu hỏi 2.

## 3. Giao diện: Monitoring › Service

Thêm mục con **Service** trong Monitoring, mọi tài khoản xem được (chỉ có số liệu).

```
Khoảng: [24 giờ] [7 ngày*] [30 ngày] [Tuỳ chọn: từ … đến …]           [Tải lại]

┌ Proxy ─────────────────────────── ● Đang chạy ┐  ┌ NER ───────────────────────────── ● Đang chạy ┐
│ Uptime 99,82 %   Down 18 phút   3 sự cố        │  │ ...                                           │
│ ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▯▮▮▮▮▮▮▮▮▮▮▮▮▮ (thanh)    │  │                                               │
│ Độ trễ healthz p95 4 ms · Lần đổi trạng thái…  │  │                                               │
│ Sự cố gần nhất: 10/12 14:02 – 14:20 (18 phút)  │  │                                               │
│                                  [↻ Restart]   │  │                                  [↻ Restart]  │
└────────────────────────────────────────────────┘  └───────────────────────────────────────────────┘
┌ OCR (vision) ─ ...  Restart = restart vision ──┐  ┌ VLM (vision) ─ ... / "Đã tắt" ────────────────┐
```

- Mỗi service một panel (Proxy, NER, OCR, VLM; inspector có thể thêm panel thứ năm, xem câu hỏi 4). Panel có trạng
  thái hiện tại, % uptime trong khoảng đang chọn, tổng thời gian down, số sự cố, độ trễ healthz.
- **Thanh uptime**: chia khoảng thời gian thành khoảng 90 ô (7 ngày thì mỗi ô khoảng 2 giờ). Ô màu xanh nếu chỉ có up,
  vàng nếu có down, đỏ nếu down quá nửa ô, xám nếu không có dữ liệu. Rê chuột vào ô thì hiện giờ và số phút down.
  Bên dưới là danh sách sự cố.
- Khoảng mặc định là 7 ngày. Khoảng tuỳ chọn dài tối đa 90 ngày, tức thời hạn giữ mẫu. Màu theo service dùng
  `--s-*` đã có, luôn kèm tên.
- API: `GET /api/health?from=&to=` trả về các ô đã gộp và danh sách sự cố, gộp ở phía server.

## 4. Restart

Admin không gọi được service, và không nên có quyền Docker. Có mấy cách:

| | Cách | Đánh giá |
|---|---|---|
| A | Mount Docker socket vào Admin | Admin có quyền tương đương root trên máy. **Không làm.** |
| B | Service nhỏ `control` mới (đề xuất): giữ Docker socket, chỉ có `POST /restart/{proxy\|inspector\|ner\|vision}`, nằm trên mạng internal `control` dùng chung với Admin, xác thực bằng token trong file secret | Quyền Docker gói trong khoảng 100 dòng code, chỉ restart 4 container có tên cố định. Đây là thành phần mới. |
| C | Mỗi service có endpoint tự thoát, Docker `restart: unless-stopped` khởi động lại | Admin phải vào được mạng `ner` / `vision` / `inspect`, phá cách ly của các service nhận dữ liệu chưa che. **Không làm.** |

Với cách B:

- `POST /api/services/{name}/restart`: chỉ role admin, có hộp xác nhận nêu ảnh hưởng. Restart proxy thì cắt mọi kết
  nối đang mở. Restart inspector thì mọi request bị chặn đến khi lên lại (fail closed). Restart vision thì OCR và
  VLM cùng mất; nạp lại model mất tới 5 phút, trong lúc đó ảnh bị chặn còn chữ vẫn qua. Restart NER thì chữ đi theo
  rule dự phòng.
- Mỗi service tối đa 1 lần / 60 giây. Ghi sự kiện `restart` (ai, service, kết quả) vào log của Admin và đánh dấu trên
  thanh uptime.
- `uv run proxy` (máy dev, không có Docker): nút Restart bị khoá, ghi "chỉ có khi chạy bằng Docker", vì `stack.py`
  dừng cả nhóm khi một process dừng. Câu hỏi 3.

## 5. Thay đổi dự kiến

- `proxy/health.py` (mới): ghi và đọc `health.db`, dùng chung cho bên ghi (inspector, proxy) và bên đọc (Admin).
- `proxy/inspector.py`: thread lấy mẫu. `proxy/interceptor.py`: heartbeat. Lỗi khi ghi không làm hỏng request.
- `network/control/` (mới, uv project và image riêng): service restart. Compose thêm mạng `control` (internal),
  secret `control.token`, `restart: unless-stopped` cho 4 service.
- `admin/health.py`, `admin/server.py`: API đọc và restart. `admin/ui/src/Monitoring.jsx`: thêm mục Service.
- Test: gộp ô / sự cố / "không có dữ liệu", quyền viewer (không có nút restart), giới hạn tần suất, `control` từ chối
  tên lạ và token sai (dùng Docker client giả, không đụng Docker thật). Playwright cho các panel.
- Cập nhật `diagrams/overview.mmd`, README, CLAUDE.md.

## 6. Câu hỏi cần duyệt

1. Restart theo cách **B** (service `control` giữ Docker socket)? Hoặc trước mắt chỉ làm phần uptime, để restart sau.
2. Giữ mẫu health **90 ngày** rồi tự xoá, khoảng tuỳ chọn tối đa 90 ngày?
3. Trên máy dev (`uv run proxy`) khoá nút Restart? Hay sửa `stack.py` để restart được từng process (phải thêm cổng
   điều khiển trên loopback)?
4. Có thêm panel **Inspector** không? Inspector chết thì mọi request bị chặn, nên đây là service quan trọng nhất.

## 7. Quyết định (11/12/2026)

1. Restart theo cách **B**: service `control` giữ Docker socket, chỉ restart 4 service cố định của project compose.
2. Giữ lịch sử health **90 ngày**, tự xoá phần cũ hơn; khoảng tuỳ chọn tối đa 90 ngày, mặc định 7 ngày.
3. Máy dev: **sửa `stack.py`** để restart được từng process qua cổng điều khiển trên loopback (`127.0.0.1:8093`),
   không dừng cả nhóm. Process do launcher mở mà tự dừng (không phải do restart) thì vẫn dừng cả nhóm như cũ.
4. Có **5 panel**: Proxy, Inspector, NER, OCR, VLM.
5. **Bên giám sát lấy mẫu** (thay mục 2): theo đề xuất cũ, proxy hay inspector chết thì không ai ghi lại, panel chỉ
   hiện "không có dữ liệu". Nay bên giám sát là bên duy nhất ghi `health.db`:
   - máy dev: `stack.py` gọi `/healthz` của inspector / NER / vision, kiểm tra process và cổng của proxy;
   - Docker: `control` đọc trạng thái container và kết quả healthcheck của Docker (không gọi vào mạng của NER /
     vision). Healthcheck của vision in thêm `{"ready", "vlm"}` để biết VLM có bị tắt không.
   Inspector và proxy không đổi. Bên giám sát cũng ghi các lần restart (ai yêu cầu, kết quả) vào cùng file.

## 8. Thiết kế khi làm

- `control/health.py`: `logs/health/health.db` (SQLite, WAL). Bảng `spans(service, status, start, end, step,
  samples, latency_sum)`: mẫu liền nhau cùng trạng thái được gộp vào một dòng (chỉ ghi dòng mới khi đổi trạng thái
  hoặc có khoảng trống), nên đọc 90 ngày vẫn nhanh. Một mẫu phủ `step` giây (mặc định 30) kể từ lúc lấy; hai mẫu
  cách nhau quá 2,5 × `step` thì phần giữa là "không có dữ liệu". Bảng `events(at, service, action, result, actor)`
  cho restart. Chỉ có tên service cố định, trạng thái `up` / `down` / `disabled`, số và tên tài khoản admin.
- `control/api.py`: HTTP dùng chung cho `stack.py` và `control/docker.py`. `GET /healthz`; `GET /v1/status` và
  `POST /v1/restart/{proxy|inspector|ner|vision}` cần `Authorization: Bearer <token>`. Token sinh lần đầu ở
  `secrets/control/control.token` (0600); Admin đọc file này (Docker: mount chỉ đọc). Mỗi service tối đa 1 lần
  restart / 60 giây; restart chạy nền, trả 202 ngay.
- `control/docker.py`: container `control` (image `pii-network`), mount `/var/run/docker.sock`, mạng `control`
  (internal) chung với Admin, tìm container theo nhãn `com.docker.compose.project` / `service`.
- Admin: `GET /api/services/health?range=7d|from=&to=` (mọi tài khoản), `POST /api/services/{name}/restart` (chỉ
  admin). Admin đọc `health.db` chỉ đọc, gọi `control` theo `ADMIN_CONTROL_URL` (mặc định `http://127.0.0.1:8093`).
- UI: Monitoring › **Service**, 5 panel, thanh uptime 90 ô, sự cố, nút Restart (OCR / VLM restart vision).

### Thanh theo ngày (người dùng yêu cầu 13/12/2026)

Giống trang status của Claude: thanh uptime có **30 ô, mỗi ô một ngày** (0 giờ đến 0 giờ theo giờ máy), ô cuối là
hôm nay. Mỗi lần xem 30 ngày; nút **30 ngày trước / 30 ngày sau** đi lùi tới hết 90 ngày lưu (3 trang). Bỏ ô chọn
khoảng (24 giờ / 7 / 30 / 90 ngày / Tuỳ chọn) và bỏ dòng "khoảng thời gian · mỗi ô … · Bên giám sát: …"; chỉ còn cảnh
báo khi không kết nối được bên giám sát. Trục dưới thanh: ngày đầu và "Hôm nay" (hoặc ngày cuối ở trang cũ hơn).
Số liệu Uptime / Down / sự cố của panel tính trên 30 ngày đang xem.

- API thêm `GET /api/services/health?from=<0 giờ ngày đầu, ISO có múi giờ>&days=30`: `days` ô, mỗi ô một ngày,
  không cắt ở bây giờ (phần chưa tới là ô "chưa tới"); `days` từ 1 đến 90, khoảng phải chạm 90 ngày lưu, sai thì 400.
  `range` / `from` + `to` cũ vẫn nhận (90 ô).
- Ô coi mỗi ngày dài 24 giờ; nơi có giờ mùa hè thì ngày đổi giờ lệch một giờ (Việt Nam không có).
