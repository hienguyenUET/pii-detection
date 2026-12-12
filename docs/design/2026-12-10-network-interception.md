# Proxy tầng mạng: giải mã HTTPS của AI, giữ đăng nhập của người dùng

Trạng thái: **đã duyệt mục 14.1 và 14.2 (10/12/2026), đã triển khai bước đầu**: mitmproxy thay hẳn proxy API-key, bảng endpoint
cấu hình qua Admin UI. Phần còn lại (parser web AI, thử từng client) theo mục 12. Lộ trình chung ở [README.md](README.md).

## 1. Mục tiêu

Mọi request tới dịch vụ AI đều đi qua proxy và được che dữ liệu, kể cả khi người dùng dùng gói subscription (Claude
Pro/Max, ChatGPT Plus...) chứ không dùng API key. Client không đổi base URL, không cần biết proxy tồn tại ngoài việc máy
được cấu hình proxy và tin CA của công ty.

Đã chốt với người dùng (10/12/2026):

- Client giai đoạn này: Claude Code (Pro/Max), Codex CLI (đăng nhập ChatGPT), claude.ai web/desktop, ChatGPT
  web/desktop.
- Trước mắt chỉ chạy và kiểm chứng **trên máy dev này** (proxy tường minh). Cách ép cả mạng (chặn đường ra, transparent,
  VPN) quyết định sau.
- Proxy API-key hiện tại (gắn key công ty, DRY-RUN, client đổi base URL) chuyển vào `legacy/`.

### Không thuộc giai đoạn này

- Ép traffic toàn công ty, chặn đường đi vòng (4G, VPN riêng), cài CA hàng loạt qua MDM.
- App điện thoại.
- Đổi placeholder trong câu trả lời ngược lại thành giá trị thật.
- (Đã làm sau, theo [bản thiết kế inspector](2026-12-10-inspection-service.md): addon không gọi thẳng lõi trong cùng
  process nữa mà gọi inspector.)

## 2. Khác gì proxy hiện tại

| | Proxy API-key (chuyển vào legacy) | Proxy tầng mạng |
|---|---|---|
| Cách tới proxy | Client đổi base URL | Client đặt proxy HTTP(S) (`HTTPS_PROXY` / proxy hệ thống), gọi đúng domain thật |
| HTTPS | Không giải mã | mitmproxy giải mã các domain AI trong danh sách; domain khác đi tunnel, không giải mã |
| Credential | Bỏ của client, gắn key công ty | **Giữ nguyên** của người dùng (OAuth, cookie, API key riêng); không bao giờ ghi ra log / trace |
| Định dạng | API công khai Anthropic / OpenAI | Thêm API nội bộ của Codex, claude.ai, ChatGPT |
| Không biết che ở đâu | Chặn | Vẫn chặn (endpoint lạ có body trên domain AI) |
| Dry-run | Khi thiếu key | Bỏ (không còn key) |

## 3. Kiến trúc

```mermaid
flowchart LR
    subgraph Dev["Máy dev (giai đoạn này)"]
        CC["Claude Code<br/>HTTPS_PROXY + NODE_EXTRA_CA_CERTS"]
        CX["Codex CLI"]
        BR["Trình duyệt / app desktop<br/>proxy hệ thống, CA trong keychain"]
    end
    CC & CX & BR -->|"HTTP CONNECT :8080"| MITM["mitmproxy<br/>network/proxy/interceptor.py"]
    MITM -->|"domain AI: giải mã, che, gửi lại<br/>credential của người dùng giữ nguyên"| AI["api.anthropic.com · claude.ai<br/>chatgpt.com · api.openai.com"]
    MITM -->|"domain khác: tunnel TCP, không giải mã"| WEB["Internet"]
    MITM --> CORE["Lõi che dữ liệu (cùng process)<br/>detector · policy · ảnh · trace"]
    CORE <--> NER["NER :8090"]
    CORE <--> VISION["Vision :8091"]
    CORE <--> PG[("Postgres policy<br/>version + bảng endpoint + endpoint đã gặp")]
    MITM --> LOG[("audit.jsonl + traces.db<br/>chỉ bản đã che")]
    ADMIN["Admin UI :8070<br/>network/admin/"] -->|"version mới của bảng endpoint"| PG
    ADMIN -->|"đăng nhập"| ACC[("accounts.users")]
```

