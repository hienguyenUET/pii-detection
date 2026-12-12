# Network: proxy che dữ liệu

Dự án hiện tập trung vào network: che dữ liệu tiếng Việt / Nhật trước khi gửi API Anthropic và OpenAI. Backend web, frontend, MDM, laptop demo và firewall chặn tên miền đã chuyển sang [legacy/](legacy/README-LEGACY.md).

Proxy là **proxy tầng mạng bằng mitmproxy**: client đặt HTTP(S) proxy là `http://127.0.0.1:8080` và tin CA của proxy. Người dùng giữ tài khoản/subscription của mình (OAuth của Claude Code, cookie của web): proxy không cần API key, credential đi nguyên văn, chỉ body được che. Chỉ host khai báo trong **bảng endpoint** mới bị giải mã HTTPS; host khác đi tunnel, proxy không đọc được nội dung (chỉ ghi host, cổng, máy vào Endpoint › Đã gặp). Bảng endpoint (host nào giải mã, host / sub-endpoint nào cho qua, chặn hay che PII) sửa qua **Admin UI** `http://127.0.0.1:8070`.

Proxy **không xác thực thiết bị hay tài khoản**: mọi request dùng policy `default` của version đang kích hoạt. Chỉ dùng trong mạng tin cậy; cổng trên host mặc định chỉ mở ở `127.0.0.1`. Bản proxy cũ dùng API key tổ chức (đổi base URL, DRY-RUN) ở `legacy/network/api-key-proxy/`.

## Thành phần

| Đường dẫn | Vai trò |
|---|---|
| `network/proxy/interceptor.py` | Addon mitmproxy :8080: chọn host giải mã, gửi mỗi request cho inspector một lần, ghi audit/trace bản đã che; mọi lỗi đều chặn. Không có credential DB, không nạp lõi |
| `network/proxy/inspector.py` | Inspector :8092 (lõi che chạy thành service): policy, bảng endpoint, dictionary/regex, gọi NER/vision, ghi endpoint đã gặp. Nhận dữ liệu chưa che nên không ra internet |
| `network/proxy/pipeline.py` | Lõi quyết định một request theo bảng endpoint (chạy trong inspector): che, cho qua, chặn |
| `network/proxy/inspection.py`, `inspector_client.py` | Kết quả kiểm tra (`Decision`) và JSON trao đổi; client của addon, kiểm tra chặt định dạng trả về |
| `network/proxy/restore.py`, `restore_store.py` | Trả lại giá trị gốc trong phản hồi ([thiết kế](docs/design/2026-12-13-restore-placeholders.md)): đổi placeholder trong JSON / SSE (proxy, không nạp lõi); kho tạm Redis cho bảng placeholder → chữ gốc |
| `network/proxy/endpoints.py`, `parsers.py` | Bảng endpoint có version; `parsers.py` chọn trường cần quét (mọi khoá trừ cấu hình request), kiểu lỗi trả client và parser prompt (selector admin khai báo trong bảng endpoint) chọn phần người dùng gõ cho NER / OCR |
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

- inspector: kho policy trống thì nạp `proxy/policy.json` + `proxy/rules/` thành bản sửa rule r1 (kèm version v1) và `rules/endpoints.json` thành bảng endpoint; kho cũ chưa có bảng endpoint riêng thì lấy bảng endpoint của bản đang kích hoạt (hoặc `endpoints.json`), mỗi version cũ thành một tag cùng số;
- mitmproxy tạo CA ở `network/secrets/mitmproxy/` (không commit, không đưa vào image).

Ctrl+C dừng proxy rồi tới inspector, vision, NER. Một service tự dừng giữa chừng thì cả nhóm dừng, không chạy proxy thiếu service.

Launcher cũng là bên giám sát: mỗi 30 giây ghi trạng thái proxy, inspector, NER, OCR, VLM vào `logs/health/health.db` (Monitoring › Dịch vụ), và mở API điều khiển trên `127.0.0.1:8093` (`CONTROL_PORT`, rỗng = tắt) để Admin UI restart **từng** process do launcher mở mà không dừng cả nhóm. Token nằm ở `network/secrets/control/control.token` (tự sinh lần đầu, 0600). Service được dùng lại (đang chạy sẵn) thì không restart được từ UI.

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

