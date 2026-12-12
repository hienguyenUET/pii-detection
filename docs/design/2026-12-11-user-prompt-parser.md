# Parser prompt người dùng: NER / OCR chỉ chạy trên prompt

Trạng thái: **người dùng duyệt và đã làm 11/12/2026** (ảnh ngoài prompt: tính là tệp chưa quét). Mục 3.1 (parser viết
cứng, tự chọn theo path) được thay bằng [parser do admin khai báo](2026-12-11-configurable-parsers.md); phạm vi từng lớp
(mục 3.2) giữ nguyên. Bổ sung cho [quét mọi chuỗi](2026-12-11-generic-text-masking.md):
không quay lại parser chọn trường để che, chỉ thêm parser chọn **phần nào gọi NER / OCR**.

Người dùng đề xuất: “thông thường việc che NER / OCR chỉ nằm ở prompt của user”, thêm lại parser, bắt đầu từ OpenAI.

## 1. Hiện trạng

- Endpoint `mask` quét mọi chuỗi trong body JSON (trừ cấu hình request, khoá kỹ thuật, block thinking / reasoning).
  Mọi chuỗi đi qua đủ các lớp: dictionary, regex, rule tên, NER.
- Mọi khối ảnh trong các trường được quét đều gửi vision (OCR / VLM).
- Request của Codex / Claude Code có phần lớn là chữ không do người dùng gõ: `instructions` dài, lịch sử trả lời
  của model, kết quả tool (`function_call_output`), ngữ cảnh môi trường. NER chạy trên hết phần này nên chậm và
  hay nhận nhầm tên trong code.

## 2. Định dạng prompt người dùng của OpenAI

Nguồn: tài liệu API OpenAI (Chat Completions, Responses) và bài “Unrolling the Codex agent loop” của OpenAI.

### 2.1 Chat Completions: `POST …/chat/completions`

```json
{"model": "...", "messages": [
  {"role": "system" | "developer", "content": "..."},
  {"role": "user", "content": "chuỗi"  hoặc  [
     {"type": "text", "text": "..."},
     {"type": "image_url", "image_url": {"url": "data:image/png;base64,...", "detail": "auto"}},
     {"type": "input_audio", "input_audio": {"data": "...", "format": "wav"}},
     {"type": "file", "file": {"file_data": "...", "file_id": "...", "filename": "..."}}]},
  {"role": "assistant", "content": "...", "tool_calls": [{"id": "...", "type": "function",
     "function": {"name": "...", "arguments": "chuỗi JSON"}}]},
  {"role": "tool", "tool_call_id": "...", "content": "..."}]}
```

Prompt người dùng = `messages[i]` có `role: "user"`: `content` dạng chuỗi, hoặc `text` của part `type: "text"`,
và ảnh `image_url`.

### 2.2 Responses: `POST …/responses`, `…/responses/input_tokens`, `…/responses/compact`

Dùng cho OpenAI SDK và Codex (`api.openai.com/v1/responses`, đăng nhập ChatGPT thì
`chatgpt.com/backend-api/codex/responses`).

```json
{"model": "...", "instructions": "...", "tools": [...], "input": "chuỗi"  hoặc  [
  {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "<permissions instructions>..."}]},
  {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions ..."}]},
  {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>...</environment_context>"}]},
  {"type": "message", "role": "user", "content": [
     {"type": "input_text", "text": "câu người dùng gõ"},
     {"type": "input_image", "image_url": "data:image/png;base64,...", "detail": "auto"},
     {"type": "input_file", "file_data": "...", "filename": "..."}]},
  {"type": "reasoning", "summary": [...], "encrypted_content": "..."},
  {"type": "function_call", "call_id": "...", "name": "shell", "arguments": "chuỗi JSON"},
  {"type": "function_call_output", "call_id": "...", "output": "kết quả lệnh / nội dung file"},
  {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "..."}]}],
 "prompt": {"id": "...", "variables": {"ten_bien": "chuỗi hoặc input_text / input_image"}}}
```

Prompt người dùng:

- `input` là chuỗi: cả chuỗi.
- Phần tử `input[i]` là message (`type: "message"` hoặc không có `type`) với `role: "user"`: `content` dạng chuỗi,
  hoặc `text` của part `input_text`, và ảnh `input_image`.
- Giá trị trong `prompt.variables` (biến của prompt template, do ứng dụng điền từ người dùng).

Codex cũng gửi ngữ cảnh do chính Codex tạo dưới `role: "user"`. Các part bắt đầu bằng `<environment_context>`,
`<user_instructions>`, `# AGENTS.md instructions` hoặc `<permissions instructions>` không tính là prompt (cấu hình /
môi trường, không phải câu người dùng gõ). Danh sách mẫu đặt trong `parsers.py`, có test; Codex đổi định dạng thì
phần đó bị coi là prompt (quét nhiều hơn, không ít hơn).

Không phải prompt: `instructions`, message `system` / `developer` / `assistant`, `tool`, `function_call`,
`function_call_output`, `custom_tool_call*`, `reasoning` (đã bỏ qua sẵn).

## 3. Thay đổi

### 3.1 Parser tự chọn theo path, không có trong bảng endpoint

`parsers.prompt_parser(path)` chọn theo path (khớp toàn bộ, mọi host):

| Parser | Path | Prompt |
| --- | --- | --- |
| `openai_chat` | `.*/chat/completions` | mục 2.1 |
| `openai_responses` | `.*/responses(/input_tokens|/compact)?` | mục 2.2 |

