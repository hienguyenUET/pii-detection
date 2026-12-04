# Giao diện Deptspace

Giao diện React dùng Material UI Core (MIT). Các trang là `/login`, `/chat` và `/users`. Chỉ tài khoản `admin` thấy mục quản lý và được gọi API người dùng. Chế độ sáng/tối và ngôn ngữ Anh, Việt, Nhật được lưu trong trình duyệt. Trang chat hiển thị danh sách hội thoại trong một cột cạnh thanh điều hướng trên màn hình rộng và trong menu trên màn hình nhỏ. Mỗi hội thoại lấy câu hỏi đầu tiên làm tiêu đề. Khi hỏi tiếp, app gửi lại các lượt của hội thoại đang mở qua proxy. Tải lại trang hoặc đăng xuất sẽ xoá danh sách khỏi bộ nhớ.

## Chạy khi phát triển

Frontend cần Node.js 22.12 trở lên.

Để thử chatbot local, chạy proxy trong `network/` bằng `PROXY_DRY_RUN=1 ORG_OPENAI_API_KEY=demo-only uv run proxy` và web backend trong `backend/` bằng `uv run backend` (cần chạy `uv run mdm/enroll.py` một lần để có service token). Trong `frontend/` chạy:

```sh
npm ci
npm run dev
```

Mở URL Vite in ra. Vite chuyển `/api` tới web backend `http://127.0.0.1:8000` mặc định. Nếu đổi cổng, đặt `DEPT_PROXY_URL` khi chạy Vite. Bản build (`npm run build`) được phục vụ bằng nginx trong `Dockerfile`; `nginx.conf` chuyển `/api` tới service `backend`. Chạy cả hệ thống bằng `docker compose up -d` ở thư mục gốc rồi mở http://127.0.0.1:3000.

Web xác thực bằng bảng `users` trong `backend/data/company.db`. Chat dùng phòng ban của tài khoản để áp dụng policy, che dữ liệu và ghi audit. Tài khoản tạo trên web có thể chat ngay và không tự cấp thiết bị MDM. Quản trị viên có thể đổi tên đăng nhập, tên hiển thị, phòng ban và quyền, đặt lại mật khẩu hoặc xoá tài khoản. Đổi tên đăng nhập, đặt lại mật khẩu và xoá tài khoản kết thúc các phiên của người đó. Cơ sở dữ liệu phải có quyền ghi để quản lý người dùng.

Sau khi đăng nhập, frontend gọi `GET /api/models`. BFF chuyển nguyên danh sách do proxy trả về: proxy giữ key tổ chức trong `network/.env` và tự quyết định model nào dùng được với phòng ban của tài khoản. Frontend chỉ nhận thông tin model và cờ `available`. `PROXY_DRY_RUN=1` dùng danh sách local của provider đã cấu hình, nên có thể dùng giá trị `demo-only` để thử luồng OpenAI. Để gọi API thật, cấu hình key tổ chức trong `network/.env` rồi chạy lại proxy.

Môi trường ngoài máy local cần HTTPS, `WEB_SECURE_COOKIE=1` và mật khẩu riêng cho tài khoản mẫu. Phiên đăng nhập hết hạn sau 8 giờ hoặc khi web backend khởi động lại. Luồng Docker vẫn phục vụ cả client MDM.

## Model và effort

Danh sách model, các mức effort và mặc định của web nằm trong [`network/proxy/models.json`](../network/proxy/models.json). Mặc định hiện tại là `high` cho mọi model. Proxy đọc lại file ở mỗi request, không cần khởi động lại.

Khi đổi model, giao diện chọn effort mặc định từ cấu hình. Ô chat định dạng Markdown ngay khi gõ, ví dụ `# ` tạo tiêu đề và `**chữ đậm**` tạo chữ đậm. Nhấn `Enter` để gửi hoặc để tiếp tục danh sách đang soạn. Dùng `Shift + Enter` để xuống dòng và `Ctrl/⌘ + Enter` để gửi từ bất kỳ vị trí nào trong ô chat. Tin nhắn và câu trả lời đều hiển thị theo định dạng Markdown.

Chạy kiểm thử API với database tạm và upstream loopback từ `backend/` bằng `uv run python -m unittest web.test_app`.