**Không cần CA: base URL (reverse proxy, như claude-tap).** Proxy mở thêm một cổng cho mỗi upstream trong
`PROXY_REVERSE` (mặc định `api.anthropic.com:8081,api.openai.com:8082`, rỗng = tắt), chỉ nghe `127.0.0.1`. Client gọi
HTTP thường tới cổng đó, proxy gửi HTTPS tới upstream; request vẫn qua inspector như trên và trace ghi Cách bắt = Base
URL. Upstream phải có trong bảng endpoint, nếu không mọi request trên cổng đó bị chặn (403).

| Client | Base URL |
|---|---|
| Claude Code | `ANTHROPIC_BASE_URL=http://127.0.0.1:8081 claude` |
| SDK / CLI OpenAI | `OPENAI_BASE_URL=http://127.0.0.1:8082/v1` |

Cách này chỉ bắt được ứng dụng có biến base URL; trình duyệt và app desktop vẫn cần HTTP(S) proxy + CA.

Bảng endpoint mặc định che PII cho API Anthropic / OpenAI (Claude Code, SDK, Codex). Endpoint (host) mặc định **cho qua nguyên văn, không che**: `claude.ai` và `chatgpt.com` chưa có sub-endpoint Che PII nên tin nhắn web hiện đi ra không che. Muốn chặn hay che, đặt hành động của endpoint là Chặn, hoặc mở Admin UI > **Endpoint › Đã gặp** để xem API proxy đã gặp và bấm **Thêm vào bảng Endpoint** (sub-endpoint nháp là Chặn, đổi sang Cho qua / Che PII nếu cần), rồi bấm **Áp dụng** (ghi ngay; bảng endpoint không thuộc version). Proxy nhận thay đổi trong vài giây, không cần khởi động lại.

Thử không gọi provider (body không phải JSON tới endpoint Che PII nên bị proxy chặn, trả 400). Đừng thử bằng path lạ: endpoint mặc định cho qua, request sẽ tới provider thật:

