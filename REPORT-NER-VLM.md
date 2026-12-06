# So sánh model NER và VLM cho proxy PII Việt–Nhật

Ngày 06/12/2026. Giữ `fastino/gliner2.5-multi-v1` cho tên người và địa chỉ. Với ảnh, chọn PaddleOCR PP-OCRv6 Small làm bước đầu và `Qwen/Qwen3.5-2B` làm VLM nội bộ khi OCR chưa đủ căn cứ.

## NER

Hai model được chạy qua `entities()` của dự án với cùng bộ 10 câu giả lập tiếng Việt và 10 câu tiếng Nhật. Mỗi ngôn ngữ có 9 thực thể tên hoặc địa chỉ và 2 câu không chứa thực thể mục tiêu. Phép đo giữ kết quả có điểm từ 0,5 và chỉ tính đúng khi khớp cả nhãn, vị trí bắt đầu và kết thúc. Độ trễ là trung vị cho một câu sau khi nạp và làm nóng model, dùng 4 luồng CPU. [Hàm nhận dạng](network/ner/server.py)

| Tiêu chí | GLiNER2.5-Multi | GLiNER2 Privacy Filter PII Multi |
|---|---:|---:|
| Recall tiếng Việt / tiếng Nhật | 7/9 (78%) / 8/9 (89%) | 7/9 (78%) / 5/9 (56%) |
| Precision gộp hai ngôn ngữ | 15/22 (68%) | 12/16 (75%) |
| Độ trễ trung vị mỗi câu, Việt / Nhật | 34 / 39 ms | 38 / 44 ms |
| Dung lượng file trọng số | 1,15 GB | 1,23 GB |

GLiNER2.5 bắt trọn thêm 3 thực thể tiếng Nhật với cùng số thực thể tiếng Việt. Bản Privacy Filter có precision cao hơn. Với mục tiêu hạn chế bỏ lọt PII, kết quả ủng hộ việc giữ model hiện tại. Cỡ mẫu nhỏ và phép đo chỉ bao phủ lớp NER. Kết quả che dữ liệu của toàn proxy còn phụ thuộc vào từ điển, regex và bước chỉnh biên.

## VLM

Ba điểm chất lượng dưới đây do Qwen công bố cho cùng chế độ *non-thinking*. Dung lượng là kích thước file trọng số gốc trên đĩa. [Benchmark của Qwen](https://huggingface.co/Qwen/Qwen3.5-2B) · [File 0.8B](https://huggingface.co/Qwen/Qwen3.5-0.8B/tree/main) · [File 2B](https://huggingface.co/Qwen/Qwen3.5-2B/tree/main)

| Tiêu chí | Qwen3.5-0.8B | Qwen3.5-2B |
|---|---:|---:|
| OCRBench · đọc chữ trong ảnh | 79,1 | 85,4 |
| MMLongBench-Doc · hiểu tài liệu | 28,1 | 38,8 |
| HallusionBench · trả lời dựa trên nội dung ảnh | 46,7 | 51,3 |
| Dung lượng file trọng số | 1,75 GB | 4,55 GB |

Chọn bản 2B vì VLM sẽ nhận những ảnh khó và bản này cao hơn trên cả ba benchmark. Chi phí là thêm 2,80 GB trọng số. Chưa đo RAM, độ trễ hoặc tỷ lệ bỏ lọt PII của hai bản trên ảnh Việt–Nhật của dự án.

## Áp dụng cho ảnh

1. Chạy nội bộ `PP-OCRv6_small_det` và `PP-OCRv6_small_rec`. Hai phần chiếm tổng cộng khoảng 30 MB và hỗ trợ cả tiếng Việt lẫn tiếng Nhật. Đưa chữ đọc được qua detector và policy hiện có. Nếu đã thấy dữ liệu buộc phải che hoặc chặn, chặn ảnh gốc ngay. [Thông số và đầu ra PaddleOCR](https://www.paddleocr.ai/latest/en/version3.x/pipeline_usage/OCR.html)
2. Gọi Qwen3.5-2B khi OCR không thấy vùng chữ, có vùng thiếu kết quả hoặc điểm nhận dạng của một vùng thấp hơn ngưỡng. Xét từng vùng để một dòng nhạy cảm bị mờ vẫn ảnh hưởng đến quyết định. Ảnh rõ và đã đủ căn cứ theo policy có thể kết thúc ở bước OCR.
3. Dùng kết quả VLM để bổ sung tín hiệu về giấy tờ hoặc nội dung nhạy cảm. Nếu ảnh vẫn không đọc rõ, giữ trạng thái chưa quét được và áp policy của phòng ban. Điểm cao trên các vùng đã thấy vẫn có thể đi kèm một dòng bị bỏ sót hoàn toàn.

Trước khi dùng trong thực tế, cần đo tỷ lệ ảnh chứa PII bị cho qua trong nhóm OCR đọc chưa rõ, tách theo tiếng Việt và tiếng Nhật. Theo dõi thêm tỷ lệ gọi VLM và độ trễ p95 để chọn ngưỡng OCR phù hợp. Báo cáo này chưa xác lập ngưỡng bằng thực nghiệm.
