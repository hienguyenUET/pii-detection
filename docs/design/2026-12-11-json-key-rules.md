# Rule theo khoá JSON: thấy khoá là che cả giá trị

Trạng thái: **người dùng duyệt và làm 12/12/2026**. Bổ sung cho [quét mọi chuỗi](2026-12-11-generic-text-masking.md) và
[parser do admin khai báo](2026-12-11-configurable-parsers.md). Phần B (JSON nằm trong chuỗi tool output) và C (giới
hạn NER theo khoá) làm thiết kế riêng sau.

Người dùng hỏi ngày 11/12/2026: body thường là JSON, có cách nào phát hiện PII theo khoá thay vì quét tất cả không.
Người dùng đồng ý làm phần A trước, yêu cầu admin tuỳ chỉnh dễ nhất có thể. Hướng đã trao đổi hai vòng với Codex
(`gpt-6.2-astra`, effort high).

## 1. Hiện trạng và lỗ hổng

- Endpoint Che PII quét mọi chuỗi của body JSON, trừ cấu hình request (`parsers.TECHNICAL_TOP_KEYS`), khoá kỹ thuật
  (`MaskSession.SKIP_KEYS`: `name`, `data`, `type`, `role`, `url`...; mọi khoá `*_id` / `*Id`) và block có chữ ký
  (`SKIP_TYPES`). Chỉ **giá trị** được quét; **tên khoá không được dùng** để quyết định gì.
- Regex có nhãn đứng trước giá trị (`national_id_keyword`, `bank_account_keyword`, mã số thuế) không khớp khi nhãn là
  khoá JSON. Chạy thử với `rules/regex.json`:

  | Chuỗi | Kết quả |
  | --- | --- |
  | `CMND: 123456789` | che (NATIONAL_ID) |
  | `{"cmnd": "123456789"}` | **không rule nào khớp, lọt** |
  | `{"cccd": "001234567890"}` | che nhờ `cccd_vn` (12 số bắt đầu bằng 0) |

  Tương tự với số tài khoản, mã số thuế, tên một từ ngắn (`{"ho_ten": "An"}`), số điện thoại sai định dạng.
- Không nên chuyển sang “chỉ quét khoá trong danh sách”: PII trong khoá tự do (`note`, `description`, nội dung file,
  log, câu chat) sẽ lọt, và tên khoá đặt rất tuỳ ý. Rule theo khoá chỉ **cộng thêm**: lớp dictionary / regex / rule
  tên / NER giữ nguyên.

## 2. Rule theo khoá

### 2.1 Admin khai báo gì

Một rule = một nhãn + danh sách khoá + action:

```json
{"rule": "key_national_id", "label": "NATIONAL_ID", "action": "mask", "enabled": true,
 "keys": ["cccd", "cmnd", "can cuoc", "national_id", "マイナンバー"], "note": "..."}
```

| Trường | Ý nghĩa |
| --- | --- |
| `label` | Nhãn `CHỮ_HOA`, như keyword / regex: dùng trong placeholder `[NATIONAL_ID_1]`, `allow_labels`, `block_labels` |
| `keys` | Tên khoá (`cmnd`) hoặc chuỗi khoá ngăn bằng `.` (`customer.name`); tối đa 100 mỗi rule |
| `action` | `mask` (mặc định): che cả giá trị. `block`: khoá có giá trị khác rỗng là chặn cả request (ví dụ `password`, `private_key`). Không có `pass`: rule theo khoá không được làm request bị che ít hơn |
| `enabled`, `note` | Như keyword |
| `rule` | Tên duy nhất, Admin UI tự sinh (`key_1`...), admin không phải điền |

Không có regex, glob hay code: admin chỉ gõ tên khoá.

### 2.2 So khớp tên khoá: gõ một lần, khớp mọi cách viết

Tên khoá trong rule và trong body được **chuẩn hoá** trước khi so: NFKC, viết thường, bỏ dấu tiếng Việt (`đ` → `d`),
bỏ `_`, `-`, khoảng trắng. So **bằng nhau** sau chuẩn hoá, không so chuỗi con.

| Admin gõ | Khớp các khoá | Không khớp |
| --- | --- | --- |
| `so dien thoai` | `so_dien_thoai`, `soDienThoai`, `SO-DIEN-THOAI`, `Số điện thoại` | `so_dien_thoai_2`, `dien_thoai` |
| `cmnd` | `cmnd`, `CMND`, `Cmnd` | `so_cmnd` (thêm riêng nếu cần) |
| `customer.name` | `name` nằm ngay trong object `customer` (ở mọi độ sâu) | `name` ở chỗ khác (tên tool...) |