```sh
curl -x http://127.0.0.1:8080 --cacert network/secrets/mitmproxy/mitmproxy-ca-cert.pem \
  https://api.anthropic.com/v1/messages -H 'content-type: application/json' -d 'khong-phai-json'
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

Compose có `db-secrets`, `postgres`, `init`, `proxy`, `inspector`, `admin`, `ner`, `vision`, `control`, `restore-secrets`, `restore-redis`; `docker compose up -d proxy` tự bật Postgres, NER, vision rồi inspector trước (`depends_on` chờ healthcheck), container proxy chạy thẳng `interceptor.py`, không dùng launcher. CA của mitmproxy mount từ `network/secrets/mitmproxy/`. Tạo tài khoản admin: `docker compose run --rm admin python admin/users.py add <tên> --role admin`. Project tên `pii-network`, dùng volume Postgres riêng với demo cũ. Không có bước seed tài khoản hay enroll thiết bị. Lần build model đầu có thể tải nhiều GB.

Container `control` (`control/docker.py`) là bên giám sát: đọc trạng thái container và kết quả healthcheck của Docker để ghi `logs/health/health.db`, và restart `proxy` / `inspector` / `ner` / `vision` khi Admin UI yêu cầu (mạng internal `control`, token ở `network/secrets/control/`). Nó giữ `/var/run/docker.sock` (quyền tương đương root trên máy) nhưng chỉ gọi 3 đường cố định của Docker API và chỉ cho 4 service của project `pii-network`.

`restore-redis` (Redis 7) giữ tạm bảng placeholder → giá trị gốc cho tính năng trả lại giá trị gốc: chỉ chạy trong RAM (không RDB / AOF), không publish cổng, mạng internal `restore` chỉ inspector và proxy vào được. `restore-secrets` sinh lần đầu `network/secrets/restore/users.acl` cùng URL riêng cho inspector (chỉ `SET` / `DEL`) và proxy (chỉ `GETDEL` / `DEL`); user `default` tắt, không ai liệt kê được khoá.

Proxy :8080 và Admin UI :8070 chỉ publish trên loopback. Inspector, NER, vision và Postgres không publish cổng, nằm trong mạng internal. Chỉ proxy có đường ra internet, và proxy chỉ thấy inspector (mạng `inspect`): không tới được Postgres, NER, vision, không giữ credential DB hay CSV. Không có laptop demo được tạo sẵn.

Hiện chỉ client được đặt proxy mới đi qua: proxy **không ngăn client không cấu hình proxy gọi thẳng provider** (chưa có firewall, chưa ép cả mạng, xem [lộ trình](docs/design/README.md)). Bản firewall chặn tên miền cũ được lưu ở `legacy/network/firewall/`.

## Policy, bảng endpoint và dữ liệu

Một version policy gồm `policy.json`, `regex.json`, `names.json`, `dictionary.json`, `keys.json` (rule theo khoá JSON; version cũ không có thì coi như chưa có rule) và `endpoints.json`; mọi lớp che của một request dùng cùng một version. Bảng endpoint là một bảng trên Admin UI ([thiết kế](docs/design/2026-12-11-endpoint-exceptions-traces-traffic.md)): mỗi **endpoint** là một host được giải mã (`hosts`), mỗi endpoint có nhiều **sub-endpoint** (method + path regex, `endpoints`). Sub-endpoint được ưu tiên: endpoint Chặn nhưng sub-endpoint Cho qua thì request khớp sub-endpoint vẫn đi qua. Giữa các sub-endpoint, dòng trên thắng. Không khớp sub-endpoint nào thì theo hành động của endpoint (mặc định Cho qua). Hành động:

- **Cho qua** (`pass`, mặc định của endpoint): gửi nguyên văn, không quét, không lưu body vào trace.
- **Chặn** (`block`): trả lỗi, không gửi gì (endpoint Chặn thì chặn cả request không có body).
- **Che PII** (`mask`): quét mọi chuỗi trong body JSON rồi mới gửi, trừ cấu hình request (`model`, `tools`, `metadata`...), khoá kỹ thuật (`id`, `*_id`, `signature`, dữ liệu base64...) và block thinking có chữ ký; không cần parser ([thiết kế](docs/design/2026-12-11-generic-text-masking.md)). Body không phải JSON object thì chặn. Khoá `parser` ở version cũ chỉ còn dùng để chọn kiểu lỗi. Dòng Che PII gán được nhiều **parser** (card Parser trong trang Endpoint): NER và OCR / VLM chỉ chạy trên phần người dùng gõ, gộp từ mọi parser dùng được; dictionary / regex / rule tên vẫn quét mọi chuỗi, tên / địa chỉ NER tìm thấy trong prompt được che lại ở chỗ khác với cùng placeholder, ảnh ngoài prompt tính là tệp chưa quét ([thiết kế](docs/design/2026-12-11-user-prompt-parser.md)). Parser là selector admin điền, ví dụ `messages[role=user].content[type=text|image]` (`[]` mọi phần tử, `[k=a|b]` lọc, `[k=x|null]` kể cả khi thiếu khoá, `*` mọi khoá), kèm khoá bắt buộc và chuỗi bỏ qua (ngữ cảnh ứng dụng tự chèn như `<system-reminder>`, `<environment_context>`). Có sẵn `openai_chat`, `openai_responses` (Codex, SDK) và `anthropic_messages` (Claude Code: bỏ `system`, `tool_result`), sửa / xoá được; parser đang được dùng thì không xoá được. Không parser nào dùng được (thiếu khoá, lệch cấu trúc, không tìm được phần prompt) thì NER / OCR trên mọi phần; trace ghi các parser đã dùng ([thiết kế](docs/design/2026-12-11-configurable-parsers.md)).
- **Rule theo khoá JSON** (tab **PII › Khoá JSON**, `keys.json`, [thiết kế](docs/design/2026-12-11-json-key-rules.md)): khoá trong body JSON khớp rule thì che **nguyên giá trị** thành `[NHÃN_n]`, kể cả khi sai định dạng (ví dụ `{"cmnd": "123456789"}` mà regex cần nhãn đứng trước giá trị không bắt được). Admin chỉ gõ tên khoá: không phân biệt hoa thường, dấu tiếng Việt, `_` `-` và khoảng trắng (`so dien thoai` khớp `soDienThoai`); một tên khoá khớp ở mọi độ sâu, chuỗi khoá `customer.name` khớp theo hậu tố đường dẫn. Khoá kỹ thuật / cấu trúc message (`name`, `id`, `content`, `input`...) không dùng một mình được. Action `mask` hoặc `block` (khoá có giá trị là chặn cả request, `blocked_by` `key`); không có `pass`. Giá trị gốc vẫn được xét keyword block và `block_labels`; nhãn trong `allow_labels` thì gửi nguyên văn như regex cùng nhãn. Có rule mẫu cho CCCD / SĐT / email / STK / MST / địa chỉ / họ tên (rule chặn mật khẩu tắt sẵn). Chưa đi vào JSON nằm trong chuỗi (kết quả tool của Claude Code / Codex): làm ở thiết kế sau.
- Ô **Thử với JSON mẫu** (tab Khoá JSON, card Parser và popup sửa của cả hai): dán body mẫu để xem giá trị nào bị thay / phần nào là prompt, kể cả rule / parser đang sửa chưa Áp dụng. Chạy trong trình duyệt bằng bản JS (`admin/ui/src/selector.js`, cùng ca kiểm thử với Python ở `proxy/testdata/selector_cases.json`): JSON mẫu không gửi lên server, không lưu. Chỉ chạy rule theo khoá / parser, không chạy dictionary / regex / NER.
- **Trả lại gốc** (cột trên trang Endpoint, chỉ dòng Che PII, mặc định tắt; [thiết kế](docs/design/2026-12-13-restore-placeholders.md)): placeholder trong câu trả lời của provider được đổi lại thành chữ gốc trước khi tới người dùng, cả phản hồi JSON lẫn stream (SSE) của Anthropic Messages, OpenAI Chat Completions và Responses, kể cả tham số tool. Dòng bật thì mỗi cách viết có placeholder riêng ("Yamada Taro" và "山田太郎" là hai placeholder) để trả lại đúng chữ đã gõ, và số mới bỏ qua placeholder đã có sẵn trong request. Trace vẫn lưu phản hồi đã che, kèm span `restore` (số lần đổi theo nhãn). Cần Redis: máy dev chạy `redis-server --save "" --appendonly no --bind 127.0.0.1` và đặt `INSPECTOR_RESTORE_REDIS_URL` / `PROXY_RESTORE_REDIS_URL` (xem `.env.example`); không có Redis thì vẫn che như cũ, chỉ không trả lại. Chưa trả lại: request dùng hội thoại lưu phía provider (`previous_response_id`, `conversation`, Assistants), placeholder model viết khác dạng `[NHÃN_n]`, phản hồi nén ([backlog](docs/BACKLOG.md)).
- WebSocket gặp Chặn / Che PII thì bị chặn (không quét được WebSocket). Khoá `unknown` của host ở version cũ không còn tác dụng.

Mỗi lần bấm Áp dụng trong popup, Bật/Tắt hay Xoá là ghi luôn, không có nút **Huỷ** / **Lưu**; riêng ngưỡng NER / OCR có nút **Lưu** / **Huỷ** cho từng panel, bấm Lưu (hoặc Enter) mới ghi. Đã ghi thì proxy dùng trong vài giây ([thiết kế](docs/design/2026-12-11-live-rules-endpoint-config.md)). Bảng **Endpoint** không thuộc version (`policy.endpoint_config`, lịch sử ở `policy.endpoint_revisions`). Rule PII mỗi lần sửa thành một bản sửa (r1, r2, …). Version (tag v1, v2, …) đã tạm bỏ ([thiết kế](docs/design/2026-12-12-remove-policy-tags.md)): muốn quay rule về một bản sửa cũ thì chạy `uv run proxy/policy_store.py activate BẢN_SỬA --author TÊN` từ `network/`, bảng endpoint giữ nguyên. Tác giả là tài khoản đăng nhập. Role `viewer` chỉ xem. Tab **Endpoint › Đã gặp** (trước là Traces › Traffic, tab API History cũ; [thiết kế](docs/design/2026-12-11-api-history-all-traffic.md), [thiết kế lại](docs/design/2026-12-12-traces-monitoring-redesign.md)) có hai bảng:

- **Endpoint** của host được giải mã: host, method, path đã chuẩn hoá (id thay bằng `{id}`) và tên khoá của body, không có nội dung (Postgres, `policy.endpoint_seen`). Dòng tô vàng là request có body được cho qua mà không quét; admin bấm **Thêm vào bảng Endpoint** để mở popup sub-endpoint điền sẵn (Chặn), bấm Áp dụng mới ghi.
- **Đã gặp** (Endpoint › Đã gặp, thay cho tab Traffic cũ): gồm endpoint đã gặp và **traffic không giải mã**, tức mọi kết nối khác đi qua proxy. HTTPS đi tunnel nên proxy chỉ biết host và cổng; HTTP thường có thêm method và path đã chuẩn hoá (bỏ query). Kèm IP máy (chỉ admin thấy; viewer thấy bản gộp) và ứng dụng theo User-Agent. Proxy ghi vào `traces.db` (bảng `hosts_seen`, giữ `PROXY_HOSTS_SEEN_KEEP` = 5000 dòng mới nhất). Mặc định HTTP thường được gộp theo đích ("HTTP · N request"); đặt `PROXY_HOSTS_SEEN_DETAIL=1` để mỗi request là một dòng riêng ở Traces (bảng `http_seen`, cùng giới hạn, vẫn không có query / header / body). Tunnel luôn ghi theo kết nối vì proxy không thấy request bên trong. Muốn xem đầy đủ từng request của một host thì thêm host đó vào bảng endpoint. Nút **Thêm vào bảng Endpoint** tạo endpoint nháp (Cho qua) để admin cho proxy giải mã host đó. **Xoá danh sách** (admin) xoá `endpoint_seen`, `hosts_seen` và `http_seen`. Thiết kế: [thiết kế lại](docs/design/2026-12-12-traces-monitoring-redesign.md).

Sidebar có hai mục cấu hình: **Endpoint** (bảng endpoint) và **PII**. Tab **PII** (chỉ admin; viewer không thấy mục này, link `#pii/...` về Endpoint) có 4 tab con: **Keyword**, **Regex**, **Khoá JSON** và **NER / OCR** (hai panel ngưỡng NER và OCR); link `#rules`, `#versions`, `#pii/versions` cũ về Keyword. Các bảng có cột STT. Keyword / regex thêm/sửa/xoá, bật/tắt (không sắp lại thứ tự); ngưỡng NER/OCR. Rule tên người không có tab: sửa `network/proxy/rules/names.json` rồi import thành bản sửa mới. Mỗi keyword/regex chọn **All** (dùng chung NER, OCR, VLM) hoặc chọn riêng một hay nhiều lớp; cột Áp dụng hiện bằng chip. Mỗi thao tác ghi ngay; regex sai hoặc ngưỡng ngoài 0–1 thì từ chối, rule vừa bị người khác sửa thì báo lỗi và tải lại bảng. Rule cũ mặc định dùng chung. Dữ liệu CSV theo catalog vẫn dùng chung cho mọi lớp.

