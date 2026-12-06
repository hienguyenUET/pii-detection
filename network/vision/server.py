#!/usr/bin/env python3
"""Service quét ảnh nội bộ cho proxy: OCR (PaddleOCR PP-OCRv6 Small) và VLM (Qwen/Qwen3.5-2B).

    cd network/vision && uv run server.py      # 127.0.0.1:8091; lần đầu tải model

Chỉ proxy gọi service này (docker-compose: mạng nội bộ "vision", không ra internet, model nằm sẵn trong image).
Ảnh nhận vào là ảnh CHƯA được quyết định gửi đi, nên service không bao giờ ghi ảnh hay chữ đọc được ra log hay đĩa:
log chỉ có kích thước ảnh, số vùng, số ký tự và thời gian.

POST /ocr  {"image": "<base64>"}
    -> {"model": "PP-OCRv6_small_det+PP-OCRv6_small_rec",
        "regions": [{"text": "...", "score": 0.97, "box": [x0, y0, x1, y1]}]}
    Mỗi vùng chữ small_det tìm thấy có một phần tử, kể cả vùng small_rec không ra chữ (text "", score 0, box null):
    proxy coi đó là vùng thiếu kết quả và gọi VLM. Proxy tự so điểm với detection.ocr_min_score của policy.json.
    box là hình chữ nhật bao vùng chữ (pixel).
POST /vlm  {"image": "<base64>"}
    -> {"model": "Qwen/Qwen3.5-2B", "text": "<chữ chép lại>", "legible": true, "sensitive": false}
    VLM tắt (VISION_VLM_MODEL rỗng) -> 503; proxy coi ảnh là chưa kết luận.
POST /redact {"image": "<base64>", "boxes": [{"box": [x0, y0, x1, y1], "text": "[PHONE_1] [PERSON_NAME_1]"}]}
    -> {"model": "pillow-redact", "image": "<base64 PNG>"}
    Phủ mỗi ô (nới thêm 15% chiều cao để trùm cả dấu) bằng nền trắng viền đen và ghi placeholder lên đó. text chỉ
    là placeholder (chữ ASCII), không phải chữ gốc. Ảnh ra là PNG, không giữ metadata của ảnh gốc.
GET /healthz -> {"ocr": "...", "vlm": "..." | null, "ready": true}

Ảnh nhiều khung (GIF / WebP động) trả 422: OCR chỉ đọc khung đầu, các khung sau có thể chứa dữ liệu.

Biến môi trường: VISION_HOST (127.0.0.1), VISION_PORT (8091), VISION_OCR_DET (PP-OCRv6_small_det),
VISION_OCR_REC (PP-OCRv6_small_rec), VISION_VLM_MODEL (Qwen/Qwen3.5-2B; rỗng = tắt VLM), VISION_VLM_MAX_TOKENS
(2048), VISION_DEVICE (auto = mps / cuda / cpu), VISION_MAX_BYTES (16 MiB ảnh sau giải mã), VISION_MAX_PIXELS (40 triệu).
"""
import base64
import binascii
import io
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

import numpy as np
from PIL import Image, ImageDraw, ImageFont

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
    return image.convert("RGB")


def ocr(image: Image.Image) -> list[dict]:
    with OCR_LOCK:
        results = list(OCR.predict(np.ascontiguousarray(np.asarray(image)[:, :, ::-1])))  # PaddleOCR nhận BGR
    regions = []
    for result in results:
        texts, scores, polys = list(result["rec_texts"]), list(result["rec_scores"]), list(result["rec_polys"])
        regions += [{"text": str(text), "score": round(min(max(float(score), 0.0), 1.0), 4),
                     "box": bounding_box(poly, image)} for text, score, poly in zip(texts, scores, polys)]
        # Vùng small_det thấy mà không có kết quả nhận dạng: vẫn báo cho proxy (vùng thiếu, không có toạ độ).
        regions += [{"text": "", "score": 0.0, "box": None}] * max(0, len(result["dt_polys"]) - len(texts))
    return regions


