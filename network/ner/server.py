#!/usr/bin/env python3
"""Service NER cho proxy che dữ liệu: nhận đoạn chữ, trả vị trí tên người / địa chỉ kèm điểm.

    cd network/ner && uv run server.py      # 127.0.0.1:8090, model tải từ cache Hugging Face

Chỉ proxy gọi service này (docker-compose: mạng nội bộ "ner", không ra internet, model nằm sẵn trong image).
Chữ nhận vào là chữ CHƯA được gửi đi, nên service không bao giờ ghi chữ ra log hay ra đĩa: log chỉ có số
đoạn, số ký tự, số span và thời gian.

POST /entities  {"texts": ["..."]}
    -> {"model": "<tên model>", "entities": [[{"start": 0, "end": 4, "label": "PERSON_NAME", "score": 0.97}]]}
    start / end là vị trí ký tự (Python str) trong đúng đoạn đã gửi. Proxy tự lọc theo ngưỡng của policy.json,
    service chỉ bỏ các span dưới NER_MIN_SCORE.
GET /healthz    -> {"model": "...", "ready": true}

Biến môi trường: NER_HOST (127.0.0.1), NER_PORT (8090), NER_MODEL (fastino/gliner2.5-multi-v1),
NER_MIN_SCORE (0.3), NER_MAX_CHARS (200000 ký tự mỗi request, vượt -> 413).
"""
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

from gliner2 import AutoExtractor

HOST = os.environ.get("NER_HOST", "127.0.0.1")
PORT = int(os.environ.get("NER_PORT", "8090"))
MODEL_NAME = os.environ.get("NER_MODEL", "fastino/gliner2.5-multi-v1")
MIN_SCORE = float(os.environ.get("NER_MIN_SCORE", "0.3"))
MAX_CHARS = int(os.environ.get("NER_MAX_CHARS", "200000"))
# Nhãn hỏi model -> nhãn của proxy. Không hỏi "organization": tên công ty / sản phẩm (Anthropic, Docker...)
# xuất hiện khắp nơi trong prompt của IT, che đi thì câu hỏi mất nghĩa.
LABELS = {"person": "PERSON_NAME", "address": "ADDRESS"}
CJK_CHARS = "぀-ヿ㐀-䶿一-鿿ｦ-ﾟ"
CJK = re.compile(f"[{CJK_CHARS}]")
# Tiếng Nhật viết liền nên mỗi ký tự là một token; từ Latin / tiếng Việt (kể cả có dấu: "Mở", "Nguyễn") giữ
# nguyên. Splitter "char" có sẵn của gliner2 chỉ giữ từ ASCII, nên cắt "Mở" thành "M" + "ở" và span lấn sang.
MIXED_TOKEN = re.compile(rf"[{CJK_CHARS}]|[^\W{CJK_CHARS}]+|\S")


def mixed_splitter(text: str, lower: bool = True):
    for m in MIXED_TOKEN.finditer(text):
        yield (m.group().lower() if lower else m.group()), m.start(), m.end()

MODEL = None
MODEL_LOCK = Lock()  # model và word splitter dùng chung, mỗi lần chỉ một request chạy


def load_model():
    global MODEL
    MODEL = AutoExtractor.from_pretrained(MODEL_NAME)


def entities(text: str) -> list[dict]:
    if not text.strip():
        return []
    with MODEL_LOCK:
        MODEL.set_word_splitter(mixed_splitter if CJK.search(text) else "whitespace")
        result = MODEL.extract_entities_long(text, list(LABELS), threshold=MIN_SCORE, chunk_size=384,
                                             chunk_overlap=64, include_spans=True, include_confidence=True,
                                             overlap_policy="flat")
    spans = []
    for label, found in result.get("entities", {}).items():
        for item in found:
            start, end = int(item["start"]), int(item["end"])
            if 0 <= start < end <= len(text):
                spans.append({"start": start, "end": end, "label": LABELS[label],
                              "score": round(float(item["confidence"]), 4)})
    return sorted(spans, key=lambda s: (s["start"], s["end"]))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # không dùng log mặc định (có path, client); log riêng không chứa chữ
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
            return self.reply(200, {"model": MODEL_NAME, "ready": MODEL is not None})
        self.reply(404, {"error": "notFound"})

    def do_POST(self):
        if self.path != "/entities":
            return self.reply(404, {"error": "notFound"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
            texts = body["texts"]
            if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "badRequest"})
        chars = sum(map(len, texts))
        if chars > MAX_CHARS:
            return self.reply(413, {"error": "tooLarge", "max_chars": MAX_CHARS})
        started = time.monotonic()
        try:
            found = [entities(text) for text in texts]
        except Exception as e:  # không trả chi tiết (có thể chứa chữ của request)
            print(f"[ner] lỗi model: {type(e).__name__}", flush=True)
            return self.reply(500, {"error": "modelError"})
        ms = round((time.monotonic() - started) * 1000)
        print(f"[ner] {len(texts)} đoạn, {chars} ký tự, {sum(map(len, found))} span, {ms} ms", flush=True)
        self.reply(200, {"model": MODEL_NAME, "entities": found})


def main():
    print(f"[ner] đang nạp {MODEL_NAME}...", flush=True)
    load_model()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[ner] sẵn sàng tại http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