Trong JSON, trường tuỳ chọn `applies_to` của mỗi mục `dictionary.terms`, `regex.patterns` và của `names` nhận danh sách không rỗng gồm `ner`, `ocr`, `vlm`; ví dụ `"applies_to": ["ocr", "vlm"]`. `ner` là đường quét chữ (keyword/regex chạy trước model NER); ảnh không gọi NER. VLM chỉ chạy khi OCR cần kiểm tra thêm, nên rule chỉ dành cho VLM không chạy trên ảnh được OCR kết luận ngay. Khi đọc lại ảnh đã che theo từ, OCR kiểm tra cả rule OCR và VLM để phát hiện dữ liệu còn sót.

Admin UI dùng bố cục dashboard Material: sidebar trên desktop, Drawer điều hướng trên mobile; theme màu/typography tập trung tại `network/admin/ui/src/main.jsx`. Các control dùng MUI Select, TextField, Checkbox và Button; nút có kích thước cố định. Font Roboto được build và phục vụ cùng ứng dụng, không tải font từ bên ngoài lúc mở trang.

Tab **Traces** ([thiết kế](docs/design/2026-12-10-admin-traces.md), [thiết kế lại](docs/design/2026-12-12-traces-monitoring-redesign.md)) đọc `traces.db` ở chế độ chỉ đọc (`PROXY_TRACE_DB`), tự tải lại mỗi 5 giây. Giống mitmweb / MLflow, mỗi dòng là **một request proxy đã xử lý** (đã giải mã và qua inspector, gồm cả request bị chặn) trong thời gian lưu. Kết nối không giải mã (tunnel), HTTP thường và CONNECT bị từ chối không có trong Traces mà xem ở **Endpoint › Đã gặp**. Request không có body và handshake WebSocket được phép cũng có trace (chỉ metadata). Mỗi request có người gửi (ứng dụng theo User-Agent, IP máy), kết quả (qua / đã lọc = che rồi gửi / bị chặn / lỗi), bước đã chặn ("Chặn bởi"), version policy và service đã tìm thấy dữ liệu. Màu cố định theo service: Từ điển, Regex, Rule tên, NER, OCR, VLM (luôn kèm tên).

