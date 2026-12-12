# Trả lại giá trị gốc trong phản hồi (giai đoạn A: API không giữ trạng thái)

Trạng thái: **đã duyệt và làm (13/12/2026)**. Sau khi provider (Claude, ChatGPT...) trả lời, proxy đổi placeholder
(`[CUSTOMER_NAME_1]`, `[EMAIL_2]`...) trong phản hồi về lại giá trị gốc trước khi tới máy người dùng. Giai đoạn A chỉ
làm cho API mà mỗi request mang đủ lịch sử. Dịch vụ giữ hội thoại phía server và web AI để giai đoạn B (mục 9).

Người dùng chốt ngày 13/12/2026:

| # | Câu hỏi | Quyết định |
|---|---|---|
| 1 | Mặc định | Tắt; admin bật / tắt từng dòng trên trang Endpoint |
| 2 | Dạng placeholder được đổi | **Chưa quyết định** (backlog). Tạm thời chỉ đổi đúng dạng proxy sinh ra `[NHÃN_n]` |
| 3 | Nhiều cách viết của một giá trị | Mỗi cách viết một placeholder ("Yamada Taro" → `[CUSTOMER_NAME_1]`, "山田太郎" → `[CUSTOMER_NAME_2]`), trả lại đúng chữ đã gõ: không làm đổi prompt hay response |
| 4 | Chỗ giữ bảng ánh xạ | Kho tạm trong RAM: Redis |
| 5 | Request dùng hội thoại phía server | **Tính sau** (backlog). Tạm thời: vẫn che và gửi, không trả lại |
| – | Đánh số theo bản ghi (`[CUSTOMER_1_EMAIL]`) | Không làm; mapping bình thường, mỗi nhãn đánh số riêng |

## 1. Hiện trạng trước thay đổi

- Inspector che body trong một `MaskSession`. Bảng `placeholders: (nhãn, khoá gộp) → [NHÃN_n]` sống trong request.
  Dictionary gộp các biến thể của một bản ghi, regex / NER gộp theo chữ chuẩn hoá, tên rút gọn gộp vào tên đầy đủ.
- Inspector chỉ trả proxy body đã che. Phản hồi đi thẳng qua `Capture` (giữ phần đầu / đuôi cho trace), người dùng nhận
  phản hồi còn placeholder.

## 2. Mục tiêu

1. Dòng mask bật "Trả lại gốc": phản hồi JSON thường lẫn SSE tới client với giá trị gốc thay cho placeholder, kể cả
   tham số tool_use / tool_calls.
2. Bảng ánh xạ không vào trace, audit, log, metrics. Trace vẫn lưu phản hồi **đã che**.
3. Không làm chậm stream: chỉ giữ lại sự kiện có đuôi giống phần đầu một placeholder, tới sự kiện cùng luồng kế tiếp.
4. Lỗi khi trả lại: phần còn lại tới client ở dạng đã che, không chặn, không cắt luồng (không lộ dữ liệu: client chính
   là người đã gửi giá trị gốc).

## 3. Luồng

```mermaid
sequenceDiagram
    participant C as Client
    participant P as Proxy (adapter)
    participant I as Inspector
    participant R as Redis (restore)
    participant U as Provider
    C->>P: request (giá trị gốc)
    P->>I: POST /v1/inspect
    I->>R: SET restore:khoá {placeholder: chữ gốc} EX 600
    I-->>P: body đã che + restore_key
    P->>U: request đã che (accept-encoding: identity)
    U-->>P: phản hồi / SSE (placeholder)
    P->>R: GETDEL restore:khoá
    Note over P: Capture giữ bản đã che cho trace,<br/>rồi Restore đổi placeholder
    P-->>C: phản hồi (giá trị gốc)
    Note over P: response / error hook: bỏ bảng,<br/>khoá chưa dùng thì DEL
```

### 3.1 Inspector

