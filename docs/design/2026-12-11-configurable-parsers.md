# Parser do admin khai báo, một endpoint nhiều parser

Trạng thái: **người dùng duyệt và làm 11/12/2026** (gộp kết quả nhiều parser, card Parser trong trang Endpoint). Mở rộng [parser prompt người dùng](2026-12-11-user-prompt-parser.md).

Người dùng yêu cầu ngày 11/12/2026: bổ sung parser (Claude Code chưa có), người dùng điền được parser, và một endpoint
có thể có nhiều parser.

## 1. Hiện trạng

- Parser chỉ quyết định **phần nào của body là prompt người dùng gõ**, để NER / OCR chỉ chạy trên phần đó. Dictionary,
  keyword, regex, rule tên vẫn quét mọi chuỗi; lọc khoá cấu hình (`model`, `tools`...) không đổi. Parser không làm
  request bị che ít hơn ở các lớp đó.
- Có 2 parser viết cứng trong `proxy/parsers.py`, tự chọn theo path cho mọi host: `openai_chat` (`.*/chat/completions`)
  và `openai_responses` (`.*/responses...`, gồm Codex). Mẫu ngữ cảnh Codex (`<environment_context>`...) cũng viết cứng.
- Claude Code (`/v1/messages`) không có parser: NER chạy trên `system`, lịch sử, `tool_result`.
- Bảng endpoint và Admin UI không có parser. Khoá `parser` cũ của dòng endpoint chỉ còn chọn kiểu thông báo lỗi.

## 2. Thay đổi

### 2.1 Parser là dữ liệu cấu hình, không phải code

Bảng endpoint (`policy.endpoint_config`, không thuộc version, ghi ngay, có revision) có thêm danh sách `parsers`.
Mỗi parser:

| Trường | Ý nghĩa |
| --- | --- |
| `id` | `a-z 0-9 _`, duy nhất, không đổi sau khi tạo (trace ghi id này) |
| `name`, `note` | Tên hiển thị, ghi chú |
| `requires` | Các selector phải có trong body thì parser mới dùng được cho request đó (mỗi dòng một selector, tất cả phải có) |
| `prompts` | Các selector chỉ tới phần prompt (mỗi dòng một selector) |
| `skip_prefixes` | Phần prompt có chữ bắt đầu bằng một trong các chuỗi này (bỏ khoảng trắng đầu) thì không tính là prompt |

Dòng endpoint (host và sub-endpoint) có thêm `parsers`: danh sách id (không cần thứ tự), chỉ có tác dụng khi action
là Che PII.
Không có parser → NER / OCR trên mọi phần, như hiện tại.

### 2.2 Cú pháp selector

Đường đi trong body JSON, ngăn bằng `.`:

| Cú pháp | Nghĩa |
| --- | --- |
| `messages` | khoá của object |
| `*` | mọi khoá của object (ví dụ `prompt.variables.*`) |
| `[]` | mọi phần tử của mảng |
| `[role=user]` | phần tử của mảng là object có `role` bằng `user` |
| `[type=text\|image]` | bằng một trong các giá trị |
| `[type=message\|null]` | bằng `message` hoặc không có khoá `type` |

Ví dụ: `messages[role=user].content[type=text|image]`.

Quy tắc khớp, ưu tiên “lệch thì quét rộng hơn, không bao giờ hẹp hơn”:

- Nút cuối là chuỗi hoặc object → là một phần prompt (object: cả cây con, ví dụ part `{type: text, text: ...}`).
  Nút cuối là mảng hoặc kiểu khác → không lấy (dùng `[]` / bộ lọc để đi vào mảng).
- Thiếu khoá, hoặc gặp chuỗi / số / null ở giữa đường → selector không khớp nhánh đó (không phải lỗi). Nhờ vậy
  `content` dạng chuỗi và `content[type=text]` dạng mảng cùng nằm trong một parser được.