- Bộ lọc chính: tìm kiếm (ID, host / path, ứng dụng; admin bật **Tìm cả nội dung** để tìm trong body / câu hỏi đã che), khoảng thời gian (mặc định 24 giờ, có tự chọn từ–đến), kết quả, **Sắp xếp** (Mới nhất, Chậm nhất, Nhiều token nhất). Nút **Bộ lọc** ([thiết kế](docs/design/2026-12-12-trace-filters-capture.md), như MLflow) thêm chip cho Host, Method, Path (bắt đầu bằng / chính xác), Ứng dụng, Model, HTTP status (2xx… hoặc mã), Thời gian xử lý ≥, Token ≥, Nhãn, Service, Chặn bởi, Bản sửa, Endpoint, Cách bắt (HTTP(S) proxy / Base URL), Hội thoại; gợi ý kèm số dòng trong khoảng thời gian. Nhiều giá trị trong một chip là "hoặc", các chip là "và". Bấm chip để sửa, × để bỏ. Bấm số liệu Monitoring mở danh sách đã lọc sẵn. Tải thêm theo đúng bộ lọc; xuất JSONL (admin, tối đa 200 trace) chỉ áp một giá trị mỗi trường cũ, bộ lọc không áp được được báo sau khi tải.
- Bảng lịch sử request gồm Đích (method, path và host), Kết quả, Trace ID, Input (câu hỏi đã che, chỉ admin), Thời điểm, Status, Token, Thời lượng.
- Bấm một dòng (admin) để mở chi tiết trace. Dùng ↑ / ↓ hoặc `k` / `j` để chuyển dòng, menu ⋮ để tải trace JSON, sao chép Trace ID, request JSON hoặc lệnh cURL (header xác thực đã che, body đã che) và Esc để đóng.
- Tab **So sánh** (khi có request trước cùng hội thoại, hoặc cùng ứng dụng + máy + path, như diff của claude-tap): model, system prompt (tô phần đổi), tool thêm / bớt, các lượt hội thoại thêm / bớt. Chỉ so bản đã che.
- **Bước xử lý** có hai nút cạnh nhau. **Flow** hiển thị cây bước mặc định. **Graph** hiển thị sơ đồ trong cùng khung, có thể phóng to, thu nhỏ hoặc đưa về vừa khung. Đổi chế độ giữ bước đang chọn, bộ lọc và vị trí khung chi tiết.
- **Request** mở mặc định. Chọn **Response** để xem phản hồi. Mỗi tab có hai khối thu gọn riêng. **Headers** hiển thị bảng theo thứ tự đã ghi, kể cả các dòng trùng tên. **Body** giữ chế độ xem khi chuyển tab. **Pretty** nhóm hội thoại, tool và tham số, ghép câu trả lời SSE. **Plain** hiển thị nguyên văn body đã lưu. **JSON** chuyển SSE thành danh sách event và giữ body không đọc được dưới dạng chuỗi.
- Nút sao chép ở dòng đầu lấy cả dòng đầu, header và body đã lưu, theo dạng JSON khi chọn **JSON** và văn bản thuần khi chọn **Plain** hoặc **Pretty**.
- Không có tab Chat vì proxy bắt mọi traffic, không chỉ hội thoại. **Events** hiển thị SSE và lỗi của bước, **Tóm tắt** hiển thị kết quả, thông tin trace và hội thoại (nếu request có). Bấm placeholder để mở phát hiện tương ứng ở tab **Che dữ liệu**, bấm lại để quay về nội dung request.
- Dòng gộp (tunnel, HTTP, CONNECT bị từ chối) chỉ có tab Tóm tắt. Endpoint pass và request không có body chỉ có metadata. Nút Tải JSON xuất trace.

