# Che PII bằng cách quét mọi chuỗi trong body JSON

Trạng thái: **người dùng chốt hướng 11/12/2026, đã làm** (bản thiết kế do Codex viết, code do Claude làm). Thay phần bắt buộc chọn parser của
[thiết kế endpoint](2026-12-11-endpoint-exceptions-traces-traffic.md).

Người dùng quyết định: “request căn bản là text thì cứ quét text, cần gì parser”.

## 1. Hiện trạng

Hiện trạng trước thay đổi này:

- `mask` (Che PII) bắt buộc có parser `anthropic_messages` hoặc `openai_api` trong bảng endpoint.
- Parser chỉ chọn danh sách trường top-level và kiểu lỗi trả client. Anthropic chọn `system` / `messages`;
  OpenAI Chat chọn `messages`, Responses chọn `instructions` / `input` / `prompt`. OpenAI gặp path lạ thì chặn.
- `Inspection.mask` chuyển danh sách trường sang `MaskSession.mask_fields`; `_walk` đã duyệt chuỗi, list và dict,
  bỏ qua `SKIP_KEYS` và block `SKIP_TYPES`. Ảnh được tìm bằng `images.image_blocks` trên cùng các trường.
- Vì phụ thuộc danh sách trường và path của parser, đặt Che PII cho body web AI hoặc host mới chưa đủ để quét
  nội dung ở trường lạ.

## 2. Thay đổi

### 2.1 Quét chung, không cần parser

`Inspection.mask` vẫn yêu cầu body là JSON object. JSON lỗi hoặc body là array, chuỗi, số, bool, null thì chặn
(fail closed). Trong object, chọn mọi trường top-level trừ các khoá cấu hình request dưới đây; dùng `_walk` sẵn có
để quét mọi giá trị chuỗi trong các trường được chọn, kể cả list / dict lồng nhau:

```text
model, tools, tool_choice, metadata, stream, stream_options, max_tokens,
max_output_tokens, max_completion_tokens, temperature, top_p, top_k,
stop_sequences, thinking, reasoning, service_tier, include, store,
parallel_tool_calls, previous_response_id, prompt_cache_key, text, truncation,
response_format, modalities, seed, n, logprobs, frequency_penalty,
presence_penalty, context_management, container, mcp_servers, user
```

Bỏ toàn bộ `tools` vì định nghĩa tool của Claude Code rất dài, làm NER chậm; đổi mô tả tool còn có thể khiến model
gọi tool sai. Các khoá này chỉ bị loại ở top-level; `text` bên trong message vẫn được quét.

Giữ các ngoại lệ kỹ thuật của detector ở mọi cấp, kể cả trường top-level:

- `SKIP_KEYS` hiện có: `type`, `id`, `tool_use_id`, `name`, `media_type`, `data`, `signature`, `cache_control`,
  `role`, `url`, `file_id`, `tool_call_id`, `call_id`, `image_url`, `file_data`, `file_url`, `encrypted_content`.
- Thêm mọi khoá kết thúc bằng `_id` hoặc `Id`, ví dụ `conversation_id`, `parent_message_id`, `conversationId`,
  để giữ UUID / ID hội thoại nguyên vẹn. Đây là ngoại lệ theo tên khoá, không phải bỏ mọi chuỗi có dạng UUID.
- Giữ nguyên toàn bộ block có `type` thuộc `SKIP_TYPES`: `thinking`, `redacted_thinking`, `reasoning`, vì sửa
  phần có chữ ký / mã hoá có thể làm provider từ chối request.

Một danh sách trường dùng xuyên suốt `mask_fields`, đếm tệp chưa quét, `images.image_blocks` và `Inspection.unsent`.
Khi request bị chặn sau quét, `unsent` tiếp tục che nghiêm ngặt các trường đó để lưu trace; nếu không che được thì
không lưu body. Quy tắc quét ảnh / tệp và policy hiện có vẫn áp dụng; không coi base64 hay URL là chữ để quét.

### 2.2 Kiểu lỗi và provider cho ảnh

Chọn kiểu lỗi trả client theo thứ tự:

1. Dòng khớp ở version cũ còn `parser`: `anthropic_messages` → `anthropic`, `openai_api` → `openai`.
2. Không có parser cũ: `*.anthropic.com`, `claude.ai` → `anthropic`; `*.openai.com`, `chatgpt.com` → `openai`.
   Nhận cả domain gốc `anthropic.com` / `openai.com`; khớp theo ranh giới domain, không tìm chuỗi con trong host.
3. Host khác → `plain`.

