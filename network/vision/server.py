#!/usr/bin/env python3
"""Service quét ảnh nội bộ cho proxy: OCR (PaddleOCR PP-OCRv6 Small) và VLM (Qwen/Qwen3.5-2B).

    cd network/vision && uv run server.py      # 127.0.0.1:8091; lần đầu tải model

Chỉ proxy gọi service này (docker-compose: mạng nội bộ "vision", không ra internet, model nằm sẵn trong image).
Ảnh nhận vào là ảnh CHƯA được quyết định gửi đi, nên service không bao giờ ghi ảnh hay chữ đọc được ra log hay đĩa:
log chỉ có kích thước ảnh, số vùng, số ký tự và thời gian.

POST /ocr  {"image": "<base64>"}
    -> {"model": "PP-OCRv6_small_det+PP-OCRv6_small_rec",
        "regions": [{"text": "...", "score": 0.97, "box": [x0, y0, x1, y1],
                     "words": [{"start": 0, "end": 3, "box": [x0, y0, x1, y1]}]}]}
    Mỗi vùng chữ small_det tìm thấy có một phần tử, kể cả vùng small_rec không ra chữ (text "", score 0, box null):
    proxy coi đó là vùng thiếu kết quả và gọi VLM. Proxy tự so điểm với detection.ocr_min_score của policy.json.
    box là hình chữ nhật bao vùng chữ (pixel). words: từng từ (đoạn không có khoảng trắng) của text, start / end là
    vị trí ký tự trong text, box chiều ngang nới tới điểm giữa khoảng trống với từ bên cạnh (mép vùng với từ đầu /
    cuối), chiều dọc bằng cả vùng (xem words_of). null khi không dựng được chắc chắn.
POST /vlm  {"image": "<base64>"}
    -> {"model": "Qwen/Qwen3.5-2B", "text": "<chữ chép lại>", "legible": true, "sensitive": false}
    VLM tắt (VISION_VLM_MODEL rỗng) -> 503; proxy coi ảnh là chưa kết luận.
POST /redact {"image": "<base64>", "boxes": [{"box": [x0, y0, x1, y1], "text": "[PHONE_1] [PERSON_NAME_1]",
                                              "pad_x": true}]}
    -> {"model": "pillow-redact", "image": "<base64 PNG>"}
    Phủ mỗi ô (nới thêm 15% chiều cao để trùm cả dấu; pad_x false = không nới theo chiều ngang, dùng cho ô theo từ
    mà proxy đã tính tới giữa khoảng trống) bằng nền trắng viền đen và ghi placeholder lên đó. Placeholder dài hơn ô
    thì phần còn lại của dòng được đẩy sang phải (ảnh rộng thêm). text chỉ là placeholder (chữ ASCII), không phải chữ
    gốc. Ảnh ra là PNG, không giữ metadata của ảnh gốc.
POST /resize {"image": "<base64>", "limits": {"max_edge": 2576, "max_patches": 4784, "patch": 28} | null}
    -> {"model": "pillow-resize", "resized": true, "width": 2576, "height": 1449, "image": "<base64>"}
       | {"model": "pillow-resize", "resized": false, "width": 1920, "height": 1080}
    Chuẩn bị ảnh trước khi quét: proxy quét và gửi lên provider đúng ảnh trả về ở đây, nên ảnh gửi đi luôn là ảnh đã
    quét. Thu nhỏ (giữ tỉ lệ, không phóng to) về kích thước lớn nhất mà cạnh dài <= max_edge và
    ceil(w / patch) * ceil(h / patch) <= max_patches: provider đằng nào cũng thu nhỏ ảnh lớn hơn mức model của nó
    xử lý, quét phần dư chỉ tốn thời gian. Ảnh có hướng EXIF được xoay thẳng, ảnh có kênh trong suốt được phủ lên nền
    trắng (đúng như OCR / VLM đọc nó), để provider không thấy khác ảnh đã quét. JPEG ra JPEG chất lượng 95, còn lại ra
    PNG; không giữ metadata. Không phải đổi gì thì resized false, proxy giữ nguyên bytes gốc. limits null = chỉ
    xoay / bỏ trong suốt.
GET /healthz -> {"ocr": "...", "vlm": "..." | null, "ready": true}

Ảnh nhiều khung (GIF / WebP động) trả 422: OCR chỉ đọc khung đầu, các khung sau có thể chứa dữ liệu.

Biến môi trường: VISION_HOST (127.0.0.1), VISION_PORT (8091), VISION_OCR_DET (PP-OCRv6_small_det),
VISION_OCR_REC (PP-OCRv6_small_rec), VISION_VLM_MODEL (Qwen/Qwen3.5-2B; rỗng = tắt VLM), VISION_VLM_MAX_TOKENS
(2048), VISION_DEVICE (auto = mps / cuda / cpu), VISION_MAX_BYTES (16 MiB ảnh sau giải mã), VISION_MAX_PIXELS (40 triệu).

Log (servicelog.py, chỉ số liệu, không ảnh / chữ / toạ độ): logs/vision/ocr.jsonl (/ocr), vlm.jsonl (/vlm) và
vision.jsonl (/resize, /redact, nạp model, khởi động / dừng); request_id lấy từ header X-Request-Id của inspector.
VISION_LOG_DIR (rỗng = chỉ in stdout), VISION_LOG_MAX_BYTES, VISION_LOG_KEEP.
"""
import base64
import binascii
import io
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from servicelog import ServiceLog

