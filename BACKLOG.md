# Backlog

Các việc để đưa demo gần với production hơn. Chưa làm; hiện proxy vẫn đọc org key từ `network/.env`.

## Quản lý org key

- [ ] **Đọc key từ file**: hỗ trợ `ORG_ANTHROPIC_API_KEY_FILE` / `ORG_OPENAI_API_KEY_FILE` trong `proxy/reverse_proxy.py`, rồi đổi `docker-compose.yml` từ `env_file` sang `secrets:` (mount trên tmpfs). Lý do: biến môi trường lộ qua `docker inspect`, `/proc/<pid>/environ` và crash dump. Cách này dùng được luôn với Kubernetes Secret (volume), Vault Agent và Secrets Store CSI driver mà không phải sửa code.
- [ ] **Dùng secrets manager**: lấy key từ AWS Secrets Manager / GCP Secret Manager / Azure Key Vault / HashiCorp Vault bằng danh tính của service proxy (IAM role, workload identity). Chỉ proxy được quyền đọc secret.
- [ ] **Bỏ key tĩnh nếu provider hỗ trợ**: AWS Bedrock dùng IAM role (SigV4), Vertex AI dùng service account, Azure OpenAI dùng managed identity (Entra ID).
- [ ] **Tách key theo phạm vi**: mỗi môi trường hoặc phòng ban một key (Anthropic workspace, OpenAI project), mỗi key có hạn mức chi tiêu. Lộ một key chỉ ảnh hưởng phạm vi đó, và tách được chi phí theo phòng ban.
- [ ] **Xoay key**: xoay định kỳ, có quy trình thu hồi, và proxy đọc lại key mà không cần restart (giống cách đang hot reload `policy.json`).
- [ ] **Siết quyền file**: `chmod 600 network/.env` (hiện là 644).

## Hạ tầng

- [ ] **HTTPS** giữa laptop/backend và proxy.
- [ ] **Chạy nhiều bản proxy** để không có điểm lỗi đơn; mỗi bản tự lấy key từ secrets manager.
- [x] **Chặn ở tầng mạng** (Docker Compose): mạng `office` là `internal`, laptop chỉ ra web qua service `firewall` (`network/firewall/`), chặn theo tên miền trong `rules.json`.
- [ ] **Chặn ở tầng mạng trên máy thật**: firewall công ty / MDM chỉ cho IP của proxy gọi `api.anthropic.com` / `api.openai.com`, laptop chỉ ra web qua firewall (PAC file hoặc cấu hình proxy do MDM đẩy), VPN always-on khi ở ngoài văn phòng.
- [ ] **Firewall theo phòng ban**: laptop xác thực với firewall bằng device token (`Proxy-Authorization`), mỗi phòng một bộ luật, log ghi tài khoản thay vì chỉ tên container.
- [ ] **Chặn domain fronting**: firewall hiện chỉ thấy tên miền trong `CONNECT`. Cần kiểm SNI của TLS ClientHello khớp tên đã xin, hoặc TLS inspection; chặn thêm DNS-over-HTTPS công cộng.

## Demo

- [ ] **Laptop có trình duyệt**: hiện container laptop chỉ có terminal (`client/chat.py`), còn web UI mở bằng trình duyệt trên host. Thêm một laptop (không cần cả 11) có trình duyệt xem qua noVNC, để thấy trong trình duyệt là laptop vào được web UI nhưng không mở được claude.ai / chatgpt.com. Cần:
  - image có trình duyệt + noVNC (ví dụ image Firefox của linuxserver hoặc Kasm), nặng cỡ vài trăm MB đến hơn 1 GB;
  - một container trung gian ở cả `public` và `office`, chỉ chuyển tiếp noVNC ra host, vì Docker không publish cổng cho container chỉ nằm trong mạng `internal` (cho laptop vào mạng thường thì nó ra được internet, mất cách ly);
  - nối `frontend` vào mạng `office` để laptop thấy được web UI;
  - trình duyệt đặt `firewall:3128` làm proxy (bỏ qua `frontend`), để thấy claude.ai / chatgpt.com bị chặn 403 còn trang khác vẫn mở.
