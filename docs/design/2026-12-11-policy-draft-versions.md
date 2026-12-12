# Bản nháp policy dùng chung, version = tag

Trạng thái: **đã làm 11/12/2026, được thay** bằng [Sửa rule áp dụng ngay, bảng endpoint không thuộc version](2026-12-11-live-rules-endpoint-config.md) (bỏ bản nháp và nút Huỷ / Lưu). Người dùng chọn hướng “Lưu nháp, tag = version” ngày 11/12/2026.

Yêu cầu: mỗi tab sửa policy (PII › Keyword / Regex / Tên người / NER / OCR, Endpoint) có nút Huỷ / Lưu ngay trên
bảng, bên phải; bỏ khung “Ghi chú version + Thao tác” ở cuối trang. Tab Version có nút tạo tag (version mới) khi muốn,
còn Lưu thì giữ thay đổi mà proxy vẫn chạy version cũ.

## 1. Hiện trạng

- Version policy (`policy.policy_versions`) bất biến (trigger chặn UPDATE / DELETE / TRUNCATE); proxy dùng version
  trong `policy.policy_state`.
- Bản nháp chỉ nằm trong state React của trang: Endpoint giữ ở `App.jsx`, rule giữ ở `Rules.jsx`. Tải lại trang hoặc
  đăng xuất là mất. Mỗi lần “Lưu” ở một tab là tạo ngay một version (`save_section` / `save_sections`), nên sửa ba
  tab là ba version, và ghi chú version phải nhập ở từng tab.

## 2. Thay đổi

### 2.1 Bảng `policy.policy_draft`

Một dòng duy nhất (bản nháp dùng chung cho mọi admin), nằm trong schema `policy`, tạo trong `SCHEMA` của
`policy_store.py`:

```text
id          INTEGER PRIMARY KEY CHECK (id = 1)
base_version INTEGER NOT NULL REFERENCES policy.policy_versions (version)   -- version nháp dựa vào
sections    TEXT NOT NULL      -- JSON: chỉ các phần đã sửa, {section: nội dung}, section ∈ rules_loader.SECTIONS; {} = không có nháp
revision    INTEGER NOT NULL   -- tăng mỗi lần lưu / bỏ / tạo version, để phát hiện hai người lưu cùng lúc
updated_at  TEXT NOT NULL
updated_by  TEXT NOT NULL
```

- Không có trigger bất biến: nháp được ghi đè. Dòng nháp không bị xoá (bỏ nháp / tạo version đặt `sections = {}`) để revision luôn tăng, trang đang mở bản cũ lưu là bị từ chối. Version vẫn bất biến như cũ.
- Proxy / inspector không đọc bảng này (`current()` chỉ đọc `policy_state` + `policy_versions`; thêm test).
- Nháp là cấu hình, không chứa dữ liệu người dùng. Keyword có thể là dữ liệu nội bộ nên chỉ admin đọc nội dung nháp.
- Không ghi lịch sử từng lần lưu nháp vào `policy_events`; dòng nháp giữ người sửa / lúc sửa cuối.

### 2.2 `PolicyStore`

- `draft()` → `{base_version, sections, revision, updated_at, updated_by}` hoặc `None`.
- `save_draft(values, author, revision, base_version)`: dưới khoá ghi, `revision` phải khớp dòng hiện có (`0` khi chưa
  có nháp) và `base_version` phải là version trang đang sửa (nháp trống: version đang kích hoạt), sai thì `Conflict`. Nội dung `{active ∪ nháp cũ ∪ values}`
  phải qua `parse()` (sai thì `ValueError`, không ghi), nên nháp luôn hợp lệ. Phần nào trùng hẳn version gốc thì
  bỏ khỏi `sections`.
- `discard_draft(author, revision)`: nháp về trống.
- `tag_draft(author, note, activate, revision)`: tạo version = version đang kích hoạt + các phần của nháp, trong một
  transaction với việc xoá nháp. Nếu version đang kích hoạt đã khác `base_version`: phần nào nháp có sửa mà version
  đang kích hoạt cũng đã đổi so với `base_version` thì `Conflict` (không ghi đè thay đổi của người khác); phần khác thì
  cứ gộp. Trùng nội dung version mới nhất thì không tạo (như `create`). `activate=True` kích hoạt luôn.
