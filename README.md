# Network: proxy che dữ liệu

Dự án hiện tập trung vào network: che dữ liệu tiếng Việt / Nhật trước khi gửi API Anthropic và OpenAI. Backend web, frontend, MDM, laptop demo và firewall chặn tên miền đã chuyển sang [legacy/](legacy/README-LEGACY.md).

Proxy là **proxy tầng mạng bằng mitmproxy**: client đặt HTTP(S) proxy là `http://127.0.0.1:8080` và tin CA của proxy. Người dùng giữ tài khoản/subscription của mình (OAuth của Claude Code, cookie của web): proxy không cần API key, credential đi nguyên văn, chỉ body được che. Chỉ host khai báo trong **bảng endpoint** mới bị giải mã HTTPS; host khác đi tunnel, proxy không đọc được. Bảng endpoint (host nào giải mã, endpoint nào che / cho qua / chặn) sửa qua **Admin UI** `http://127.0.0.1:8070`.

Proxy **không xác thực thiết bị hay tài khoản**: mọi request dùng policy `default` của version đang kích hoạt. Chỉ dùng trong mạng tin cậy; cổng trên host mặc định chỉ mở ở `127.0.0.1`. Bản proxy cũ dùng API key tổ chức (đổi base URL, DRY-RUN) ở `legacy/network/api-key-proxy/`.

## Thành phần

| Đường dẫn | Vai trò |
|---|---|
| `network/proxy/interceptor.py` | Addon mitmproxy :8080: chọn host giải mã, gửi mỗi request cho inspector một lần, ghi audit/trace bản đã che; mọi lỗi đều chặn. Không có credential DB, không nạp lõi |
| `network/proxy/inspector.py` | Inspector :8092 (lõi che chạy thành service): policy, bảng endpoint, dictionary/regex, gọi NER/vision, ghi endpoint đã gặp. Nhận dữ liệu chưa che nên không ra internet |
| `network/proxy/pipeline.py` | Lõi quyết định một request theo bảng endpoint (chạy trong inspector): che, cho qua, chặn |
| `network/proxy/inspection.py`, `inspector_client.py` | Kết quả kiểm tra (`Decision`) và JSON trao đổi; client của addon, kiểm tra chặt định dạng trả về |
| `network/proxy/endpoints.py`, `parsers.py` | Bảng endpoint có version và parser theo định dạng body (`anthropic_messages`, `openai_api`) |
| `network/admin/` | Admin UI :8070: đăng nhập `accounts.users`, sửa bảng endpoint, endpoint đã gặp, version policy, Traces và Monitoring (đọc `traces.db` / `health.db` chỉ đọc, restart service qua bên giám sát) |
| `network/control/` | Bên giám sát ([thiết kế](docs/design/2026-12-11-service-health.md)): lịch sử health (`logs/health/health.db`), API restart có token; `stack.py` dùng trên máy dev, `control/docker.py` là container `control` |
| `network/ner/` | Service NER :8090, phát hiện tên người và địa chỉ |
| `network/vision/` | Service :8091, OCR / VLM / resize / che chữ trên ảnh |
| `network/data/` | `catalog.json` và CSV mẫu cho dictionary; chỉnh file được nạp lại khi thay đổi |
| `network/db/setup.py` | Tạo role `dept_proxy` (schema `policy`), role `dept_admin` (bảng `accounts.users`) và credential riêng của từng role |
| `diagrams/` | [Tổng quan](diagrams/overview.mmd) và sơ đồ từng thành phần |

Kho policy dùng Postgres. Dictionary đọc CSV bằng `CsvRecords` có sẵn, không cần schema `company` hay backend. Thiếu CSV/cột mà catalog yêu cầu hoặc lỗi detection/policy thì request bị chặn. Không tự xoá database, schema hoặc volume của bản demo cũ.

## Chạy local

Cần uv, Node.js >= 22.12 và Postgres >= 14. Chạy từ gốc repo:

```sh
npm --prefix network/admin/ui ci
uv run network/db/setup.py
cp network/.env.example network/.env
cd network
uv run admin/users.py add <tên> --role admin   # tài khoản Admin UI, hỏi mật khẩu
uv run proxy                                   # terminal 1: NER, vision, inspector, proxy
uv run admin                                   # terminal 2: Admin UI, tự tải lại khi sửa code
```