Trace có phản hồi của provider và giá trị policy cho gửi nguyên văn, nên `viewer` chỉ xem danh sách (không IP, không câu hỏi xem trước, không tìm trong nội dung, không mở chi tiết, không xuất).

Tab **Monitoring** hiển thị số liệu cho mọi tài khoản. Năm tab đầu đọc bảng `metrics` (số liệu theo giờ, không có nội dung hay IP), dùng chung khoảng thời gian (mặc định 7 ngày) và tự tải lại mỗi 30 giây khi đang xem (có thể tắt). Số liệu tính từ đầu giờ chứa mốc bắt đầu. Bấm vào ô tổng, kết quả, số màu xanh trong bảng nguồn, nguyên nhân chặn, bộ dò hoặc nhãn để mở **Traces** theo bộ lọc tương ứng. Trace chi tiết có thể đã hết hạn lưu.

- **Tổng quan** hiển thị biểu đồ cột chồng theo kết quả và biểu đồ vòng theo nhóm mã HTTP từ upstream. Tổng request bằng **Cho qua** (gửi không che) + **Đã che rồi gửi** + **Bị chặn** + **Lỗi** (lỗi upstream) + **Huỷ** (client huỷ). Số đã gửi gồm hai nhóm đầu, kể cả khi upstream trả HTTP 4xx hoặc 5xx. Dữ liệu cũ có thể thiếu mã HTTP hoặc chưa phân loại lỗi. Kết nối không giải mã và CONNECT bị từ chối xem ở **Endpoint › Đã gặp**.
- **Nguồn** so sánh tối đa 8 ứng dụng, endpoint hoặc model có nhiều request nhất bằng thanh ngang xếp chồng và bảng chi tiết.
- **Bảo vệ dữ liệu** hiển thị nguyên nhân chặn, số request cho qua có hoặc không có bước quét, bộ dò và nhãn phổ biến. Các lượt che và cho phép tính theo giá trị phát hiện, kể cả trong request bị chặn. Một request có thể khớp nhiều bộ dò.
- **Hiệu năng** hiển thị độ trễ p95 theo thời gian và so sánh p50, p95 của từng bước. Dữ liệu cũ có thể tính cả thời gian upstream vào bước cuối của inspector.
- **Tài nguyên** hiển thị token vào và ra theo thời gian, token cache, lượt xử lý NER, OCR, VLM và kết quả xử lý ảnh.
- **Dịch vụ** ([thiết kế](docs/design/2026-12-11-service-health.md)): mỗi service một panel (Proxy, Inspector, NER, OCR, VLM) với trạng thái hiện tại, % uptime, thời gian down, số sự cố, thời gian không có dữ liệu, độ trễ healthz và thanh uptime như trang status: 30 ô, mỗi ô một ngày, ô cuối là hôm nay. Nút 30 ngày trước / sau xem lùi tới 90 ngày (dữ liệu cũ hơn tự xoá). Không có dữ liệu (bên giám sát tắt) hiện màu xám, không tính là down. Nút **Restart** chỉ admin thấy, có hộp xác nhận nêu ảnh hưởng, tối đa 1 lần / phút mỗi service; OCR và VLM chạy chung process vision nên restart cả hai. Mỗi lần restart ghi lại người yêu cầu và kết quả.