- **Một tên khoá** khớp khoá đó **ở mọi độ sâu** của body (JSON nghiệp vụ không biết trước đường dẫn).
- **Chuỗi khoá** (`a.b`) khớp khi đường dẫn **kết thúc** bằng các khoá đó liên tiếp; phần tử mảng không tính vào
  chuỗi khoá (`customers[3].phone` khớp `customers.phone` và `phone`). Dùng cho khoá mơ hồ.
- Tên khoá kỹ thuật đứng một mình (`name`, `data`, `type`, `role`, `id`, `url`, `content`, `text`, `input`,
  `messages`, các khoá của `SKIP_KEYS` / `TECHNICAL_TOP_KEYS`) bị **từ chối khi lưu**, kèm gợi ý dùng chuỗi khoá
  (`customer.name`). Như vậy rule không thể đổi tên tool, id giao thức hay cấu trúc message.
- Một khoá (sau chuẩn hoá) chỉ thuộc một rule: lưu rule có khoá trùng rule khác thì bị từ chối, thông báo nêu tên
  rule kia.

### 2.3 Che thế nào

- Giá trị chuỗi: che **nguyên** giá trị thành placeholder của nhãn, kể cả khi sai định dạng (không có
  `value_pattern`).
- Số / bool: thay bằng placeholder dạng chuỗi (request gửi AI, model đọc chữ). `null` / chuỗi rỗng: giữ nguyên.
- Mảng / object: che mọi giá trị chuỗi / số bên trong (`"phones": ["090...", "091..."]`, `"address": {"street": ..}`),
  giữ cấu trúc, giữ tên khoá con.
- Cùng giá trị luôn ra cùng placeholder trong request, kể cả khi lớp khác (regex, rule tên) cũng thấy giá trị đó:
  dùng chung bảng placeholder của `MaskSession` và cùng cách tính canonical của nhãn đó (regex: NFKC hoặc `lower`;
  `PERSON_NAME`: như rule tên).
- Phạm vi: các trường top-level được quét (`parsers.text_fields`), cả trong và ngoài prompt (lớp rẻ như dictionary).
  Không đi vào block `SKIP_TYPES` (thinking / reasoning có chữ ký, mọi lớp đều không sửa).
- Không ghi nhớ giá trị của rule theo khoá để che lại ở chỗ khác như giá trị NER (để sau, cần đo che nhầm).

### 2.4 Thứ tự với các lớp khác

1. Rule theo khoá chạy **trước** khi `_walk` quét giá trị đó. Trước khi thay, giá trị gốc vẫn được kiểm tra keyword
   action `block` và `block_labels`: gặp là chặn như hiện tại, không bị rule theo khoá che mất.
2. Nhãn của rule nằm trong `block_labels` → chặn; trong `allow_labels` → gửi nguyên văn, giống regex / keyword cùng
   nhãn (nhãn có một nghĩa duy nhất trong policy). Muốn luôn che thì đặt nhãn không nằm trong `allow_labels`.
3. Keyword action `pass` không áp lên giá trị khớp rule theo khoá (rule theo khoá cụ thể hơn).
4. Action `block` của rule: chặn trước khi gọi NER / vision; `blocked_by` mới `key` (`inspection.BLOCKED_BY`), lý do
   chỉ ghi tên rule, không ghi giá trị.
5. Phần còn lại của body đi qua dictionary / regex / rule tên / NER / ảnh như hiện tại.

### 2.5 Lưu trữ và version

- Phần rule mới `keys` → file `proxy/rules/keys.json` (`rules_loader.SECTIONS`, thuộc `RULE_SECTIONS`): nằm trong bản
  sửa rule (rN) và version (vN) như keyword / regex; sửa trên Admin UI là ghi ngay, có kiểm tra revision.
- Version đang kích hoạt chưa có `keys`: `bootstrap` bổ sung từ file như các phần thiếu khác.
- `keys.json` sai (khoá kỹ thuật, trùng khoá, nhãn sai, quá giới hạn) → import / lưu báo lỗi, không ghi gì. Lỗi đọc
  phần `keys` lúc chạy → chặn (fail closed), như các phần rule khác.

### 2.6 Rule mẫu có sẵn (`keys.json`, sửa / tắt / xoá được)

