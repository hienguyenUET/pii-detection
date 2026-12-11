# Phần hệ thống demo được lưu trữ

Theo phạm vi mới, dự án chỉ phát triển network. Các thư mục/file ở đây giữ nguyên nội dung tại thời điểm tách, bao gồm thay đổi chưa commit của người dùng:

- `backend/`: web API, tài khoản/phiên, lịch sử chat, dữ liệu company, MDM, laptop CLI demo.
- `frontend/`: web chat, quản lý tài khoản, giao diện policy/trace.
- `db/`: công cụ provision database của bản đầy đủ, có accounts/chat/company.
- `network/proxy/reverse_proxy.py`: bản proxy cũ chứa xác thực thiết bị, service token và API cho web.
- `network/proxy/company_records.py`: adapter đọc dữ liệu company thuộc backend.
- `network/proxy/test_policy_store.py`: test cũ, có kiểm tra quyền role backend.
- `network/firewall/`: forward proxy chặn tên miền (:3128, HTTPS tunnel không giải mã), luật `rules.json` và test; `diagrams/network/firewall.mmd` là sơ đồ của nó. Gỡ khỏi network ngày 10/12/2026 vì hiện chưa cần; giữ cả thay đổi chưa commit lúc gỡ.
- `network/api-key-proxy/`: reverse proxy :8080 dùng API key tổ chức (client đổi base URL, bỏ credential client, DRY-RUN khi thiếu key, `allowed_paths`) và test của nó. Thay bằng proxy tầng mạng mitmproxy (`network/proxy/interceptor.py`) ngày 10/12/2026. `network/proxy/` (không có `api-key-`) là bản cũ hơn nữa, từ trước khi tách network.
- `docker-compose.yml`, `README.md`, `CLAUDE.md`, `BACKLOG.md`, `diagrams/`: cấu hình và tài liệu hệ thống demo cũ.

## Database (10/12/2026)

Trong Postgres database `dept`, dữ liệu cũ được đổi tên schema, không xoá: `chat` → `legacy_chat`, `company` → `legacy_company`, `policy` → `legacy_policy` (4 version policy cũ), `accounts` → `legacy_accounts` (bảng users đủ cột cũ: department, full_name, device_id). Chủ sở hữu các schema và bảng này chuyển sang superuser, nên `dept_proxy`, `dept_admin` và `dept_backend` (không còn dùng) không đọc được.

Sau đó `network/db/setup.py` tạo lại schema `policy` mới (v1 nạp từ `proxy/policy.json` + `proxy/rules/`; nội dung che giống v4 cũ, chỉ khác `_comment` của dictionary) và bảng `accounts.users` mới. 11 tài khoản cũ được chép sang bảng mới, giữ username và hash mật khẩu; role `admin` giữ nguyên, `user` thành `viewer`.

Sao lưu trước khi chuyển (gitignore, quyền 600, có hash mật khẩu và dữ liệu demo, không commit):

- `db/backups/dept-2026-12-10-before-archive.dump`: `pg_dump -Fc` của database `dept`; khôi phục bằng `pg_restore`.
- `db/backups/policy-sqlite-truoc-postgres.db`: kho policy SQLite cũ (trước đây ở `network/policy/policy.db`).

Đây là mã tham khảo, **không phải một bản triển khai độc lập có thể chạy ngay**. Các đường dẫn trong tài liệu/code cũ mô tả layout trước khi tách; Compose và công cụ đang được hỗ trợ nằm ở gốc repo và `network/`.

Không xoá database/volume cũ. CSV/catalog cần cho masking được sao chép sang `network/data/`; dictionary network không còn đọc backend hay Postgres company. Secrets, token, venv, node_modules và output cũ nếu có vẫn nằm trong thư mục đã di chuyển và được gitignore; không đưa chúng vào commit.
