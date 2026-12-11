# Hệ thống 3 phòng ban + reverse proxy che dữ liệu nhạy cảm

```
 Laptop MDM (11 máy)                 Reverse proxy (server công ty)             org key
 HR x2, IT x5, Sale x4                                                          ┌──────────────────┐
 ┌──────────────────┐  device token  ┌────────────────────────────────┐ /v1/... │ api.anthropic.com│
 │ chatbot / Claude │ ─────────────> │ 1. xác thực thiết bị (MDM)     │ ──────> └──────────────────┘
 │ Code / tool dùng │                │ 2. chặn gói cá nhân / key riêng│
 │ SDK OpenAI       │ <───────────── │ 3. detect + mask theo phòng ban│ /openai/v1/... ┌────────────────┐
 │ (không giữ key   │   stream SSE   │ 4. ghi audit log               │ ─────────────> │ api.openai.com │
 │  nào)            │                └────────────────────────────────┘                └────────────────┘
 └──────────────────┘
```

Ba phần khởi tạo riêng: proxy và firewall (`network/`), web backend (`backend/`), giao diện (`frontend/`).

```
 trình duyệt ──> frontend (nginx) ──/api──> backend (web API) ──service token + X-Auth-User──┐
 laptop MDM ─────────────────────────────────────────────────device token──────────────────>  proxy ──> Anthropic / OpenAI
 laptop MDM ──HTTP(S)_PROXY──> firewall ──> web được phép (AI ngoài, gọi thẳng API: chặn 403)
```

```
docker-compose.yml       môi trường cách ly: postgres, proxy, NER, vision (OCR / VLM), firewall, backend, frontend + 11 laptop giả lập
db/setup.py              dựng Postgres: database `dept`, role riêng cho backend / proxy, schema accounts / chat / policy

network/                 proxy (thư viện chuẩn + psycopg) và firewall (thư viện chuẩn); phần duy nhất ra được internet (chỉ proxy giữ key tổ chức)
  proxy/reverse_proxy.py   reverse proxy: xác thực, policy, che, đổi key, audit log, trace
  proxy/detector.py        bộ phát hiện + che (dictionary, regex, ứng viên tên, NER)
  proxy/names.py           ứng viên tên người: rule chung (regex + ngữ cảnh, không chấm điểm), không cần tên có trong data
  proxy/rules/             nguồn rule tuỳ chỉnh: regex.json, names.json, dictionary.json (rules_loader.py kiểm tra)
  proxy/policy_store.py    kho policy masking có version (Postgres, schema policy): import / kích hoạt / quay lại version
  proxy/database.py        kết nối Postgres của proxy (role dept_proxy: ghi policy, chỉ đọc accounts)
  proxy/ner_client.py      gọi service NER (chỉ thư viện chuẩn), cache theo hash
  proxy/images.py          quét ảnh base64 trong body (cả lịch sử): OCR -> detector, VLM khi OCR chưa đủ căn cứ
  proxy/vision_client.py   gọi service vision (chỉ thư viện chuẩn, chỉ địa chỉ nội bộ), cache theo hash ảnh
  proxy/traces.py          kho trace cho trang Traces của web (logs/traces.db)
  proxy/policy.json        nguồn policy phòng ban + ngưỡng detection (import vào kho cùng rules/)
  proxy/models.json        model của giao diện web, các mức effort và kích thước ảnh model xử lý ("image")
  firewall/forward_proxy.py  firewall: lối ra web duy nhất của laptop, chặn trang web theo tên miền
  firewall/rules.json      luật chặn / cho phép trang web
  .env.example             mẫu file .env chứa key tổ chức
  secrets/database.url     chuỗi kết nối Postgres của proxy (db/setup.py ghi, quyền 600, không commit)
  logs/audit.jsonl         audit log
  logs/traces.db           trace từng request: header, body đã che, span, phát hiện bằng gì
  logs/firewall.jsonl      log của firewall: máy nào mở / bị chặn trang nào
  Dockerfile, pyproject.toml
  ner/                     service NER riêng (uv project + Dockerfile riêng, dùng gliner2 + torch): nhận chữ chưa che,
                           trả vị trí tên người / địa chỉ kèm điểm; chỉ proxy gọi được
  vision/                  service quét ảnh riêng (uv project + Dockerfile riêng): OCR PaddleOCR PP-OCRv6 Small
                           (small_det + small_rec) và VLM Qwen/Qwen3.5-2B; nhận ảnh chưa quét, chỉ proxy gọi được

backend/                 web API, dữ liệu, MDM giả lập, laptop giả lập (proxy chỉ đọc data/ và mdm/devices.json)
  web/app.py               web API: đăng nhập, quản lý người dùng, chat (gọi proxy qua HTTP, không giữ key)
  web/database.py          kết nối Postgres của backend (role dept_backend: schema accounts + chat)
  web/auth.py              schema accounts.users, băm / kiểm tra mật khẩu
  web/history.py           lịch sử hội thoại web + phiên thu hồi: schema chat và truy vấn
  web/migrate_sqlite.py    chuyển một lần users (company.db) + history/chat.db của bản SQLite cũ sang Postgres
  secrets/                 khoá ký phiên + chuỗi kết nối Postgres của backend (quyền 600, không commit)
  data/seed.py             tạo mock data: khách hàng + hợp đồng (Postgres, schema company; xuất customers.csv + contracts.csv
                           cho laptop), tài khoản trong accounts.users
  data/catalog.json        cột nào nhạy cảm, gắn nhãn gì
  mdm/enroll.py            đăng ký 11 laptop, cấp device token + service token của web -> devices.json (chỉ lưu hash)
  mdm/claude-code-managed-settings.json   mẫu cấu hình MDM đẩy xuống máy cho Claude Code
  client/chat.py           chatbot trên laptop (mặc định OpenAI; --provider anthropic để dùng Claude)
  client/check_isolation.py  kiểm tra máy chỉ ra ngoài được qua firewall (gọi AI: firewall -> proxy)
  Dockerfile               image dùng chung cho init, backend và laptop

frontend/                giao diện React + Material UI Core; Dockerfile build rồi phục vụ bằng nginx
```

## Dữ liệu

Toàn bộ dữ liệu khách hàng nằm trong Postgres, schema `company` (bảng `customers`, `contracts`; backend sở hữu, proxy chỉ `SELECT`). `data/seed.py` ghi vào đó rồi xuất `backend/data/customers.csv` + `contracts.csv`: bản export trên laptop cho `/sql` và `/csv` (laptop không thấy Postgres). Proxy không đọc hai file CSV này.

| Nhóm | Khách Việt | Khách Nhật | Hợp đồng |
|---|---|---|---|
| CRM chính | KH001–KH006 | KH011–KH013 | HD2026-001..008 |
| Export của phòng Sale | KH007–KH010 | KH014–KH015 | HD2025-101..105 |

Cột `nationality` (VN/JP). Khách Nhật có thêm `name_latin` (romaji) và `name_kana` (katakana); `national_id` là My Number; SĐT dạng `090-xxxx-xxxx` / `03-xxxx-xxxx`; địa chỉ có `〒`; `tax_code` là 法人番号 13 số.

Nhạy cảm (bị che): tên khách (mọi cách viết), email, SĐT, CCCD/My Number, địa chỉ, giá trị hợp đồng, số tài khoản, mã số thuế.
Không nhạy cảm (gửi bình thường): mã KH/HĐ, quốc tịch, thành phố, phân khúc, sản phẩm, ngày, trạng thái, nhân viên phụ trách.

### Tài khoản đăng nhập (bảng `accounts.users` trong Postgres)

| Tài khoản | Phòng | Quyền |
|---|---|---|
| `hr1`, `hr2` | HR | user |
| `it1` | IT | **admin** |
| `it2`..`it5` | IT | user |
| `sales1`..`sales4` | Sale | user |

Cột: `username`, `password_hash`, `role` (`user` / `admin`, có ràng buộc CHECK), `department` (trùng tên phòng trong policy đang kích hoạt), `full_name`, `device_id` (laptop MDM của người đó). Mật khẩu mặc định của mọi tài khoản là `password`, chỉ lưu hash PBKDF2-SHA256 có salt riêng. Chạy lại `data/seed.py` sẽ đặt lại toàn bộ tài khoản và mật khẩu về mặc định (và làm trống lịch sử chat). Laptop chỉ có bản export CSV của schema `company`, không thấy bảng này, nên laptop không thấy hash và hash mật khẩu không bao giờ bị gửi lên AI.

## Chạy trên máy (uv)