- `MaskSession.exact` (bật khi dòng có `restore`): khoá của placeholder là **chữ gốc đúng như trong request**, không phải
  khoá gộp. Mỗi cách viết một placeholder; cùng chữ thì cùng placeholder. Dòng không bật giữ cách gộp như cũ.
- `MaskSession.originals`: placeholder → chữ gốc, ghi khi cấp placeholder mới. `fork()` dùng chung (ảnh cũng có trong
  bảng). Giá trị policy cho gửi nguyên văn không có placeholder nên không vào bảng.
- `MaskSession.reserve(body)`: trước khi che, ghi lại số của mọi chuỗi dạng placeholder đã có trong body (kể cả block
  thinking có chữ ký không quét). Số mới bỏ qua các số đó, nên phản hồi nhắc placeholder cũ không bị đổi nhầm.
- `pipeline.mask()` đặt `Decision.restore` (chỉ trong inspector) ở nhánh gửi đi; request có `previous_response_id` /
  `conversation` hoặc path `/v1/threads`, `/v1/assistants` thì không (`restore = stateful` trong span mask).
- `Inspector.save_restore()` ghi bảng vào Redis với khoá ngẫu nhiên 128 bit, Decision chỉ mang `restore_key`. Trạng thái
  ghi vào span `mask` (`restore`: on / empty / store_off / store_error / stateful). Kho tắt / lỗi không chặn request.
- `to_wire` không có bảng; `from_wire` kiểm tra `restore_key` (32 ký tự hex, chỉ với forward), sai thì chặn như mọi trả
  lời sai định dạng của inspector.

### 3.2 Kho tạm Redis (`proxy/restore_store.py`)

- Chỉ RAM (`--save "" --appendonly no`), không publish cổng, mạng internal `restore` chỉ inspector và proxy vào được.
- ACL (`secrets/restore/users.acl`, service `restore-secrets` sinh lần đầu): user `default` tắt; `inspector` chỉ
  `SET` / `DEL`, `proxy` chỉ `GETDEL` / `DEL`, cả hai chỉ trên khoá `restore:*`. Không ai `KEYS` / `SCAN` được, nên proxy
  chỉ lấy được bảng của request nó đang có khoá.
- Bảng hết hạn sau `PROXY_RESTORE_TTL` (600 giây) nếu không có phản hồi; proxy `GETDEL` ngay khi phản hồi bắt đầu về.
- URL phải là địa chỉ nội bộ (như `PROXY_INSPECTOR_URL`). Biến: `INSPECTOR_RESTORE_REDIS_URL`, `PROXY_RESTORE_REDIS_URL`
  (hoặc `_FILE`). Máy dev chạy `redis-server` tại chỗ; không đặt URL thì tính năng tắt.
- Sau `GETDEL`, bảng nằm trong bộ nhớ của proxy tới khi phản hồi xong (proxy phải gửi chữ gốc cho client nên không
  tránh được), rồi bị bỏ.

### 3.3 Proxy (`proxy/restore.py`, `interceptor.py`)

- Có `restore_key` thì request gửi đi có `accept-encoding: identity`.
- `responseheaders`: lấy bảng, kiểm tra định dạng, dựng `Restore`; hàm stream thành `Capture → Restore`. Bỏ
  `content-length`, client HTTP/1 nhận `transfer-encoding: chunked`. Phản hồi vẫn nén thì không đổi (`skipped = encoding`).
- `restore.py` thuần, không import lõi (test cách ly hiện có vẫn qua). Hàm stream trả list (có thể rỗng), không trả
  `b""`, vì mitmproxy gửi `b""` thành chunk rỗng và client HTTP/1 chunked coi là hết phản hồi.
- Mẫu đổi: `\[[A-Z][A-Z0-9_]*_\d+\]`, đúng chữ hoa. Không có trong bảng thì giữ nguyên.

## 4. Định dạng phản hồi

### 4.1 JSON thường