HOST = os.environ.get("VISION_HOST", "127.0.0.1")
PORT = int(os.environ.get("VISION_PORT", "8091"))
OCR_DET = os.environ.get("VISION_OCR_DET", "PP-OCRv6_small_det")
OCR_REC = os.environ.get("VISION_OCR_REC", "PP-OCRv6_small_rec")
OCR_NAME = f"{OCR_DET}+{OCR_REC}"
VLM_NAME = os.environ.get("VISION_VLM_MODEL", "Qwen/Qwen3.5-2B")
VLM_MAX_TOKENS = int(os.environ.get("VISION_VLM_MAX_TOKENS", "2048"))
# Thiết bị chạy VLM: auto = GPU của Mac (mps) hoặc CUDA nếu có, không thì CPU. PaddleOCR luôn chạy CPU
# (Paddle không có backend GPU cho Mac).
VLM_DEVICE = os.environ.get("VISION_DEVICE", "auto")
MAX_BYTES = int(os.environ.get("VISION_MAX_BYTES", str(16 * 1024 * 1024)))
Image.MAX_IMAGE_PIXELS = int(os.environ.get("VISION_MAX_PIXELS", "40000000"))  # lớn hơn -> lỗi, không giải nén

# Prompt tiếng Anh: model nhỏ làm theo chỉ dẫn tiếng Anh ổn định hơn. Câu trả lời phải là JSON đúng ba khoá.
VLM_PROMPT = (
    "Transcribe every piece of text visible in this image exactly as written (Vietnamese, Japanese, English, "
    "digits, symbols), keeping diacritics, one line per text line, including small, rotated, vertical or "
    "handwritten text. Then answer with JSON only, no other words: "
    '{"text": "<all transcribed text>", '
    '"legible": <true only if every piece of text in the image was read completely and with certainty>, '
    '"sensitive": <true if the image shows an identity document, ID or bank card, payment details, a contract, '
    "a form with personal data, or a photo of a real person's face>}"
)
JSON_OBJECT = re.compile(r"\{.*\}", re.S)
REDACT_TEXT = re.compile(r"[\[\]A-Z0-9_ ]{0,400}")  # chỉ placeholder, không nhận chữ gốc
MAX_BOXES = 1000

LOG_DIR = Path(__file__).resolve().parent.parent / "logs" / "vision"
IMAGE_FIELDS = {"width": "int", "height": "int", "chars": "int"}
LOGS = {
    "ocr": ServiceLog.from_env("ocr", "VISION", {**IMAGE_FIELDS, "regions": "int", "empty_regions": "int"}, LOG_DIR),
    "vlm": ServiceLog.from_env("vlm", "VISION", {**IMAGE_FIELDS, "legible": "bool", "sensitive": "bool"}, LOG_DIR),
    "vision": ServiceLog.from_env("vision", "VISION", {**IMAGE_FIELDS, "endpoint": "word", "out_width": "int",
                                                      "out_height": "int", "resized": "bool", "boxes": "int",
                                                      "device": "word", "load_ms": "int"}, LOG_DIR),
}


