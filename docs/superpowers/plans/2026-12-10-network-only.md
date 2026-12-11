# Tách network khỏi hệ thống demo

Phạm vi đã được người dùng chốt: chỉ tập trung network; chuyển backend, frontend, MDM, laptop demo và tài liệu cũ sang `legacy/`. Không đổi sang mitmproxy trong lần này.

- [x] Thêm test HTTP thật: gọi AI không token, che dữ liệu, dùng policy mặc định, không lộ API quản trị và không chuyển credential của client lên provider.
- [x] Lưu nguyên phần cũ (kể cả thay đổi chưa commit); chuyển CSV/catalog cần cho detector vào `network/data/`.
- [x] Gỡ xác thực và tích hợp web khỏi proxy; giữ masking, audit, trace, streaming và xử lý lỗi.
- [x] Đặt công cụ khởi tạo Postgres trong network, chỉ tạo role/schema policy; sửa test và Docker Compose để không phụ thuộc legacy.
- [x] Cập nhật README, hướng dẫn, sơ đồ và gitignore; chạy test network, kiểm tra Compose và rà soát diff.

Quyết định: dùng lại CsvRecords đã có thay cho dữ liệu company thuộc backend. Giữ Postgres PolicyStore để không viết lại cơ chế version/rollback. Không xoá database/volume đang có, không commit những thay đổi sẵn có của người dùng. Làm trực tiếp trong workspace hiện tại để giữ đầy đủ thay đổi chưa commit.

Mốc ban đầu: 100 test network qua khi chạy ngoài sandbox (sandbox chặn localhost/Postgres).

Kết quả: 86 test proxy, 20 test firewall và 7 test vision qua; Compose config hợp lệ (7 service network,
không mount legacy, cổng publish loopback). Kiểm tra checksum: 86 file lưu trữ giữ nguyên nội dung,
CSV/catalog khớp bản gốc; secret/token/cache vẫn gitignore. Review độc lập không báo lỗi quan trọng.
Không build/chạy lại toàn bộ Docker, không gọi AI thật, không chạy OCR/VLM thật, không restart process hay commit.
Lệnh unittest discovery phải bỏ `-t .` vì proxy là namespace package không có __init__.py trên Python 3.12;
lệnh README đã sửa và chạy thành công. Test quyền backend được lưu ở legacy, không chạy trong network.
