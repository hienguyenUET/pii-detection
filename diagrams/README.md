# Sơ đồ network

- [overview.mmd](overview.mmd): client → mitmproxy → provider (host khai báo được giải mã, host khác đi tunnel), inspector (lõi che) và các service nội bộ phía sau, Admin UI, bên giám sát (stack.py / container control: lấy mẫu health, restart), vùng mạng; client không đặt proxy vẫn gọi thẳng được provider.
- [proxy.mmd](proxy.mmd): CONNECT → giải mã hay tunnel → gọi inspector → bảng endpoint (mask / pass / block / chưa cấu hình) → che → gửi → trả lại giá trị gốc trong phản hồi (dòng bật, qua Redis); mọi nhánh chặn kèm mã lỗi, audit/trace, endpoint đã gặp.
- [ner.mmd](ner.mmd): service NER và lớp phát hiện trong inspector.
- [vision.mmd](vision.mmd): resize, OCR, VLM, che chữ và kiểm tra lại ảnh.
- [database.mmd](database.mmd): kho policy Postgres (version bất biến, gồm bảng endpoint), `endpoint_seen`, `accounts.users` cho Admin UI và cột của trace SQLite (Admin UI đọc chỉ đọc cho tab Traces).

Sơ đồ hệ thống demo đầy đủ nằm trong `legacy/diagrams/`. Sơ đồ network không có xác thực thiết bị; Admin UI quản lý bảng endpoint, version và xem trace.

Các sơ đồ ở đây mô tả code đang chạy. Kiến trúc đích (ICAP, ép cả mạng) nằm trong [docs/design/](../docs/design/README.md) và chưa triển khai.