`uv run proxy` chạy launcher `proxy/stack.py`: NER và vision theo `network/.env`, inspector (`proxy/inspector.py`, :8092, theo `PROXY_INSPECTOR_URL`), chờ tất cả báo sẵn sàng rồi mới mở mitmproxy (:8080). Lần chạy đầu:

- inspector: kho policy trống thì nạp `proxy/policy.json` + `proxy/rules/` (gồm `rules/endpoints.json`) thành version 1; version đang kích hoạt tạo trước khi có bảng endpoint thì inspector tự tạo version mới = bản đó + `endpoints.json`;
- mitmproxy tạo CA ở `network/secrets/mitmproxy/` (không commit, không đưa vào image).

Ctrl+C dừng proxy rồi tới inspector, vision, NER. Một service tự dừng giữa chừng thì cả nhóm dừng, không chạy proxy thiếu service.

Launcher cũng là bên giám sát: mỗi 30 giây ghi trạng thái proxy, inspector, NER, OCR, VLM vào `logs/health/health.db` (Monitoring › Service), và mở API điều khiển trên `127.0.0.1:8093` (`CONTROL_PORT`, rỗng = tắt) để Admin UI restart **từng** process do launcher mở mà không dừng cả nhóm. Token nằm ở `network/secrets/control/control.token` (tự sinh lần đầu, 0600). Service được dùng lại (đang chạy sẵn) thì không restart được từ UI.

- URL NER / vision trống: service đó tắt, không chạy. Đã chạy sẵn (ví dụ tự mở ở terminal khác): dùng lại, không tắt khi dừng proxy.
- `uv run proxy --no-services`: chỉ proxy (inspector phải đang chạy, nếu không proxy dừng ngay).
- Inspector tắt hay trả sai định dạng khi proxy đang chạy: CONNECT tới mọi host bị từ chối (không biết host nào phải giải mã), request đang giải mã bị chặn 503. Một vòng gọi inspector thêm khoảng 1,2 ms cho request chỉ có chữ (đo trên máy này).
- Admin UI (`admin/server.py`, :8070) là service riêng, không nằm trong nhóm của `uv run proxy`: dừng hay khởi động lại UI không ảnh hưởng proxy. Cần `network/secrets/admin-database.url`. `uv run admin` (`admin/dev.py`) theo dõi `admin/`, `proxy/` và `.env`: UI React + MUI nằm ở `admin/ui/src/`; launcher build bằng Vite rồi theo dõi source để build lại. Sửa file `.py` thì server Admin UI tự khởi động lại; trang đang mở tự tải lại (sửa `.css` thì chỉ thay CSS). Bảng endpoint có thay đổi chưa lưu thì trang không tự tải lại mà chỉ báo. `uv run admin --no-reload` chạy như production (container `admin` chạy thẳng `admin/server.py`, không có tự tải lại). Khi chạy thẳng `uv run admin/server.py`, build trước bằng `npm --prefix network/admin/ui run build` từ gốc repo. `admin/static/` là kết quả build, không sửa trực tiếp; Docker tự build UI trong stage Node rồi chỉ dùng file tĩnh khi chạy.
- Lần đầu service model phải tải trọng số: launcher chờ tối đa `PROXY_SERVICE_TIMEOUT` giây (mặc định 900). `VISION_VLM_MODEL=` tắt VLM và chỉ dùng OCR.

### Cho client đi qua proxy (chỉ trên máy này)

Tin CA của proxy (tự chạy, cần quyền admin máy; gỡ bằng Keychain Access khi thôi dùng):

```sh
sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain \
  network/secrets/mitmproxy/mitmproxy-ca-cert.pem
```

| Client | Cách đi qua proxy |
|---|---|
| Claude Code | `HTTPS_PROXY=http://127.0.0.1:8080 NODE_EXTRA_CA_CERTS=$PWD/network/secrets/mitmproxy/mitmproxy-ca-cert.pem claude` (Node không đọc Keychain) |
| Codex CLI | `HTTPS_PROXY=http://127.0.0.1:8080 codex` sau khi tin CA trong Keychain (chưa kiểm chứng; path `/backend-api/codex/responses` trong bảng là giả định) |
| claude.ai, ChatGPT (trình duyệt, app desktop) | System Settings > Network > Proxies: Web proxy + Secure web proxy `127.0.0.1:8080` |