- Admin không gọi `save_section` / `save_sections` nữa (giữ trong kho; CLI `import` vẫn tạo version thẳng như cũ).

### 2.3 Admin API

| Route | Quyền | Việc |
|---|---|---|
| `GET /api/draft` | mọi tài khoản | Admin: cả nháp. Viewer: chỉ `base_version`, tên phần đã sửa, người / lúc sửa |
| `POST /api/draft` | admin | `{sections: {...}, revision, base_version}`; lưu nháp. 409 khi revision / base lệch |
| `POST /api/draft/discard` | admin | `{revision}`; bỏ nháp |
| `POST /api/draft/tag` | admin | `{note, activate, revision}`; tạo version từ nháp. 409 khi xung đột |

- `GET /api/endpoints` (admin) và `GET /api/rules` trả nội dung đã gộp nháp kèm `draft` (thông tin nháp như
  `GET /api/draft`); viewer đọc `GET /api/endpoints` vẫn thấy bảng của version đang kích hoạt. `GET /api/versions` trả
  thêm `draft`.
- Tab Endpoint / rule gửi đúng phần của mình: Endpoint gửi `endpoints`; Keyword gửi `dictionary`; Regex gửi `regex`;
  Tên người gửi `names`; NER / OCR gửi `policy` với `detection` đã sửa (các khoá khác của `policy` giữ như cũ).
- Bỏ `POST /api/endpoints` và `POST /api/rules` (tạo version thẳng).

### 2.4 Admin UI

- PII: tab “Ngưỡng” đổi tên thành **NER / OCR**, chia hai panel: “NER” (`ner_min_score`, giải thích dùng cho span model
  NER) và “OCR” (`ocr_min_score`, vùng chữ dưới ngưỡng thì chuyển ảnh sang VLM).
- Bỏ khung “Ghi chú version rule + Thao tác” (PII) và thanh “Ghi chú thay đổi + Thao tác” (Endpoint).
- Mỗi bảng có **Huỷ** và **Lưu** ở đầu bảng, bên phải (cạnh nút thêm). Huỷ: bỏ chỉnh sửa chưa lưu của tab đó, trở
  về nháp trên server. Lưu: ghi phần của tab đó vào nháp; proxy vẫn chạy version cũ. Hai nút bị tắt khi tab không có
  gì chưa lưu; kích thước cố định.
- Các tab giữ chung một `revision`; lưu ở tab này cập nhật revision cho tab kia nên không tự gây 409.
- Tab Version thêm panel **Bản nháp** trên bảng version: dựa trên vX, các phần đã sửa, ai / lúc nào lưu, ô ghi chú,
  nút **Tạo version** (menu: Tạo version / Tạo và kích hoạt) và **Bỏ nháp**. Viewer thấy panel nhưng không có nút.
- Rời trang khi còn chỉnh sửa chưa lưu vào nháp vẫn hỏi như hiện nay (`markDirty`).

## 3. Không làm

- Không cho sửa version đã tạo; không đặt tên tag dạng chữ (tag là số version + ghi chú).
- Không có nhiều nháp / nháp theo người.
- Không đổi cách proxy chọn version, không đổi CLI.

## 4. Test

- `proxy/test_policy_store.py` (hoặc test hiện có của kho): lưu / gộp / bỏ nháp, revision lệch → `Conflict`, nháp
  sai → không ghi, tag khi version đang chạy đổi ở phần khác (gộp) và ở cùng phần (`Conflict`), `current()` không đổi
  khi chỉ lưu nháp.
- `admin/test_admin.py`: quyền admin / viewer của các route mới, viewer không thấy nội dung nháp, route cũ đã bỏ.
- Playwright: Huỷ / Lưu ở Keyword và Endpoint, tab NER / OCR có hai panel, tạo version từ tab Version.
- Cập nhật `diagrams/database.mmd` (bảng mới) và CLAUDE.md.
