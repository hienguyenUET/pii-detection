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

```
docker-compose.yml       môi trường cách ly: proxy + 3 laptop giả (HR, IT, Sale) chung một mạng không có internet
frontend/                web UI React + Material UI Core
backend/                 toàn bộ phần Python, các đường dẫn bên dưới tính từ đây:

data/seed.py             tạo mock data: company.db (SQLite) + customers.csv + contracts.csv + bảng users
web/auth.py              schema bảng users, băm / kiểm tra mật khẩu
web/app.py               đăng nhập, quản lý người dùng và chatbot web dùng chung proxy
data/catalog.json        cột nào nhạy cảm, gắn nhãn gì
mdm/enroll.py            đăng ký 11 laptop, cấp device token -> devices.json (chỉ lưu hash)
mdm/claude-code-managed-settings.json   mẫu cấu hình MDM đẩy xuống máy cho Claude Code
proxy/reverse_proxy.py   reverse proxy (stdlib)
proxy/detector.py        bộ phát hiện + che
proxy/policy.json        bộ policy riêng cho từng phòng ban
client/chat.py           chatbot trên laptop (mặc định OpenAI; --provider anthropic để dùng Claude)
client/check_isolation.py  kiểm tra máy client chỉ ra ngoài được qua proxy
pyproject.toml, uv.lock  môi trường uv: SDK anthropic + openai cho client (proxy chỉ dùng thư viện chuẩn)
.env.example             mẫu file .env chứa key tổ chức cho proxy
Dockerfile               image dùng chung cho init, proxy và client
logs/audit.jsonl         audit log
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

## Chạy giao diện web

Từ thư mục gốc, build giao diện rồi khởi động backend. Lệnh `uv run backend` tự bật web khi lắng nghe trên loopback. Dữ liệu mẫu có sẵn trong `backend/data/company.db`.

```sh
cd frontend
npm ci
npm run build
cd ../backend
PROXY_DRY_RUN=1 ORG_OPENAI_API_KEY=demo-only uv run backend
```

Mở [http://127.0.0.1:8080/login](http://127.0.0.1:8080/login). Bản demo dùng `it1` / `password` cho quản trị viên và `hr1` / `password` cho người dùng thường, nếu mật khẩu chưa được thay đổi. `demo-only` bật lựa chọn OpenAI khi thử với `PROXY_DRY_RUN=1`. Để chạy thật, cấu hình API key của tổ chức trong `backend/.env` rồi chạy `uv run backend`. Xem [hướng dẫn frontend](frontend/README.md) để chạy Vite và xem bảng effort theo model.

## Chạy trên máy (uv)

Cần [uv](https://docs.astral.sh/uv/). Mọi lệnh chạy trong `backend/`. `uv sync` tạo `backend/.venv` (Python >= 3.10) và cài đúng phiên bản trong `uv.lock`; `uv run` tự sync nếu chưa có.

```sh
cd backend
uv sync
uv run data/seed.py
uv run mdm/enroll.py

# Key tổ chức: điền vào .env (đã nằm trong .gitignore, không commit)
cp .env.example .env             # rồi điền ORG_OPENAI_API_KEY / ORG_ANTHROPIC_API_KEY

# Terminal 1: proxy. Thiếu key của bên nào -> bên đó chạy DRY-RUN (không gửi gì ra ngoài, trả về nội dung đã che)
uv run backend