- Phần tử mảng thiếu khoá lọc → không khớp phần tử đó (trừ khi bộ lọc có `null`).
- **Lệch cấu trúc** → parser không dùng được cho request này: gặp mảng ở chỗ cần object (hoặc ngược lại), phần tử của
  mảng có bộ lọc mà không phải object, giá trị khoá lọc là object / mảng.
- Parser đủ `requires` mà **không tìm được phần prompt nào** cũng coi như không dùng được (ví dụ cấu trúc khác hẳn
  mong đợi): không bao giờ để NER chạy trên “không có gì” chỉ vì selector viết sai.
- `skip_prefixes` so với chuỗi của nút cuối, hoặc khoá `text` khi nút cuối là object.
- Selector sai cú pháp bị từ chối khi lưu (không lưu được bảng sai). Giới hạn: 20 selector mỗi ô, 300 ký tự mỗi
  selector, 50 chuỗi `skip_prefixes` (mỗi chuỗi 3–200 ký tự), 50 parser. Selector không có regex hay code, không chạy được gì.

### 2.3 Nhiều parser trên một endpoint

Một endpoint có thể nhận nhiều định dạng (host `chatgpt.com` nhận cả Codex lẫn web; `/v1/responses` từ Codex và SDK).
Với mỗi request, inspector chạy **mọi** parser của dòng khớp và **gộp** các phần prompt của những parser dùng được
(đủ `requires`, không lệch cấu trúc, có ít nhất một phần prompt). Không parser nào dùng được → NER / OCR trên mọi
phần. Thứ tự parser không quan trọng.

Gộp chỉ làm phạm vi NER / OCR rộng ra: một parser khớp nhầm chỉ thêm phần được quét (chậm hơn / che nhầm nhiều hơn),
không làm NER bỏ sót phần của parser khác. Trace ghi các id parser đã dùng (span `mask`, thuộc tính `parser` sẵn có,
nối bằng dấu phẩy) hoặc `null`.

### 2.4 Parser có sẵn (seed, sửa / xoá được như parser người dùng thêm)

| id | requires | prompts | skip_prefixes |
| --- | --- | --- | --- |
| `openai_chat` | `messages` | `messages[role=user].content`<br>`messages[role=user].content[type=text\|image_url]` | |
| `openai_responses` | `input` | `input`<br>`input[type=message\|null][role=user].content`<br>`input[type=message\|null][role=user].content[type=input_text\|input_image\|image_url]`<br>`prompt.variables.*` | `<environment_context>`, `<user_instructions>`, `# AGENTS.md instructions`, `<permissions instructions>` |
| `anthropic_messages` (mới) | `messages` | `messages[role=user].content`<br>`messages[role=user].content[type=text\|image]` | `<system-reminder>`, `<command-name>`, `<command-message>`, `<local-command-stdout>`, `<local-command-caveat>` |

`anthropic_messages`: `tool_result` nằm trong message `role: user` nhưng không phải part `text` / `image` nên không
tính là prompt; `system` không phải prompt. Mẫu `skip_prefixes` của Claude Code là giả định, cần xác nhận bằng traffic
thật. Mẫu mới chưa có trong danh sách → bị coi là prompt (chậm hơn, không lộ).

Hai parser OpenAI cho cùng kết quả như code hiện tại, trừ một điểm: body Responses chỉ có `prompt` mà không có
`input` sẽ không dùng parser → quét rộng hơn.

### 2.5 Chuyển đổi bảng hiện có

- Bỏ `PROMPT_PARSERS` (tự chọn theo path) và `CODEX_CONTEXT` khỏi code; parser chỉ đến từ bảng endpoint.
- Bảng chưa có khoá `parsers` (bảng cũ): khi đọc, `endpoints.upgrade()` thêm 3 parser seed và gán cho sub-endpoint
  Che PII chưa có `parsers` theo path như cũ (path chứa `chat/completions` → `openai_chat`, `responses` →
  `openai_responses`, `/v1/messages` → `anthropic_messages`). Chỉ chuyển trong bộ nhớ, không ghi DB: lần Áp dụng kế
  tiếp trên Admin UI lưu bảng đã chuyển, revision không đổi trước đó. Bảng đang chạy chỉ có `chatgpt.com`, nên
  `codex-responses` được gán `openai_responses`. Host Che PII (không có path) không được gán tự động: quét rộng hơn
  trước, admin gán parser nếu cần.