`uv run proxy` (launcher `stack.py`) mở NER, vision, Admin UI rồi mitmproxy (`proxy/interceptor.py`, chạy mitmproxy bằng
API `DumpMaster`, không gọi lệnh `mitmdump`).

## 4. Luồng một request

1. mitmproxy nhận `CONNECT host:443`. Host **không** khớp `allow_hosts` → tunnel, không giải mã, chỉ ghi số liệu kết
   nối (host, cổng, thời điểm), không ghi gì bên trong.
2. Host khớp → mitmproxy giải mã bằng chứng chỉ ký bởi CA của công ty, rồi gọi hook `request` của addon.
3. Addon tìm **endpoint** khớp (host, method, path) trong bảng endpoint của policy đang kích hoạt (mục 5):
   - `mask`: lấy một snapshot policy, che các trường chữ bằng parser của endpoint, quét ảnh, xét `block_labels` /
     `allow_unscanned_files`, thay body bằng bản đã che.
   - `pass`: endpoint đã biết là không chứa nội dung người dùng (tải trang, cài đặt, telemetry đã xem xét) → cho qua.
   - `block`: chặn.
   - Không khớp endpoint nào: request không có body (GET, HEAD, OPTIONS) → cho qua; **có body → chặn**.
4. Chặn = addon gán `flow.response` (lỗi theo định dạng của endpoint: JSON lỗi kiểu Anthropic / OpenAI, hoặc 403 chữ
   cho web) nên mitmproxy không gửi gì lên server.
5. Response: SSE (`text/event-stream`) được stream thẳng về client (`flow.response.stream`); trace giữ phần đầu như
   hiện nay.
6. Ghi audit + trace: body đã che (bị chặn thì che mọi nhãn), header đã che `authorization`, `cookie`, `x-api-key`...

### Fail closed trong mitmproxy

Theo mình biết, mặc định mitmproxy chỉ ghi log khi addon ném lỗi rồi để flow đi tiếp (test 1 ở mục 11 sẽ xác nhận). Vì vậy:

- Mọi hook bọc trong `try/except`: lỗi bất kỳ → gán response chặn. Có test cho trường hợp parser / detector / Postgres
  ném lỗi.
- Không bật `stream_large_bodies` cho request (addon phải thấy đủ body); body quá `INTERCEPT_MAX_BYTES` (mặc định
  64 MiB) trên domain AI → chặn.
- Websocket trên domain AI: tin nhắn client → server chặn, trừ endpoint có parser websocket; tin server → client cho qua.
- Không đặt `ssl_insecure`: mitmproxy vẫn kiểm tra chứng chỉ thật của server.
- Lỗi khi nạp addon / policy lúc khởi động → mitmdump không mở cổng (launcher dừng cả nhóm).

Các hook có việc chặn luồng (NER, vision, Postgres) chạy bằng `await asyncio.to_thread(...)` để một ảnh chậm không làm
treo mọi kết nối khác.

## 5. Bảng endpoint (có version, sửa qua Admin UI)

Phần `endpoints` của version policy (`rules_loader.SECTIONS` thêm `endpoints`), có version và rollback như các rule khác.
Thay cho `allowed_paths` trong `policy.json` (khoá cũ vẫn đọc được trong version cũ nhưng không còn tác dụng).
Người dùng quyết định (10/12/2026): **endpoint được cấu hình ở Admin UI**, UI cho biết endpoint nào phải lọc.
`network/proxy/rules/endpoints.json` chỉ là bản khởi đầu: lần chạy đầu, version đang kích hoạt thiếu phần này thì proxy
tạo version mới = bản đó + file. Sau đó sửa trên Admin UI; mỗi lần lưu là một version mới (author = tài khoản đăng nhập,
kiểm tra `base_version` để không ghi đè thay đổi của người khác), proxy nhận version kích hoạt trong vài giây.