# Terminal 2..n: mỗi terminal giả làm một laptop
uv run client/chat.py --device LT-HR-01                          # OpenAI (mặc định), model gpt-5.5
uv run client/chat.py --device LT-SALE-02 --provider anthropic    # Claude
uv run client/chat.py --device LT-IT-03 --model gpt-5.4-mini
```

Trong chat thử:
```
/sql SELECT * FROM customers WHERE city = 'Hà Nội'
Tóm tắt các khách này
/csv contracts
Hợp đồng nào giá trị lớn nhất?
```

## Chạy trong môi trường cách ly (Docker Compose)

Cần Docker và Compose >= 2.24 (OrbStack, Colima hoặc Docker Desktop). Chạy ở thư mục gốc repo.

```sh
cp backend/.env.example backend/.env      # điền key tổ chức (bỏ trống -> DRY-RUN)
docker compose run --rm init              # 1 lần: tạo company.db nếu chưa có + cấp device token
docker compose up -d proxy                # proxy, cổng 127.0.0.1:8080 trên host để gọi thử
docker compose run --rm hr2               # laptop của hr2 (LT-HR-02); có đủ hr1..hr2, it1..it5, sales1..sales4
docker compose run --rm sales3 --provider anthropic   # mặc định OpenAI, thêm cờ này để dùng Claude
docker compose run --rm --entrypoint python hr1 client/check_isolation.py   # phải báo "Cách ly đúng"
docker compose logs -f proxy              # xem proxy che / chặn gì; audit log ở backend/logs/audit.jsonl
docker compose down
```

| Service | Mạng | Có gì |
|---|---|---|
| `proxy` | `egress` + `office` | key tổ chức (`backend/.env`), `devices.json` (chỉ hash), `policy.json`, data (chỉ đọc) |
| `hr1`..`hr2`, `it1`..`it5`, `sales1`..`sales4` (mỗi người một laptop, tên = tài khoản) | chỉ `office` | chỉ token của chính máy đó (`backend/mdm/tokens/<máy>.token`), data (chỉ đọc) cho `/sql`, `/csv` |
| `init` | không có mạng | ghi `company.db` (nếu chưa có), `devices.json`, token |

Mạng `office` là `internal`: không có internet, laptop chỉ gọi được `proxy`. Đây là lớp chặn ở tầng mạng mà phần "Chặn gói cá nhân" bên dưới nói tới. Ba phòng chung một mạng: proxy biết phòng ban qua device token chứ không qua IP, và audit log ghi tài khoản (`username`) của máy gửi prompt. Sửa `policy.json` hay `devices.json` trên host là proxy thấy ngay; nếu editor thay file mới (đổi inode) mà proxy không thấy thay đổi thì `docker compose restart proxy`.

Thử riêng bộ detector: `uv run proxy/detector.py "Gọi anh Nguyen Van An số 0912 345 678"`

Proxy tự đọc `backend/.env` khi khởi động; biến đặt sẵn trong shell được ưu tiên hơn `.env` (ví dụ `ORG_OPENAI_API_KEY=... uv run backend`). Biến môi trường của proxy: `PROXY_HOST` (mặc định 127.0.0.1), `PROXY_PORT` (8080), `ORG_ANTHROPIC_API_KEY`, `ORG_OPENAI_API_KEY`, `PROXY_UPSTREAM` (Anthropic, mặc định `https://api.anthropic.com`), `PROXY_OPENAI_UPSTREAM` (mặc định `https://api.openai.com`), `PROXY_DRY_RUN=1` (ép cả hai bên chạy dry-run).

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

`proxy/policy.json`, mỗi phòng một bộ riêng. Sửa file có hiệu lực ngay.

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
- Reverse proxy chỉ thấy traffic được gửi tới nó. Muốn chặn hẳn gói cá nhân thì phải chặn ở tầng mạng: laptop không được ra thẳng `claude.ai`, `claude.com`, `api.anthropic.com`, `anthropic.com`, `chatgpt.com`, `api.openai.com`; chỉ IP của proxy được gọi `api.anthropic.com` / `api.openai.com`. Khi ở ngoài văn phòng thì dùng VPN always-on do MDM ép.
- Muốn dùng claude.ai bản Enterprise song song: cần thêm một forward proxy / SWG có TLS inspection, chèn header `anthropic-allowed-org-ids: <org-uuid>` (Tenant Restrictions). Tài khoản ngoài org nhận 403 `tenant_restriction_violation`.

## Audit log

Mỗi request một dòng JSON trong `logs/audit.jsonl`: thời gian, tài khoản (`username` trong bảng `users`, tra theo `device_id` của máy gửi; client chưa đăng nhập bằng tài khoản / mật khẩu nên đây là cách biết prompt do tài khoản nào gửi), máy, người, phòng ban, bên (`provider`: `anthropic` / `openai`), model, `masked` (nhãn → số lần che), `allowed_unmasked` (nhãn phát hiện nhưng policy cho qua), `prompt_preview` (300 ký tự đầu, **bản đã che**), kết quả (`forwarded` / `dry_run` / `rejected`) và lý do. Log không chứa token, và không chứa giá trị gốc nào ngoài các nhãn mà policy của phòng đó cho gửi nguyên văn (`allow_labels`, ví dụ tên khách với phòng Sale).

## Giới hạn

- Đây là chặn ở tầng ứng dụng. Thực tế còn phải chặn ở firewall/MDM để laptop không gọi thẳng `api.anthropic.com` / `claude.ai`, và proxy phải chạy HTTPS.
- Dictionary chỉ khớp nguyên chuỗi: "chị Trang", "anh An", chỉ họ hoặc chỉ tên kiểu Nhật (`山田さん`, `ハナコさん`), hiragana (`やまだ たろう`), hay số tiền viết "1,25 tỷ" sẽ lọt. Pattern chỉ bù được email/SĐT/số giấy tờ. Tên người Nhật không có trong DB/CSV (ví dụ `中村さん`) không bị phát hiện.
- File đính kèm dạng PDF/ảnh (base64) không được quét.
- Câu trả lời trả về vẫn chứa placeholder, proxy không đổi ngược lại thành giá trị thật.
- Placeholder được đánh số theo thứ tự xuất hiện trong từng request, nên chỉ nhất quán giữa các lượt khi client gửi lại toàn bộ hội thoại (như `client/chat.py`). Nếu dùng hội thoại lưu phía OpenAI (`previous_response_id`, `conversation`) thì `[CUSTOMER_NAME_1]` ở lượt mới có thể là người khác với lượt trước.
- Phần tóm tắt trong reasoning item của OpenAI được gửi lại nguyên văn (giống thinking block của Anthropic).
- `mdm/tokens.local.json` chỉ có để demo. Thực tế mỗi máy chỉ giữ token của chính nó.