Giá trị này cũng là provider đưa vào `image_config` để tra `models.json` theo `model` trong body. Model không có
cấu hình ảnh hoặc khác provider thì không thu nhỏ ảnh theo cấu hình model, đúng hành vi hiện có. Parser cũ chỉ còn
chọn kiểu lỗi / provider, không quyết định trường che hoặc giới hạn path nữa.

### 2.3 Bảng endpoint và Admin UI

- Cả endpoint cha và sub-endpoint đều cho phép `mask` không có `parser`.
- Lõi chỉ giữ đọc `parser` để tương thích version cũ: tên phải hợp lệ và chỉ đi với `mask`. Tên lạ hoặc parser
  đi với `pass` / `block` vẫn bị từ chối.
- Admin UI không có trường Parser, không đoán parser theo host / path, không từ chối Che PII vì thiếu parser.
  Khi lưu version mới, bỏ khoá `parser` ở cả hai cấp; version cũ bất biến vẫn đọc được.
- `GET /api/endpoints` không trả danh sách parser; nhãn Che PII không phụ thuộc parser.

Giữ thứ tự ưu tiên sub-endpoint trước endpoint cha. Request không body vẫn theo hành vi hiện có; WebSocket gặp
Che PII vẫn chặn vì chưa quét được nội dung WebSocket. Mọi lỗi policy, detector, NER, vision hoặc inspector trên
đường quét vẫn chặn.

## 3. Lợi ích và rủi ro

- `claude.ai`, `chatgpt.com` và host mới có thể quét body JSON object ngay khi đặt Che PII, kể cả trường lạ như
  `prompt_text`, không cần thêm parser cho từng API. Điều này chưa chứng minh toàn bộ luồng web AI hoạt động.
- Quét nhiều chữ hơn có thể làm NER chậm hơn. Cần đo thời gian và kiểm tra trace đã che của Claude Code / Codex
  trước khi dùng thật; chưa có số đo hiệu năng trong bản thiết kế này.
- Danh sách khoá kỹ thuật phải đủ. Sót khoá có thể thay ID / cấu hình thành placeholder và làm hỏng request.
  Ngược lại, PII nằm trong trường bị bỏ qua như `metadata`, `tools`, `user` sẽ không được che; đây là giới hạn của
  hướng đã chốt. Khoá kỹ thuật hoặc định dạng block mới cần được kiểm tra khi provider thay đổi request.
- Version cũ có parser cũng chuyển sang quét chung khi chạy code mới. Sau khi lưu version mới bỏ parser, kiểu
  lỗi / provider theo host có thể khác trước, nhất là host trung gian; cần kiểm thử tương thích.

## 4. Kiểm thử

Đây là các kiểm thử cần thực hiện khi triển khai, chưa phải kết quả đã chạy:

- Unit test danh sách trường và kết quả che cho body Anthropic, OpenAI Chat, Responses và body web giả có
  `conversation_id` / `parent_message_id` / khoá `Id`. Quét cả trường lạ và chuỗi lồng; giữ nguyên toàn bộ khoá
  kỹ thuật top-level, `SKIP_KEYS`, ID ở mọi cấp, block thinking / reasoning và signature.
- Kiểm tra ảnh ở trường được chọn ngoài `messages` / `input` vẫn được `images.image_blocks` tìm thấy; `unsent`
  dùng cùng danh sách trường và không lưu body nếu che thất bại.
- Unit test bảng endpoint: `mask` không parser ở cả hai cấp; parser cũ hợp lệ vẫn đọc được, không thu hẹp trường
  quét; parser sai hoặc đi với hành động khác bị từ chối. Kiểm tra ưu tiên parser cũ, suy kiểu lỗi theo host,
  host giả chứa tên provider và host khác trả `plain`; kiểm tra provider dùng cho `image_config`.
- Test interceptor với mitmproxy thật, upstream HTTPS giả trên localhost: endpoint `mask` không parser che được
  `prompt_text`; upstream nhận `model`, ID và thinking signature nguyên vẹn; version cũ có parser vẫn chạy.
  JSON lỗi / không phải object và lỗi dịch vụ phải chặn, không gửi request chưa che lên upstream.
- Admin API / UI: không có Parser hoặc danh sách parser trong `GET /api/endpoints`; lưu Che PII cho host mới
  được ngay và version mới không có `parser`, kể cả khi sửa từ version cũ.

Dùng Postgres và audit / trace tạm, tắt NER / vision thật cho test thường theo `CLAUDE.md`; không gọi provider thật,
không dùng database hoặc log thật.