Định dạng đã triển khai (`network/proxy/endpoints.py`):

- `hosts` (endpoint): `[{"host": "api.anthropic.com", "action": "pass" | "block" | "mask", "parser", "note"}]`;
  `*.example.com` = mọi tên miền con. `action` mặc định `pass`, áp dụng khi không khớp sub-endpoint nào. Khoá
  `unknown` cũ không còn tác dụng ([thiết kế](2026-12-11-endpoint-exceptions-traces-traffic.md)).
- `endpoints` (sub-endpoint, ưu tiên hơn host): `[{"id", "app", "host", "method" ("*" hoặc GET/POST/...), "path"
  (regex khớp toàn bộ path, không có query), "action" (pass/block/mask), "parser" (chỉ với mask), "enabled", "note"}]`; host của endpoint phải nằm trong
  `hosts`. Id trùng, regex sai, parser lạ, khoá lạ → không lưu được.

Bản dự kiến ban đầu (path web là giả định, chưa có trong bảng mặc định):

```json
{
  "hosts": ["api.anthropic.com", "claude.ai", "chatgpt.com", "api.openai.com"],
  "endpoints": [
    {"app": "anthropic-api", "host": "api.anthropic.com", "method": "POST",
     "path": "^/v1/messages(/count_tokens)?$", "action": "mask", "parser": "anthropic_messages"},
    {"app": "openai-api", "host": "api.openai.com", "method": "POST",
     "path": "^/v1/(chat/completions|responses)$", "action": "mask", "parser": "openai_api"},
    {"app": "codex", "host": "chatgpt.com", "method": "POST",
     "path": "^/backend-api/codex/responses$", "action": "mask", "parser": "openai_api"},
    {"app": "claude-web", "host": "claude.ai", "method": "POST",
     "path": "^/api/organizations/[^/]+/chat_conversations/[^/]+/completion$", "action": "mask",
     "parser": "claude_web_completion"},
    {"app": "chatgpt-web", "host": "chatgpt.com", "method": "POST",
     "path": "^/backend-api/(f/)?conversation$", "action": "mask", "parser": "chatgpt_web_conversation"},
    {"app": "chatgpt-web", "host": "chatgpt.com", "method": "POST",
     "path": "^/backend-api/files$", "action": "block", "note": "tải tệp: theo allow_unscanned_files"}
  ]
}
```

Path của Codex, claude.ai, ChatGPT ở trên là **giả định cần xác nhận** bằng chế độ học (mục 7); các dòng `pass` (telemetry,
cài đặt...) sẽ được thêm từ kết quả học, không đoán trước.

- `hosts` quyết định ở hook `tls_clienthello` (theo SNI và host của CONNECT) thay cho tuỳ chọn tĩnh `allow_hosts`, để
  version mới có hiệu lực không cần khởi động lại: chỉ các host này bị giải mã.
- Parser là code (`network/proxy/parsers.py`), bảng chỉ chọn parser theo tên. Tên parser lạ → không lưu được.
- Mỗi parser khai báo chính xác các đường dẫn chữ cần che (ví dụ `messages[*].content.parts[*]`), không quét mọi chuỗi
  như `mask_fields` hiện nay: tránh sửa nhầm id, mã băm có dạng giống số điện thoại / tài khoản rồi làm hỏng request.
- Parser `anthropic_messages` và `openai_api` dùng lại `MASK_FIELDS` + `mask_fields` hiện có (đã có test).

## 6. Parser theo client