Bảng endpoint mặc định mới có parser cho API Anthropic / OpenAI (Claude Code, SDK, Codex). Với `claude.ai` và `chatgpt.com`, request có body chưa khớp endpoint nào **bị chặn** (gửi tin nhắn trên web sẽ lỗi) cho tới khi admin cấu hình: mở Admin UI > **API History** để xem endpoint proxy đã gặp, bấm **Cấu hình** để thêm dòng, chọn Che (cần parser) / Cho qua / Chặn rồi lưu và kích hoạt. Proxy nhận version mới trong vài giây, không cần khởi động lại.

Thử không gọi provider (endpoint không có trong bảng nên bị proxy chặn, trả 403):

```sh
curl -x http://127.0.0.1:8080 --cacert network/secrets/mitmproxy/mitmproxy-ca-cert.pem \
  https://api.anthropic.com/v1/khong-co -H 'content-type: application/json' -d '{"x":1}'
```

Chạy riêng từng service model (tuỳ chọn):

```sh
cd network/ner && uv run server.py
cd network/vision && uv run server.py
```


### Cho VM (UTM, Shared Network) đi qua proxy

Thêm IP của Mac trên mạng VM vào `network/.env`: `PROXY_HOST=127.0.0.1,192.168.64.1` (xem IP bằng `ifconfig bridge100` khi VM đang chạy). Proxy vẫn nghe `127.0.0.1` cho Mac; `192.168.64.1` chỉ có khi VM bật, nên proxy tự nghe khi địa chỉ xuất hiện và tự thôi khi VM tắt, không cần chạy lại. Không đặt `0.0.0.0` hay IP LAN: proxy không có đăng nhập, máy khác trong mạng sẽ dùng được.

Trong VM: chép `network/secrets/mitmproxy/mitmproxy-ca-cert.pem` (chỉ file `-cert.pem`, không chép `mitmproxy-ca.pem` có khoá) vào rồi tin CA đó, ví dụ Ubuntu:

```sh
sudo cp mitmproxy-ca-cert.pem /usr/local/share/ca-certificates/dept-proxy.crt && sudo update-ca-certificates
export HTTPS_PROXY=http://192.168.64.1:8080 HTTP_PROXY=http://192.168.64.1:8080
export NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/dept-proxy.crt   # Claude Code
curl -x http://192.168.64.1:8080 https://api.anthropic.com/v1/xyz -d '{}' -H 'content-type: application/json'   # 403: proxy đã giải mã và chặn
```

Windows: `certutil -addstore -f Root mitmproxy-ca-cert.pem` (PowerShell quyền admin) rồi đặt proxy hệ thống. VM chế độ "Emulated VLAN" thì không cần đổi `PROXY_HOST`: VM gọi `http://10.0.2.2:8080`.

## Docker Compose

```sh
docker compose run --rm init
docker compose up -d
docker compose logs -f proxy
```

Compose có `db-secrets`, `postgres`, `init`, `proxy`, `inspector`, `admin`, `ner`, `vision`, `control`; `docker compose up -d proxy` tự bật Postgres, NER, vision rồi inspector trước (`depends_on` chờ healthcheck), container proxy chạy thẳng `interceptor.py`, không dùng launcher. CA của mitmproxy mount từ `network/secrets/mitmproxy/`. Tạo tài khoản admin: `docker compose run --rm admin python admin/users.py add <tên> --role admin`. Project tên `pii-network`, dùng volume Postgres riêng với demo cũ. Không có bước seed tài khoản hay enroll thiết bị. Lần build model đầu có thể tải nhiều GB.

Container `control` (`control/docker.py`) là bên giám sát: đọc trạng thái container và kết quả healthcheck của Docker để ghi `logs/health/health.db`, và restart `proxy` / `inspector` / `ner` / `vision` khi Admin UI yêu cầu (mạng internal `control`, token ở `network/secrets/control/`). Nó giữ `/var/run/docker.sock` (quyền tương đương root trên máy) nhưng chỉ gọi 3 đường cố định của Docker API và chỉ cho 4 service của project `pii-network`.

Proxy :8080 và Admin UI :8070 chỉ publish trên loopback. Inspector, NER, vision và Postgres không publish cổng, nằm trong mạng internal. Chỉ proxy có đường ra internet, và proxy chỉ thấy inspector (mạng `inspect`): không tới được Postgres, NER, vision, không giữ credential DB hay CSV. Không có laptop demo được tạo sẵn.