def bounding_box(poly, image: Image.Image) -> list[int] | None:
    points = np.asarray(poly, dtype=float).reshape(-1, 2)
    x0, y0 = max(0, int(np.floor(points[:, 0].min()))), max(0, int(np.floor(points[:, 1].min())))
    x1, y1 = min(image.width, int(np.ceil(points[:, 0].max()))), min(image.height, int(np.ceil(points[:, 1].max())))
    return [x0, y0, x1, y1] if x0 < x1 and y0 < y1 else None


def checked_boxes(boxes) -> list[tuple[list[int], str]]:
    if not isinstance(boxes, list) or not 0 < len(boxes) <= MAX_BOXES:
        raise ValueError
    out = []
    for item in boxes:
        if not isinstance(item, dict):
            raise ValueError
        box, text = item.get("box"), item.get("text")
        if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, int) and v >= 0 for v in box)
                and box[0] < box[2] and box[1] < box[3] and isinstance(text, str) and REDACT_TEXT.fullmatch(text)):
            raise ValueError
        out.append((box, text))
    return out


def redact(image: Image.Image, boxes: list[tuple[list[int], str]]) -> bytes:
    out = image.copy()
    draw = ImageDraw.Draw(out)
    for (x0, y0, x1, y1), text in boxes:
        pad = max(2, round((y1 - y0) * 0.15))
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(out.width, x1 + pad), min(out.height, y1 + pad)
        draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill="white", outline="black")
        size = max(8, int((y1 - y0) * 0.6))
        font = ImageFont.load_default(size)
        while size > 8 and draw.textlength(text, font=font) > x1 - x0 - 6:
            size -= 1
            font = ImageFont.load_default(size)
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

    def do_POST(self):
        if self.path not in ("/ocr", "/vlm", "/redact"):
            return self.reply(404, {"error": "notFound"})
        if self.path == "/vlm" and VLM is None:
            return self.reply(503, {"error": "vlmDisabled"})
        length = int(self.headers.get("content-length") or 0)
        if length > MAX_BYTES * 4 // 3 + 1024:
            return self.reply(413, {"error": "tooLarge"})
        try:
            body = json.loads(self.rfile.read(length))
            image = decode(body.get("image"))
            boxes = checked_boxes(body.get("boxes")) if self.path == "/redact" else None
        except BadImage as error:
            return self.reply(413 if str(error) == "tooLarge" else 422 if str(error) == "multiFrame" else 400,
                              {"error": str(error)})
        except (ValueError, AttributeError):
            return self.reply(400, {"error": "badRequest"})
        started = time.monotonic()
        try:
            if self.path == "/ocr":
                payload = {"model": OCR_NAME, "regions": ocr(image)}
                found = f"{len(payload['regions'])} vùng, {sum(len(r['text']) for r in payload['regions'])} ký tự"
            elif self.path == "/redact":
                payload = {"model": "pillow-redact", "image": base64.b64encode(redact(image, boxes)).decode()}
                found = f"{len(boxes)} ô"
            else:
                payload = {"model": VLM_NAME, **vlm(image)}
                found = f"{len(payload['text'])} ký tự, legible={payload['legible']}, sensitive={payload['sensitive']}"
        except Exception as e:  # không trả chi tiết (có thể chứa chữ trong ảnh)
            print(f"[vision] {self.path[1:]} lỗi: {type(e).__name__}", flush=True)
            return self.reply(500, {"error": "modelError"})
        ms = round((time.monotonic() - started) * 1000)
        print(f"[vision] {self.path[1:]} {image.width}x{image.height}: {found}, {ms} ms", flush=True)
        self.reply(200, payload)


def main():
    print(f"[vision] đang nạp {OCR_NAME}" + (f" và {VLM_NAME}" if VLM_NAME else " (VLM tắt)") + "...", flush=True)
    load_models()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[vision] sẵn sàng tại http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
