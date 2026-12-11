# Dữ liệu mẫu để test che dữ liệu + NER

`mock_masking_ner.md` là một ghi chú họp giả (dữ liệu giả hoàn toàn) gồm 5 mục, mỗi mục nhắm vào một lớp của detector. Bảng dưới là kết quả **đã chạy thật** (06/12/2026, sau khi bỏ điểm của ứng viên tên; ngưỡng mặc định trong `policy.json`, model `fastino/gliner2.5-multi-v1`, có rule `address_vn` / `address_jp`).

## Cách dùng

- **Web UI**: đăng nhập tài khoản phòng IT (`it1`..`it5`), đính kèm file (file chữ UTF-8 được proxy che như câu hỏi) hoặc dán nội dung, gửi. Xem kết quả ở **Traces → Sensitive** (lọc method `ner` / `regex` / `dictionary`).
- **Không cần proxy**: `cd network && uv run proxy/detector.py "$(cat ../backend/data/samples/mock_masking_ner.md)"`, thêm `PROXY_NER_URL=http://127.0.0.1:8090` ở đầu lệnh để bật NER (service `network/ner` phải đang chạy).
- Chạy hai lần, NER tắt và NER bật, rồi so sánh mục 3–5.

Phòng HR và Sale sẽ bị **chặn cả request (403)**, không thấy kết quả che: file có `BANK_ACCOUNT`, `CREDIT_CARD`, `CONTRACT_VALUE` (nhãn bị chặn của HR) và `NATIONAL_ID`, `CREDIT_CARD` (nhãn bị chặn của Sale). Dùng chính file này để test việc chặn; muốn xem che thì dùng tài khoản IT.

## Kết quả mong đợi

### 1. Khách hàng cũ: lớp dictionary (giống nhau dù NER tắt hay bật)

| Trong file | Nhãn | Biến thể được test |
|---|---|---|
| Nguyễn Văn An, an.nguyen@mail.example | CUSTOMER_NAME, EMAIL | giá trị gốc trong `company.db` |
| Tran Thi Bich Ngoc, +84987654321 | CUSTOMER_NAME, PHONE | không dấu, số +84 |
| Le Hoang Phuc, 78 Bach Dang, Hai Chau | CUSTOMER_NAME, ADDRESS | địa chỉ không dấu |
| 180.000.000, 3100212345678, MST 1801234567 | CONTRACT_VALUE, BANK_ACCOUNT, TAX_CODE | số tiền có dấu chấm |
| Bùi Quang Huy, 0961122334, HD2025-101 | CUSTOMER_NAME, PHONE, CONTRACT_ID | bản ghi chỉ có trong `customers.csv` / `contracts.csv` |
| 山田太郎 / Taro Yamada / やまだ たろう | **cùng một** `[CUSTOMER_NAME_n]` | viết liền, đảo thứ tự romaji, hiragana |
| ０９０－４８２１－３３０７ | PHONE | số full-width |
| ｻﾄｳ ﾊﾅｺ, 大阪府大阪市北区梅田3-4-5 | CUSTOMER_NAME, ADDRESS | katakana half-width, địa chỉ không có 〒 |
| 鈴木ケンイチ | CUSTOMER_NAME (rule `customers.full_name+name_kana`) | trộn kanji + kana |
| 田中 翔太, 03-5512-8840 | CUSTOMER_NAME, PHONE | bản ghi Nhật trong CSV |
| KH001, HD2026-001, 0912 345 678 | CUSTOMER_ID, CONTRACT_ID, PHONE | regex (số có dấu cách không có trong DB) |

### 2. Khách mới: lớp regex (giống nhau dù NER tắt hay bật)

| Trong file | Nhãn / rule |
|---|---|
| tuan.vo@example.com | EMAIL / `email` |
| 0938 111 222 | PHONE / `phone_vn` |
| CCCD 012345678901, マイナンバー：1234 5678 9012 | NATIONAL_ID / `national_id_keyword` (giữ lại từ khoá) |
| 4111 1111 1111 1111 | CREDIT_CARD / `credit_card_luhn` |
| 4111 1111 1111 **1112** | **không che** (sai Luhn) |
| MST 0312345678-001 | TAX_CODE / `tax_code_branch` |
| số tài khoản 1234567890 | BANK_ACCOUNT / `bank_account_keyword` |
| KH099, HĐ2027-015 | CUSTOMER_ID, CONTRACT_ID (không có trong DB vẫn che) |
| 〒150-0002, 080-1111-2222, 法人番号 1234567890123 | ADDRESS, PHONE, TAX_CODE |

### 3–5. Tên người và địa chỉ: chỗ NER tạo khác biệt

| Trong file | NER tắt | NER bật |
|---|---|---|
| anh Đỗ Quốc Bảo | che (rule `name_honorific`) | như cũ |
| Hiển ơi | che (rule `name_honorific`) | như cũ |
| Kimura-san | che (rule `name_honorific`) | như cũ |
| 中村さん | che (rule `name_jp_honorific`) | che, nhưng NER trả một span gộp `中村さんと小林` nên cả cụm thành một placeholder (che thừa `さんと`) |
| 小林部長 | che (rule dự phòng `name_jp_title`) | che nhờ NER (xem dòng trên) |
| Khổng Minh Triết | chỉ che `Minh Triết` (rule dự phòng `name_latin`), **lọt chữ "Khổng"** | che cả tên (NER) |
| Michael Johnson, Sarah Miller, David Chen | **không che** (tên Tây, không có ngữ cảnh) | che (NER) |
| 25 Nguyễn Thị Minh Khai, Quận 1, TP. Hồ Chí Minh | che cả cụm thành ADDRESS (regex `address_vn`) | như cũ |
| 木村拓也, 伊藤由美子 | **không che** (không có kính ngữ) | che (NER) |
| 京都府京都市下京区…20番地 | che thành ADDRESS (regex `address_jp`) | như cũ |
| nhớ gửi cho hiển | không che | không che (giới hạn đã biết: tên viết thường) |
| Hà Lan, Trang chủ, お客様, 皆さん, Docker, Anthropic, 35 tỷ, 12% | không che | không che |
| Bệnh viện Chợ Rẫy | che nhầm `Chợ Rẫy` (rule dự phòng `name_latin`) | không che (NER quyết, không thấy tên) |
| đường Lê Lợi | không che | che thành ADDRESS (NER): che thừa |

Ứng viên tên theo rule không có điểm: rule chắc chắn luôn che, rule dự phòng (`name_latin`, `name_jp_title`, `name_jp_short`) chỉ che khi NER tắt; NER bật thì NER quyết. Kết quả của NER phụ thuộc model, ngữ cảnh và `ner_min_score` trong `policy.json`, nên các dòng ở bảng cuối có thể đổi theo.