Hiện chỉ client được đặt proxy mới đi qua: proxy **không ngăn client không cấu hình proxy gọi thẳng provider** (chưa có firewall, chưa ép cả mạng, xem [lộ trình](docs/design/README.md)). Bản firewall chặn tên miền cũ được lưu ở `legacy/network/firewall/`.

## Policy, bảng endpoint và dữ liệu

Một version policy gồm `policy.json`, `regex.json`, `names.json`, `dictionary.json` và `endpoints.json`; mọi lớp che của một request dùng cùng một version. Bảng endpoint (`hosts` + `endpoints`, xét từ trên xuống, dòng đầu khớp thắng):

- **Che** (`mask` + parser): body JSON qua parser, các trường chữ được che rồi mới gửi; body không đọc được thì chặn.
- **Cho qua** (`pass`): gửi nguyên văn, không quét, không lưu body vào trace.
- **Chặn** (`block`): trả lỗi, không gửi gì.
- Request có body không khớp dòng nào: theo cột "Chưa cấu hình" của host (mặc định chặn). Request không có body (GET...) đi qua. WebSocket chỉ qua khi có dòng `pass`.

Admin UI ghi mỗi lần lưu thành version mới (tác giả là tài khoản đăng nhập), có thể kích hoạt lại version cũ. Role `viewer` chỉ xem. Tab **API History** chỉ lưu host, method, path đã chuẩn hoá (id thay bằng `{id}`) và tên khoá của body, không có nội dung.

Tab **Rule Configuration** (chỉ admin) cho thêm/sửa/xoá, bật/tắt keyword, regex (không sắp lại thứ tự); sửa danh sách từ cho rule tên người và ngưỡng NER/OCR. Mỗi keyword/regex chọn **Dùng chung NER, OCR, VLM** hoặc chọn riêng một hay nhiều lớp. Nhóm rule tên người cũng chọn được phạm vi. Lưu thành một version rồi kích hoạt; regex sai, ngưỡng sai hoặc version đang sửa đã cũ thì từ chối lưu và giữ bản nháp. Rule cũ mặc định dùng chung. Dữ liệu CSV theo catalog vẫn dùng chung cho mọi lớp.

Trong JSON, trường tuỳ chọn `applies_to` của mỗi mục `dictionary.terms`, `regex.patterns` và của `names` nhận danh sách không rỗng gồm `ner`, `ocr`, `vlm`; ví dụ `"applies_to": ["ocr", "vlm"]`. `ner` là đường quét chữ (keyword/regex chạy trước model NER); ảnh không gọi NER. VLM chỉ chạy khi OCR cần kiểm tra thêm, nên rule chỉ dành cho VLM không chạy trên ảnh được OCR kết luận ngay. Khi đọc lại ảnh đã che theo từ, OCR kiểm tra cả rule OCR và VLM để phát hiện dữ liệu còn sót.

Admin UI dùng bố cục dashboard Material: sidebar trên desktop, Drawer điều hướng trên mobile; theme màu/typography tập trung tại `network/admin/ui/src/main.jsx`. Các control dùng MUI Select, TextField, Checkbox và Button; nút có kích thước cố định. Font Roboto được build và phục vụ cùng ứng dụng, không tải font từ bên ngoài lúc mở trang.

Tab **Traces** ([thiết kế](docs/design/2026-12-10-admin-traces.md), [tách Monitoring](docs/design/2026-12-11-admin-monitoring.md)) đọc `traces.db` ở chế độ chỉ đọc (`PROXY_TRACE_DB`), tự tải lại mỗi 5 giây. Mỗi request có người gửi (ứng dụng theo User-Agent, IP máy), kết quả (qua / đã lọc = che rồi gửi / bị chặn / lỗi), bước đã chặn ("Chặn bởi"), version policy và service đã tìm thấy dữ liệu. Màu cố định theo service: Từ điển, Regex, Rule tên, NER, OCR, VLM (luôn kèm tên).