Đệm cả phản hồi, tối đa `PROXY_RESTORE_MAX_BYTES` (8 MiB, quá thì phần còn lại đi nguyên văn, `skipped = size`). Đổi
trong mọi chuỗi trừ block `thinking` / `redacted_thinking` / `reasoning` và khoá `signature` / `encrypted_content`.
Không có gì để đổi thì gửi nguyên byte gốc. Content-Type không phải JSON / SSE thì không đổi.

### 4.2 SSE

1. Gom byte tới dòng trống thành một sự kiện. Sự kiện không có dữ liệu hoặc `ping` đi ngay.
2. **Delta chữ** (bảng dưới): nếu chữ (cộng đuôi dời từ sự kiện trước) kết thúc bằng phần đầu của một placeholder
   (`[` + chữ hoa / số / `_`, ngắn hơn placeholder dài nhất trong bảng) thì **giữ cả sự kiện**. Sự kiện cùng luồng kế
   tiếp tới: gửi sự kiện đang giữ với phần trước đuôi, dời đuôi sang sự kiện sau. Không thêm / bớt / đổi thứ tự sự kiện
   (OpenAI Responses có `sequence_number`).
3. Sự kiện khác tới khi đang giữ (kết thúc luồng, sự kiện có JSON khác): gửi sự kiện đang giữ với cả đuôi (không còn gì
   để ghép) rồi tới sự kiện đó.
4. Sự kiện JSON khác: đổi placeholder nằm trọn trong một chuỗi (`*.done`, `response.completed`, `message_start`...).
5. Tham số tool là mẩu JSON: giá trị gốc chèn ở dạng đã escape (`json.dumps(v)[1:-1]`).

| API | Delta chữ (khoá luồng) | Không đụng |
|---|---|---|
| Anthropic Messages | `content_block_delta`: `text_delta.text`, `input_json_delta.partial_json` (`index`) | `thinking_delta`, `signature_delta`, block thinking |
| OpenAI Chat Completions | `choices[i].delta.content`, `delta.tool_calls[j].function.arguments` | |
| OpenAI Responses | `response.output_text.delta` (`item_id` + `content_index`), `response.function_call_arguments.delta` (`item_id`) | item `reasoning`, `encrypted_content` |

### 4.3 Lỗi

Lỗi bất kỳ trong `Restore`: sự kiện đang giữ, byte còn trong bộ đệm và phần sau đi nguyên văn (đã che), span `restore`
có `error` (tên lỗi). Không chặn, không cắt luồng.

## 5. Các trường hợp cần nói rõ

- **Lượt sau**: client gửi lại lịch sử có giá trị gốc, lượt sau được che lại từ đầu, số có thể khác lượt trước; model
  không nhớ lượt trước nên không ảnh hưởng. Block thinking còn placeholder cũ: 3.1 tránh trùng số.
- **Exact và prompt cache**: cùng chữ thì cùng placeholder trong một request, nên prefix giữa các lượt vẫn ổn định như
  trước.
- **Exact và chất lượng câu trả lời**: model thấy "Yamada Taro" và "山田太郎" là hai placeholder khác nhau, không còn biết
  là cùng một người. Đây là đánh đổi người dùng chọn để trả lại đúng chữ.
- **Ảnh**: placeholder phủ trên ảnh có trong bảng, model đọc ra và nhắc lại thì cũng được đổi. Ảnh do model sinh không sửa.

## 6. Cấu hình và giao diện

- Bảng endpoint có khoá `restore` (bool) cho host và sub-endpoint, chỉ có tác dụng khi action là mask; thiếu = tắt.
  Ghi ngay như các khoá khác (revision, không thuộc version).
- Admin UI › Endpoint: cột **Trả lại gốc** (Bật / Không trên dòng Che PII), mục **Bật / Tắt trả lại gốc** trong menu
  Thao tác, ô chọn trong popup sửa. Viewer chỉ xem.

## 7. Trace