| Parser | Client | Trường cần che (dự kiến) | Ghi chú |
|---|---|---|---|
| `anthropic_messages` | Claude Code (Pro/Max), SDK có key riêng | `system`, `messages` | Đã có; Claude Code subscription dùng OAuth nhưng cùng định dạng `/v1/messages` |
| `openai_api` | Codex CLI, SDK OpenAI | `instructions`, `input`, `messages`, `prompt` | Codex đăng nhập ChatGPT: xác nhận path và việc Codex tin CA hệ thống / biến môi trường nào |
| `claude_web_completion` | claude.ai web, Claude desktop | chữ người dùng nhập, nội dung tệp đã trích (nếu có) | Tải tệp qua endpoint riêng: theo `allow_unscanned_files` |
| `chatgpt_web_conversation` | ChatGPT web, ChatGPT desktop | `messages[*].content.parts[*]` | Tải tệp qua endpoint riêng; có thể có websocket |

API nội bộ của web/desktop không có tài liệu và hay đổi. Parser kiểm tra **đúng cấu trúc đã biết**; gặp trường lạ chứa
chữ hoặc kiểu khác thì chặn, không đoán. Khi app cập nhật làm parser chặn, trace ghi rõ endpoint và cấu trúc để sửa.

## 7. Endpoint đã gặp (thay chế độ học)

Thay cho `--learn` + `shapes.jsonl`: proxy luôn ghi các endpoint đã gặp trên host được giải mã vào bảng
`policy.endpoint_seen` (gom trong RAM, ghi theo lô mỗi 5 giây), Admin UI > **Traces › Traffic** hiển thị:

- host, method, path (đoạn giống id thay bằng `{id}`), số lần, số lần bị chặn, status cuối, content-type, **tên khoá cấp
  một** của body JSON; không có giá trị nào, không có header, cookie, query.
- cột "Hiện tại" tính lại theo version đang kích hoạt: che / chặn / **cho qua mặc định, không quét** (tô vàng);
- nút **Thêm vào Endpoint config** mở popup sub-endpoint điền sẵn Chặn (path regex gợi ý từ path đã chuẩn hoá) để admin
  chọn hành động rồi bấm Áp dụng (ghi ngay).

Vẫn che mọi request khớp `mask`. Từ 11/12/2026, request không khớp sub-endpoint nào theo hành động của host, mặc định
**cho qua** theo quyết định của người dùng ([thiết kế](2026-12-11-endpoint-exceptions-traces-traffic.md)); trước đó bị chặn.
Khi cần viết parser mới mà tên khoá chưa đủ, chế độ ghi cây khoá + kiểu (như dự kiến cũ) là việc riêng.

Traffic không giải mã (HTTPS đi tunnel, HTTP thường, CONNECT bị từ chối) được proxy ghi vào `traces.db` (`hosts_seen`)
và hiện ở bảng riêng của Traces › Traffic: xem [thiết kế](2026-12-11-api-history-all-traffic.md).

## 8. Chứng chỉ (CA)

- `mitmdump --set confdir=network/secrets/mitmproxy`: CA sinh lần đầu ở đó (gitignore sẵn qua `network/secrets/`, quyền
  700 / 600). Không nhúng vào image, không commit, không in ra.
- Ai có khoá riêng CA giả mạo được mọi trang HTTPS trên máy đã tin CA đó: chỉ dùng CA này trên máy dev; khi triển khai
  thật sinh CA riêng cho công ty, quản lý ngoài repo.
- Tin CA trên máy dev (người dùng tự chạy, cần sudo):
  `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain network/secrets/mitmproxy/mitmproxy-ca-cert.pem`.
  Firefox dùng kho riêng. Claude Code (Node) cần thêm `NODE_EXTRA_CA_CERTS=<đường dẫn cert>`.
- Gỡ: xoá chứng chỉ "mitmproxy" khỏi keychain, tắt proxy hệ thống.

## 9. Cấu hình client trên máy dev

| Client | Cách cho đi qua proxy |
|---|---|
| Claude Code | `HTTPS_PROXY=http://127.0.0.1:8080 NODE_EXTRA_CA_CERTS=…/mitmproxy-ca-cert.pem claude` |
| Codex CLI | `HTTPS_PROXY=http://127.0.0.1:8080` + CA (cần kiểm tra Codex dùng kho CA hệ thống hay biến `SSL_CERT_FILE`) |
| Trình duyệt, Claude desktop, ChatGPT desktop | Proxy hệ thống: `networksetup -setsecurewebproxy "Wi-Fi" 127.0.0.1 8080` (và `-setwebproxy`), CA trong keychain |

