# Tách NER và quét ảnh thành hai luồng độc lập

Trạng thái: **đã duyệt và làm (11/12/2026)**: "ở ảnh chỉ thêm phần che, không dùng NER nữa, NER chỉ cho text". Không
đối chiếu kết quả NER của phần chữ sang ảnh, không có công tắc policy, giữ tên `proxy/ner/` (mục 6). Người dùng yêu cầu
tách thư mục NER và xử lý ảnh, và cho NER và ảnh hoạt động riêng lẻ.

## 1. Hiện trạng

- Hai service model đã tách: `network/ner/` (:8090, GLiNER) và `network/vision/` (:8091, OCR + VLM + resize/redact).
  Mỗi service có uv project, image và mạng internal riêng, không gọi nhau. Phần này giữ nguyên.
- Phía inspector thì chưa tách. Mọi file nằm phẳng trong `network/proxy/`: `ner_client.py`, `names.py`, `detector.py`,
  `images.py`, `vision_client.py` cùng khoảng 25 file khác.
- Về luồng, quét ảnh phụ thuộc NER:
  - `images.ImageScan._scan` cho chữ của từng vùng OCR và từng dòng VLM qua `MaskSession.fork().scan_text()`, tức
    là qua cả 4 lớp dictionary → regex → NER → ứng viên tên. Mỗi ảnh có thể gọi NER nhiều lần (mỗi vùng, mỗi dòng).
  - `_recheck` (OCR đọc lại ảnh đã che theo từ) cũng chạy NER, kèm một luật riêng cho NER: chỉ tính khi giá trị trùng
    với chữ vừa bị phủ, vì NER coi mẩu chữ còn lại như "Goi ch" là tên.
  - Khi NER lỗi trong lúc quét ảnh, cả request bị chặn, kể cả khi ảnh không có chữ nào là tên.
  - Trace có các trường `ner` / `recheck.ner_*` trong span `images`.

## 2. Mục tiêu

1. **Quét ảnh không gọi NER.** Chữ trong ảnh chỉ qua dictionary, regex và rule tên (`names.py`). NER chỉ chạy trên
   phần chữ của body.
2. **Lỗi bên này không kéo theo bên kia.** NER lỗi / tắt không làm hỏng việc quét ảnh, vision lỗi / tắt không làm hỏng
   việc che chữ (điều này đã đúng). Mỗi bên vẫn fail closed theo cách của nó.
3. **Tách thư mục** phía inspector thành `proxy/ner/` và `proxy/images/`.
4. Không đổi API của service NER / vision, không đổi wire format inspector ↔ proxy, không đổi schema Postgres.

## 3. Luồng mới

```mermaid
flowchart LR
    BODY["Body request"] --> TEXT["Chữ: dictionary → regex → NER → ứng viên tên"]
    TEXT <--> NER["NER :8090"]
    TEXT -.->|"placeholder dùng chung<br/>(cùng giá trị → cùng placeholder)"| IMG
    BODY --> IMG["Ảnh: resize → OCR → dictionary → regex → rule tên<br/>→ VLM → redact → recheck (không NER)"]
    IMG <--> VISION["Vision :8091"]
```

### 3.1 Detector trên chữ của ảnh

- `MaskSession.fork(ner=False)` tạo session phụ không gọi NER. `_names_and_ner` coi session đó như khi NER tắt:
  - rule tên chắc chắn (`name_honorific`, `name_vn`, `name_jp_honorific`) che như cũ;
  - rule tên dự phòng (`name_latin`, `name_jp_title`, `name_jp_short`) **luôn che** (fail closed, giống `NER.enabled`
    false hiện nay). Đếm vào `name_stats["masked_without_ner"]` như cũ.
- Cờ NER nằm trên session (`use_ner`, kết hợp với `NER.enabled` thành `ner_on`), nên phần chữ của cùng request vẫn
  dùng NER bình thường. `sibling()` giữ cờ, nên lần kiểm tra lại cũng không gọi NER.
- Placeholder vẫn dùng chung với phần chữ như trước: một giá trị dictionary / regex / rule tên có trong cả chữ và ảnh
  có cùng placeholder.
- **Không làm** (người dùng quyết định, mục 6): lấy tên / địa chỉ NER đã che trong phần chữ làm dictionary tạm cho
  ảnh. Ảnh không dùng kết quả NER dưới bất kỳ dạng nào.

### 3.2 Kiểm tra lại ảnh đã che (`_recheck`)

Không còn NER nên bỏ luật riêng cho NER. Từ giờ OCR đọc lại thấy **bất kỳ** phát hiện nào ngoài placeholder (dictionary,
regex, rule tên) thì che lại cả dòng. Cách này đơn giản hơn và chặt hơn. Đổi lại, rule tên dự
phòng gặp mẩu chữ còn sót có thể làm việc che theo từ chuyển sang che cả dòng nhiều hơn trước. Hướng sai này an toàn:
che rộng hơn chứ không lọt.

### 3.3 Lỗi

| Tình huống | Trước | Sau |
|---|---|---|
| NER lỗi / timeout, request chỉ có ảnh | Chặn | Ảnh vẫn được quét và che; không gọi NER |
| NER lỗi, request có chữ | Chặn | Chặn (không đổi) |
| NER tắt | Ảnh dùng rule dự phòng | Như trước |
| Vision lỗi / tắt | Ảnh chưa kết luận, `allow_unscanned_files` quyết định | Không đổi |