def log_for(path: str) -> ServiceLog:
    """/ocr -> ocr.jsonl, /vlm -> vlm.jsonl, còn lại (resize, redact, đường dẫn lạ) -> vision.jsonl."""
    return LOGS.get(path[1:], LOGS["vision"])


OCR = VLM = PROCESSOR = None
DEVICE = "cpu"
OCR_LOCK, VLM_LOCK = Lock(), Lock()  # mỗi model chạy một ảnh một lúc


class BadImage(ValueError):
    pass


def load_models():
    global OCR, VLM, PROCESSOR, DEVICE
    from paddleocr import PaddleOCR
    # Chỉ hai model small_det + small_rec: tắt xoay / làm phẳng tài liệu và phân loại hướng dòng (model khác).
    # text_rec_score_thresh=0: giữ mọi vùng, kể cả điểm thấp; proxy quyết định ngưỡng.
    OCR = PaddleOCR(text_detection_model_name=OCR_DET, text_recognition_model_name=OCR_REC,
                    use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False,
                    text_rec_score_thresh=0.0)
    if VLM_NAME:
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor
        DEVICE = VLM_DEVICE
        if DEVICE == "auto":
            DEVICE = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
        PROCESSOR = AutoProcessor.from_pretrained(VLM_NAME)
        # GPU: bfloat16 (trọng số gốc của Qwen3.5); CPU: dtype trong config của model.
        VLM = AutoModelForImageTextToText.from_pretrained(
            VLM_NAME, dtype=torch.bfloat16 if DEVICE != "cpu" else "auto").to(DEVICE)
        VLM.eval()


def decode(encoded) -> Image.Image:
    """Ảnh RGB để OCR / VLM / che, kênh trong suốt phủ lên nền trắng."""
    return flatten(open_image(encoded))


def has_alpha(image: Image.Image) -> bool:
    return image.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in image.info


def flatten(image: Image.Image) -> Image.Image:
    """RGB; phần trong suốt thành nền trắng (convert("RGB") để lại màu ẩn dưới phần trong suốt, thường là đen: chữ
    đen trên nền trong suốt thành đen trên đen, OCR không thấy mà provider thì có thể thấy)."""
    if not has_alpha(image):
        return image.convert("RGB")
    out = Image.new("RGBA", image.size, "white")
    out.alpha_composite(image.convert("RGBA"))
    return out.convert("RGB")