Tất cả request dùng phần `default` trong policy đang kích hoạt. Các mục `departments` cũ vẫn được giữ để đọc/import kho policy hiện có, chưa được dùng để chọn policy cho request network. Policy mặc định che mọi nhãn phát hiện được và chặn ảnh/tệp chưa quét được; PDF, ảnh URL và file id chưa được quét nội dung.

Từ `network/`:

```sh
uv run proxy/policy_store.py list
uv run proxy/policy_store.py import --author local --activate
uv run proxy/policy_store.py activate 1 --author local
uv run proxy/detector.py "Khách Nguyễn Văn An, SĐT 0912345678"
```

Sửa `proxy/policy.json` hoặc `proxy/rules/*.json` rồi import/activate để có hiệu lực (import thay cả bảng endpoint bằng `rules/endpoints.json`, áp dụng ngay; bảng đã sửa trên Admin UI thì `export` ra trước). Không sửa trực tiếp bản sửa đã lưu. Thêm dữ liệu dictionary vào `data/*.csv` và khai báo nhãn/cột trong `data/catalog.json`. Có thể đổi nguồn bằng `PROXY_DATA_DIR`.

## Database

Database `dept` chỉ còn hai schema đang dùng:

- `policy` (role `dept_proxy`): bản sửa rule (`policy_versions`, `policy_state`, `policy_events`), bảng endpoint (`endpoint_config`, `endpoint_revisions`), bảng cũ `policy_draft` và `policy_tags` (không dùng, không xoá) và `endpoint_seen` (endpoint proxy đã gặp). Inspector và Admin UI đọc/ghi schema này bằng credential `dept_proxy`; process mitmproxy không dùng.
- `accounts.users` (role `dept_admin`): tài khoản đăng nhập Admin UI, quản lý bằng `uv run admin/users.py` (`list`, `add`, `passwd`, `role`, `disable`, `enable`). Cột `username`, `password_hash` (chỉ dạng `pbkdf2_sha256$...`), `role` (`admin` / `viewer`), `disabled`, `created_at`, `last_login_at`. Proxy không đọc được bảng này. `setup.py` không tạo tài khoản. Đổi mật khẩu hay khoá tài khoản thì phiên đăng nhập cũ hết hiệu lực ngay.