| Nhãn | Action | Khoá |
| --- | --- | --- |
| `NATIONAL_ID` | mask | `cccd`, `cmnd`, `so cccd`, `so cmnd`, `can cuoc`, `can cuoc cong dan`, `national id`, `id card`, `id number`, `passport`, `passport no`, `ho chieu`, `my number`, `マイナンバー`, `個人番号` |
| `PHONE` | mask | `sdt`, `so dien thoai`, `dien thoai`, `phone`, `phone number`, `mobile`, `tel`, `telephone`, `電話番号`, `携帯番号` |
| `EMAIL` | mask | `email` (cũng khớp `e_mail`, `E-mail`), `メールアドレス` |
| `BANK_ACCOUNT` | mask | `stk`, `so tai khoan`, `tai khoan ngan hang`, `account number`, `bank account`, `iban`, `口座番号` |
| `TAX_CODE` | mask | `mst`, `ma so thue`, `tax code`, `tax id`, `法人番号` |
| `ADDRESS` | mask | `dia chi`, `address`, `住所` |
| `PERSON_NAME` | mask | `ho ten`, `ho va ten`, `full name`, `ten khach hang`, `customer.name`, `氏名` |
| `SECRET` | block (**tắt sẵn**) | `password`, `mat khau`, `private key`, `api secret`, `パスワード` |

Rule `SECRET` tắt sẵn vì có thể chặn nhầm request hợp lệ (ví dụ tool đọc file cấu hình mẫu); admin bật khi cần.

## 3. Admin UI: tuỳ chỉnh dễ nhất

### 3.1 Tab PII › Khoá JSON

Tab con mới cạnh Keyword / Regex, cùng cách làm với Keyword để admin không phải học thêm:

- Bảng: STT, Nhãn, Khoá (chip, quá 6 thì `+n`), Action, Trạng thái, Ghi chú, Thao tác (Sửa / Bật-Tắt / Xoá). Ô lọc
  tìm theo khoá hoặc nhãn: gõ `sdt` thấy ngay rule đang che khoá đó (tìm theo dạng chuẩn hoá).
- Popup Thêm / Sửa, chỉ ba ô bắt buộc:
  - **Nhãn**: chọn từ nhãn đã có (keyword, regex, rule theo khoá) hoặc gõ nhãn mới, tự viết hoa.
  - **Khoá**: ô chip, gõ rồi Enter; dán danh sách ngăn bằng dấu phẩy / xuống dòng thì tự tách. Dưới mỗi chip hiện dạng
    chuẩn hoá (`so dien thoai → sodienthoai`) để admin biết sẽ khớp gì. Khoá kỹ thuật hoặc trùng rule khác báo lỗi
    ngay trên chip, trước khi Áp dụng.
  - **Action**: Mask / Block.
- Ghi ngay khi Áp dụng / Bật-Tắt / Xoá, kiểm tra revision. Tab chỉ dành cho admin, như Keyword / Regex / NER / OCR.
- Nút giữ kích thước cố định (`FixedButton`).

### 3.2 Thử với JSON mẫu (chạy trong trình duyệt)

Ô **Thử** ở tab Khoá JSON và ở card Parser của trang Endpoint (parser prompt đã làm chưa có ô này):

- Admin dán một body JSON mẫu (copy từ Traces › chi tiết request, hoặc tự viết). Trang hiện body dạng cây, tô màu:
  - Tab Khoá JSON: giá trị khớp rule theo khoá, kèm nhãn, tên rule và placeholder sẽ thay (`[PHONE_1]`); khoá kỹ
    thuật bị bỏ qua hiện mờ.
  - Card Parser: chọn một hoặc nhiều parser; tô phần được tính là prompt, phần bị `skip_prefixes` loại, và báo khi
    parser không dùng được (thiếu `requires`, lệch cấu trúc, không có phần prompt) kèm lý do.
- Cũng thử được với rule / parser **đang sửa chưa Áp dụng**, để sửa tới khi đúng rồi mới lưu.
- Chỉ chạy trong trình duyệt: JSON mẫu **không gửi lên server, không lưu**, mất khi rời tab hoặc đăng xuất. Admin
  server và inspector không nhận dữ liệu mẫu (dữ liệu chưa che chỉ được xử lý ở inspector / NER / vision).
- Ô thử chỉ chạy rule theo khoá / parser, **không** chạy dictionary / regex / NER; trang ghi rõ điều này.
- Logic khớp viết lại bằng JS (`admin/ui/src/selector.js`). Để hai bản Python / JS không lệch: một file ca kiểm thử
  chung (`proxy/testdata/selector_cases.json`: body, rule / parser, kết quả mong đợi) được cả `unittest` và
  `node --test` đọc.