Không khớp parser nào (Anthropic, claude.ai, chatgpt.com web, host khác) → giữ hành vi hiện tại: NER / OCR trên mọi
chuỗi / ảnh được quét. Bảng endpoint, Admin UI và khoá `parser` cũ không đổi (khoá cũ vẫn chỉ chọn kiểu lỗi).

`parsers.prompt_paths(parser, body)` trả tập đường dẫn JSON của các phần prompt (ví dụ `input[7].content[0]`,
`messages[3].content`). Body không đúng cấu trúc parser biết (`messages` / `input` sai kiểu, phần tử không phải
object, `role` không phải chuỗi) → trả `None` = NER / OCR trên mọi phần như hiện tại. Lệch cấu trúc chỉ làm quét
rộng hơn, không bao giờ hẹp hơn.

### 3.2 Phạm vi từng lớp

| Lớp | Trong prompt | Ngoài prompt |
| --- | --- | --- |
| Dictionary (CSV + keyword), regex, rule tên chắc chắn | có | có (như hiện tại) |
| NER | có | không |
| Rule tên dự phòng | che khi NER cũng thấy tên | luôn che (như chữ của ảnh, fail closed) |
| OCR / VLM | có | không: ảnh tính là tệp chưa quét, `allow_unscanned_files` quyết định (mặc định chặn) |
| Keyword action block, `block_labels` | có | có |

Giá trị NER tìm thấy trong prompt (ví dụ tên người dùng gõ) được che ở **mọi chỗ khác** của request bằng cùng
placeholder: sau khi quét hết phần prompt, session giữ trong bộ nhớ danh sách chuỗi gốc NER đã che và quét phần ngoài
prompt (và chữ đọc từ ảnh) bằng một lớp so khớp chính xác (phân biệt hoa thường, khoảng trắng linh hoạt, cùng ranh
giới từ như dictionary), finding ghi `method: ner`, `rule: prompt`. Không ghi nhớ tên Latin một từ ngắn hơn 4 ký tự
(“An”, “Lan”) vì so khớp trong code / log sẽ che nhầm quá nhiều; tên đầy đủ chứa nó vẫn được ghi nhớ. Danh sách chỉ
nằm trong bộ nhớ của request, không log / lưu.

Thứ tự quét: phần prompt trước, phần còn lại sau (placeholder đánh số theo thứ tự này). `unsent` (body trace của
request bị chặn) dùng cùng tập đường dẫn.

### 3.3 Trace

Span `mask` thêm `parser` (`openai_chat` / `openai_responses` / `null`) và `prompt_parts` (số phần prompt, `null` khi
quét toàn bộ). Chỉ số đếm, không nội dung. Admin UI hiện thuộc tính span sẵn có, không sửa UI.

## 4. Lợi ích và rủi ro

- NER chỉ chạy trên câu người dùng gõ: request Codex / SDK OpenAI nhanh hơn, ít nhận nhầm tên trong code / log.
  Chưa có số đo; đo bằng Traces (span `mask` › `ner`) trước và sau.
- **Rủi ro chính:** PII nằm ngoài prompt mà chỉ NER bắt được (tên người, địa chỉ không có trong CSV / keyword, không
  có kính ngữ) sẽ không được che: ví dụ Codex đọc file khách hàng (`function_call_output`), lịch sử trả lời của
  model, system prompt của ứng dụng. Dictionary, regex, rule tên vẫn chạy ở đó. Đây là đánh đổi người dùng chọn.
- Rule tên dự phòng luôn che ở ngoài prompt: có thể che nhầm nhiều hơn trong code / log so với khi có NER xác nhận.
- Ảnh ngoài prompt (ví dụ ảnh trong kết quả tool) không qua OCR nên bị chặn theo `allow_unscanned_files` mặc định.
  Nếu Codex gửi ảnh `view_image` ngoài message user, request đó sẽ bị chặn cho tới khi chỉnh parser.
- Định dạng Codex thay đổi theo bản (bài đo Codex 0.145 thấy `instructions` / tools nằm trong `input` dạng message
  `developer`); vẫn không phải prompt vì role là `developer`. Mẫu ngữ cảnh mới dưới `role: user` sẽ bị coi là prompt
  (chậm hơn, không lộ).
- Anthropic (Claude Code) chưa có parser ở bước này: vẫn NER toàn bộ. Có thể thêm `anthropic_messages` sau (chú ý
  `tool_result` nằm trong message `role: user`).

## 5. Kiểm thử

- `test_parsers`: Chat (content chuỗi / part `text` / `image_url`, bỏ system / assistant / tool), Responses
  (`input` chuỗi, message user có / không `type`, `input_text` / `input_image`, bỏ developer / assistant /
  `function_call_output` / reasoning, bỏ part ngữ cảnh Codex, `prompt.variables`), path không khớp → `None`,
  body sai cấu trúc → `None`.
- Detector / pipeline (NER giả, không gọi NER thật): NER chỉ nhận chữ của prompt; tên NER tìm trong prompt được che
  trong `function_call_output` với cùng placeholder; rule tên dự phòng ngoài prompt luôn che; dictionary / regex vẫn
  che ngoài prompt; ảnh ngoài prompt không gọi vision và bị chặn khi `allow_unscanned_files` false; body sai cấu
  trúc thì NER toàn bộ; `unsent` dùng cùng phạm vi.
- Interceptor với mitmproxy thật + upstream HTTPS giả trên localhost cho `/v1/responses`: upstream nhận prompt đã
  che, `function_call_output` chứa cùng tên cũng đã che; trace có `parser`.
- Chạy lại toàn bộ test proxy / admin theo `CLAUDE.md`.