Credential nằm ở `network/secrets/database.url` (inspector) và `network/secrets/admin-database.url` (admin), quyền 600. Dữ liệu demo cũ đã chuyển sang schema `legacy_accounts`, `legacy_chat`, `legacy_company`, `legacy_policy` (chủ sở hữu là superuser, các role service không đọc được), xem [legacy/README-LEGACY.md](legacy/README-LEGACY.md). Không xoá các schema này.

Audit ở `network/logs/audit.jsonl`; trace ở `network/logs/traces.db`, giữ 2000 request gần nhất (`PROXY_TRACE_KEEP=0` tắt trace và metrics). Bảng `metrics` trong cùng file không bị giới hạn này cắt và không tự xoá; xoá bằng tay khi cần (`DELETE FROM metrics WHERE hour < '2026-01-01'`, chạy khi proxy dừng). Request không có body và handshake WebSocket được phép cũng được ghi audit / trace (chỉ metadata, có ghi chú `body_note`) và cộng vào `metrics`. Header có tên chứa `key`, `token`, `secret`, `auth`, `cookie`, `session`, `signature` hoặc `password` bị thay bằng `***` (`Authorization` giữ `Bearer ***` / `Basic ***`); body chỉ lưu bản đã che; endpoint `pass` không lưu body; phản hồi chỉ lưu cho endpoint `mask` (có thể chứa giá trị policy cho phép và câu trả lời của provider). Xem trên Admin UI > **Traces**, hoặc đọc cục bộ bằng SQLite / `proxy/traces.py`.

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

Chưa kiểm chứng Che PII trên body thật của claude.ai / ChatGPT web, chưa ép cả mạng đi qua proxy. Giới hạn NER/OCR/VLM được ghi trong [REPORT-NER-VLM.md](REPORT-NER-VLM.md).
