# Sơ đồ

Các sơ đồ Mermaid của hệ thống. Bắt đầu từ [overview.mmd](overview.mmd), rồi mở file chi tiết của từng component.

Quy ước: nét liền = đã implement, nét đứt = khuyến nghị / chưa implement.

## Mục lục

- [overview.mmd](overview.mmd): tổng quan, Laptop → Backend → Network → Internet, kèm model của từng service
  - [frontend.mmd](frontend.mmd): UI (React + Material UI, nginx :3000): đăng nhập, chat, trace
  - [backend.mmd](backend.mmd): web backend (`backend/web/app.py`, :8000): phiên ký HMAC, `/api/*`, lịch sử chat
  - [proxy.mmd](proxy.mmd): reverse proxy (`network/proxy/reverse_proxy.py`, :8080): xác thực, policy, che dữ liệu, chuyển tiếp, audit, trace
    - [ner.mmd](ner.mmd): lớp NER (client trong proxy + service `network/ner/server.py`, :8090)
    - [vision.mmd](vision.mmd): quét ảnh (`ImageScan` + service `network/vision/server.py`, :8091: resize, OCR, VLM, redact)
  - [firewall.mmd](firewall.mmd): firewall (`network/firewall/forward_proxy.py`, :3128), lối ra web duy nhất của laptop
- [database.mmd](database.mmd): sơ đồ ER mọi bảng (Postgres `accounts` / `chat` / `company` / `policy`, SQLite `traces.db`)
- [old/flow.mmd](old/flow.mmd): sơ đồ cũ gộp một file, giữ để tham khảo, không cập nhật nữa

## Cập nhật

- Luồng, service hoặc model thay đổi → sửa file của component đó; thêm / bớt component, liên kết hoặc model → sửa cả `overview.mmd` và mục lục ở trên.
- Schema thay đổi (`CREATE TABLE`) → sửa `database.mmd`.
- Thêm file sơ đồ mới → thêm một dòng vào mục lục.
