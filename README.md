# Hệ thống 3 phòng ban + reverse proxy che dữ liệu nhạy cảm

```
 Laptop MDM (11 máy)                 Reverse proxy (server công ty)            Anthropic
 HR x2, IT x5, Sale x4
 ┌──────────────────┐  device token  ┌───────────────────────────────┐ org key ┌──────────────┐
 │ chatbot / Claude │ ─────────────> │ 1. xác thực thiết bị (MDM)    │ ──────> │ api.anthropic│
 │ Code             │                │ 2. chặn gói cá nhân / key riêng│         │ .com         │
 │ (không có key    │ <───────────── │ 3. detect + mask theo phòng ban│ <────── │              │
 │  Anthropic nào)  │   stream SSE   │ 4. ghi audit log               │         └──────────────┘
 └──────────────────┘                └───────────────────────────────┘
```

```
data/seed.py             tạo mock data: company.db (SQLite) + customers.csv + contracts.csv
data/catalog.json        cột nào nhạy cảm, gắn nhãn gì
mdm/enroll.py            đăng ký 11 laptop, cấp device token -> devices.json (chỉ lưu hash)
mdm/claude-code-managed-settings.json   mẫu cấu hình MDM đẩy xuống máy cho Claude Code
proxy/reverse_proxy.py   reverse proxy (stdlib)
proxy/detector.py        bộ phát hiện + che
proxy/policy.json        bộ policy riêng cho từng phòng ban
client/chat.py           chatbot trên laptop (Anthropic Python SDK)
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

## Chạy

```sh
cd dept-system
python3 data/seed.py
python3 mdm/enroll.py
pip install anthropic            # chỉ client cần

# Terminal 1: proxy. Không có key -> DRY-RUN (không gửi gì ra ngoài, trả về nội dung đã che)
python3 proxy/reverse_proxy.py
# Có key tổ chức -> gửi thật
ORG_ANTHROPIC_API_KEY=sk-ant-api... python3 proxy/reverse_proxy.py

