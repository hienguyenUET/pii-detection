# Lộ trình và bản thiết kế

Mục tiêu: sản phẩm che dữ liệu cá nhân / bí mật khi nhân viên dùng AI, dùng được cho doanh nghiệp và mở rộng thành hệ
sinh thái. Giá trị riêng của dự án là **lõi phát hiện và che dữ liệu tiếng Việt / Nhật** (dictionary, regex, NER, ảnh,
policy có version). Đường dẫn traffic (gateway, giải mã HTTPS, ICAP) dùng thành phần có sẵn, chỉ là adapter mỏng gọi
vào lõi.

Thay đổi kiến trúc phải có bản thiết kế trong thư mục này và được người dùng duyệt trước khi code.

## Kiến trúc đích

```mermaid
flowchart LR
    CLIENTS["Máy nhân viên<br/>Claude Code, Codex, trình duyệt, app desktop<br/>đăng nhập subscription hoặc key riêng"]
    CLIENTS -->|"proxy hệ thống / transparent / VPN<br/>(giai đoạn 3 mới ép cả mạng)"| MITM["Proxy tầng mạng: mitmproxy + addon<br/>giải mã domain AI, giữ credential người dùng"]
    MITM -->|"domain khác: tunnel, không giải mã"| WEB["Internet"]
    MITM -->|"đã che"| AI["api.anthropic.com · claude.ai<br/>chatgpt.com · api.openai.com"]
    NGFW["Firewall doanh nghiệp<br/>Fortinet, Palo Alto..."] -->|"ICAP REQMOD (giai đoạn 4)"| ICAP["ICAP adapter"]
    MITM --> CORE["Lõi che dữ liệu<br/>detector + policy + endpoint + ảnh<br/>fail closed"]
    ICAP --> CORE
    CORE <--> NER["NER"]
    CORE <--> VISION["Vision"]
    CORE <--> PG[("Postgres<br/>policy + accounts.users")]
    ADMIN["Admin UI / API (giai đoạn 2)"] --> PG
```

## Các giai đoạn

| # | Giai đoạn | Nội dung chính | Trạng thái |
|---|---|---|---|
| 1 | Proxy tầng mạng | mitmproxy giải mã HTTPS của domain AI, giữ đăng nhập subscription của người dùng; Claude Code, Codex, claude.ai, ChatGPT; thử trên máy dev; proxy API-key vào legacy | [Thiết kế](2026-12-10-network-interception.md); đang làm: mitmproxy, bảng endpoint, Admin UI cho endpoint và [inspector](2026-12-10-inspection-service.md) (lõi thành service, làm sớm theo yêu cầu) xong, còn parser web AI |
| 2 | Admin + TLS nội bộ | Admin API + UI: đã có đăng nhập `accounts.users`, bảng endpoint, endpoint đã gặp, [traces](2026-12-10-admin-traces.md) (làm sớm theo yêu cầu, trong giai đoạn 1); còn trạng thái service, rule che, playground, quản lý tài khoản trên UI; mTLS giữa các service | Chưa thiết kế phần còn lại |
| 3 | Ép cả mạng | Chặn đường ra trừ qua proxy (router / firewall, UDP 443), proxy hệ thống hoặc transparent / VPN, cài CA qua MDM; danh tính người dùng và policy theo phòng ban | Chưa thiết kế |
| 4 | Tích hợp và mở rộng | ICAP cho firewall doanh nghiệp (gọi cùng inspector); thêm lối vào khác dùng chung inspector; browser extension; trace sang Postgres / SIEM; nhiều replica | Chưa thiết kế |

