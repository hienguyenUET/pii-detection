# Rule PII áp dụng ngay, endpoint tách khỏi version, version = bản chụp

Trạng thái: **đã duyệt và làm 11/12/2026**. Thay [bản nháp dùng chung](2026-12-11-policy-draft-versions.md) (bỏ hướng nháp).

Người dùng chốt ngày 11/12/2026:

- Bỏ nút Huỷ / Lưu ở tab Endpoint và PII.
- Endpoint không liên quan đến version: sửa (Áp dụng trong popup, Xoá) là ghi luôn, proxy dùng trong vài giây.
- Rule PII (Keyword, Regex, Tên người, NER / OCR): mỗi thao tác tự lưu và áp dụng ngay.
- Version tạo lúc nào cũng được, kể cả khi không có thay đổi; luôn chụp các rule đang có.

Sửa đổi ngày 11/12/2026 (người dùng yêu cầu): bỏ tab con **Tên người** khỏi PII (rule tên vẫn chạy ở backend, sửa
`names.json` rồi import); tab **NER / OCR** có nút **Lưu** / **Huỷ** riêng cho từng panel, không còn lưu khi rời ô.

## 1. Hiện trạng

- `policy.policy_versions` bất biến, chứa cả rule lẫn bảng endpoint. Proxy dùng version trong `policy_state`. Số
  version này được ghi vào trace (`policy_version`), bảng `metrics`, log inspector và là "run" của Monitoring.
- Admin đang có nháp (`policy_draft`), Lưu ghi vào nháp, tab Version tạo version từ nháp.

## 2. Mô hình mới

### 2.1 Rule PII: bản sửa (revision) tự kích hoạt

- Giữ nguyên `policy_versions` / `policy_state` / `policy_events` và trigger bất biến, nhưng mỗi dòng nay là một
  **bản sửa** (revision, hiển thị `r12`): mỗi thao tác sửa rule trên Admin tạo một bản sửa = bản đang chạy + phần vừa
  sửa, rồi kích hoạt luôn trong cùng transaction (đường `save_sections(..., activate=True)` đã có, có kiểm tra
  `base_version` dưới khoá ghi, người khác vừa sửa thì 409 và trang tải lại).
- Proxy không đổi cách đọc: vẫn là dòng đang kích hoạt, hỏi lại mỗi 2 giây. Trace / metrics / log vẫn ghi số này (nay
  là số bản sửa), nên biết chính xác request đã chạy với rule nào.
- Bản sửa mới không còn phần `endpoints` (xem 2.2). Dòng cũ có phần này thì bị bỏ qua.

### 2.2 Endpoint: bảng riêng, không version

```text
policy.endpoint_config     một dòng: content (JSON bảng endpoint), revision, updated_at, updated_by
policy.endpoint_revisions  bất biến (trigger như policy_versions): revision, at, author, note, content
```

- Lần đầu (bảng trống): chép phần `endpoints` của bản đang kích hoạt (hoặc `rules/endpoints.json`).
- Admin ghi cả bảng mỗi lần Áp dụng / Xoá, kèm `revision` đã xem (lệch -> 409, tải lại). Ghi đồng thời một dòng
  `endpoint_revisions` để biết ai đổi gì, lúc nào.
- `PolicyStore.current()` ghép: rule của bản đang kích hoạt + bảng endpoint hiện tại (cũng hỏi lại mỗi 2 giây). Thiếu /
  hỏng bảng endpoint thì lỗi như hiện nay (fail closed). Trace ghi thêm `policy.endpoints_revision`.
- CLI `import` đọc `rules/endpoints.json` thì ghi vào `endpoint_config` (thay cho phần endpoints của version);
  `export` xuất bảng hiện tại.

### 2.3 Version = bản chụp (tag)

```text
policy.policy_tags   tag (số version, v5), revision FK policy_versions, created_at, author, note
```

- **Tạo version**: luôn được, chụp bản sửa đang chạy (tức rule hiện có). Không có thay đổi gì vẫn tạo tag mới.
  Không chứa endpoint.