Cần [uv](https://docs.astral.sh/uv/), Postgres >= 14 chạy local (ví dụ `brew install postgresql@16 && brew services start postgresql@16`) và Node.js >= 22.12 (cho giao diện). Mỗi phần một terminal.

```sh
# Lần đầu: database Postgres (role + schema, ghi backend/secrets/database.url và network/secrets/database.url),
# dữ liệu mẫu + tài khoản, device token cho laptop, service token cho web backend
uv run db/setup.py               # ở gốc repo; cần quyền superuser (mặc định postgresql://localhost/postgres, DEPT_DB_ADMIN_URL)
cd backend
uv run data/seed.py              # --if-empty: chỉ ghi phần còn trống (giữ tài khoản + lịch sử chat đang có)
uv run mdm/enroll.py

# Terminal 1: proxy (cổng 8080). Key tổ chức trong network/.env (đã nằm trong .gitignore, không commit).
# Thiếu key của bên nào -> bên đó chạy DRY-RUN (không gửi gì ra ngoài, trả về nội dung đã che)
cd network
cp .env.example .env             # rồi điền ORG_OPENAI_API_KEY / ORG_ANTHROPIC_API_KEY
uv run proxy                     # hoặc thử không key: PROXY_DRY_RUN=1 ORG_OPENAI_API_KEY=demo-only uv run proxy

# Tuỳ chọn: service NER (cổng 8090). Lần đầu tải model (~1 GB) từ Hugging Face.
# Rồi chạy proxy với PROXY_NER_URL=http://127.0.0.1:8090 (hoặc ghi vào network/.env)
cd network/ner
uv run server.py

# Tuỳ chọn: service quét ảnh (cổng 8091). Lần đầu tải PP-OCRv6 small_det + small_rec và Qwen3.5-2B (~4,5 GB).
# Rồi chạy proxy với PROXY_VISION_URL=http://127.0.0.1:8091. VISION_VLM_MODEL= (rỗng) để chỉ chạy OCR.
cd network/vision
uv run server.py

# Tuỳ chọn: firewall (cổng 3128), luật trong network/firewall/rules.json
cd network
uv run firewall
curl -x http://127.0.0.1:3128 https://chatgpt.com/   # bị chặn: CONNECT tunnel failed, response 403

# Terminal 2: web backend (cổng 8000), gọi proxy ở http://127.0.0.1:8080 (đổi bằng PROXY_URL)
cd backend
uv run backend

# Terminal 3: giao diện (Vite chuyển /api sang backend)
cd frontend
npm ci
npm run dev

# Terminal 4..n: mỗi terminal giả làm một laptop, gọi thẳng proxy bằng device token
cd backend
uv run client/chat.py --device LT-HR-01                          # OpenAI (mặc định), model gpt-5.5
uv run client/chat.py --device LT-SALE-02 --provider anthropic    # Claude
uv run client/chat.py --device LT-IT-03 --model gpt-5.4-mini
```

Mở URL Vite in ra. Bản demo dùng `it1` / `password` cho quản trị viên và `hr1` / `password` cho người dùng thường. `demo-only` là key giả để bật lựa chọn OpenAI khi thử với `PROXY_DRY_RUN=1`. Xem [hướng dẫn frontend](frontend/README.md) để xem bảng effort theo model.

Trong chat của laptop thử:
```
/sql SELECT * FROM customers WHERE city = 'Hà Nội'
Tóm tắt các khách này
/csv contracts
Hợp đồng nào giá trị lớn nhất?
```

## Chạy trong môi trường cách ly (Docker Compose)

Cần Docker và Compose >= 2.24 (OrbStack, Colima hoặc Docker Desktop). Chạy ở thư mục gốc repo.

```sh
cp network/.env.example network/.env      # điền key tổ chức (bỏ trống -> DRY-RUN)
docker compose run --rm init              # 1 lần: dựng Postgres (role, schema), ghi dữ liệu khách hàng + tài khoản nếu chưa có,
                                          # cấp device token, service token web
docker compose up -d                      # postgres + proxy + firewall + backend + frontend; giao diện ở http://127.0.0.1:3000
docker compose up -d proxy                # hoặc chỉ proxy (cổng 127.0.0.1:8080 trên host để gọi thử)
docker compose run --rm hr2               # laptop của hr2 (LT-HR-02); có đủ hr1..hr2, it1..it5, sales1..sales4
docker compose run --rm sales3 --provider anthropic   # mặc định OpenAI, thêm cờ này để dùng Claude
docker compose run --rm --entrypoint python hr1 client/check_isolation.py   # phải báo "Cách ly đúng"
docker compose logs -f proxy              # xem proxy che / chặn gì; audit log ở network/logs/audit.jsonl
docker compose logs -f firewall           # trang nào được mở / bị chặn; log ở network/logs/firewall.jsonl
docker compose down
```

| Service | Mạng | Có gì |
|---|---|---|
| `postgres` | chỉ `db` (internal) | tài khoản (`accounts`), lịch sử chat (`chat`), kho policy (`policy`) trong volume `pgdata`; mật khẩu superuser `db/secrets/admin_password` (service `db-secrets` tạo, không commit) |
| `proxy` | `egress` + `ai` + `ner` + `vision` + `db` | key tổ chức (`network/.env`), chuỗi kết nối role `dept_proxy` (`network/secrets/database.url`: ghi schema policy, chỉ đọc accounts, không đọc được chat), `devices.json` (chỉ hash), `policy.json` + `rules/` (chỉ đọc, nguồn import), `models.json`, data (chỉ đọc) |
| `ner` | chỉ `ner` (internal) | model NER nằm sẵn trong image (tải lúc build); nhận chữ chưa che nên chỉ proxy thấy, không ra internet, không ghi chữ ra log |
| `vision` | chỉ `vision` (internal) | PP-OCRv6 small_det + small_rec và Qwen3.5-2B nằm sẵn trong image (tải lúc build); nhận ảnh chưa quét nên chỉ proxy thấy, không ra internet, không ghi ảnh hay chữ đọc được ra log |
| `firewall` | `egress` + `office` + `ai` | `firewall/rules.json` (chỉ đọc); không giữ key hay token nào |
| `backend` | `office` + `ai` + `web` + `db` | service token (`backend/mdm/tokens/web.token`), `backend/secrets/` (khoá ký phiên, chuỗi kết nối role `dept_backend`: schema accounts + chat); không có key tổ chức, không mount `data/` |
| `frontend` | `web` + `public` | chỉ file tĩnh đã build; cổng 127.0.0.1:3000 trên host |
| `hr1`..`hr2`, `it1`..`it5`, `sales1`..`sales4` (mỗi người một laptop, tên = tài khoản) | chỉ `office`; mọi request (gọi AI lẫn ra web) qua `firewall` (`HTTP_PROXY` / `HTTPS_PROXY`) | chỉ token của chính máy đó (`backend/mdm/tokens/<máy>.token`), CSV export của `company` (chỉ đọc) cho `/sql`, `/csv` |
| `init` | chỉ `db` | dựng database + role (`db/setup.py`), ghi schema `company` (+ CSV export) và tài khoản (nếu còn trống), `devices.json`, token |

Mạng `office`, `ai`, `web`, `ner`, `vision` và `db` là `internal`: không có internet; laptop không thấy Postgres. Lần đầu `docker compose up` build image NER (tải torch bản CPU và model, vài phút, image vài GB) và image vision (Paddle, torch CPU, model OCR và Qwen3.5-2B; image nhiều GB, chưa đo); proxy chờ cả hai sẵn sàng rồi mới chạy. Laptop không cùng mạng với `proxy`: mọi request đi qua `firewall` trước, firewall chỉ cho tới `proxy:8080` (luật `internal`) rồi proxy mới xét prompt; gọi thẳng provider bị firewall chặn. Backend gọi `proxy` trực tiếp qua mạng `ai` (frontend không thấy proxy). `public` chỉ để mở cổng 3000 cho trình duyệt trên host. Đây là lớp chặn ở tầng mạng mà phần "Chặn gói cá nhân" bên dưới nói tới. Ba phòng chung một mạng: proxy biết phòng ban qua device token chứ không qua IP, và audit log ghi tài khoản (`username`) của máy gửi prompt. Sửa `policy.json` hay `devices.json` trên host là proxy thấy ngay; nếu editor thay file mới (đổi inode) mà proxy không thấy thay đổi thì `docker compose restart proxy`.

Thử riêng bộ detector (trong `network/`): `uv run proxy/detector.py "Gọi anh Nguyen Van An số 0912 345 678"`

### Database (Postgres)

Tài khoản web, lịch sử chat, dữ liệu khách hàng và kho policy masking nằm chung một database Postgres `dept`, mỗi phần một schema, mỗi service một role (`db/setup.py`):

| Schema | Chủ | Ai đọc được |
|---|---|---|
| `accounts` (`users`) | `dept_backend` | `dept_proxy` chỉ `SELECT` (phòng ban, quyền admin, tài khoản của laptop) |
| `chat` (hội thoại, tin nhắn, tệp, phiên thu hồi) | `dept_backend` | chỉ backend: có câu hỏi gốc chưa che |
| `company` (`customers`, `contracts`, `revision`) | `dept_backend` | `dept_proxy` chỉ `SELECT` (bộ từ điển che) |
| `policy` (version, version đang kích hoạt, lịch sử) | `dept_proxy` | chỉ proxy; admin xem qua `/api/policy` |

Mỗi service tự tạo bảng trong schema của nó lúc khởi động. `db/setup.py` chỉ tạo database, role, schema, quyền và ghi chuỗi kết nối của từng service vào file riêng (quyền 600, không commit); chạy lại thì giữ mật khẩu cũ, `--rotate` để đổi. `company.revision` tăng mỗi lần `customers` / `contracts` đổi (trigger): proxy hỏi số này mỗi 2 giây và dựng lại bộ từ điển khi nó đổi, không cần restart. Chỉ `network/logs/traces.db` còn là SQLite. Postgres lỗi thì đăng nhập / chat trả 503 và proxy chặn request (fail closed).

Test tự tạo database + role tên ngẫu nhiên trên Postgres local rồi xoá khi xong (`DEPT_TEST_ADMIN_URL`, mặc định `postgresql://localhost/postgres`); không có Postgres thì test báo lỗi.

Chuyển từ bản SQLite cũ (một lần, Postgres phải trống; `company.db` bị xoá bảng `users`, `history/chat.db` và `network/policy/policy.db` giữ nguyên làm bản sao):

```sh
uv run db/setup.py
cd backend && uv run python -m web.migrate_sqlite                     # users + lịch sử chat, giữ nguyên id
cd ../network && uv run proxy/policy_store.py import-sqlite policy/policy.db   # các version policy + lịch sử
```

Dữ liệu khách hàng của `company.db` cũ chính là dữ liệu mẫu, nên chỉ cần chạy lại `uv run db/setup.py` (thêm schema `company` và quyền đọc cho proxy) rồi `cd backend && uv run data/seed.py --if-empty` (ghi `company` khi còn trống, giữ tài khoản và lịch sử chat).

Proxy tự đọc `network/.env` khi khởi động; biến đặt sẵn trong shell được ưu tiên hơn `.env` (ví dụ `ORG_OPENAI_API_KEY=... uv run proxy`). Biến môi trường của proxy: `PROXY_HOST` (mặc định 127.0.0.1), `PROXY_PORT` (8080), `PROXY_DATA_DIR` (mặc định `../backend/data`), `PROXY_DEVICES_FILE` (mặc định `../backend/mdm/devices.json`), `PROXY_AUDIT_LOG` (mặc định `network/logs/audit.jsonl`), `ORG_ANTHROPIC_API_KEY`, `ORG_OPENAI_API_KEY`, `PROXY_UPSTREAM` (Anthropic, mặc định `https://api.anthropic.com`), `PROXY_OPENAI_UPSTREAM` (mặc định `https://api.openai.com`), `PROXY_DRY_RUN=1` (ép cả hai bên chạy dry-run), `PROXY_TRACE_DB` (mặc định `network/logs/traces.db`), `PROXY_TRACE_KEEP` (số trace giữ lại, mặc định 2000, `0` = tắt trace), `PROXY_RULES_DIR` (mặc định `network/proxy/rules`), `PROXY_NER_URL` (service NER, bỏ trống = tắt NER), `PROXY_NER_TIMEOUT` (giây, mặc định 30), `PROXY_VISION_URL` (service quét ảnh, bỏ trống = không quét ảnh; host phải là địa chỉ nội bộ), `PROXY_VISION_TIMEOUT` (giây, mặc định 120), `PROXY_DATABASE_URL` hoặc `PROXY_DATABASE_URL_FILE` (mặc định `network/secrets/database.url`), `PROXY_DB_POOL_SIZE` (10). Service NER: `NER_HOST` (127.0.0.1), `NER_PORT` (8090), `NER_MODEL` (`fastino/gliner2.5-multi-v1`), `NER_MIN_SCORE` (0.3), `NER_MAX_CHARS` (200000 ký tự mỗi request). Service vision: `VISION_HOST` (127.0.0.1), `VISION_PORT` (8091), `VISION_OCR_DET` (`PP-OCRv6_small_det`), `VISION_OCR_REC` (`PP-OCRv6_small_rec`), `VISION_VLM_MODEL` (`Qwen/Qwen3.5-2B`, rỗng = tắt VLM), `VISION_VLM_MAX_TOKENS` (2048), `VISION_DEVICE` (`auto`: GPU của Mac `mps`, rồi CUDA, rồi CPU; PaddleOCR luôn chạy CPU), `VISION_MAX_BYTES` (16 MiB), `VISION_MAX_PIXELS` (40 triệu).

## Web backend và proxy

Backend không giữ key Anthropic / OpenAI nào. Mỗi lượt chat trên web, backend kiểm tra phiên đăng nhập rồi gọi proxy qua HTTP bằng service token (`backend/mdm/tokens/web.token`, `devices.json` chỉ lưu hash trong `services`) kèm header `X-Auth-User` là tài khoản đang đăng nhập. Proxy tra `accounts.users` (Postgres, chỉ đọc) để lấy phòng ban, áp policy, che, ghi audit, bỏ `X-Auth-User` rồi mới gửi lên provider. Tài khoản không tồn tại → 403, thiếu `X-Auth-User` → 401. Danh sách model do proxy quyết định: backend gọi `GET /internal/models` (chỉ service token, kèm `X-Auth-User`) rồi chuyển nguyên kết quả cho giao diện. Proxy đọc `network/proxy/models.json` và đánh dấu một model là dùng được khi bên đó có key tổ chức, phòng ban của tài khoản được gọi path chat của bên đó trong `policy.json`, và provider xác nhận model còn tồn tại. Key không rời proxy. Sửa `models.json` có hiệu lực ngay ở request kế tiếp. Phiên đăng nhập là token ký HMAC-SHA256 giống phiên console AWS (`backend/web/sessions.py`): cookie chứa tài khoản, hạn và chữ ký; backend không lưu phiên, chỉ giữ khoá ký `backend/secrets/session.key` (tự tạo lần đầu, quyền 600, không commit, chỉ mount vào backend). Khởi động lại backend không phải đăng nhập lại. Phiên hết hạn sau 24 giờ kể từ lúc đăng nhập (`WEB_SESSION_TTL_HOURS`), hoặc sớm hơn khi đăng xuất, đổi / đặt lại mật khẩu, đổi tên hoặc xoá tài khoản. Đổi khoá: `uv run python -m web.sessions rotate` (phiên cũ vẫn dùng được), đăng xuất tất cả: `uv run python -m web.sessions revoke-all`. Triển khai thật thì lấy khoá từ Secrets Manager / KMS thay cho file.

### Lịch sử hội thoại

Lịch sử chat web nằm trong schema `chat` của Postgres (schema trong `backend/web/history.py`): mỗi tài khoản (`accounts.users.username`, khoá ngoại `ON UPDATE / DELETE CASCADE`) có nhiều `conversations`, mỗi hội thoại có nhiều `messages`. Chỉ role của backend đọc được schema này; proxy và laptop không thấy, vì lịch sử có câu hỏi gốc chưa che và chỉ chủ hội thoại được xem.

Mỗi tin nhắn lưu hai bản: `original_content` (câu người dùng gõ, chưa che) và `masked_content` (đúng như proxy gửi lên provider). Giao diện và API `/api/conversations` trả bản gốc cho chính chủ hội thoại (người dùng thấy lại đúng câu mình gõ, tiêu đề hội thoại cũng lấy từ câu gốc); bản đã che không trả ra ngoài, chỉ để đối chiếu (bản gửi provider cũng có trong trace của proxy). Hội thoại tạo trước thay đổi này giữ tiêu đề đã che. Câu trả lời không được bỏ che nên hai bản của assistant giống nhau.

Mỗi lượt chat, giao diện chỉ gửi câu hỏi mới và id hội thoại. Backend lấy lịch sử (bản gốc) từ schema `chat` rồi gửi cả hội thoại cho proxy; proxy che lại toàn bộ trong một lần nên placeholder của các câu cũ giữ đúng số như bản đã lưu. Với luồng chat của web, proxy gửi trước một event SSE `dept.masked` chứa câu hỏi cuối đã che; backend lưu câu hỏi (hai bản) rồi gửi cho giao diện event `dept.turn` (id hội thoại, tiêu đề, câu hỏi gốc), sau đó chuyển tiếp câu trả lời và lưu khi luồng kết thúc (`status`: `complete`, `stopped` khi người dùng bấm dừng, `error`). Lượt lỗi trước khi có chữ nào thì không lưu. Bị proxy chặn (403) thì không lưu gì.

### Tệp đính kèm

Nút kẹp giấy trong ô soạn (hoặc kéo thả, dán) đính kèm tối đa 5 tệp mỗi câu hỏi: 10 MB mỗi tệp, 20 MB tổng. Backend nhận loại tệp theo nội dung, không theo tên:

- **Tệp chữ** (UTF-8: `.txt`, `.csv`, `.md`, `.json`, code…, tối đa 2 MB): gửi lên provider như một khối chữ, proxy che như câu hỏi. Giao diện hiện tên gốc và link tải trả tệp gốc.
- **Ảnh** (PNG, JPEG, GIF, WebP): gửi nguyên (base64). Khi bật service vision, proxy đọc chữ trong ảnh và phủ placeholder lên dòng có dữ liệu phải che (xem mục Phát hiện, phần Ảnh); provider nhận ảnh đã che, giao diện vẫn hiện ảnh gốc. Ảnh chưa đọc chắc theo `allow_unscanned_files`. Không bật thì ảnh không được quét, như PDF.
- **PDF**: gửi nguyên (base64). Proxy **không** quét được nên dữ liệu trong đó không bị che; ô soạn hiện cảnh báo, và policy `allow_unscanned_files` quyết định phòng nào được gửi.
- Loại khác (Word, Excel, zip…) bị từ chối (415).

Mỗi tệp đi kèm một khối chữ `Tệp đính kèm: <tên>` để proxy che cả tên tệp; câu hỏi nằm sau các tệp. Bảng `attachments` lưu tên và tệp gốc cùng tên đã che và nội dung chữ đã che. Ở các lượt sau, backend gửi lại cả tệp của các câu cũ (giống lịch sử chữ), nên hội thoại có nhiều ảnh / PDF sẽ làm request lớn dần và có thể vượt giới hạn của provider. `event: dept.masked` chứa mọi khối chữ đã che của câu hỏi cuối (`texts`) theo đúng thứ tự backend dựng.

API (chỉ hội thoại của chính tài khoản, hội thoại của người khác trả 404): `GET /api/conversations`, `GET /api/conversations/<id>`, `DELETE /api/conversations/<id>`, `PUT /api/messages/<id>/bookmark`, `GET /api/attachments/<id>` (tệp chữ: bản đã che; ảnh / PDF: tệp gốc, đúng thứ đã gửi lên provider). Đổi tên tài khoản thì lịch sử đi theo; xoá tài khoản thì xoá luôn lịch sử. Chạy lại `data/seed.py` làm trống lịch sử chat.

`WEB_CHAT_RETENTION_DAYS` (mặc định `0` = giữ mãi): số ngày giữ hội thoại kể từ lần cập nhật cuối; backend xoá hội thoại quá hạn khi khởi động và mỗi giờ. Trong Docker Compose đặt bằng biến cùng tên trên máy host. Kết nối: `WEB_DATABASE_URL` hoặc `WEB_DATABASE_URL_FILE` (mặc định `backend/secrets/database.url`), `WEB_DB_POOL_SIZE` (10).

## Anthropic và OpenAI

Proxy chọn đích theo path. Phải tách prefix vì hai API trùng path (`/v1/models`).

| Bên | Client trỏ tới | Path được che | Trường được che |
|---|---|---|---|
| Anthropic | `base_url=http://proxy:8080` (Claude Code: `ANTHROPIC_BASE_URL`) | `/v1/messages`, `/v1/messages/count_tokens` | `system`, `messages` |
| OpenAI | `base_url=http://proxy:8080/openai/v1` | `/openai/v1/chat/completions` | `messages` |
| OpenAI | như trên | `/openai/v1/responses`, `/openai/v1/responses/input_tokens` | `instructions`, `input`, `prompt` |

Proxy bỏ credential của client (`x-api-key`, `Authorization`, `OpenAI-Organization`, `OpenAI-Project`) rồi gắn key tổ chức của bên tương ứng. Request có body gửi tới path không nằm trong bảng trên (embeddings, upload file, batch...) bị chặn 403 vì proxy không biết che chỗ nào, kể cả khi path đó có trong `allowed_paths`.

## Phát hiện

1. **Dictionary**: mọi giá trị ở cột nhạy cảm (`backend/data/catalog.json`) của schema `company`, kèm biến thể:
   - tiếng Việt: không dấu, không phân biệt hoa thường
   - tiếng Nhật: tên viết liền (`山田太郎`) hoặc cách bằng dấu cách full-width, romaji đảo họ tên (`Taro Yamada`), địa chỉ bỏ `〒`, số full-width (`０９０－…`)
   - kana: mọi giá trị có katakana thêm bản hiragana (`ヤマダ タロウ` → `やまだ たろう`) và bản katakana half-width (`ﾔﾏﾀﾞ ﾀﾛｳ`)
   - tên Nhật viết trộn: ghép chéo họ và tên giữa `full_name` (kanji) và `name_kana` (katakana / hiragana), ví dụ `山田たろう`, `やまだ太郎`, `ヤマダ太郎`; rule trong trace là `customers.full_name+name_kana`
   - SĐT dạng `+84…` / `+81…`, số tiền dạng `1.250.000.000` / `1,250,000,000`

   Tiếng Nhật viết liền nên `山田太郎さん` vẫn khớp. Sửa dữ liệu trong schema `company` (hoặc `catalog.json`) là proxy tự nạp lại (tối đa 2 giây).

   **Vì sao không đổi mọi chữ Nhật (cả kanji) sang hiragana rồi mới so?** Nghe thì đơn giản, nhưng kém an toàn hơn cách sinh biến thể từ DB:
   - Đổi kanji ra cách đọc cần bộ phân tích hình thái (MeCab, SudachiPy, pykakasi), và với tên người nó hay đọc sai: `中田` là なかた hay なかだ, `東` là あずま hay ひがし, `幸子` là さちこ hay ゆきこ. Đọc sai là không khớp với `name_kana`, tức là **lọt**, trong khi viết đúng kanji như trong DB thì hiện đã khớp thẳng với `full_name`.
   - Câu toàn hiragana mất ranh giới từ (tiếng Nhật không có dấu cách), nên tên khách trùng với một đoạn của câu thường và bị **che nhầm**: `この前だけど` → このまえだけど chứa まえだ (前田), `生やしている` → はやしている chứa はやし (林), `下等` → かとう trùng `加藤`.
   - Một chữ kanji thành 2–3 chữ hiragana nên phải ánh xạ ngược vị trí để che đúng chỗ trên câu gốc; proxy còn phải mang thêm thư viện và từ điển (hàng chục MB), trong khi hiện chỉ dùng thư viện chuẩn.
   - Không thêm được gì: DB đã lưu sẵn cả kanji, katakana và romaji của từng khách.

   Vì vậy proxy chỉ đổi katakana sang hiragana: mỗi ký tự đổi đúng thành một ký tự, không có cách đọc nào phải đoán. Việc đổi làm trên giá trị trong DB (sinh biến thể) chứ không làm trên prompt, nên vị trí che trên câu gốc không bị lệch. Test (trong `network/`): `uv run python -m unittest proxy.test_detector`.
2. **Pattern (regex)**: email, mã khách hàng (`KH007`, `KH-120`) và mã hợp đồng (`HD2026-001`, `HĐ2025-101`), SĐT Việt và Nhật, CCCD 12 số, My Number / CCCD đứng sau từ khoá (`マイナンバー`, `個人番号`, `CCCD`), số thẻ (kiểm Luhn), MST / `法人番号`, số tài khoản sau `STK` / `tài khoản` / `口座`, mã bưu điện `〒xxx-xxxx`, địa chỉ Việt (`số 25 đường X, P. Y, Q.1`, `56 Lê Lợi, Huế`, `thôn 3, xã X, huyện Y, Z`) và Nhật (`東京都港区六本木6-10-1`, `千代田区丸の内2-7-3`, kể cả 〒 đứng trước: một placeholder). Bắt cả dữ liệu không có trong schema `company`. Địa chỉ Việt không có từ khoá (đường / phường / quận...) thì tên đường phải có dấu, để không che nhầm `15 Pro Max, Plus`; địa chỉ không dấu, không từ khoá (`78 Bach Dang, Hai Chau`) chỉ được che nhờ dictionary hoặc NER.
3. **Ứng viên tên người** (`proxy/names.py`, nhãn `PERSON_NAME`): bắt cả tên không có trong data và tên rút gọn ("Hiển" của Nguyễn Chí Hiển). Không chấm điểm: mỗi ứng viên khớp đúng một rule, rule **chắc chắn** thì luôn che, rule **dự phòng** thì che khi chưa bật NER (fail closed); bật NER thì che khi NER cũng trả span tên người trùng chỗ đó, **kể cả dưới `ner_min_score`** (rule và model cùng thấy), NER không thấy gì thì không che. Ngưỡng `ner_min_score` chỉ áp cho span NER tự tìm mà không rule nào gợi ý; span dưới `NER_MIN_SCORE` của service (0.3) thì proxy không nhận được. Cụm không khớp rule nào thì chỉ NER bắt được.
   - chữ Latin (1–4 từ viết hoa liền nhau): `name_honorific` (chắc chắn) khi có xưng hô đứng trước (`anh`, `chị`, `khách`, `Mr.`…) hoặc từ đứng sau (`ơi`, `-san`); `name_vn` (chắc chắn) khi từ 2 từ, bắt đầu bằng họ Việt có dấu (`Nguyễn Chí Hiển`); `name_latin` (dự phòng) khi từ 2 từ, có dấu hoặc bắt đầu bằng họ Việt không dấu (`Nguyen Van Binh`). Đứng sau tên đường / số nhà (`đường Lê Lợi`, `56 Trần Hưng Đạo`) thì không phải ứng viên. Bỏ hẳn các cụm như `Hà Nội`, `Hà Lan`, `Trang chủ`.
   - chữ Nhật (kanji / katakana / hiragana đứng ngay trước kính ngữ `さん`, `様`, `氏`, `くん`… hoặc chức danh `部長`, `社長`…): `name_jp_honorific` (chắc chắn) với từ 2 kanji hoặc katakana + kính ngữ (`中村さん`, `ヤマダ様`); `name_jp_title` (dự phòng, vì `営業部長` cũng khớp) và `name_jp_short` (dự phòng: 1 kanji hoặc hiragana + kính ngữ, `林さん`). Bỏ `お客様`, `皆さん`, `仕様`, `カスタマー様`…

   Tên rút gọn trùng đúng một tên đầy đủ trong cùng request dùng chung placeholder (`Nguyễn Chí Hiển … Hiển ơi` → `[PERSON_NAME_1] … [PERSON_NAME_1] ơi`).
4. **NER** (service `network/ner`, model `fastino/gliner2.5-multi-v1`): bật khi đặt `PROXY_NER_URL`. Chạy trên toàn bộ phần chữ còn lại (đã thay giá trị đã che bằng placeholder, đúng như sẽ gửi đi), che span tên người / địa chỉ có confidence của model `>= ner_min_score`, kể cả tên không có ngữ cảnh (`太郎に送って`). Proxy cắt xưng hô / kính ngữ ở hai đầu span (`anh Hiển` → `Hiển`, `佐藤部長` → `佐藤`), bỏ span chạm vào placeholder, bỏ danh từ chung (`khách hàng`, `お客様`) và tên chữ Latin viết thường toàn bộ (NER hay nhận nhầm `self` trong code). Kết quả được cache theo sha256 của đoạn chữ (chỉ giữ vị trí, nhãn, điểm), nên lịch sử hội thoại gửi lại mỗi lượt không phải chạy model lại. NER lỗi, quá `PROXY_NER_TIMEOUT` hay trả sai định dạng thì request bị chặn (500). Không hỏi model nhãn tổ chức: tên công ty / sản phẩm (`Docker`, `Claude Code`) có khắp nơi trong prompt của IT. Test (không cần model): `uv run python -m unittest proxy.test_names`.

   Đã thử hai model trên câu tiếng Việt / Nhật: `gliner2.5-multi-v1` và `gliner2-privacy-filter-PII-multi` đều bắt được `anh Hiển`, `chị Lan`, `太郎`, `山田太郎`, nhưng bản `2.5-multi` bắt thêm địa chỉ (`25 Lý Thường Kiệt`, `東京都港区六本木1-1`) và không nhận nhầm `Hà Lan`. Model card của bản PII chỉ ghi 7 ngôn ngữ châu Âu. Khoảng 40–60 ms mỗi câu ngắn trên CPU (Apple Silicon). Chữ Nhật được tách thành từng ký tự, chữ Latin / tiếng Việt giữ nguyên từ (splitter `char` có sẵn của gliner2 cắt `Mở` thành `M` + `ở`).

5. **Ảnh** (`proxy/images.py`, service `network/vision`): bật khi đặt `PROXY_VISION_URL`. Mọi ảnh base64 trong các trường được che (`image` của Anthropic, `input_image` của Responses, `image_url` của Chat Completions, cả ảnh của các lượt cũ trong lịch sử) được quét và **che ngay trên ảnh** trước khi gửi:
   - Chuẩn bị ảnh trước khi quét (`POST /resize` của service, khoảng 0,1 s với ảnh 12 MP): ảnh lớn hơn mức model đích xử lý được **thu nhỏ** về đúng mức đó, vì provider đằng nào cũng thu nhỏ ảnh lớn hơn trước khi model đọc, quét phần dư chỉ tốn thời gian OCR / VLM. Mức của từng model nằm ở khoá `image` trong `proxy/models.json`: `patch` và `sizes` theo `detail` của khối ảnh (`{"max_edge": 2576, "max_patches": 4784}`: cạnh dài tối đa và số ô `ceil(w / patch) × ceil(h / patch)` tối đa); khối không ghi `detail` (Anthropic, hoặc OpenAI để mặc định) dùng `auto`. Giá trị hiện tại lấy từ tài liệu: Claude Opus 5.5 2576 px / 4784 ô 28 px, Claude Sonnet 4.6 1568 px / 1568 ô; GPT-5.5 `auto` = `original` 6000 px / 10.000 ô 32 px (gần như không thu nhỏ), `high` 2048 px / 2500 ô, `low` 512 px; GPT-5.4 mini `auto` = `high`. Model không có trong `models.json` (laptop gọi model khác) hoặc `detail` lạ thì không thu nhỏ. Ảnh có hướng EXIF được xoay thẳng, ảnh có phần trong suốt được phủ nền trắng (đúng như OCR / VLM đọc). **Proxy quét và gửi lên provider đúng ảnh đã chuẩn bị**, kể cả ảnh sạch, để ảnh gửi đi luôn là ảnh đã quét: chỉ thu nhỏ bản để quét mà vẫn gửi ảnh gốc thì chữ nhỏ OCR không đọc được ở bản thu nhỏ vẫn tới provider. JPEG ra JPEG chất lượng 95, còn lại ra PNG. Lỗi ở bước này: ảnh chưa kết luận. Lịch sử chat vẫn giữ ảnh gốc của người dùng.
   - OCR (`PP-OCRv6_small_det` + `PP-OCRv6_small_rec`) trả chữ, điểm và toạ độ của từng vùng chữ (thường là một dòng). Chữ của từng vùng qua đúng detector và policy ở trên (dictionary, regex, tên, NER), kể cả vùng điểm thấp.
   - VLM nội bộ `Qwen/Qwen3.5-2B` đọc lại ảnh khi OCR không thấy vùng chữ, có vùng rỗng / thiếu kết quả, một vùng có điểm dưới `ocr_min_score`, hoặc **có chữ Latin**. Lý do của điều kiện cuối: bộ chữ của `PP-OCRv6_small_rec` (cả `medium_rec` và `latin_PP-OCRv5_mobile_rec`) chỉ có 23 / 67 chữ thường có dấu tiếng Việt, thiếu ả ạ ầ ấ ậ ế ệ ị ọ ố ổ ộ ớ ờ ợ ụ ứ ừ ự…, nên OCR bỏ hoặc đổi chữ mà điểm vẫn cao (`Gặp chị Lan lúc 9 giờ` → `Gp ch Lan lúc 9 gi`, điểm 0,999) và tên lọt detector. VLM chép lại chữ (cho biết đọc được hết chưa: `legible`, có phải giấy tờ / thẻ / ảnh người không: `sensitive`); từng dòng của bản chép qua detector, dòng có dữ liệu được khớp với vùng OCR theo khung chữ (bỏ dấu, chữ thường, chỉ chữ và số; một dòng VLM có thể trùm nhiều vùng OCR).
   - Dữ liệu phải che (nhãn không thuộc `allow_labels`) được service phủ một ô trắng viền đen ghi placeholder (`[PHONE_1]`), **theo từ** khi biết chắc vị trí, rồi ảnh PNG đã che thay ảnh gốc trong body: `Gặp chị Lan lúc 9 giờ` thành `Gặp chị [PERSON_NAME_1] lúc 9 giờ`. Placeholder dùng chung với phần chữ của request: cùng số điện thoại trong câu hỏi và trong ảnh là cùng `[PHONE_1]`.
     - Vị trí từng từ: OCR trả khung từng mảnh chữ (`return_word_box`), service ghép thành từ (đoạn không có dấu cách) và nới khung tới **điểm giữa khoảng trống** với từ bên cạnh (đầu / cuối dòng: tới mép vùng), vì khung mảnh chỉ là ước lượng (thử thật: hụt 3–10 px, chữ bị OCR làm rơi như `ị` của `chị` nằm giữa hai khung). Một mảnh chứa nhiều từ (PaddleOCR có khi trả `Huy đông`, `' ý '`) được tách theo khoảng không có mực trên ảnh, rộng ít nhất 15% chiều cao dòng; không đủ khoảng thì các từ đó gộp lại (che rộng hơn, không che hụt).
     - Dữ liệu OCR đọc thấy: biết đúng ký tự nào trong dòng. Dữ liệu chỉ VLM thấy (chữ có dấu OCR đọc sai): dóng từng ký tự của giá trị sang chữ OCR theo khung chữ; chỉ che theo từ khi dóng được ký tự đầu, cuối và ít nhất `WORD_MATCH` (0.5) số ký tự, trong cùng một dòng OCR. Không thì che cả dòng.
     - Placeholder dài hơn chữ bị che (tên ngắn) thì phần còn lại của dòng được đẩy sang phải cho vừa (ảnh rộng thêm), không che lấn chữ bên cạnh; hai dòng chữ chồng nhau theo chiều dọc (hai cột cùng hàng) thì nới ô sang hai bên.
     - Kiểm tra lại: che theo từ xong, OCR đọc lại ảnh đã che (khoảng 0,2 s); dictionary / regex còn thấy dữ liệu, NER thấy một tên trùng hoặc lồng với chữ vừa phủ (phần còn lại của tên), hoặc OCR lỗi thì che lại cả dòng (`word_fallback`). Tên mới NER thấy trong phần chữ còn lại không tính: chạy thật, NER coi mẩu `Goi ch` còn lại là tên người. Lần kiểm tra này chỉ bằng OCR, nên không bắt được chữ có dấu OCR đọc sai.
   - **Chặn cả request** (403) khi: nhãn thuộc `block_labels` (không gọi VLM, không quét các ảnh sau), hoặc có dữ liệu phải che mà không che được: VLM thấy dữ liệu nhưng không khớp được dòng đó với vùng OCR nào (ví dụ OCR không thấy vùng chữ nào), vùng không có toạ độ, hoặc service lỗi khi che.
   - **Chưa kết luận**: VLM đọc không rõ hoặc thấy giấy tờ nhạy cảm, OCR / VLM lỗi, quá `PROXY_VISION_TIMEOUT` hay trả sai định dạng, service tắt VLM, ảnh không giải mã được hoặc là ảnh nhiều khung (GIF động). Ảnh chưa kết luận tính như tệp không quét được: `allow_unscanned_files` quyết định; phần dữ liệu đã tìm thấy vẫn được che trước khi gửi. Lỗi scanner không bao giờ được coi là ảnh sạch.

   Ảnh chưa che chỉ được gửi tới địa chỉ nội bộ: host của `PROXY_VISION_URL` phân giải ra IP công khai thì proxy không gửi (ảnh thành chưa kết luận). Kết quả OCR / VLM và ảnh đã che được cache trong RAM của proxy theo sha256 của ảnh, nên ảnh trong lịch sử không phải chạy model lại; lỗi không được cache. Chữ đọc từ ảnh không vào audit, trace hay log của proxy và service: audit có `images` (số ảnh sạch / đã che / bị chặn / chưa kết luận, số ô đã phủ theo từ / cả dòng (`covered`), lý do, số lần gọi OCR / VLM / redact / cache, thời gian, model) và `masked` gồm cả dữ liệu che trên ảnh; trace có span `images` và các phát hiện với trường kết thúc bằng `#ocr` / `#vlm` (`input[4].content[1]#ocr`). `masked` và số lần trong findings đếm theo chỗ trên ảnh: OCR và VLM cùng đọc thấy một giá trị ở cùng một dòng thì tính một lần, cùng giá trị ở hai dòng thì tính hai. Ngưỡng `ocr_min_score` (0.9), ngưỡng khớp dòng VLM với vùng OCR (`REGION_MATCH`, `LINE_COVER` = 0.6 trong `images.py`), `WORD_MATCH` (0.5) và khoảng trắng tối thiểu 15% chiều cao dòng là giá trị tạm, **chưa có benchmark** (xem `REPORT-NER-VLM.md`). Test (không cần model): `uv run python -m unittest proxy.test_images` (trong `network/`) và `uv run python -m unittest test_server` (trong `network/vision/`: tính kích thước, xoay, phần trong suốt).

Mỗi lớp chỉ thấy phần chữ chưa được lớp trước xử lý: giá trị đã che hay được `allow_labels` cho gửi nguyên văn không bị lớp sau quét lại (Sale gửi nguyên `Nguyễn Văn An` thì lớp tên không che lại thành `PERSON_NAME`).

Mỗi lần phát hiện được ghi lại cho trace: nhãn, phương pháp (`dictionary` / `regex` / `ner`), rule (`customers.full_name`, tên regex như `phone_vn`, `credit_card_luhn`, `name_latin`, `name_jp_honorific`, `name_honorific`, `name_jp_honorific`, hoặc tên model NER), confidence của model (`score`, chỉ với NER), placeholder, trường JSON chứa nó (`messages[0].content`) và khoá bản ghi với dictionary (`customers:KH001`). Không ghi giá trị gốc.

Mọi cách viết của cùng một bản ghi đều về cùng một placeholder (`山田 太郎`, `Yamada Taro`, `ヤマダ タロウ` → `[CUSTOMER_NAME_1]`), nên model vẫn hiểu dòng nào thuộc khách nào và placeholder giữ nguyên qua các lượt hội thoại. Thinking block (Anthropic) và reasoning item (OpenAI) không bị đụng tới vì có chữ ký / mã hoá. Ảnh, file, id, tên tool cũng được giữ nguyên; `arguments` của tool call và kết quả tool thì vẫn được che. Nếu detector lỗi thì request bị chặn, không gửi đi.

### Policy masking có version

Toàn bộ policy masking (policy phòng ban + ngưỡng trong `policy.json`, và ba file rule `regex.json`, `names.json`, `dictionary.json`) là **một bộ có version**, lưu trong Postgres, schema `policy` (`proxy/policy_store.py`; chỉ role của proxy đọc / ghi được). Mọi lớp che của proxy (dictionary, regex, ứng viên tên, NER, OCR / VLM trên ảnh) dùng chung bộ này, và mỗi request dùng đúng một version từ đầu tới cuối (chữ và ảnh không bao giờ lệch nhau). Version được ghi vào audit log (`policy_version`) và trace (span `policy`, mục "Policy áp dụng").

- Proxy nạp version đang kích hoạt lúc khởi động và giữ trong RAM; kho trống thì tự import `proxy/policy.json` + `proxy/rules/` thành v1. Không nạp được thì proxy không chạy.
- Version đã ghi không sửa, không xoá được (trigger chặn UPDATE / DELETE / TRUNCATE). Muốn đổi thì tạo version mới rồi kích hoạt; kích hoạt có hiệu lực trong khoảng 2 giây, không cần khởi động lại. Chỉ bộ hợp lệ mới ghi / kích hoạt được.
- Version đang kích hoạt bị hỏng (ví dụ sửa tay vào DB) hoặc Postgres không kết nối được thì mọi request bị chặn (500), không dùng tạm bản cũ.
- Sửa file trong `proxy/rules/` hay `proxy/policy.json` **chưa có hiệu lực** cho tới khi import:

```sh
cd network
uv run proxy/policy_store.py list                         # các version, * = đang kích hoạt
uv run proxy/policy_store.py export --out /tmp/policy     # lấy bản đang dùng ra 4 file để sửa
uv run proxy/policy_store.py import --from /tmp/policy --author it1 --note "thêm mã nhân viên" --activate
uv run proxy/policy_store.py activate 1 --author it1 --note "quay lại"   # quay lại version cũ
uv run proxy/policy_store.py show --section regex         # xem một phần của version đang dùng
# Docker: docker compose exec proxy python proxy/policy_store.py ...
```

`import` không có `--from` đọc `proxy/rules/` và `proxy/policy.json`. Nội dung trùng version mới nhất thì không tạo version mới. Admin xem bộ đang dùng, các version cũ và lịch sử kích hoạt ở trang **Trace request → Policy masking** (`/traces/policy`, chỉ xem). Test: `uv run python -m unittest proxy.test_policy_store`.

### Tuỳ chỉnh rule

Nguồn rule của detector nằm trong `network/proxy/rules/`; sửa xong thì import thành version mới (mục trên). Mỗi file có `_comment` giải thích các khoá.

| File | Lớp | Thêm / xoá gì |
|---|---|---|
| `regex.json` | Pattern | Mỗi mục một regex: `label`, `rule` (tên duy nhất, hiện trong trace), `pattern` (regex Python; trong JSON viết `\\d` thay cho `\d`), tuỳ chọn `ignore_case`, `check: "luhn"`, `canonical: "lower"`, `enabled: false` (tắt mà không xoá), `note`. Chạy theo thứ tự trong file, regex hẹp (có từ khoá) đặt trước regex rộng. Nhóm `(?P<v>...)` thì chỉ che phần đó. |
| `names.json` | Ứng viên tên | Họ Việt, xưng hô, từ đứng sau tên (`ơi`, `san`), từ chỉ địa danh, cụm không phải tên (`latin_stop`, `jp_stop`, `generic_stop`), kính ngữ / chức danh Nhật, trợ từ. Không có trọng số / điểm. |
| `dictionary.json` | Dictionary | Từ khoá tự thêm ngoài dữ liệu của schema `company`, ví dụ tên dự án nội bộ: `label`, `rule`, `values`. Mỗi giá trị được sinh biến thể như dữ liệu khách hàng (không dấu, hiragana…). Dữ liệu khách hàng / hợp đồng vẫn khai báo trong `backend/data/catalog.json`. |

Nhãn mới (ví dụ `EMPLOYEE_ID`, `PROJECT_NAME`) dùng được ngay trong `allow_labels` / `block_labels` của `policy.json`; không có trong hai danh sách đó thì bị che. File sai (JSON hỏng, regex không biên dịch được, thiếu khoá, `rule` trùng, nhãn không phải CHỮ_HOA, regex khớp chuỗi rỗng) thì `import` báo lỗi và không ghi gì. Thử nhanh trước khi import: `uv run proxy/detector.py "câu thử"` (lệnh này đọc thẳng `proxy/rules/`, không qua kho). Test: `uv run python -m unittest proxy.test_rules`.

## Policy phòng ban

Nằm trong phần `policy` của version đang kích hoạt (nguồn: `network/proxy/policy.json`, sửa xong import như mục Policy masking có version), mỗi phòng một bộ riêng. Backend lấy danh sách phòng ban từ proxy (`GET /internal/departments`), không đọc file.

- `allow_labels`: nhãn được gửi nguyên văn.
- `block_labels`: gặp nhãn này là chặn cả request (403), không gửi gì đi. Hiện mọi phòng để trống cả `allow_labels` lẫn `block_labels`: mọi dữ liệu phát hiện được đều bị che, không request nào bị chặn vì nhãn (vẫn chặn khi detector lỗi, path không được phép, tệp không quét được mà phòng không cho, hoặc dữ liệu trên ảnh không che được).
- `allow_unscanned_files`: `true` thì được gửi ảnh, PDF, tệp (base64 / URL / file id) mà proxy không quét được nên không che. Thiếu hoặc `false` thì request có tệp như vậy bị chặn (403), kể cả tệp nằm trong lịch sử. HR, IT, Sale đang để `true`, `default` để `false`. Tệp chữ đính kèm trên web không tính, vì được gửi như chữ và che như câu hỏi. Khi bật quét ảnh, ảnh đã đọc chắc (sạch hoặc đã che) cũng không tính; ảnh chưa kết luận thì vẫn tính. Phòng không được gửi tệp không quét được mà request có PDF / tệp khác thì proxy chặn luôn, không quét ảnh.
- `allowed_paths`: path phòng đó được gọi tới proxy (`/v1/...` là Anthropic, `/openai/v1/...` là OpenAI). Bỏ hết path của một bên là phòng đó không dùng được bên đó.
- Nhãn không nằm trong hai danh sách trên thì bị che. Phòng không có trong file dùng bộ `default`.
- `detection` (dùng chung mọi phòng): `ner_min_score` (0.5), ngưỡng confidence của model NER, và `ocr_min_score` (0.9, chưa có benchmark), điểm nhận dạng tối thiểu của mỗi vùng chữ OCR trước khi phải gọi VLM; xem mục Phát hiện. Giá trị sai hoặc khoá lạ (kể cả `name_mask_score` / `name_review_score` cũ) thì mọi request bị chặn (500). Confidence của từng phát hiện NER, số ứng viên tên che theo rule / che vì chưa bật NER / che vì NER cũng thấy / không che vì NER không thấy (`name_candidates`: `masked`, `masked_without_ner`, `masked_with_ner`, `rejected_by_ner`), số đoạn NER đã chạy / lấy từ cache (`ner`) có trong trace, để chỉnh ngưỡng.
- Tên người không có trong data mang nhãn `PERSON_NAME`, khác `CUSTOMER_NAME`: một phòng cho gửi `CUSTOMER_NAME` (tên khách trong data) thì `anh Hiển` vẫn bị che. Muốn cho gửi thì thêm `PERSON_NAME` vào `allow_labels`.

| Phòng | Gửi nguyên văn | Chặn cả request | Path |
|---|---|---|---|
| HR | (không) | (không) | Anthropic + OpenAI |
| IT | (không) | (không) | Anthropic + OpenAI |
| Sale | (không) | (không) | Anthropic + OpenAI |

Anthropic: messages, count_tokens, models. OpenAI: chat/completions, responses, models.

## Chặn gói cá nhân

- Laptop không giữ API key hay đăng nhập Anthropic / OpenAI nào, chỉ có device token do MDM cấp. Proxy mới giữ key của tổ chức.
- Token OAuth của gói Claude Pro/Max (`sk-ant-oat...`) → 403. API key riêng của Anthropic (`sk-ant-api...`) hay OpenAI (`sk-...`, `sk-proj-...`) → 403. Token lạ → 401. Máy có `status` khác `active` trong `devices.json` → 403 (thu hồi máy).
- Với Claude Code: MDM đẩy `mdm/claude-code-managed-settings.json` (đặt `ANTHROPIC_BASE_URL` về proxy, `apiKeyHelper` in ra device token). Không kèm `forceLoginMethod` / `forceLoginOrgUUID`, vì khi có hai key đó thì Claude Code chặn phiên dùng `apiKeyHelper`.
- Reverse proxy chỉ thấy traffic được gửi tới nó. Muốn chặn hẳn gói cá nhân thì phải chặn ở tầng mạng: laptop không được ra thẳng `claude.ai`, `claude.com`, `api.anthropic.com`, `anthropic.com`, `chatgpt.com`, `api.openai.com`; chỉ IP của proxy được gọi `api.anthropic.com` / `api.openai.com`. Trong Docker Compose phần này đã có (xem [Firewall](#firewall-chặn-trang-web)). Khi ở ngoài văn phòng thì dùng VPN always-on do MDM ép.
- Muốn dùng claude.ai bản Enterprise song song: cần thêm một forward proxy / SWG có TLS inspection, chèn header `anthropic-allowed-org-ids: <org-uuid>` (Tenant Restrictions). Tài khoản ngoài org nhận 403 `tenant_restriction_violation`.

## Firewall (chặn trang web)

Hai lớp đi cùng nhau:
- **Tầng mạng**: laptop nằm trong mạng `office` là `internal`, không có đường ra internet. Gọi thẳng `chatgpt.com` hay `api.openai.com` đều không tới, kể cả khi phần mềm trên máy bỏ qua cấu hình proxy.
- **Tầng ứng dụng** (`network/firewall/forward_proxy.py`): service `firewall` nằm ở `office`, `egress` và `ai`, là cửa duy nhất của laptop, cả khi ra web lẫn khi gọi AI. Laptop có `HTTP_PROXY` / `HTTPS_PROXY` = `http://firewall:3128` (`NO_PROXY` chỉ còn `backend` và localhost) và không cùng mạng với reverse proxy. Mỗi kết nối được xét theo `network/firewall/rules.json`: đích là reverse proxy (`proxy:8080`, nhóm `internal`) thì được chuyển tiếp nguyên request (body, stream SSE) để proxy xét token và prompt; gọi thẳng `api.anthropic.com` / `api.openai.com` hay AI ngoài thì bị chặn ngay ở firewall.

Muốn chặn thêm trang nào thì thêm tên miền vào một nhóm trong `block` (tên nhóm tuỳ ý, hiện trong log và trang báo chặn). Sửa file có hiệu lực ngay ở kết nối kế tiếp, không cần restart. Ví dụ dưới đây thêm nhóm `mang_xa_hoi` và mở riêng `status.openai.com` so với file mặc định:

```json
{
  "default": "allow",
  "allowed_ports": [80, 443],
  "block_ip_literals": true,
  "block_private_networks": true,
  "block": {
    "ai_phai_qua_proxy": ["anthropic.com", "claude.ai", "claude.com", "openai.com", "chatgpt.com"],
    "ai_ngoai_cong_ty": ["gemini.google.com", "perplexity.ai", "deepseek.com"],
    "mang_xa_hoi": ["facebook.com", "tiktok.com"]
  },
  "allow": {
    "trang_trang_thai": ["status.openai.com"]
  },
  "internal": {
    "reverse_proxy": ["proxy:8080"]
  }
}
```

- Tên miền khớp cả tên miền con: `openai.com` chặn luôn `api.openai.com`, `chat.openai.com`; `notopenai.com` không bị chặn.
- Luật khớp dài nhất thắng, bằng nhau thì chặn thắng. Ví dụ trên chặn `openai.com` nhưng vẫn mở `status.openai.com`.
- `default`: `allow` thì chỉ chặn những gì có trong `block`. `deny` thì chỉ cho những gì có trong `allow` (danh sách trắng).
- `allowed_ports`: cổng khác bị chặn.
- `internal`: đích nội bộ laptop được tới, ghi đúng `host:port` (không khớp tên miền con, cổng khác của cùng host vẫn theo luật thường). Xét trước mọi luật khác, không bị chặn vì cổng ngoài `allowed_ports` hay vì IP nội bộ. Chỉ dùng cho reverse proxy; triển khai thật với Claude Code (`ANTHROPIC_BASE_URL=https://ai-proxy.company.internal`) thì là `ai-proxy.company.internal:443`. Thiếu dòng này thì laptop không gọi được AI (fail closed).
- `block_ip_literals`: chặn gọi thẳng bằng địa chỉ IP (kể cả dạng `2130706433`), để không vượt được luật tên miền.
- `block_private_networks`: tên miền phân giải ra IP nội bộ / loopback / link-local thì chặn, để không dùng firewall đi vào backend, Postgres hay máy host (trừ đích trong `internal`).
- File thiếu hoặc lỗi thì chặn tất cả (fail closed) cho tới khi sửa xong.

Bị chặn thì firewall trả 403 kèm luật đã áp (curl: `CONNECT tunnel failed, response 403`). Mỗi kết nối ghi một dòng JSON vào `network/logs/firewall.jsonl`: thời gian, IP và tên máy gửi (reverse DNS, trong Docker là tên container, ví dụ `pii-detection-hr1-run-…`), phương thức, host, cổng, kết quả (`allowed` / `blocked` / `error`) và luật. Không ghi path hay query.

Test (trong `network/`, không cần internet): `uv run python -m unittest firewall.test_firewall`.

Giới hạn: firewall không giải mã HTTPS, chỉ thấy tên miền trong `CONNECT`. Nó không chặn được domain fronting (CONNECT tới tên được phép rồi gửi SNI / Host của trang bị chặn) và không xét nội dung trang. Luật hiện áp chung cho mọi phòng ban, vì firewall không biết máy nào thuộc phòng nào (chưa xác thực bằng device token). Request gọi AI của laptop tới proxy từ IP của firewall, nên `client_ip` trong audit log là IP firewall; máy gửi vẫn có trong `device_id` / `username` (theo device token) và IP thật của laptop nằm trong `firewall.jsonl`.

## Audit log

Mỗi request một dòng JSON trong `network/logs/audit.jsonl`: thời gian, nguồn (`source`: `device` cho laptop, `web` cho giao diện), tài khoản (`username`: với laptop tra `accounts.users` theo `device_id` của máy gửi, vì laptop không đăng nhập; với web là tài khoản đang đăng nhập do backend gửi kèm), máy (`device_id`, `null` với web), hội thoại (`conversation_id`: id trong lịch sử chat web, `null` với laptop), người, phòng ban, bên (`provider`: `anthropic` / `openai`), model, `masked` (nhãn → số lần che), `unscanned_files` (số ảnh / PDF / tệp gửi nguyên văn mà proxy chưa quét được, cả trong lịch sử), `images` (khi bật quét ảnh: kết quả và số lần gọi OCR / VLM, không có chữ đọc được), `allowed_unmasked` (nhãn phát hiện nhưng policy cho qua), `prompt_preview` (300 ký tự đầu, **bản đã che**), kết quả (`forwarded` / `dry_run` / `rejected` / `cancelled`) và lý do. Log không chứa token, và không chứa giá trị gốc nào ngoài các nhãn mà policy của phòng đó cho gửi nguyên văn (`allow_labels`, ví dụ tên khách với phòng Sale).

## Trace request (trang Traces)

Admin mở **Trace request** (`/traces`) trên web để xem mọi request đi qua proxy, cả từ web lẫn từ laptop, kiểu MLflow Tracing / [claude-tap](https://github.com/liaohch3/claude-tap). Trang chia thành các trang con, chọn ở thanh điều hướng: mục con dưới "Trace request" khi thanh điều hướng mở rộng, hoặc submenu hiện ra khi rê chuột vào biểu tượng lúc thu gọn:

| Trang con | Đường dẫn | Nội dung |
|---|---|---|
| Tổng quan | `/traces` | Ô số liệu kèm sparkline (tổng request, có dữ liệu nhạy cảm, bị chặn, token vào, token ra); **Request theo thời gian** (cột chồng: không phát hiện / có dữ liệu nhạy cảm / bị từ chối / bị chặn), **Token theo thời gian**, **Dữ liệu nhạy cảm theo loại** (chia theo từ điển / regex / NER), **Token theo nhóm** (model, phòng ban hoặc người dùng; 8 nhóm nhiều nhất, còn lại gộp vào "Khác"). |
| Request | `/traces/requests` | Bảng request mới nhất trước: thời gian, request id (trùng `request_id` trong audit log), họ tên và tên đăng nhập, phòng ban, nguồn, model, trạng thái, phương pháp đã phát hiện, số giá trị che / cho phép, nhãn làm request bị chặn, token vào / ra, thời lượng. Nút **Xuất JSONL**: tải trace đầy đủ theo bộ lọc (tối đa 200 trace mới nhất). Nút chuyển **Theo phiên / Từng request** ở đầu trang: mặc định xem theo phiên, từng request là `/traces/requests?view=list` (đường dẫn cũ `/traces/sessions` chuyển về `/traces/requests`). Theo phiên: request từ web gom theo hội thoại trong lịch sử chat (backend gửi id hội thoại cho proxy qua header `X-Conversation-Id`, proxy không gửi header này lên provider): mỗi hội thoại là một phiên, dù hai lượt cách nhau bao lâu. Request từ laptop (và trace cũ chưa có id hội thoại) gom các request liên tiếp của cùng người gửi (nguồn + tài khoản + thiết bị), cách nhau không quá 30 phút. Mỗi phiên có: thời điểm bắt đầu, thời lượng, số request, model, token (trạng thái và phát hiện xem ở từng request). Mở một phiên để xem lần lượt từng request, mỗi request ghi đủ ngày giờ. |
| Dữ liệu nhạy cảm | `/traces/sensitive` | Số request có dữ liệu nhạy cảm, số giá trị đã che / policy cho gửi, số request bị chặn; biểu đồ theo loại dữ liệu và theo phòng ban (chia theo phương pháp); bảng **theo rule** (`customers.full_name`, `phone_vn`…: số giá trị, số request), nút **Xem request** mở trang Request đã lọc theo loại + phương pháp đó. |
| Token | `/traces/tokens` | Token vào, ra, đọc cache, ghi cache, token trung bình mỗi request; **Token vào theo thời gian** (không cache / đọc cache / ghi cache), **Token ra theo thời gian**, **Token theo nhóm** (xem dạng bảng có cả cột cache). |

- Bộ lọc ở đầu trang dùng chung cho mọi trang con, lọc trước rồi mới tính biểu đồ / gom phiên: khoảng thời gian (1 giờ / 24 giờ / 7 ngày / 30 ngày / toàn bộ), kết quả, che dữ liệu (có che / bị chặn vì dữ liệu nhạy cảm / không phát hiện gì), phương pháp (từ điển / regex / NER), loại dữ liệu, phòng ban, nguồn, model, path. Ô tìm kiếm tìm theo id, tài khoản, path, model, câu hỏi (đã che); bật nút **tìm toàn văn** bên phải ô để tìm cả trong body request / response, công cụ và header đã lưu. Trang luôn tự tải lại mỗi 5 giây để bắt request mới (tạm dừng khi tab ẩn hoặc sau khi bấm "Tải thêm"; nút **Làm mới** tải lại ngay). Độ rộng mỗi cột thời gian tự chọn theo khoảng (tối đa 36 cột); mỗi biểu đồ có tooltip và nút xem dạng bảng.
- Token lấy từ `usage` mà provider trả về trong phản hồi (Messages: `message_start` / `message_delta`; Responses: `response.completed`; Chat Completions: `usage` của JSON hoặc chunk cuối khi client bật `stream_options.include_usage`). Token vào luôn gồm cả phần cache; đọc cache lấy từ `cache_read_input_tokens` (Anthropic) hoặc `*_tokens_details.cached_tokens` (OpenAI), ghi cache từ `cache_creation_input_tokens` (chỉ Anthropic). Request bị chặn hay lỗi không có usage thì để trống và không tính vào tổng; dry-run không gọi provider nên ghi 0.
- Bấm một request mở chi tiết; phím **j / k** chuyển sang request sau / trước trong danh sách đang xem (bảng Request hoặc một phiên), **Esc** đóng. Bên trái: thông tin người gửi, token (kèm cache), các bước xử lý dạng graph (xác thực → policy → phát hiện & che → chờ provider → trả phản hồi / dry-run; mũi tên = chạy sau, khung "Song song" = các bước chồng thời gian, bước con nằm trong bước cha) với thuộc tính của từng bước. Bước phát hiện & che có các bước con: nạp rule & từ điển → từ điển → regex → NER (khi bật) → ứng viên tên & gộp kết quả; mỗi lớp chạy lần lượt trên từng đoạn chữ nên thời gian là tổng qua mọi đoạn. Bước quét ảnh (khi có ảnh) cũng có bước con, cộng qua mọi ảnh: OCR → các lớp detector trên chữ đọc từ ảnh (NER ở đây chỉ tính chữ trên ảnh, NER của bước phát hiện & che chỉ tính chữ của request) → VLM → che trên ảnh → kiểm tra lại ảnh đã che (OCR + detector + NER, thuộc tính tách thời gian từng phần). Hiện proxy chạy mọi bước nối tiếp nên graph là một chuỗi; nhánh song song chỉ hiện khi hai bước thật sự chồng thời gian. Các tab:
  - **Hội thoại**: system + các lượt + câu trả lời ghép từ SSE, kể cả lời gọi công cụ (`tool_use`, `tool_calls`, `function_call`) và kết quả công cụ; placeholder tô màu theo phương pháp phát hiện. Nút chọn cách hiển thị (trình duyệt nhớ lựa chọn): **Plain** (chữ nguyên văn), **Markdown** (dựng tiêu đề, danh sách, bảng, code; không chạy HTML và không tải ảnh từ ngoài, placeholder vẫn được tô) và **JSON** (đúng phần JSON của từng lượt trong body request; câu trả lời là body JSON của provider, hoặc phần ghép từ luồng SSE).
  - **So sánh**: diff có cấu trúc với request trước của cùng người gửi tới cùng path (như "Structural diff" của claude-tap): tham số đổi (model, `max_tokens`…), system prompt (tô từng từ thêm / bỏ; tiếng Nhật theo từng ký tự), tin nhắn (số tin nhắn giống nhau ở đầu, tin nhắn thêm / bỏ / sửa), công cụ thêm / bỏ / đổi, token vào trước → sau. Nút mở request trước đó.
  - **Công cụ**: các công cụ khai báo trong request (tên, mô tả, schema tham số; công cụ có sẵn như `web_search` được đánh dấu).
  - **Phát hiện**: placeholder, loại, phương pháp, rule, xử lý (đã che / policy cho gửi / bị chặn), số lần, vị trí, policy của phòng.
  - **Request**: header client gửi tới proxy, header + URL proxy gửi lên provider, body đã che. **Response**: header và body proxy trả cho client, luồng SSE tách thành từng event.
- Nút trên đầu ngăn chi tiết: sao chép **cURL** (gửi lại đúng request đã lên provider với body đã che; key không có trong trace nên thay bằng `$ANTHROPIC_API_KEY` / `$OPENAI_API_KEY`, request không tới provider thì gửi lại proxy với `$PROXY_URL` + `$DEVICE_TOKEN`; ảnh / tệp base64 đã bị rút gọn nên không gửi lại được nguyên vẹn), sao chép JSON body request, tải trace (JSON).

Trace nằm trong `network/logs/traces.db` (`network/proxy/traces.py`), giữ 2000 request mới nhất. Proxy chỉ trả trace qua `GET /internal/traces` cho service token kèm tài khoản admin; backend chuyển tiếp qua `/api/traces` (cũng chỉ admin). Trace không chứa token, key hay cookie (thay bằng `***`), không chứa body gốc: body request là bản đã che, đúng thứ gửi lên provider; request bị chặn sau khi quét thì lưu bản che hết mọi nhãn (kể cả nhãn policy cho gửi nguyên văn). Base64 của ảnh / tệp được rút gọn, body quá 512 KB bị cắt (proxy vẫn giữ 64 KB cuối của phản hồi để đọc usage). `traces.db` của bản cũ được tự thêm cột token / cache / phát hiện và tính lại từ trace đã lưu ngay lần đầu proxy mới mở nó (`PRAGMA user_version`). Tìm toàn văn quét cả nội dung đã lưu (tối đa 2000 trace, mỗi body tới 512 KB) nên chậm hơn tìm thường; chữ không phải ASCII trong phản hồi mà provider gửi dạng `\uXXXX` sẽ không khớp. Như audit log, trace vẫn chứa những giá trị mà policy của phòng cho gửi nguyên văn trong request đã chuyển tiếp, và câu trả lời của model.

## Giới hạn

- Firewall chỉ có trong môi trường Docker Compose (mạng `internal` + service `firewall`). Chạy bằng uv trên máy thật thì laptop vẫn gọi thẳng được `api.anthropic.com` / `claude.ai`; thực tế còn phải chặn ở firewall của công ty / MDM, và proxy phải chạy HTTPS.
- Tên viết thường không có ngữ cảnh (`gửi cho hiển`) lọt: không phải ứng viên của regex, và NER cũng không bắt (đã thử). Tên tiếng Việt / romaji một từ không có xưng hô (`Hiển gọi chưa?`, `hôm nay Lan gửi`), tên Tây không có xưng hô (`Michael Johnson`) và tên Nhật không có kính ngữ chỉ NER bắt được. Không bật NER thì các trường hợp này lọt. Ngược lại, xưng hô đứng trước một từ viết hoa luôn bị coi là tên, kể cả khi NER bật (`em Google giúp` → che `Google`).
- Regex tên bắt dư: tên đường mang tên người không có `đường` / số nhà đứng trước (`Trần Hưng Đạo`), tên công ty hai từ có họ Việt, quận / huyện (`Hoàn Kiếm`, khi chưa bật NER) có thể bị che thành `PERSON_NAME`. Tên nhân viên cũng bị che như tên khách.
- Số tiền viết "1,25 tỷ" lọt.
- File đính kèm dạng PDF không được quét; ảnh qua URL / file id cũng vậy. Chỉ chặn được theo phòng ban (`allow_unscanned_files`). Word / Excel chưa được đọc thành chữ nên web từ chối.
- Quét ảnh chỉ dựa vào chữ: khuôn mặt, chữ ký, con dấu không có nhãn nào, chỉ VLM có thể báo `sensitive`. OCR đọc sai chữ số (`0`/`O`, `1`/`l`) hay mất dấu tiếng Việt thì regex / dictionary có thể trượt; một dòng OCR bỏ sót hoàn toàn vẫn có thể đi kèm các vùng điểm cao. Che theo từ chỉ khi biết chắc vị trí; không thì cả dòng mất. Chữ OCR đọc sai vẫn qua detector, nên có thể che thừa: chạy thật với NER, `Lch hn ngày mai` (OCR của `Lịch hẹn ngày mai`) bị coi là tên người. Lần kiểm tra lại sau khi che theo từ chỉ dùng OCR. Chữ Nhật viết liền nên một "từ" là cả đoạn giữa hai khoảng trắng. Ảnh chỉ có chữ Nhật mà OCR đọc sai (điểm vẫn cao) không qua VLM. `ocr_min_score` và tỷ lệ gọi VLM chưa được đo trên một bộ ảnh của dự án; mới thử vài ảnh giả trên Mac (Apple Silicon): OCR khoảng 0,2 s, Qwen3.5-2B khoảng 2,5–6 s trên GPU (`mps`), 54 s trên CPU, service dùng khoảng 4 GB RAM.
- NER chạy trên mọi đoạn chữ mới của request (lịch sử đã có trong cache thì bỏ qua). Context dài (Claude Code gửi cả file, kết quả tool) sẽ chậm; chưa có giới hạn ký tự theo phòng ban hay bộ lọc trước NER. Service NER trả 413 khi một request quá `NER_MAX_CHARS`, và proxy chặn request đó.
- Câu trả lời trả về vẫn chứa placeholder, proxy không đổi ngược lại thành giá trị thật.
- Placeholder được đánh số theo thứ tự xuất hiện trong từng request, nên chỉ nhất quán giữa các lượt khi client gửi lại toàn bộ hội thoại (như `client/chat.py` và web backend). Đổi `allow_labels` của phòng ban giữa chừng có thể làm số của câu cũ khác với bản đã che đã lưu trong lịch sử web. Nếu dùng hội thoại lưu phía OpenAI (`previous_response_id`, `conversation`) thì `[CUSTOMER_NAME_1]` ở lượt mới có thể là người khác với lượt trước.
- Phần tóm tắt trong reasoning item của OpenAI được gửi lại nguyên văn (giống thinking block của Anthropic).
- `mdm/tokens.local.json` chỉ có để demo. Thực tế mỗi máy chỉ giữ token của chính nó.