### 3.3 Tìm khoá cần thêm

- Traces › chi tiết request (chỉ admin) đã có body đã che: admin nhìn thấy tên khoá thật của app.
- Không ghi thêm danh sách tên khoá lồng vào `endpoint_seen` (khoá động có thể là PII).

## 4. Trace

- Finding: `method: key`, `rule`: tên rule, nhãn, placeholder như các lớp khác; không ghi giá trị.
- Span `mask` thêm `key_hits` (số giá trị bị che bởi rule theo khoá). Chặn bởi action `block` ghi `blocked_by: key`.
- Admin UI: Traces hiện `key` như các method khác; Monitoring › params / diff version (`admin/monitoring.py`) thêm
  phần `keys`, chỉ hiện số rule và số khoá.

## 5. Không làm ở bước này

- JSON nằm trong chuỗi (`tool_result.content`, `function_call_output.output`, `function_call.arguments`). Với
  Claude Code / Codex, phần lớn dữ liệu nghiệp vụ nằm ở đó nên **rule theo khoá chưa có tác dụng nhiều với hai
  công cụ này cho tới khi làm B**. Bước này có tác dụng với app gửi JSON có cấu trúc (bot nội bộ, API riêng,
  `prompt.variables`, `tool_use.input` của Anthropic). B cần thiết kế riêng: ghi offset từng giá trị, thay đúng đoạn
  trong chuỗi gốc, không serialize lại; hai lớp cùng sửa một chuỗi mà chưa gộp an toàn thì chặn.
- Glob / regex trên tên khoá, `value_pattern`.
- Phát hiện PII trong **tên khoá** (`{"Nguyễn Văn An": {...}}`).
- Giới hạn NER theo khoá (C).
- Rule theo khoá riêng theo dòng endpoint (bước này dùng chung cho mọi endpoint Che PII, như keyword / regex).

## 6. Rủi ro

- Che nhầm khi khoá chung chung (`tel`, `address`, `email` trong cấu hình của app) → giá trị không phải PII bị che,
  model trả lời kém hơn. Giảm: so bằng nhau sau chuẩn hoá (không chuỗi con), từ chối khoá kỹ thuật, ô thử JSON mẫu.
- Số bị đổi thành chuỗi placeholder: app kiểm tra kiểu dữ liệu ở phía provider có thể từ chối (hiếm với API AI).
- Action `block` chặn nhầm request hợp lệ: rule mẫu tắt sẵn; trace ghi rõ rule chặn.
- Hai bản logic khớp (Python cho inspector, JS cho ô thử) lệch nhau → ô thử cho kết quả sai. Giảm: file ca kiểm thử
  chung; ô thử ghi rõ “kết quả xem trước, inspector quyết định”.

## 7. Kiểm thử

- `test_keys` (mới): chuẩn hoá tên khoá (dấu, hoa thường, `_` `-` khoảng trắng, camelCase, NFKC tiếng Nhật); một khoá
  ở mọi độ sâu; chuỗi khoá theo hậu tố, mảng ở giữa; từ chối khoá kỹ thuật, khoá trùng, quá giới hạn; giá trị chuỗi /
  số / bool / null / mảng / object; không đi vào `thinking` / `reasoning`; ca kiểm thử chung với JS.
- Detector / pipeline (NER giả): `{"cmnd": "123456789"}` bị che; cùng giá trị do regex và rule theo khoá ra cùng
  placeholder; keyword `block` trong giá trị vẫn chặn; `block_labels` / `allow_labels`; keyword `pass` không thắng;
  action `block` chặn trước NER với `blocked_by: key`; `unsent` (body trace của request bị chặn) cũng che theo khoá;
  tên tool / id / role không đổi.
- `test_policy_store`: phần `keys` trong bản sửa / version, `bootstrap` bổ sung, import file sai báo lỗi.
- Interceptor với mitmproxy thật + upstream HTTPS giả trên localhost: upstream nhận body đã che theo khoá; trace có
  finding `method: key`.
- `test_admin` + Playwright: tab Khoá JSON (thêm / sửa / bật-tắt / xoá, chip, dán danh sách, lỗi khoá kỹ thuật /
  trùng, viewer không thấy tab); ô thử ở tab Khoá JSON và card Parser không gửi request nào chứa JSON mẫu.
- `node --test`: `selector.js` với file ca kiểm thử chung.
- Chạy lại toàn bộ test proxy / control / admin theo `CLAUDE.md`; cập nhật `diagrams/proxy.mmd`, `CLAUDE.md`.