- **Kích hoạt** một version: kích hoạt lại bản sửa của nó (quay về rule lúc chụp); thao tác sửa tiếp theo dựa trên đó.
- Lần đầu (bảng tag trống): mỗi version cũ thành tag cùng số (v1..v4 -> r1..r4) để danh sách không mất; tag mới tiếp
  số sau tag lớn nhất.

## 3. Admin

API:

| Route | Quyền | Việc |
|---|---|---|
| `GET /api/endpoints` | mọi tài khoản | bảng endpoint hiện tại + `revision` |
| `POST /api/endpoints` | admin | `{endpoints, revision}`: ghi và áp dụng ngay |
| `GET /api/rules` | admin | rule của bản đang chạy + `revision` (số bản sửa) |
| `POST /api/rules` | admin | `{section, value, revision}` với section ∈ dictionary, regex, names, detection: tạo bản sửa và kích hoạt |
| `GET /api/versions` | mọi tài khoản | danh sách version (tag), bản sửa đang chạy, lịch sử (sửa rule, tạo version, kích hoạt) |
| `POST /api/versions` | admin | `{note}`: tạo version từ rule hiện có |
| `POST /api/versions/{tag}/activate` | admin | quay rule về version đó |

Bỏ `/api/draft*`. Bảng `policy_draft` đã tạo trong database được để nguyên, không dùng (không xoá bảng cũ).

UI:

- Endpoint: bỏ Huỷ / Lưu và badge "Chưa lưu". Áp dụng trong popup, Xoá (sau hộp xác nhận), "Thêm vào Endpoint config"
  từ Traffic: gửi ngay; lỗi thì báo và tải lại bảng.
- PII › Keyword / Regex: Áp dụng trong popup, Bật/Tắt, Xoá gửi ngay. NER / OCR: mỗi panel có Lưu / Huỷ, chỉ bật khi
  giá trị khác giá trị đang chạy; Lưu (hoặc Enter) mới gửi, Huỷ (hoặc Esc) bỏ phần đang sửa, rời ô không gửi; giá trị
  ngoài 0–1 thì báo lỗi, không gửi. Không có tab Tên người (link `#pii/names` cũ về Keyword).
- PII › Version: panel "Tạo version" (ô ghi chú + nút **Tạo version**, luôn bật); bảng version có cột bản sửa, nhãn
  "Đang dùng" cho version trùng bản sửa đang chạy, nút Kích hoạt (quay về). Rule đã sửa sau version mới nhất thì ghi
  "Rule hiện tại (r15) chưa có version".
- Monitoring / Traces: số version của request hiện là số bản sửa; thêm tag nếu có (ví dụ `r12 · v5`). Thông số
  Monitoring bỏ số host / endpoint (không còn thuộc version).
- Viewer: như cũ (chỉ xem Version, Endpoint).

## 4. Rủi ro

- Sửa rule có hiệu lực ngay: một keyword sai là áp dụng luôn. Regex / ngưỡng sai vẫn bị chặn bởi kiểm tra
  `parse()` trước khi ghi. Quay lại bằng Kích hoạt version cũ.
- Số bản sửa tăng theo từng thao tác: Monitoring có nhiều "run" hơn; lọc theo version (tag) gộp được sau nếu cần.

## 5. Test

- `test_policy_store`: bản sửa tự kích hoạt, endpoint_config (seed, revision 409, bất biến của endpoint_revisions,
  `current()` ghép endpoint mới trong 2 giây, hỏng thì fail closed), tag (tạo khi không đổi gì, migrate tag cũ,
  kích hoạt tag).
- `test_admin`: route mới, quyền viewer, bỏ `/api/draft`.
- `test_inspector` / `test_interceptor`: đổi endpoint không cần version mới.
- Playwright: không còn nút Huỷ / Lưu; sửa keyword / endpoint gửi ngay; NER / OCR lưu bằng nút Lưu từng panel, Huỷ không gửi; tạo version khi
  không có thay đổi.
- Cập nhật `diagrams/database.mmd`, `diagrams/proxy.mmd`, README, CLAUDE.md.
