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
- [ ] **Chặn ở tầng mạng**: firewall hoặc egress proxy không cho laptop gọi thẳng `api.anthropic.com` / `api.openai.com`, chỉ proxy được ra ngoài.
