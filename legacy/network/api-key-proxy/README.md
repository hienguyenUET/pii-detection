# Reverse proxy dùng API key tổ chức (lưu trữ 10/12/2026)

Bản proxy trước khi chuyển sang mitmproxy: client trỏ base URL về `http://127.0.0.1:8080`, proxy bỏ credential của
client, gắn key tổ chức (`ORG_ANTHROPIC_API_KEY`, `ORG_OPENAI_API_KEY`), thiếu key thì DRY-RUN. Path được phép nằm
trong `allowed_paths` của policy.json.

Thay bằng proxy tầng mạng `network/proxy/interceptor.py` (mitmproxy): người dùng giữ credential/subscription của
mình, bảng endpoint có version quyết định che / cho qua / chặn. Chỉ để tham khảo; không chạy được nếu không chép lại
các module của `network/proxy/` lúc đó.