Đi qua proxy HTTP tường minh thì trình duyệt dùng TCP (CONNECT), không dùng HTTP/3. App ghim chứng chỉ (nếu có) sẽ báo
lỗi kết nối: ghi nhận, không tìm cách vượt.

Khi tắt proxy mà proxy hệ thống vẫn bật, các trang bị lỗi kết nối. Launcher in nhắc lệnh tắt proxy hệ thống khi dừng;
không tự đổi cấu hình mạng của máy.

## 10. Cấu trúc code

Đã triển khai (gọn hơn dự kiến: không tách thư mục `interceptor/`, để package và Dockerfile giữ nguyên):

```
network/
  proxy/
    interceptor.py        # addon mitmproxy + main (DumpMaster): http_connect, tls_clienthello, requestheaders,
                          # request, responseheaders, response, error; mọi hook lỗi -> chặn
    pipeline.py           # lõi quyết định một request (không phụ thuộc mitmproxy): endpoint, che, ảnh, audit, trace
    endpoints.py          # kiểm tra + khớp bảng endpoint
    parsers.py            # anthropic_messages, openai_api (claude_web / chatgpt_web: chưa có)
    seen.py               # gom endpoint đã gặp (không có giá trị)
    rules/endpoints.json  # bản khởi đầu
    test_interceptor.py, test_endpoints.py
  admin/
    server.py             # Admin UI + API :8070 (stdlib), accounts.py (đăng nhập), users.py (CLI tài khoản)
    static/               # index.html, app.js, app.css (không build, CSP chặn script inline)
    test_admin.py
legacy/network/api-key-proxy/
  reverse_proxy.py, test_proxy.py   # proxy API-key (gắn key, dry-run, base URL)
```

- `mitmproxy>=12.3` thêm vào `network/pyproject.toml` (cần Python >= 3.12), khoá trong `uv.lock`.
- Bỏ khỏi `.env`: `ORG_*_API_KEY`, `PROXY_DRY_RUN`, `PROXY_UPSTREAM*`. Thêm `PROXY_CONFDIR` (CA),
  `PROXY_MAX_BODY_BYTES` (mặc định 32 MiB), `ADMIN_HOST` / `ADMIN_PORT`. Giữ `PROXY_HOST` / `PROXY_PORT`.
- Docker Compose: service `proxy` chạy `interceptor.py`, publish `127.0.0.1:8080`, mount `secrets/mitmproxy`; service
  `admin` publish `127.0.0.1:8070`, chỉ ở mạng `db`.

## 11. Kiểm thử

Không gọi dịch vụ AI thật trong test thường; không dùng CA hay log thật.

1. **Addon bằng `mitmproxy.test.tflow` / `taddons`** (không cần mạng): endpoint `mask` thay body đã che; endpoint lạ có
   body → chặn; GET không body → qua; `pass` → qua nguyên văn; `block_labels`, tệp chưa quét, body quá lớn → chặn;
   parser / detector / Postgres ném lỗi → chặn; websocket client → server trên domain AI → chặn; credential người dùng
   được giữ nguyên trong request gửi đi và bị che trong trace.
2. **Parser**: mẫu request tổng hợp (dữ liệu giả) cho từng client; trường lạ → chặn; id giống số điện thoại không bị sửa.
3. **Chế độ học**: file `shapes.jsonl` không chứa bất kỳ giá trị nào của request mẫu.
4. **Đầu–cuối**: mitmdump thật trên cổng ngẫu nhiên, CA tạm, server HTTPS giả có chứng chỉ ký bởi CA test; kiểm tra host
   ngoài danh sách đi tunnel (server giả thấy đúng chứng chỉ gốc), host trong danh sách bị che, SSE stream về đủ.