- Bộ lọc chính: tìm kiếm, khoảng thời gian (có tự chọn từ–đến), kết quả. Điều kiện khi bấm số liệu Monitoring (service, version, nhãn...) hiện thành nhãn có thể bỏ; tải thêm và xuất JSONL theo đúng bộ lọc (admin, tối đa 200 trace).
- Bấm một request (admin) mở khung chi tiết: tóm tắt, **đồ thị luồng** (các bước request đã đi qua, thời gian, số giá trị tìm thấy, bước chặn viền đỏ), các bước xử lý (waterfall), body request tô placeholder theo service, phản hồi (ghép luồng SSE thành câu trả lời), phát hiện, tool, hội thoại, header; sao chép curl / body, tải trace JSON; ← / → sang request trước / sau, Esc để đóng.

Trace có phản hồi của provider và giá trị policy cho gửi nguyên văn, nên `viewer` chỉ xem danh sách (không IP, không câu hỏi xem trước, không tìm trong nội dung, không mở chi tiết, không xuất).

Tab **Monitoring** đọc bảng `metrics` (số liệu theo giờ, không có nội dung hay IP), mọi tài khoản xem được. Mỗi version policy là một "run" như MLflow:

- **Tổng quan**: request / đã lọc / bị chặn / lỗi, request theo thời gian có vạch kích hoạt version, bị chặn bởi, service phát hiện, ứng dụng, độ trễ p95. Bấm số để mở Traces đã lọc sẵn.
- **Version**: bảng các version (số request, tỉ lệ lọc / chặn, độ trễ); chọn 2–4 version để so sánh số liệu, đường theo thời gian, params (ngưỡng, nhãn cấm, số rule...) và mọi khoá khác nhau.
- **Hiệu năng**: p50 / p95 / p99 từng bước, lần gọi NER / vision, cache, model đã dùng.
- **Luồng**: đồ thị luồng tổng hợp (số request qua / bị chặn tại từng bước) và sơ đồ ứng dụng → quy tắc endpoint → kết quả.
- **Phát hiện**: theo service, nhãn, rule.
- **Service** ([thiết kế](docs/design/2026-12-11-service-health.md)): mỗi service một panel (Proxy, Inspector, NER, OCR, VLM) với trạng thái hiện tại, % uptime, thời gian down, số sự cố, thời gian không có dữ liệu, độ trễ healthz và thanh uptime 90 ô. Khoảng mặc định 7 ngày; chọn 24 giờ / 30 / 90 ngày hoặc tuỳ chọn từ–đến (tối đa 90 ngày, dữ liệu cũ hơn tự xoá). Không có dữ liệu (bên giám sát tắt) hiện màu xám, không tính là down. Nút **Restart** chỉ admin thấy, có hộp xác nhận nêu ảnh hưởng, tối đa 1 lần / phút mỗi service; OCR và VLM chạy chung process vision nên restart cả hai. Mỗi lần restart ghi lại người yêu cầu và kết quả.

Tất cả request dùng phần `default` trong policy đang kích hoạt. Các mục `departments` cũ vẫn được giữ để đọc/import kho policy hiện có, chưa được dùng để chọn policy cho request network. Policy mặc định che mọi nhãn phát hiện được và chặn ảnh/tệp chưa quét được; PDF, ảnh URL và file id chưa được quét nội dung.

Từ `network/`:

```sh
uv run proxy/policy_store.py list
uv run proxy/policy_store.py import --author local --activate
uv run proxy/policy_store.py activate 1 --author local
uv run proxy/detector.py "Khách Nguyễn Văn An, SĐT 0912345678"
```

Sửa `proxy/policy.json` hoặc `proxy/rules/*.json` rồi import/activate để có hiệu lực (import thay cả bảng endpoint bằng `rules/endpoints.json`; bảng đã sửa trên Admin UI thì `export` ra trước). Không sửa trực tiếp version đã lưu. Thêm dữ liệu dictionary vào `data/*.csv` và khai báo nhãn/cột trong `data/catalog.json`. Có thể đổi nguồn bằng `PROXY_DATA_DIR`.

## Database

Database `dept` chỉ còn hai schema đang dùng:

- `policy` (role `dept_proxy`): kho policy có version (`policy_versions`, `policy_state`, `policy_events`) và `endpoint_seen` (endpoint proxy đã gặp). Inspector và Admin UI đọc/ghi schema này bằng credential `dept_proxy`; process mitmproxy không dùng.
- `accounts.users` (role `dept_admin`): tài khoản đăng nhập Admin UI, quản lý bằng `uv run admin/users.py` (`list`, `add`, `passwd`, `role`, `disable`, `enable`). Cột `username`, `password_hash` (chỉ dạng `pbkdf2_sha256$...`), `role` (`admin` / `viewer`), `disabled`, `created_at`, `last_login_at`. Proxy không đọc được bảng này. `setup.py` không tạo tài khoản. Đổi mật khẩu hay khoá tài khoản thì phiên đăng nhập cũ hết hiệu lực ngay.