- `rules/endpoints.json` (seed) thêm `parsers` và gán parser cho các dòng mẫu.
- Khoá `parser` cũ (một giá trị, kiểu lỗi) vẫn đọc được để chọn kiểu lỗi; kiểu lỗi theo host như hiện tại.

### 2.6 Admin UI (trang Endpoint)

- Card mới **Parser** dưới bảng Endpoint: cột STT, ID, Tên, Prompt (các selector), Bỏ qua (số mẫu), Dùng ở (các dòng
  endpoint gán parser này), Thao tác. Thêm / Sửa trong popup (ID, Tên, Bắt buộc có, Prompt, Bỏ qua phần bắt đầu bằng,
  Ghi chú; mỗi ô nhiều dòng, có ví dụ cú pháp). Xoá bị từ chối khi parser còn được dùng.
- Popup endpoint / sub-endpoint: khi action là Che PII có ô chọn nhiều **Parser** (chip). Đổi action khác Che PII thì
  bỏ parser của dòng. Bảng treetable thêm cột Parser.
- Ghi như bảng endpoint: Áp dụng là ghi ngay, kiểm tra revision, xung đột thì tải lại. Viewer chỉ xem.
- Admin không chạy parser trên dữ liệu thật; chỉ inspector chạy. Bước này không có ô “thử parser với JSON mẫu”.

### 2.7 Không làm ở bước này

- Body không phải JSON (ChatGPT web khi chưa đăng nhập gửi form `/unauth-mweb/conversation/...`): vẫn chặn khi Che PII.
  Cần thiết kế riêng.
- Parser chọn trường để che (Che PII vẫn quét mọi chuỗi).
- Thử parser trên JSON mẫu trong Admin UI.

## 3. Rủi ro

- Admin viết selector quá hẹp (ví dụ quên phần ảnh) → NER / OCR bỏ sót phần đó; dictionary / regex / rule tên vẫn
  chạy, ảnh ngoài prompt bị chặn theo `allow_unscanned_files`. Giảm rủi ro: seed đúng, trace hiện `parser` và
  `prompt_parts`, quy tắc lệch cấu trúc thì quét rộng.
- `skip_prefixes` quá rộng (ví dụ `<`) → bỏ cả câu người dùng gõ khỏi NER. Giới hạn: mỗi mẫu ít nhất 3 ký tự.
- Claude Code đổi định dạng ngữ cảnh → phần mới bị coi là prompt (chậm hơn, không lộ).

## 4. Kiểm thử

- `test_parsers`: cú pháp selector (hợp lệ / sai, giới hạn), khớp `*`, `[]`, bộ lọc nhiều giá trị, `null`; lệch cấu
  trúc → không dùng parser; `skip_prefixes` trên chuỗi và part `text`; hai parser OpenAI seed cho cùng kết quả với bộ
  test hiện có; `anthropic_messages` bỏ `tool_result`, `system`, part `<system-reminder>`.
- `test_endpoints` / `test_policy_store`: validate `parsers` và tham chiếu id, xoá parser đang dùng bị từ chối,
  chuyển đổi bảng cũ khi đọc (seed + gán theo path, không ghi DB), snapshot mang parser.
- Pipeline (NER giả): nhiều parser gộp phần prompt, parser không dùng được bị bỏ qua, không parser nào → NER toàn
  bộ; trace ghi id parser.
- Interceptor với mitmproxy thật + upstream HTTPS giả trên localhost cho `/v1/messages`: NER chỉ nhận chữ của prompt.
- `test_admin` + Playwright: card Parser (thêm / sửa / xoá, xoá khi đang dùng bị từ chối), chọn nhiều parser trong
  popup endpoint, viewer chỉ xem.
- Chạy lại toàn bộ test proxy / admin theo `CLAUDE.md`; cập nhật sơ đồ `diagrams/proxy.mmd`.
