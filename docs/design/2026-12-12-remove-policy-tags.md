# Tạm bỏ version (tag) của rule PII

Trạng thái: **đã duyệt và làm 12/12/2026**. Sửa phần version của [rule áp dụng ngay](2026-12-11-live-rules-endpoint-config.md).

Người dùng chốt ngày 12/12/2026: tạm thời bỏ hẳn tính năng version (tag vN): tab PII › Version, API tạo / kích
hoạt version. Bảng trong DB giữ nguyên, không xoá. Bản sửa rule (rN) vẫn như hiện tại.

## 1. Hiện trạng

- Mỗi lần sửa rule trên Admin UI tạo một **bản sửa** bất biến (`policy_versions`, rN) và kích hoạt luôn. Số rN được
  ghi vào trace (`policy_version`), bảng `metrics`, log inspector; Monitoring có bảng "Theo bản sửa" và bộ lọc
  "Bản sửa".
- **Version** (`policy_tags`, vN) là tag trỏ tới một bản sửa: tab PII › Version tạo tag từ rule đang chạy, kích hoạt
  tag = kích hoạt lại bản sửa đó (quay rule về lúc chụp). Bootstrap trên kho trống tạo v1. `ensure_schema` tạo bảng
  `policy_tags` và, lần đầu, chép mỗi bản sửa cũ thành một tag cùng số. Viewer chỉ thấy tab con Version trong PII.

## 2. Thay đổi

### 2.1 Bỏ

- Admin API: `GET /api/versions`, `POST /api/versions`, `POST /api/versions/{tag}/activate` (gọi nữa thì 404 như
  API không có). Bỏ `Admin.versions / create_version / activate` trong `admin/server.py`.
- Admin UI: tab con **Version** của PII (`Versions` trong `PolicyPages.jsx`, mục `versions` trong `PII_SUBS`).
  Link `#pii/versions`, `#versions` cũ chuyển về `#pii/keyword` (admin).
- Viewer: PII không còn tab con nào cho viewer nên mục **PII** ẩn khỏi sidebar của viewer; `#pii/...` với viewer về
  trang Endpoint. Rule vẫn chỉ admin xem như hiện tại.
- `policy_store.py`: bỏ `tag()`, `activate_tag()`, `tags()`; bootstrap không tạo v1; `versions()` không còn cột
  `tags`, `events()` không gộp sự kiện tag; CLI `list` không in cột version; docstring đầu file bỏ phần Version.
- `ensure_schema`: không tạo `policy_tags` nữa, bỏ đoạn chép bản sửa cũ thành tag; `WRITE_LOCK` không khoá
  `policy_tags` (kho mới không có bảng này).

### 2.2 Giữ

- Bảng `policy.policy_tags` trên DB đang có: không xoá, không đọc, không ghi (như `policy_draft`). Bật lại tính năng
  thì đọc lại được tag cũ.
- Bản sửa rN, `policy_state`, `policy_events`, trigger bất biến; `policy_version` trong trace / metrics / log;
  Monitoring "Theo bản sửa" và bộ lọc "Bản sửa"; chi tiết trace vẫn ghi rule rN đã dùng.
- Quay rule về bản cũ chỉ còn qua CLI: `uv run proxy/policy_store.py activate BẢN_SỬA --author TÊN` (đã có).
  Admin UI không còn nút quay về.

### 2.3 Tài liệu, sơ đồ, test

- Cập nhật `CLAUDE.md`, `README.md`, `docs/design/README.md`, `diagrams/database.mmd` (bỏ quan hệ `POLICY_TAGS`,
  ghi chú bảng giữ lại không dùng), `diagrams/overview.mmd` (bỏ "version (tag)", "tạo version").
- Test: bỏ test tag ở `proxy/test_policy_store.py`, thêm test kho mới không tạo `policy_tags` và bảng `policy_tags`
  có sẵn vẫn còn nguyên sau `ensure_schema`; `admin/test_admin.py` kiểm tra `/api/versions` trả 404; E2E bỏ phần tab
  Version, kiểm tra PII chỉ còn Keyword / Regex / Khoá JSON / NER / OCR và viewer không thấy mục PII; `serve.py` bỏ
  kho tag giả.

## 3. Rủi ro

- Mất cách quay rule về bản cũ trên UI: lỡ sửa sai thì sửa lại tay hoặc dùng CLI `activate`.
- Kho DB cũ còn bảng `policy_tags` không dùng; không ảnh hưởng proxy.
