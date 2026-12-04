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
docker-compose.yml       môi trường cách ly: proxy, firewall, backend, frontend + 11 laptop giả lập

network/                 proxy và firewall, chỉ dùng thư viện chuẩn; là phần duy nhất ra được internet (chỉ proxy giữ key tổ chức)
  proxy/reverse_proxy.py   reverse proxy: xác thực, policy, che, đổi key, audit log
  proxy/detector.py        bộ phát hiện + che
  proxy/policy.json        bộ policy riêng cho từng phòng ban
  proxy/models.json        model của giao diện web và các mức effort
  firewall/forward_proxy.py  firewall: lối ra web duy nhất của laptop, chặn trang web theo tên miền
  firewall/rules.json      luật chặn / cho phép trang web
  .env.example             mẫu file .env chứa key tổ chức
  logs/audit.jsonl         audit log
  logs/firewall.jsonl      log của firewall: máy nào mở / bị chặn trang nào
  Dockerfile, pyproject.toml

backend/                 web API, dữ liệu, MDM giả lập, laptop giả lập (proxy chỉ đọc data/ và mdm/devices.json)
  web/app.py               web API: đăng nhập, quản lý người dùng, chat (gọi proxy qua HTTP, không giữ key)
  web/auth.py              schema bảng users, băm / kiểm tra mật khẩu
  data/seed.py             tạo mock data: company.db (SQLite) + customers.csv + contracts.csv + bảng users
  data/catalog.json        cột nào nhạy cảm, gắn nhãn gì
  mdm/enroll.py            đăng ký 11 laptop, cấp device token + service token của web -> devices.json (chỉ lưu hash)
  mdm/claude-code-managed-settings.json   mẫu cấu hình MDM đẩy xuống máy cho Claude Code
  client/chat.py           chatbot trên laptop (mặc định OpenAI; --provider anthropic để dùng Claude)
  client/check_isolation.py  kiểm tra máy chỉ ra ngoài được qua proxy (AI) và firewall (web)
  Dockerfile               image dùng chung cho init, backend và laptop

frontend/                giao diện React + Material UI Core; Dockerfile build rồi phục vụ bằng nginx
```

## Dữ liệu

| Nơi | Khách Việt | Khách Nhật | Hợp đồng |
|---|---|---|---|
| `company.db` | KH001–KH006 | KH011–KH013 | HD2026-001..008 |
| CSV | KH007–KH010 | KH014–KH015 | HD2025-101..105 |

Cột `nationality` (VN/JP). Khách Nhật có thêm `name_latin` (romaji) và `name_kana` (katakana); `national_id` là My Number; SĐT dạng `090-xxxx-xxxx` / `03-xxxx-xxxx`; địa chỉ có `〒`; `tax_code` là 法人番号 13 số.

Nhạy cảm (bị che): tên khách (mọi cách viết), email, SĐT, CCCD/My Number, địa chỉ, giá trị hợp đồng, số tài khoản, mã số thuế.
Không nhạy cảm (gửi bình thường): mã KH/HĐ, quốc tịch, thành phố, phân khúc, sản phẩm, ngày, trạng thái, nhân viên phụ trách.

### Tài khoản đăng nhập (bảng `users` trong `company.db`)

| Tài khoản | Phòng | Quyền |
|---|---|---|
| `hr1`, `hr2` | HR | user |
| `it1` | IT | **admin** |
| `it2`..`it5` | IT | user |
| `sales1`..`sales4` | Sale | user |

Cột: `username`, `password_hash`, `role` (`user` / `admin`, có ràng buộc CHECK), `department` (trùng tên phòng trong `policy.json`), `full_name`, `device_id` (laptop MDM của người đó). Mật khẩu mặc định của mọi tài khoản là `password`, chỉ lưu hash PBKDF2-SHA256 có salt riêng. Chạy lại `data/seed.py` sẽ đặt lại toàn bộ mật khẩu về mặc định. Bảng này không nằm trong `catalog.json`, và `/sql` trong chatbot không đọc được bảng này, nên hash mật khẩu không bao giờ bị gửi lên AI.

## Chạy trên máy (uv)

Cần [uv](https://docs.astral.sh/uv/) và Node.js >= 22.12 (cho giao diện). Mỗi phần một terminal.

```sh
# Lần đầu: dữ liệu mẫu, device token cho laptop, service token cho web backend
cd backend
uv run data/seed.py
uv run mdm/enroll.py

