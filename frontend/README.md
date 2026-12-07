# Giao diện Deptspace

Giao diện React dùng Material UI Core (MIT). Các trang là `/login`, `/chat`, `/users` và `/traces`. Chỉ tài khoản `admin` thấy mục quản lý người dùng, trang trace và được gọi API của hai trang này. Chế độ sáng/tối và ngôn ngữ Anh, Việt, Nhật được lưu trong trình duyệt. Trang chat hiển thị danh sách hội thoại trong một cột cạnh thanh điều hướng trên màn hình rộng và trong menu trên màn hình nhỏ. Mỗi hội thoại lấy câu hỏi đầu tiên làm tiêu đề. Khi hỏi tiếp, app gửi lại các lượt của hội thoại đang mở qua proxy. Tải lại trang hoặc đăng xuất sẽ xoá danh sách khỏi bộ nhớ.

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

Môi trường ngoài máy local cần HTTPS, `WEB_SECURE_COOKIE=1` và mật khẩu riêng cho tài khoản mẫu. Phiên đăng nhập là token ký, hết hạn sau 24 giờ kể từ lúc đăng nhập (`WEB_SESSION_TTL_HOURS`), không mất khi web backend khởi động lại. Luồng Docker vẫn phục vụ cả client MDM.

## Model và effort

Danh sách model, các mức effort và mặc định của web nằm trong [`network/proxy/models.json`](../network/proxy/models.json). Mặc định hiện tại là `high` cho mọi model. Proxy đọc lại file ở mỗi request, không cần khởi động lại.

Khi đổi model, giao diện chọn effort mặc định từ cấu hình. Ô chat định dạng Markdown ngay khi gõ, ví dụ `# ` tạo tiêu đề và `**chữ đậm**` tạo chữ đậm. Nhấn `Enter` để gửi hoặc để tiếp tục danh sách đang soạn. Dùng `Shift + Enter` để xuống dòng và `Ctrl/⌘ + Enter` để gửi từ bất kỳ vị trí nào trong ô chat. Tin nhắn và câu trả lời đều hiển thị theo định dạng Markdown.

Khi chờ model, chat hiện **Đang suy nghĩ…** kèm đoạn tóm tắt suy nghĩ mới nhất nếu model cung cấp (đoạn mới thay đoạn cũ); câu trả lời bắt đầu thì phần suy nghĩ biến mất và không được lưu. Câu trả lời Markdown hiện dần theo luồng SSE, kể cả khi nhiều chữ đến cùng lúc. Khung chat chỉ tự cuộn theo câu trả lời khi đang ở cuối; kéo lên thì đứng yên. Nút **Dừng phản hồi** đóng kết nối tới backend và proxy. Câu hỏi và phần câu trả lời đã hiển thị vẫn nằm trong hội thoại. Nếu chưa có câu trả lời, ô nhập cũng khôi phục bản nháp.

Hội thoại được backend lưu (xem mục Lịch sử hội thoại trong README gốc): danh sách **Hội thoại gần đây** tải từ server khi đăng nhập, tin nhắn tải khi mở hội thoại, nút thùng rác (hiện khi rê chuột) xoá hội thoại. Câu hỏi hiện bản đã che: sau khi gửi, câu vừa gõ đổi thành đúng bản proxy gửi lên provider. Mỗi lượt chỉ gửi câu hỏi mới, tệp đính kèm và id hội thoại; backend tự lấy lịch sử.

Nút kẹp giấy bên trái ô soạn (hoặc kéo thả / dán tệp) thêm tối đa 5 tệp; `src/attachments.js` đọc tệp thành base64 và kiểm tra loại / dung lượng giống backend (test: `node --test src/attachments.test.js`). Ảnh và PDF có cảnh báo vì proxy không che được dữ liệu bên trong. Sau khi gửi, tên tệp đổi sang bản đã che; bấm tệp chữ tải về bản đã che, bấm ảnh mở ảnh.

Dưới mỗi tin nhắn là giờ gửi (24h) và nút sao chép. Giờ và nút sao chép của câu hỏi chỉ hiện khi rê chuột hoặc dùng bàn phím; nút sao chép của câu trả lời luôn hiện. Trong ô chat, `↑` ở dòng đầu lấy lại câu hỏi trước của hội thoại (mới nhất trước), `↓` ở dòng cuối đi tới câu sau rồi trả lại bản nháp.

Thanh trên cùng hiện tên cuộc trò chuyện đang mở. Thanh điều hướng bên trái mặc định thu gọn. Trên màn hình rộng, khung **Hội thoại gần đây** kéo mép phải để đổi độ rộng (tối đa 420px, hoặc ←/→ khi focus vào mép); kéo hẹp tới mức chữ trong khung sắp xuống dòng thì khung tự đóng; nút bên trái tiêu đề đóng / mở khung này. Độ rộng và trạng thái đóng / mở được lưu trong trình duyệt.

Khi hội thoại có từ hai câu hỏi và khung chat đủ rộng, cạnh trái có thanh vạch: mỗi vạch là một câu hỏi, vạch của các câu đang hiện trên màn hình sáng hơn. Rê chuột hoặc Tab tới vạch để xem trước câu hỏi và đầu câu trả lời, bấm để cuộn tới, và đánh dấu câu hỏi bằng nút bookmark (chỉ giữ trong phiên). Nút lên đầu (giữa mép trên) và xuống cuối (giữa mép dưới) hiện khi khung chat đã cuộn khỏi đầu hoặc cuối.

## Trace request

Trang `/traces` (`src/Traces.jsx`) hiện trace proxy ghi cho mọi request, chia thành các trang con `/traces` (tổng quan), `/traces/requests` (mặc định gom theo phiên, từng request với `?view=list`); hai cách xem dùng chung một bộ cột, phiên mở ra thành cây trong cùng bảng; kéo mép tiêu đề để đổi độ rộng cột, nhấp đúp để về mặc định, lưu ở `localStorage` `dept-trace-columns`, `/traces/sensitive`, `/traces/tokens` (danh sách `TRACE_SECTIONS`, phải khớp `ADMIN_PAGES['/traces'].children` trong `src/main.jsx`, nơi hiện chúng thành mục con của thanh điều hướng). Bộ lọc ở đầu trang (khoảng thời gian trước tiên, tìm toàn văn tuỳ chọn) áp cho mọi trang con. Biểu đồ tự vẽ bằng SVG trong `src/charts.jsx` (cột chồng theo thời gian, thanh ngang chồng, sparkline, xem dạng bảng; màu là biến `--c-*` trong `styles.css`, đã kiểm tra mù màu cho cả nền sáng và tối). Bấm một request mở ngăn chi tiết `src/TraceDetail.jsx` (waterfall các bước, hội thoại có lời gọi / kết quả công cụ, so sánh với request trước của cùng người gửi, công cụ khai báo, phát hiện, header và body; phím j / k để chuyển request; sao chép cURL / JSON, tải trace). Mảnh giao diện dùng chung ở `src/traceUi.jsx`. Dữ liệu lấy từ `GET /api/traces`, `/api/traces/sessions`, `/api/traces/export` và `/api/traces/<id>` (xem mục Trace request trong README gốc). `src/traces.js` đọc luồng SSE (kể cả lời gọi công cụ), dựng hội thoại từ body, tách placeholder, diff chữ / diff có cấu trúc, dựng lệnh cURL, chia vạch trục và ghi nhãn khoảng thời gian (test: `node --test src/traces.test.js`).

Chạy kiểm thử API với database tạm và upstream loopback từ `backend/` bằng `uv run python -m unittest web.test_app`.