- Span `mask`: `restore` (trạng thái phía inspector), `restore_placeholders` (số placeholder trong bảng).
- Span `restore` (proxy): `format` (sse / json / none), `placeholders`, `restored` (số lần đổi theo nhãn), `unknown`
  (placeholder không có trong bảng), `skipped` (store_off / store_error / expired / invalid / encoding / content_type /
  size), `error`, `ms`. Không có giá trị gốc.
- Phản hồi trong trace là bản trước khi đổi.

## 8. Thay đổi theo file

| File | Thay đổi |
|---|---|
| `proxy/detector.py` | `exact`, `originals`, `reserve()`, dùng chung qua `fork()` |
| `proxy/pipeline.py` | bật exact / reserve theo dòng, đặt `Decision.restore`, nhận diện request stateful |
| `proxy/inspection.py` | `Decision.restore` (không qua wire), `restore_key` trong `to_wire` / `from_wire` |
| `proxy/inspector.py` | ghi bảng vào Redis (`save_restore`) |
| `proxy/restore_store.py` (mới) | Redis (SET / GETDEL / DEL), kiểm tra URL nội bộ, sinh ACL |
| `proxy/restore.py` (mới) | đổi placeholder cho JSON và SSE |
| `proxy/interceptor.py` | `accept-encoding: identity`, `Capture → Restore`, span `restore` |
| `proxy/endpoints.py`, `admin/ui/src/Endpoints.jsx` | khoá `restore`, cột và nút trên trang Endpoint |
| `docker-compose.yml` | `restore-secrets`, `restore-redis`, mạng `restore` |
| `diagrams/proxy.mmd`, `diagrams/overview.mmd` | bước trả lại giá trị gốc, Redis |

## 9. Chưa làm (backlog, [docs/BACKLOG.md](../BACKLOG.md))

- Câu 2: đổi cả dạng model viết khác (`[person_name_1]`, `PERSON_NAME_1`...).
- Câu 5 và giai đoạn B: kho ánh xạ theo hội thoại cho OpenAI Responses có `previous_response_id`, Assistants, web
  ChatGPT / Claude.ai. Cần xác thực người dùng (giai đoạn 3) và thiết kế riêng.
- Tổng `restored` trong bảng `metrics` và cột "Đã trả lại" ở tab Che dữ liệu (hiện xem ở span `restore`).
- Giám sát uptime / restart Redis trong Monitoring › Dịch vụ; launcher `uv run proxy` tự chạy Redis ở máy dev.
- WebSocket, phản hồi nén mà provider không chịu bỏ nén.

## 10. Kiểm thử

- `proxy/test_restore.py`: placeholder bị cắt ở mọi vị trí giữa hai delta và mọi cách cắt TCP (Anthropic), từng ký tự
  một delta, tham số tool có `"` `\` tiếng Nhật, ping chen giữa, thinking không đổi, OpenAI Chat (nội dung + tool call +
  `[DONE]`), OpenAI Responses (`sequence_number` giữ nguyên, `encrypted_content` không đổi), CRLF, hết luồng khi đang giữ,
  lỗi giữa chừng đi nguyên văn, JSON quá lớn / hỏng.
- `proxy/test_interceptor.py` (mitmproxy thật, upstream HTTPS giả, kho trong bộ nhớ): JSON và SSE trả lại đúng chữ
  gốc, hai cách viết hai placeholder, không có giá trị gốc trong traces.db / audit / log inspector / kho sau khi xong,
  bỏ qua số placeholder có sẵn, phản hồi gzip không đổi, kho lỗi vẫn gửi bản đã che, request stateful không trả lại.
- `proxy/test_inspector.py`: bảng vào kho không vào wire, trạng thái kho, `restore_key` sai thì chặn.
- `proxy/test_endpoints.py`: khoá `restore` chỉ có tác dụng với mask, sai kiểu thì báo lỗi.
- `admin/ui/tests/admin.spec.js`: cột, menu Bật / Tắt ghi ngay, ô chọn trong popup, viewer chỉ xem.