# Terminal 1: proxy (cổng 8080). Key tổ chức trong network/.env (đã nằm trong .gitignore, không commit).
# Thiếu key của bên nào -> bên đó chạy DRY-RUN (không gửi gì ra ngoài, trả về nội dung đã che)
cd network
cp .env.example .env             # rồi điền ORG_OPENAI_API_KEY / ORG_ANTHROPIC_API_KEY
uv run proxy                     # hoặc thử không key: PROXY_DRY_RUN=1 ORG_OPENAI_API_KEY=demo-only uv run proxy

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
docker compose run --rm init              # 1 lần: tạo company.db nếu chưa có + cấp device token, service token web
docker compose up -d                      # proxy + firewall + backend + frontend; giao diện ở http://127.0.0.1:3000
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
| `proxy` | `egress` + `office` | key tổ chức (`network/.env`), `devices.json` (chỉ hash), `policy.json`, `models.json`, data (chỉ đọc) |
| `firewall` | `egress` + `office` | `firewall/rules.json` (chỉ đọc); không giữ key hay token nào |
| `backend` | `office` + `web` | service token (`backend/mdm/tokens/web.token`), data (ghi được, để quản lý tài khoản); không có key tổ chức |
| `frontend` | `web` + `public` | chỉ file tĩnh đã build; cổng 127.0.0.1:3000 trên host |
| `hr1`..`hr2`, `it1`..`it5`, `sales1`..`sales4` (mỗi người một laptop, tên = tài khoản) | chỉ `office`, ra web qua `firewall` (`HTTP_PROXY` / `HTTPS_PROXY`) | chỉ token của chính máy đó (`backend/mdm/tokens/<máy>.token`), data (chỉ đọc) cho `/sql`, `/csv` |
| `init` | không có mạng | ghi `company.db` (nếu chưa có), `devices.json`, token |

Mạng `office` và `web` là `internal`: không có internet. Laptop chỉ gọi được `proxy` (AI) và `firewall` (web), backend chỉ dùng `proxy` (frontend không thấy proxy). `public` chỉ để mở cổng 3000 cho trình duyệt trên host. Đây là lớp chặn ở tầng mạng mà phần "Chặn gói cá nhân" bên dưới nói tới. Ba phòng chung một mạng: proxy biết phòng ban qua device token chứ không qua IP, và audit log ghi tài khoản (`username`) của máy gửi prompt. Sửa `policy.json` hay `devices.json` trên host là proxy thấy ngay; nếu editor thay file mới (đổi inode) mà proxy không thấy thay đổi thì `docker compose restart proxy`.

Thử riêng bộ detector (trong `network/`): `uv run proxy/detector.py "Gọi anh Nguyen Van An số 0912 345 678"`

Proxy tự đọc `network/.env` khi khởi động; biến đặt sẵn trong shell được ưu tiên hơn `.env` (ví dụ `ORG_OPENAI_API_KEY=... uv run proxy`). Biến môi trường của proxy: `PROXY_HOST` (mặc định 127.0.0.1), `PROXY_PORT` (8080), `PROXY_DATA_DIR` (mặc định `../backend/data`), `PROXY_DEVICES_FILE` (mặc định `../backend/mdm/devices.json`), `PROXY_AUDIT_LOG` (mặc định `network/logs/audit.jsonl`), `ORG_ANTHROPIC_API_KEY`, `ORG_OPENAI_API_KEY`, `PROXY_UPSTREAM` (Anthropic, mặc định `https://api.anthropic.com`), `PROXY_OPENAI_UPSTREAM` (mặc định `https://api.openai.com`), `PROXY_DRY_RUN=1` (ép cả hai bên chạy dry-run).

## Web backend và proxy

Backend không giữ key Anthropic / OpenAI nào. Mỗi lượt chat trên web, backend kiểm tra phiên đăng nhập rồi gọi proxy qua HTTP bằng service token (`backend/mdm/tokens/web.token`, `devices.json` chỉ lưu hash trong `services`) kèm header `X-Auth-User` là tài khoản đang đăng nhập. Proxy tra bảng `users` để lấy phòng ban, áp policy, che, ghi audit, bỏ `X-Auth-User` rồi mới gửi lên provider. Tài khoản không tồn tại → 403, thiếu `X-Auth-User` → 401. Danh sách model do proxy quyết định: backend gọi `GET /internal/models` (chỉ service token, kèm `X-Auth-User`) rồi chuyển nguyên kết quả cho giao diện. Proxy đọc `network/proxy/models.json` và đánh dấu một model là dùng được khi bên đó có key tổ chức, phòng ban của tài khoản được gọi path chat của bên đó trong `policy.json`, và provider xác nhận model còn tồn tại. Key không rời proxy. Sửa `models.json` có hiệu lực ngay ở request kế tiếp. Phiên đăng nhập lưu trong bộ nhớ backend, hết khi backend khởi động lại.