# Terminal 2..n: mỗi terminal giả làm một laptop
python3 client/chat.py --device LT-HR-01
python3 client/chat.py --device LT-SALE-02
```

Trong chat thử:
```
/sql SELECT * FROM customers WHERE city = 'Hà Nội'
Tóm tắt các khách này
/csv contracts
Hợp đồng nào giá trị lớn nhất?
```

Thử riêng bộ detector: `python3 proxy/detector.py "Gọi anh Nguyen Van An số 0912 345 678"`

Biến môi trường của proxy: `PROXY_HOST` (mặc định 127.0.0.1), `PROXY_PORT` (8080), `PROXY_UPSTREAM`, `ORG_ANTHROPIC_API_KEY`, `PROXY_DRY_RUN=1`.

## Phát hiện

1. **Dictionary**: mọi giá trị ở cột nhạy cảm trong DB và CSV, kèm biến thể:
   - tiếng Việt: không dấu, không phân biệt hoa thường
   - tiếng Nhật: tên viết liền (`山田太郎`) hoặc cách bằng dấu cách full-width, romaji đảo họ tên (`Taro Yamada`), địa chỉ bỏ `〒`, số full-width (`０９０－…`)
   - SĐT dạng `+84…` / `+81…`, số tiền dạng `1.250.000.000` / `1,250,000,000`

   Tiếng Nhật viết liền nên `山田太郎さん` vẫn khớp. Sửa DB/CSV là proxy tự nạp lại.
2. **Pattern**: email, SĐT Việt và Nhật, CCCD 12 số, My Number / CCCD đứng sau từ khoá (`マイナンバー`, `個人番号`, `CCCD`), số thẻ (kiểm Luhn), MST / `法人番号`, số tài khoản sau `STK` / `tài khoản` / `口座`, mã bưu điện `〒xxx-xxxx`. Bắt cả dữ liệu không có trong DB/CSV.

Mọi cách viết của cùng một bản ghi đều về cùng một placeholder (`山田 太郎`, `Yamada Taro`, `ヤマダ タロウ` → `[CUSTOMER_NAME_1]`), nên model vẫn hiểu dòng nào thuộc khách nào và placeholder giữ nguyên qua các lượt hội thoại. Thinking block không bị đụng tới vì có chữ ký. Nếu detector lỗi thì request bị chặn, không gửi đi.

## Policy phòng ban

`proxy/policy.json`, mỗi phòng một bộ riêng. Sửa file có hiệu lực ngay.

- `allow_labels`: nhãn được gửi nguyên văn.
- `block_labels`: gặp nhãn này là chặn cả request (403), không gửi gì đi.
- `allowed_paths`: API path phòng đó được gọi.
- Nhãn không nằm trong hai danh sách trên thì bị che. Phòng không có trong file dùng bộ `default`.

| Phòng | Gửi nguyên văn | Chặn cả request | Path |
|---|---|---|---|
| HR | (không) | `BANK_ACCOUNT`, `CREDIT_CARD`, `CONTRACT_VALUE` | messages, count_tokens, models |
| IT | (không) | (không) | messages, count_tokens, models |
| Sale | `CUSTOMER_NAME`, `EMAIL`, `PHONE` | `NATIONAL_ID`, `CREDIT_CARD` | messages, count_tokens, models |

## Chặn gói cá nhân

- Laptop không giữ API key hay đăng nhập Anthropic nào, chỉ có device token do MDM cấp. Proxy mới giữ key của tổ chức.
- Token OAuth của gói Pro/Max (`sk-ant-oat...`) → 403. API key riêng (`sk-ant-api...`) → 403. Token lạ → 401. Máy có `status` khác `active` trong `devices.json` → 403 (thu hồi máy).
- Với Claude Code: MDM đẩy `mdm/claude-code-managed-settings.json` (đặt `ANTHROPIC_BASE_URL` về proxy, `apiKeyHelper` in ra device token). Không kèm `forceLoginMethod` / `forceLoginOrgUUID`, vì khi có hai key đó thì Claude Code chặn phiên dùng `apiKeyHelper`.
- Reverse proxy chỉ thấy traffic được gửi tới nó. Muốn chặn hẳn gói cá nhân thì phải chặn ở tầng mạng: laptop không được ra thẳng `claude.ai`, `claude.com`, `api.anthropic.com`, `anthropic.com`; chỉ IP của proxy được gọi `api.anthropic.com`. Khi ở ngoài văn phòng thì dùng VPN always-on do MDM ép.
- Muốn dùng claude.ai bản Enterprise song song: cần thêm một forward proxy / SWG có TLS inspection, chèn header `anthropic-allowed-org-ids: <org-uuid>` (Tenant Restrictions). Tài khoản ngoài org nhận 403 `tenant_restriction_violation`.

## Audit log

Mỗi request một dòng JSON trong `logs/audit.jsonl`: thời gian, máy, người, phòng ban, model, `masked` (nhãn → số lần che), `allowed_unmasked` (nhãn phát hiện nhưng policy cho qua), `prompt_preview` (300 ký tự đầu, **bản đã che**), kết quả (`forwarded` / `dry_run` / `rejected`) và lý do. Log không bao giờ chứa giá trị gốc hay token.

## Giới hạn

- Đây là chặn ở tầng ứng dụng. Thực tế còn phải chặn ở firewall/MDM để laptop không gọi thẳng `api.anthropic.com` / `claude.ai`, và proxy phải chạy HTTPS.
- Dictionary chỉ khớp nguyên chuỗi: "chị Trang", "anh An", chỉ họ hoặc chỉ tên kiểu Nhật (`山田さん`, `ハナコさん`), hiragana (`やまだ たろう`), hay số tiền viết "1,25 tỷ" sẽ lọt. Pattern chỉ bù được email/SĐT/số giấy tờ. Tên người Nhật không có trong DB/CSV (ví dụ `中村さん`) không bị phát hiện.
- File đính kèm dạng PDF/ảnh (base64) không được quét.
- Câu trả lời trả về vẫn chứa placeholder, proxy không đổi ngược lại thành giá trị thật.
- `mdm/tokens.local.json` chỉ có để demo. Thực tế mỗi máy chỉ giữ token của chính nó.