def fit_size(width: int, height: int, max_edge: int, max_patches: int | None = None, patch: int = 1) -> tuple[int, int]:
    """Kích thước lớn nhất giữ tỉ lệ (không phóng to) có cạnh dài <= max_edge và
    ceil(w / patch) * ceil(h / patch) <= max_patches: cách Claude và OpenAI tính khi tự thu nhỏ ảnh."""
    longest = max(width, height)

    def size(edge: int) -> tuple[int, int]:
        return max(1, round(width * edge / longest)), max(1, round(height * edge / longest))

    def fits(edge: int) -> bool:
        w, h = size(edge)
        return max(w, h) <= max_edge and (not max_patches or -(-w // patch) * -(-h // patch) <= max_patches)

    if fits(longest):
        return width, height
    low, high = 1, min(longest, max_edge)  # số patch tăng theo cạnh: tìm cạnh dài lớn nhất còn vừa
    while low < high:
        mid = (low + high + 1) // 2
        if fits(mid):
            low = mid
        else:
            high = mid - 1
    return size(low)


def checked_limits(limits) -> dict | None:
    if limits is None:
        return None
    if not isinstance(limits, dict) or set(limits) - {"max_edge", "max_patches", "patch"} or "max_edge" not in limits:
        raise ValueError
    for key, least in (("max_edge", 16), ("max_patches", 1), ("patch", 1)):
        value = limits.get(key)
        if key in limits and not (isinstance(value, int) and not isinstance(value, bool) and value >= least):
            raise ValueError
    return {"max_edge": limits["max_edge"], "max_patches": limits.get("max_patches"), "patch": limits.get("patch", 1)}


def prepare(raw: Image.Image, limits: dict | None) -> tuple[bytes | None, int, int]:
    """(ảnh mới hoặc None nếu giữ nguyên, rộng, cao) theo POST /resize."""
    fmt, rotated = raw.format, raw.getexif().get(0x0112, 1) not in (None, 1)
    upright = ImageOps.exif_transpose(raw) if rotated else raw
    width, height = fit_size(upright.width, upright.height, **limits) if limits else upright.size
    if (width, height) == upright.size and not rotated and not has_alpha(raw):
        return None, width, height
    image = flatten(upright)
    if (width, height) != image.size:
        image = image.resize((width, height), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    if fmt == "JPEG":
        image.save(buffer, "JPEG", quality=95, subsampling=0)  # 4:4:4: không làm nhoè màu quanh chữ
    else:
        image.save(buffer, "PNG")
    return buffer.getvalue(), width, height


def open_image(encoded) -> Image.Image:
    """Ảnh đã giải mã, đúng chế độ màu và định dạng gốc."""
    if not isinstance(encoded, str):
        raise BadImage("badRequest")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise BadImage("badRequest") from error
    if len(data) > MAX_BYTES:
        raise BadImage("tooLarge")
    try:
        image = Image.open(io.BytesIO(data))
        if getattr(image, "n_frames", 1) > 1:
            raise BadImage("multiFrame")
        image.load()
    except BadImage:
        raise
    except Exception as error:  # ảnh hỏng, định dạng lạ, quá số pixel cho phép
        raise BadImage("badImage") from error
    return image


def ocr(image: Image.Image) -> list[dict]:
    with OCR_LOCK:
        results = list(OCR.predict(np.ascontiguousarray(np.asarray(image)[:, :, ::-1]),  # PaddleOCR nhận BGR
                                   return_word_box=True))
    regions = []
    for result in results:
        texts, scores, polys = list(result["rec_texts"]), list(result["rec_scores"]), list(result["rec_polys"])
        pieces = list(result.get("text_word") or [None] * len(texts))
        piece_boxes = list(result.get("text_word_boxes") or [None] * len(texts))
        for text, score, poly, parts, part_boxes in zip(texts, scores, polys, pieces, piece_boxes):
            box = bounding_box(poly, image)
            regions.append({"text": str(text), "score": round(min(max(float(score), 0.0), 1.0), 4), "box": box,
                            "words": words_of(str(text), parts, part_boxes, box, image)})
        # Vùng small_det thấy mà không có kết quả nhận dạng: vẫn báo cho proxy (vùng thiếu, không có toạ độ).
        regions += [{"text": "", "score": 0.0, "box": None}] * max(0, len(result["dt_polys"]) - len(texts))
    return regions


def words_of(text: str, parts, part_boxes, box, image: Image.Image) -> list[dict] | None:
    """Từ của một vùng chữ (xem POST /ocr). None khi không dựng được chắc chắn (proxy che cả vùng).

    Từ = đoạn không có khoảng trắng của text; khung mực của từ = hợp khung các mảnh PaddleOCR chứa ký tự của nó. Một
    mảnh chứa ký tự của nhiều từ (PaddleOCR có khi gộp: "Huy đông") được tách theo khoảng không có mực trên ảnh; tách
    không được thì các từ đó gộp thành một (che rộng hơn, không che hụt). Khung trả về nới tới điểm giữa khoảng trống
    với từ bên cạnh (mép vùng với từ đầu / cuối): khung ký tự chỉ là ước lượng (thử thật hụt 3-10 px) và chữ bị OCR làm
    rơi ("ị" của "chị") nằm giữa hai khung."""
    if box is None or not parts or part_boxes is None or len(parts) != len(part_boxes) or "".join(parts) != text:
        return None
    runs = [(m.start(), m.end()) for m in re.finditer(r"\S+", text)]
    if not runs:
        return None
    word_of = {c: r for r, (a, b) in enumerate(runs) for c in range(a, b)}
    parent = list(range(len(runs)))

    def find(r):
        while parent[r] != r:
            r = parent[r]
        return r

    glyph: dict[int, list[int]] = {}  # từ -> [x0, x1] mực
    at, ink, min_gap = 0, None, max(3, round((box[3] - box[1]) * 0.15))
    for part, part_box in zip(parts, part_boxes):
        rect = bounding_box(part_box, image)
        if rect is None:
            return None
        words = sorted({word_of[at + k] for k, c in enumerate(part) if not c.isspace()})
        at += len(part)
        if not words:
            continue
        pieces = [(words[0], rect[0], rect[2])]
        if len(words) > 1:
            ink = ink_columns(image, box) if ink is None else ink
            cuts = gap_cuts(ink, rect[0], rect[2], box[0], len(words) - 1, min_gap)
            if cuts:
                edges = [rect[0]] + [x for cut in cuts for x in cut] + [rect[2]]
                pieces = [(r, edges[2 * k], edges[2 * k + 1]) for k, r in enumerate(words)]
            else:
                for r in words[1:]:
                    parent[find(r)] = find(words[0])
        for r, x0, x1 in pieces:
            g = glyph.setdefault(r, [x0, x1])
            g[0], g[1] = min(g[0], x0), max(g[1], x1)
    units: list[list[int]] = []  # [đầu, cuối, x0, x1] của từ / nhóm từ gộp
    for r, (a, b) in enumerate(runs):
        g = glyph.get(r)
        if g is None:
            return None
        if units and find(r) == find(r - 1):
            unit = units[-1]
            unit[1], unit[2], unit[3] = b, min(unit[2], g[0]), max(unit[3], g[1])
        else:
            units.append([a, b, g[0], g[1]])
    if any(nxt[2] < cur[2] for cur, nxt in zip(units, units[1:])):
        return None  # thứ tự khung không khớp thứ tự chữ
    out = []
    for k, (a, b, x0, x1) in enumerate(units):
        left = box[0] if k == 0 else min(x0, (units[k - 1][3] + x0) // 2)
        right = box[2] if k == len(units) - 1 else max(x1, (x1 + units[k + 1][2]) // 2)
        out.append({"start": a, "end": b, "box": [max(box[0], left), box[1], min(box[2], right), box[3]]})
    return out


def ink_columns(image: Image.Image, box) -> np.ndarray | None:
    """Cột nào của vùng chữ có mực (điểm tối hơn trung bình của sáng nhất và tối nhất); None nếu vùng gần như một
    màu."""
    band = np.asarray(image.convert("L").crop(tuple(box)), dtype=np.int16)
    low, high = int(band.min()), int(band.max())
    if high - low < 40:
        return None
    return (band < (low + high) // 2).any(axis=0)


def gap_cuts(ink, x0: int, x1: int, left: int, n: int, min_gap: int) -> list[tuple[int, int]] | None:
    """n khoảng không có mực rộng nhất bên trong [x0, x1) (không tính lề hai bên), mỗi khoảng rộng ít nhất `min_gap`
    px (15% chiều cao dòng: khe giữa hai chữ cái hẹp hơn khoảng trắng giữa hai từ), theo thứ tự trái sang phải.
    None khi không đủ."""
    if ink is None:
        return None
    cols = ink[max(0, x0 - left):max(0, x1 - left)]
    gaps, k = [], 0
    while k < len(cols):
        if cols[k]:
            k += 1
            continue
        end = k
        while end < len(cols) and not cols[end]:
            end += 1
        if k > 0 and end < len(cols) and end - k >= min_gap:
            gaps.append((end - k, x0 + k, x0 + end))
        k = end
    if len(gaps) < n:
        return None
    return sorted((g0, g1) for _, g0, g1 in sorted(gaps, reverse=True)[:n])


def bounding_box(poly, image: Image.Image) -> list[int] | None:
    points = np.asarray(poly, dtype=float).reshape(-1, 2)
    x0, y0 = max(0, int(np.floor(points[:, 0].min()))), max(0, int(np.floor(points[:, 1].min())))
    x1, y1 = min(image.width, int(np.ceil(points[:, 0].max()))), min(image.height, int(np.ceil(points[:, 1].max())))
    return [x0, y0, x1, y1] if x0 < x1 and y0 < y1 else None


def checked_boxes(boxes) -> list[tuple[list[int], str, bool]]:
    if not isinstance(boxes, list) or not 0 < len(boxes) <= MAX_BOXES:
        raise ValueError
    out = []
    for item in boxes:
        if not isinstance(item, dict):
            raise ValueError
        box, text, pad_x = item.get("box"), item.get("text"), item.get("pad_x", True)
        if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, int) and v >= 0 for v in box)
                and box[0] < box[2] and box[1] < box[3] and isinstance(text, str) and REDACT_TEXT.fullmatch(text)
                and isinstance(pad_x, bool)):
            raise ValueError
        out.append((box, text, pad_x))
    return out


def redact(image: Image.Image, boxes: list[tuple[list[int], str, bool]]) -> bytes:
    """Phủ ô trắng ghi placeholder lên từng ô. Placeholder dài hơn chữ bị che (tên ngắn) thì phần còn lại của dòng
    được đẩy sang phải cho vừa (ảnh rộng thêm), không che lấn chữ bên cạnh. Các dòng có ô chồng nhau theo chiều dọc
    (hai cột chữ cùng hàng) thì không đẩy được: nới ô sang hai bên, che cả chữ bên cạnh."""
    measure = ImageDraw.Draw(image)
    items = []  # [x0, y0, x1, y1, chữ, font, thiếu bao nhiêu px]
    for (x0, y0, x1, y1), text, pad_x in boxes:
        pad = max(2, round((y1 - y0) * 0.15))
        x0, y0 = max(0, x0 - pad * pad_x), max(0, y0 - pad)
        x1, y1 = min(image.width, x1 + pad * pad_x), min(image.height, y1 + pad)
        size, smallest = max(8, int((y1 - y0) * 0.6)), max(8, int((y1 - y0) * 0.45))
        font = ImageFont.load_default(size)
        while size > smallest and measure.textlength(text, font=font) > x1 - x0 - 6:
            size -= 1
            font = ImageFont.load_default(size)
        items.append([x0, y0, x1, y1, text, font, max(0, int(measure.textlength(text, font=font)) + 6 - (x1 - x0))])
    lines: dict[tuple[int, int], list] = {}
    for item in items:
        lines.setdefault((item[1], item[3]), []).append(item)
    bands = sorted(lines)
    can_shift = all(a[1] <= b[0] for a, b in zip(bands, bands[1:]))
    extra = max((sum(item[6] for item in line) for line in lines.values()), default=0) if can_shift else 0
    out = Image.new(image.mode, (image.width + extra, image.height), "white")
    out.paste(image, (0, 0))
    for (y0, y1), line in lines.items():
        offset = 0
        for item in sorted(line, key=lambda item: item[0]):
            item[0] += offset
            item[2] += offset
            need = item[6]
            if not need:
                continue
            if can_shift:  # đẩy phần bên phải của dòng sang phải `need` px
                right = image.width + offset
                if right > item[2]:
                    out.paste(out.crop((item[2], y0, right, y1)), (item[2] + need, y0))
                item[2] += need
                offset += need
            else:
                left = min(item[0], need // 2)
                item[0], item[2] = item[0] - left, min(out.width, item[2] + need - left)
    draw = ImageDraw.Draw(out)
    for x0, y0, x1, y1, text, font, _ in items:
        draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill="white", outline="black")
        draw.text((x0 + 3, (y0 + y1) / 2), text, fill="black", font=font, anchor="lm")
    buffer = io.BytesIO()
    out.save(buffer, "PNG")
    return buffer.getvalue()


def vlm(image: Image.Image) -> dict:
    messages = [{"role": "user", "content": [{"type": "image", "image": image},
                                             {"type": "text", "text": VLM_PROMPT}]}]
    with VLM_LOCK:
        import torch
        inputs = PROCESSOR.apply_chat_template(messages, tokenize=True, add_generation_prompt=True,
                                               return_dict=True, return_tensors="pt", enable_thinking=False)
        inputs = inputs.to(DEVICE)
        with torch.inference_mode():
            output = VLM.generate(**inputs, max_new_tokens=VLM_MAX_TOKENS, do_sample=False)
        answer = PROCESSOR.batch_decode(output[:, inputs["input_ids"].shape[1]:], skip_special_tokens=True)[0]
    match = JSON_OBJECT.search(answer)
    result = json.loads(match.group()) if match else None
    if not (isinstance(result, dict) and isinstance(result.get("text"), str)
            and isinstance(result.get("legible"), bool) and isinstance(result.get("sensitive"), bool)):
        raise ValueError("VLM không trả JSON đúng định dạng")  # proxy nhận 500 -> ảnh chưa kết luận
    return {"text": result["text"], "legible": result["legible"], "sensitive": result["sensitive"]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # không dùng log mặc định; log riêng không chứa ảnh hay chữ
        pass

    def reply(self, status: int, payload: dict):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, {"ocr": OCR_NAME, "vlm": VLM_NAME or None, "device": DEVICE,
                                    "ready": OCR is not None and (VLM is not None or not VLM_NAME)})
        self.reply(404, {"error": "notFound"})

    def reject(self, status: int, error: str, **values):
        log_for(self.path).write("reject", "warn", request_id=self.headers.get("x-request-id"), status=status,
                                 error=error, endpoint=self.path[1:], **values)
        self.reply(status, {"error": error})

    def do_POST(self):
        if self.path not in ("/ocr", "/vlm", "/redact", "/resize"):
            return self.reject(404, "notFound")
        if self.path == "/vlm" and VLM is None:
            return self.reject(503, "vlmDisabled")
        length = int(self.headers.get("content-length") or 0)
        if length > MAX_BYTES * 4 // 3 + 1024:
            return self.reject(413, "tooLarge")
        try:
            body = json.loads(self.rfile.read(length))
            raw = open_image(body.get("image"))
            image = raw if self.path == "/resize" else flatten(raw)
            boxes = checked_boxes(body.get("boxes")) if self.path == "/redact" else None
            limits = checked_limits(body.get("limits")) if self.path == "/resize" else None
        except BadImage as error:
            return self.reject(413 if str(error) == "tooLarge" else 422 if str(error) == "multiFrame" else 400,
                               str(error))
        except (ValueError, AttributeError):
            return self.reject(400, "badRequest")
        log = log_for(self.path)
        model = {"/ocr": OCR_NAME, "/vlm": VLM_NAME, "/resize": "pillow-resize", "/redact": "pillow-redact"}[self.path]
        values = {"request_id": self.headers.get("x-request-id"), "model": model, "width": image.width,
                  "height": image.height, "endpoint": self.path[1:]}
        started = time.monotonic()
        try:
            if self.path == "/ocr":
                payload = {"model": OCR_NAME, "regions": ocr(image)}
                found = {"regions": len(payload["regions"]), "chars": sum(len(r["text"]) for r in payload["regions"]),
                         "empty_regions": sum(1 for r in payload["regions"] if not r["text"])}
            elif self.path == "/resize":
                data, width, height = prepare(raw, limits)
                payload = {"model": "pillow-resize", "resized": data is not None, "width": width, "height": height,
                           **({"image": base64.b64encode(data).decode()} if data is not None else {})}
                found = {"resized": data is not None, "out_width": width, "out_height": height}
            elif self.path == "/redact":
                payload = {"model": "pillow-redact", "image": base64.b64encode(redact(image, boxes)).decode()}
                found = {"boxes": len(boxes)}
            else:
                payload = {"model": VLM_NAME, **vlm(image)}
                found = {"chars": len(payload["text"]), "legible": payload["legible"],
                         "sensitive": payload["sensitive"]}
        except Exception as e:  # không trả chi tiết (có thể chứa chữ trong ảnh), log chỉ có tên lớp lỗi
            log.write("error", "error", status=500, error=type(e).__name__,
                      duration_ms=round((time.monotonic() - started) * 1000), **values)
            return self.reply(500, {"error": "modelError"})
        log.write("call", status=200, duration_ms=round((time.monotonic() - started) * 1000), **values, **found)
        self.reply(200, payload)


def main():
    log = LOGS["vision"]
    log.write("start", model=OCR_NAME)
    started = time.monotonic()
    try:
        load_models()
    except Exception as e:
        log.write("error", "error", model=OCR_NAME, error=type(e).__name__)
        raise
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    for name, model in (("ocr", OCR_NAME), ("vlm", VLM_NAME)):
        if model:
            LOGS[name].write("ready", model=model, load_ms=round((time.monotonic() - started) * 1000))
    log.write("ready", device=DEVICE, load_ms=round((time.monotonic() - started) * 1000))
    print(f"[vision] sẵn sàng tại http://{HOST}:{PORT}" + ("" if VLM_NAME else " (VLM tắt)"), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        log.write("stop")


if __name__ == "__main__":
    main()