## Anthropic và OpenAI

Proxy chọn đích theo path. Phải tách prefix vì hai API trùng path (`/v1/models`).

| Bên | Client trỏ tới | Path được che | Trường được che |
|---|---|---|---|
| Anthropic | `base_url=http://proxy:8080` (Claude Code: `ANTHROPIC_BASE_URL`) | `/v1/messages`, `/v1/messages/count_tokens` | `system`, `messages` |
| OpenAI | `base_url=http://proxy:8080/openai/v1` | `/openai/v1/chat/completions` | `messages` |
| OpenAI | như trên | `/openai/v1/responses`, `/openai/v1/responses/input_tokens` | `instructions`, `input`, `prompt` |

Proxy bỏ credential của client (`x-api-key`, `Authorization`, `OpenAI-Organization`, `OpenAI-Project`) rồi gắn key tổ chức của bên tương ứng. Request có body gửi tới path không nằm trong bảng trên (embeddings, upload file, batch...) bị chặn 403 vì proxy không biết che chỗ nào, kể cả khi path đó có trong `allowed_paths`.

## Phát hiện

1. **Dictionary**: mọi giá trị ở cột nhạy cảm trong DB và CSV, kèm biến thể:
   - tiếng Việt: không dấu, không phân biệt hoa thường
   - tiếng Nhật: tên viết liền (`山田太郎`) hoặc cách bằng dấu cách full-width, romaji đảo họ tên (`Taro Yamada`), địa chỉ bỏ `〒`, số full-width (`０９０－…`)
   - SĐT dạng `+84…` / `+81…`, số tiền dạng `1.250.000.000` / `1,250,000,000`

   Tiếng Nhật viết liền nên `山田太郎さん` vẫn khớp. Sửa DB/CSV là proxy tự nạp lại.
2. **Pattern**: email, SĐT Việt và Nhật, CCCD 12 số, My Number / CCCD đứng sau từ khoá (`マイナンバー`, `個人番号`, `CCCD`), số thẻ (kiểm Luhn), MST / `法人番号`, số tài khoản sau `STK` / `tài khoản` / `口座`, mã bưu điện `〒xxx-xxxx`. Bắt cả dữ liệu không có trong DB/CSV.

Mọi cách viết của cùng một bản ghi đều về cùng một placeholder (`山田 太郎`, `Yamada Taro`, `ヤマダ タロウ` → `[CUSTOMER_NAME_1]`), nên model vẫn hiểu dòng nào thuộc khách nào và placeholder giữ nguyên qua các lượt hội thoại. Thinking block (Anthropic) và reasoning item (OpenAI) không bị đụng tới vì có chữ ký / mã hoá. Ảnh, file, id, tên tool cũng được giữ nguyên; `arguments` của tool call và kết quả tool thì vẫn được che. Nếu detector lỗi thì request bị chặn, không gửi đi.

## Policy phòng ban

`network/proxy/policy.json`, mỗi phòng một bộ riêng. Sửa file có hiệu lực ngay.

- `allow_labels`: nhãn được gửi nguyên văn.
- `block_labels`: gặp nhãn này là chặn cả request (403), không gửi gì đi.
- `allowed_paths`: path phòng đó được gọi tới proxy (`/v1/...` là Anthropic, `/openai/v1/...` là OpenAI). Bỏ hết path của một bên là phòng đó không dùng được bên đó.
- Nhãn không nằm trong hai danh sách trên thì bị che. Phòng không có trong file dùng bộ `default`.