Thiết kế lẻ: [tách NER và quét ảnh](2026-12-11-split-ner-images.md) (đã duyệt và làm 11/12/2026). [Traces + Monitoring](2026-12-11-admin-monitoring.md) (giai đoạn 2, làm sớm theo yêu cầu; đã duyệt và làm 11/12/2026). [Log theo service + tab Logs](2026-12-11-service-logs.md) (đã duyệt và làm 11/12/2026). [Uptime và restart service trong Monitoring](2026-12-11-service-health.md) (đã duyệt và làm 11/12/2026). [API History ghi mọi traffic đi qua proxy](2026-12-11-api-history-all-traffic.md) (đã duyệt và làm 11/12/2026). [Endpoint config: endpoint + sub-endpoint trong một bảng, API History gộp vào Traces](2026-12-11-endpoint-exceptions-traces-traffic.md) (người dùng chốt và làm 11/12/2026).
[Che PII bằng cách quét mọi chuỗi trong body JSON](2026-12-11-generic-text-masking.md) (người dùng chốt hướng 11/12/2026, đang làm). [Bản nháp policy dùng chung, version = tag](2026-12-11-policy-draft-versions.md) (đã làm 11/12/2026, được thay bằng bản sau). [Sửa rule áp dụng ngay, bảng endpoint không thuộc version](2026-12-11-live-rules-endpoint-config.md) (đã duyệt và làm 11/12/2026). [Parser prompt người dùng: NER / OCR chỉ chạy trên prompt (OpenAI)](2026-12-11-user-prompt-parser.md) (đã duyệt và làm 11/12/2026). [Parser do admin khai báo, một endpoint nhiều parser](2026-12-11-configurable-parsers.md) (đã duyệt và làm 11/12/2026). [Rule theo khoá JSON: thấy khoá là che cả giá trị](2026-12-11-json-key-rules.md) (đã duyệt và làm 12/12/2026). [Thiết kế lại tab Traces và Monitoring](2026-12-12-traces-monitoring-redesign.md) (đã duyệt và đã làm 12/12/2026; giữ ghi đủ request và danh sách hợp nhất, bỏ tab Traffic / Version / Hiệu năng). [Bộ lọc Traces và cách bắt request theo MLflow / claude-tap](2026-12-12-trace-filters-capture.md) (đã duyệt và làm 12/12/2026: menu Bộ lọc, sắp xếp, so sánh request trước, reverse proxy theo base URL, ghi từng request HTTP thường khi bật; sau đó chốt Traces chỉ còn trace, tunnel / HTTP xem ở Endpoint › Đã gặp). [Tạm bỏ version (tag) của rule PII](2026-12-12-remove-policy-tags.md) (đã duyệt và làm 12/12/2026). [Trả lại giá trị gốc trong phản hồi, giai đoạn A: API không giữ trạng thái](2026-12-13-restore-placeholders.md) (đã duyệt và làm 13/12/2026; kho tạm Redis, mỗi cách viết một placeholder; việc còn lại ở [backlog](../BACKLOG.md)).

Việc xuyên suốt: benchmark recall NER / OCR trên dữ liệu Việt–Nhật (REPORT-NER-VLM chưa có), bộ test rò rỉ cho mọi
adapter, đánh giá pháp lý (luật bảo vệ dữ liệu cá nhân Việt Nam, APPI Nhật) trước khi giải mã traffic nhân viên.

## Nguyên tắc chung

- Mọi đường lỗi đều chặn: lõi lỗi, không trả lời, trả sai định dạng, định dạng request chưa hỗ trợ.
- Chỉ lõi (inspector, NER, vision) thấy dữ liệu chưa che, và các service này không có đường ra internet.
- Không tự viết phần giải mã TLS: dùng mitmproxy, chỉ giải mã domain AI trong danh sách. Chưa ép cả mạng: client không đặt proxy thì không bị che.
- Không log / lưu dữ liệu chưa che. Trace chỉ chứa bản đã che (vẫn có giá trị policy cho phép gửi nguyên văn).
- Không khôi phục code backend / frontend / MDM cũ trong `legacy/`; làm mới theo bản thiết kế khi tới giai đoạn.