5. **Rò rỉ**: với mọi ca chặn, server giả không nhận request nào; giá trị mẫu không có trong audit, trace, stdout.
6. **Thủ công trên máy dev** (người dùng chạy, có tài khoản thật): Claude Code, Codex, claude.ai, ChatGPT; mỗi client ghi
   lại kết quả vào bản thiết kế này.

## 12. Các bước thực hiện

- [x] Chuyển `reverse_proxy.py`, `test_proxy.py` vào `legacy/network/api-key-proxy/`; dọn `.env.example`, README, CLAUDE.md.
- [x] Thêm `mitmproxy`; `rules/endpoints.json` + `rules_loader`; tự nâng cấp version đang kích hoạt.
- [x] `interceptor.py`, `pipeline.py`, `endpoints.py`, parser `anthropic_messages` + `openai_api`; test 1, 2, 4, 5
  (end-to-end với mitmproxy thật, upstream HTTPS giả trên localhost).
- [x] `stack.py` mở mitmproxy + Admin UI; CA trong `secrets/mitmproxy`.
- [x] Admin UI: đăng nhập `accounts.users`, sửa bảng endpoint (version mới), endpoint đã gặp, version / kích hoạt.
- [x] Cập nhật sơ đồ `diagrams/`, Docker Compose, skill `restart-services`.
- [ ] Thử Claude Code (Pro/Max) trên máy dev (người dùng chạy).
- [ ] Thử Codex: xác nhận path + CA → sửa dòng `codex-responses`.
- [ ] claude.ai web + Claude desktop: xem Traces › Traffic → parser `claude_web_completion` → thử.
- [ ] ChatGPT web + desktop: xem Traces › Traffic → parser `chatgpt_web_conversation` → thử.

## 13. Rủi ro và câu hỏi mở

- **Pháp lý / quyền riêng tư**: giải mã traffic AI của nhân viên cần thông báo và đánh giá theo luật bảo vệ dữ liệu cá
  nhân trước khi dùng ngoài máy dev.
- **Điều khoản dịch vụ**: dùng tài khoản subscription qua proxy sửa nội dung request; cần người dùng tự xem điều khoản của
  Anthropic / OpenAI.
- **App ghim chứng chỉ / không tin CA hệ thống**: chưa biết với Codex, Claude desktop, ChatGPT desktop; kiểm chứng ở các
  bước thử.
- **API web hay đổi**: parser chặn khi cấu trúc lạ, nên app có thể ngừng hoạt động sau mỗi lần cập nhật cho tới khi sửa
  parser.
- **Placeholder trong câu trả lời**: người dùng web sẽ thấy `[PERSON_NAME_1]`; đổi ngược là việc riêng, chưa làm.
- **Ép cả mạng**: chưa làm; trên máy dev người dùng vẫn có thể tắt proxy. Firewall cũ ở `legacy/network/firewall/` có thể
  dùng lại một phần khi tới bước này.

- **Domain fronting**: host quyết định theo CONNECT / SNI; Host header khác host kết nối trên host được giải mã thì chặn
  (421), nhưng CONNECT + SNI tới host không khai báo rồi gửi Host của AI bên trong thì đi tunnel, proxy không thấy.

## 14. Cần người dùng duyệt

1. Thay hẳn proxy API-key bằng mitmproxy (mục 2, 10). Đã duyệt 10/12/2026.
2. Bảng endpoint có version trong kho policy, cấu hình qua Admin UI, endpoint lạ có body thì chặn, kể cả khi làm app
   hỏng (mục 4, 5). Đã duyệt 10/12/2026.
3. Endpoint đã gặp chỉ ghi host / method / path / tên khoá, không có chế độ cho qua tất cả (mục 7).
4. CA dev ở `network/secrets/mitmproxy`, người dùng tự cài vào keychain bằng sudo (mục 8).
5. Thứ tự: Claude Code → Codex → claude.ai → ChatGPT (mục 12).