| Phòng | Gửi nguyên văn | Chặn cả request | Path |
|---|---|---|---|
| HR | (không) | `BANK_ACCOUNT`, `CREDIT_CARD`, `CONTRACT_VALUE` | Anthropic + OpenAI |
| IT | (không) | (không) | Anthropic + OpenAI |
| Sale | `CUSTOMER_NAME`, `EMAIL`, `PHONE` | `NATIONAL_ID`, `CREDIT_CARD` | Anthropic + OpenAI |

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
- **Tầng ứng dụng** (`network/firewall/forward_proxy.py`): service `firewall` nằm ở cả `office` và `egress`, là lối ra web duy nhất của laptop. Laptop có `HTTP_PROXY` / `HTTPS_PROXY` = `http://firewall:3128`; `NO_PROXY` gồm `proxy` nên gọi AI vẫn đi thẳng tới reverse proxy. Mỗi kết nối được xét theo `network/firewall/rules.json`.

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
  }
}
```

- Tên miền khớp cả tên miền con: `openai.com` chặn luôn `api.openai.com`, `chat.openai.com`; `notopenai.com` không bị chặn.
- Luật khớp dài nhất thắng, bằng nhau thì chặn thắng. Ví dụ trên chặn `openai.com` nhưng vẫn mở `status.openai.com`.
- `default`: `allow` thì chỉ chặn những gì có trong `block`. `deny` thì chỉ cho những gì có trong `allow` (danh sách trắng).
- `allowed_ports`: cổng khác bị chặn.
- `block_ip_literals`: chặn gọi thẳng bằng địa chỉ IP (kể cả dạng `2130706433`), để không vượt được luật tên miền.
- `block_private_networks`: tên miền phân giải ra IP nội bộ / loopback / link-local thì chặn, để không dùng firewall đi vào proxy, backend hay máy host.
- File thiếu hoặc lỗi thì chặn tất cả (fail closed) cho tới khi sửa xong.

Bị chặn thì firewall trả 403 kèm luật đã áp (curl: `CONNECT tunnel failed, response 403`). Mỗi kết nối ghi một dòng JSON vào `network/logs/firewall.jsonl`: thời gian, IP và tên máy gửi (reverse DNS, trong Docker là tên container, ví dụ `pii-detection-hr1-run-…`), phương thức, host, cổng, kết quả (`allowed` / `blocked` / `error`) và luật. Không ghi path hay query.

Test (trong `network/`, không cần internet): `uv run python -m unittest firewall.test_firewall`.

Giới hạn: firewall không giải mã HTTPS, chỉ thấy tên miền trong `CONNECT`. Nó không chặn được domain fronting (CONNECT tới tên được phép rồi gửi SNI / Host của trang bị chặn) và không xét nội dung trang. Luật hiện áp chung cho mọi phòng ban, vì firewall không biết máy nào thuộc phòng nào (chưa xác thực bằng device token).

## Audit log

Mỗi request một dòng JSON trong `network/logs/audit.jsonl`: thời gian, nguồn (`source`: `device` cho laptop, `web` cho giao diện), tài khoản (`username`: với laptop tra bảng `users` theo `device_id` của máy gửi, vì laptop không đăng nhập; với web là tài khoản đang đăng nhập do backend gửi kèm), máy (`device_id`, `null` với web), người, phòng ban, bên (`provider`: `anthropic` / `openai`), model, `masked` (nhãn → số lần che), `allowed_unmasked` (nhãn phát hiện nhưng policy cho qua), `prompt_preview` (300 ký tự đầu, **bản đã che**), kết quả (`forwarded` / `dry_run` / `rejected` / `cancelled`) và lý do. Log không chứa token, và không chứa giá trị gốc nào ngoài các nhãn mà policy của phòng đó cho gửi nguyên văn (`allow_labels`, ví dụ tên khách với phòng Sale).

## Giới hạn

- Firewall chỉ có trong môi trường Docker Compose (mạng `internal` + service `firewall`). Chạy bằng uv trên máy thật thì laptop vẫn gọi thẳng được `api.anthropic.com` / `claude.ai`; thực tế còn phải chặn ở firewall của công ty / MDM, và proxy phải chạy HTTPS.
- Dictionary chỉ khớp nguyên chuỗi: "chị Trang", "anh An", chỉ họ hoặc chỉ tên kiểu Nhật (`山田さん`, `ハナコさん`), hiragana (`やまだ たろう`), hay số tiền viết "1,25 tỷ" sẽ lọt. Pattern chỉ bù được email/SĐT/số giấy tờ. Tên người Nhật không có trong DB/CSV (ví dụ `中村さん`) không bị phát hiện.
- File đính kèm dạng PDF/ảnh (base64) không được quét.
- Câu trả lời trả về vẫn chứa placeholder, proxy không đổi ngược lại thành giá trị thật.
- Placeholder được đánh số theo thứ tự xuất hiện trong từng request, nên chỉ nhất quán giữa các lượt khi client gửi lại toàn bộ hội thoại (như `client/chat.py`). Nếu dùng hội thoại lưu phía OpenAI (`previous_response_id`, `conversation`) thì `[CUSTOMER_NAME_1]` ở lượt mới có thể là người khác với lượt trước.
- Phần tóm tắt trong reasoning item của OpenAI được gửi lại nguyên văn (giống thinking block của Anthropic).
- `mdm/tokens.local.json` chỉ có để demo. Thực tế mỗi máy chỉ giữ token của chính nó.
