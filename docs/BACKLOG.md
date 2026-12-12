# Backlog

Việc đã ghi nhận nhưng chưa làm, kèm lý do và chỗ bàn chi tiết. Việc nào lớn thì cần bản thiết kế được duyệt trong
[docs/design/](design/README.md) trước khi code.

## Chờ người dùng quyết định

- **Trả lại giá trị gốc: dạng placeholder model viết khác** (13/12/2026, câu 2 của
  [thiết kế](design/2026-12-13-restore-placeholders.md)). Hiện chỉ đổi đúng `[NHÃN_n]` chữ hoa. Cần chốt có đổi cả
  `[person_name_1]`, `PERSON_NAME_1`, `[PERSON NAME 1]` không. Đổi rộng thì bắt được nhiều hơn nhưng có thể đổi nhầm tên
  biến trong code.
- **Trả lại giá trị gốc: request dùng hội thoại phía server** (13/12/2026, câu 5). Hiện vẫn che và gửi, không trả lại
  (`restore = stateful`). Cần chốt: giữ như vậy, chặn hẳn, hay làm kho ánh xạ theo hội thoại (giai đoạn B: cần xác thực
  người dùng, mã hoá, thời hạn).

## Chưa làm

- Trả lại giá trị gốc: tổng `restored` trong bảng `metrics`, cột "Đã trả lại" ở tab Che dữ liệu của Traces.
- Trả lại giá trị gốc: theo dõi uptime / restart Redis trong Monitoring › Dịch vụ; `uv run proxy` tự chạy Redis ở máy dev.
- Trả lại giá trị gốc: WebSocket; phản hồi vẫn nén dù đã xin `identity`.