Credential nằm ở `network/secrets/database.url` (inspector) và `network/secrets/admin-database.url` (admin), quyền 600. Dữ liệu demo cũ đã chuyển sang schema `legacy_accounts`, `legacy_chat`, `legacy_company`, `legacy_policy` (chủ sở hữu là superuser, các role service không đọc được), xem [legacy/README-LEGACY.md](legacy/README-LEGACY.md). Không xoá các schema này.

Audit ở `network/logs/audit.jsonl`; trace ở `network/logs/traces.db`, giữ 2000 request gần nhất (`PROXY_TRACE_KEEP=0` tắt trace và metrics). Bảng `metrics` trong cùng file không bị giới hạn này cắt và không tự xoá; xoá bằng tay khi cần (`DELETE FROM metrics WHERE hour < '2026-01-01'`, chạy khi proxy dừng). Chỉ request có body hoặc bị chặn mới có audit/trace. Header token/cookie bị thay bằng `***`; body chỉ lưu bản đã che; endpoint `pass` không lưu body; phản hồi chỉ lưu cho endpoint `mask` (có thể chứa giá trị policy cho phép và câu trả lời của provider). Xem trên Admin UI > **Traces**, hoặc đọc cục bộ bằng SQLite / `proxy/traces.py`.

Log của từng service ([thiết kế](docs/design/2026-12-11-service-logs.md)): mỗi service tự ghi file JSONL của mình, chỉ có số liệu (không chữ, ảnh hay body), kèm `request_id` mà inspector gửi qua header `X-Request-Id`: `network/logs/inspector/inspector.jsonl`, `network/logs/ner/ner.jsonl`, `network/logs/vision/{ocr,vlm,vision}.jsonl`. Mọi file log, kể cả `audit.jsonl`, xoay vòng ở 10 MB và giữ 5 bản (`*_LOG_DIR` để rỗng thì chỉ in stdout; `*_LOG_MAX_BYTES`, `*_LOG_KEEP`; audit dùng `PROXY_AUDIT_MAX_BYTES`, `PROXY_AUDIT_KEEP`). Admin UI > **Logs** đọc gộp các file này theo thời gian và lọc được theo service, mức, request; viewer không thấy câu hỏi đã che / IP trong log của proxy.

## Kiểm thử

Từ `network/`, cần Postgres local có quyền tạo database/role (đổi bằng `DEPT_TEST_ADMIN_URL`):

```sh
uv run python -m unittest discover -s proxy -p 'test_*.py'
uv run python -m unittest discover -s control -p 'test_*.py'
uv run python -m unittest admin.test_admin admin.test_logs admin.test_dev db.test_setup
```

Test tạo database tạm, chạy mitmproxy thật → inspector thật (HTTP) → upstream HTTPS giả trên `localhost`, không gọi provider thật; có test kiểm tra process mitmproxy không nạp lõi / Postgres. Test phần xử lý ảnh và log của vision không cần model chạy từ `network/vision/`: `uv run python -m unittest test_server`; log của NER (model giả) chạy từ `network/ner/` bằng cùng lệnh.

Kiểm thử UI React (từ gốc repo):

```sh
npm --prefix network/admin/ui run build
npm --prefix network/admin/ui test
cd network/admin/ui
npx playwright install chromium   # một lần nếu máy chưa có browser tương ứng
npm run test:e2e
```

E2E dùng server HTTP thật trên `127.0.0.1:8079`, tài khoản/policy trong bộ nhớ và trace tạm; không đọc database hoặc log thật. Kiểm tra đăng nhập, lưu endpoint, CSP, Traces/Monitoring, quyền viewer, kích thước nút khi text đổi, Drawer, mobile và giảm chuyển động. Có thể đặt `PLAYWRIGHT_CHROMIUM_EXECUTABLE` tới Chromium có sẵn.

Chưa có parser cho claude.ai / ChatGPT web, chưa ép cả mạng đi qua proxy. Giới hạn NER/OCR/VLM được ghi trong [REPORT-NER-VLM.md](REPORT-NER-VLM.md).