### 3.4 Trace và audit

- Span `images`: bỏ `ner` và `recheck.ner_ms / ner_requests / ner_cached`, bỏ bước con `ner` trong các lớp detector
  của ảnh. Bước con `names` của ảnh vẫn có `candidates` (gồm `masked_without_ner`) để thấy rule dự phòng che bao nhiêu.
- Trace cũ vẫn có các trường đó. Admin UI hiển thị trường nào có trong span, nên không cần sửa.
- Findings của ảnh vẫn có hậu tố field `#ocr` / `#vlm`. Không ghi giá trị gốc.

## 4. Thư mục

```
network/proxy/
  ner/            # phía inspector của NER (không phải service; service là network/ner/)
    __init__.py
    client.py       ← ner_client.py (chưa có test riêng; các test hiện chỉ tắt nó bằng NerClient(None))
  images/
    __init__.py
    scan.py         ← images.py
    client.py       ← vision_client.py
    test_scan.py    ← test_images.py
  names.py, detector.py, ...  # rule tên là một lớp của detector, chạy cả khi không có NER: giữ ở proxy/
```

- `names.py` ở lại `proxy/` vì đó là rule thuần (regex + danh sách từ), dùng được cho cả chữ lẫn ảnh, không phụ thuộc NER.
- Import đổi theo (`from .ner.client import NerClient`, `from .images import scan as images`). `__init__.py` của hai
  package chỉ có docstring: nơi gọi import thẳng module để `images.VISION` (và `patch` trong test) là một chỗ. Kiểu
  `try: from . import … except ImportError` vẫn giữ vì inspector chạy trực tiếp (`python proxy/inspector.py`,
  sys.path = `proxy/`): khi đó `images`, `ner` là package top-level, `scan.py` lấy `detector` từ `proxy/`.
- Test addon vẫn kiểm tra `interceptor.py` không import lõi / NER / vision. Thêm một test kiểm tra `proxy/images/` không
  import `proxy.ner`.
- Lệnh test không đổi: `uv run python -m unittest discover -s proxy -p 'test_*.py'` tìm được test trong subpackage.
- Dockerfile vẫn `COPY proxy/ proxy/`, không đổi.

## 5. Đánh đổi

Bỏ NER khỏi ảnh làm **giảm recall trên ảnh**. Những thứ hiện chỉ có NER bắt được trên ảnh:

- tên không có xưng hô / kính ngữ, không bắt đầu bằng họ Việt: "John Smith", "Lan" đứng một mình, tên Nhật không có
  kính ngữ (太郎に送って);
- địa chỉ không có trong CSV và không có 〒.

Bù lại bằng: (a) rule dự phòng luôn che trên ảnh; (b) cờ `sensitive` của VLM vẫn làm ảnh giấy tờ / thẻ thành chưa kết
luận. Phần còn lọt là tên / địa chỉ trên ảnh không khớp dictionary, regex hay rule tên nào, kể cả khi phần chữ của
cùng request đã che chúng bằng NER. Chưa có benchmark NER / OCR (việc xuyên suốt trong lộ trình) nên chưa đo
được mức giảm.

Lợi:

- Ảnh không còn phụ thuộc NER chạy được. Ảnh nhanh hơn: không còn một lần gọi NER cho mỗi vùng / dòng (cache theo
  sha256 chỉ giúp ở lượt sau).
- `_recheck` bớt luật đặc biệt. Hai phần có thể đổi model độc lập.
- Ít false positive do NER đọc chữ OCR lỗi ("Goi ch").

## 6. Quyết định (11/12/2026)

1. Đối chiếu tên / địa chỉ NER đã che trong phần chữ sang ảnh: **không làm**. NER chỉ cho text.
2. Công tắc policy `detection.image_ner`: **không làm**.
3. Tên thư mục: giữ `proxy/ner/`, docstring ghi rõ đây là client, service là `network/ner/`.

## 7. Kiểm thử

- Ảnh có tên chỉ NER bắt được, NER (client giả) bật: ảnh **không** gọi NER (đếm số lần gọi client giả = số lần gọi của
  phần chữ).
- NER client giả luôn lỗi, request chỉ có ảnh chứa SĐT: ảnh được che, request không bị chặn. Request có chữ: vẫn chặn.
- Rule dự phòng trên ảnh ("Nguyen Van Binh"): luôn che, kể cả khi NER bật.
- `_recheck`: OCR đọc lại thấy phần còn lại của tên khớp rule → che cả dòng.
- Test cấu trúc: `proxy/images/` không import `proxy.ner`; interceptor vẫn không import lõi.
- Chạy lại toàn bộ test proxy, admin, db.

## 8. Việc cần làm

- [x] Chuyển file vào `proxy/ner/`, `proxy/images/`, sửa import, test (discover vẫn chạy được subpackage, lệnh không đổi)
- [x] `MaskSession.fork(ner=False)`, `_names_and_ner` theo cờ của session
- [x] `_recheck` bỏ luật NER; span `images` bỏ trường NER
- [x] Test mục 7 (`proxy/images/test_scan.py`: `SeparationTest`, các test NER giả trong `ImageScanTest`)
- [x] Cập nhật `diagrams/vision.mmd`, `diagrams/ner.mmd`, `diagrams/proxy.mmd`, docstring, CLAUDE.md,
      `docs/design/README.md`
