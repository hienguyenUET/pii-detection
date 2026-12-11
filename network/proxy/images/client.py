"""Client gọi service quét ảnh nội bộ (network/vision/server.py): OCR PP-OCRv6 Small và VLM Qwen3.5-2B.
Chỉ dùng thư viện chuẩn.

Bật khi có PROXY_VISION_URL (ví dụ http://127.0.0.1:8091). Không đặt thì proxy không quét ảnh: mọi ảnh là
"không quét được" như trước, policy allow_unscanned_files quyết định.

Ảnh gửi cho service là ảnh CHƯA che, nên:
- chỉ gọi địa chỉ nội bộ: host phân giải ra IP công khai thì từ chối, không gửi gì (không dùng OCR / VLM bên ngoài);
- gọi thẳng service, không đi qua HTTP_PROXY của môi trường.
Lỗi, timeout hay phản hồi sai định dạng đều raise; images/scan.py coi ảnh đó là chưa kết luận, không bao giờ là ảnh sạch.

Cache theo sha256 của ảnh: lịch sử hội thoại gửi lại ảnh của các lượt cũ mỗi lượt. Cache chỉ nằm trong RAM của
proxy và giữ chữ nhận dạng (phải quét lại theo policy của từng phòng ban), không ghi ra đĩa, log hay trace.
Ảnh đã che (redact) và ảnh đã thu nhỏ (resize) cũng được cache theo ảnh + các ô che / giới hạn, ít mục hơn vì mỗi mục
là cả một ảnh. Lỗi không được cache.
"""
import base64
import hashlib
import ipaddress
import json
import os
import socket
import urllib.request
from collections import OrderedDict
from threading import Lock
from urllib.parse import urlsplit

try:
    from .. import request_id
except ImportError:  # inspector chạy trực tiếp: proxy/ nằm trong sys.path
    import request_id

MAX_TEXT = 50_000  # ký tự tối đa của một vùng OCR / bản chép của VLM
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"


class VisionClient:
    def __init__(self, url: str | None = None, timeout: float = 120.0, cache_size: int = 256):
        self.url = (url or "").rstrip("/")
        self.timeout = timeout
        self.cache_size = cache_size
        self._cache: OrderedDict[tuple[str, bytes], tuple[str, object]] = OrderedDict()
        self._redacted: OrderedDict[bytes, tuple[str, bytes]] = OrderedDict()
        self._resized: OrderedDict[bytes, tuple[str, bytes | None]] = OrderedDict()
        self.redact_cache_size = 32
        self._lock = Lock()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def from_env(cls) -> "VisionClient":
        return cls(os.environ.get("PROXY_VISION_URL"), float(os.environ.get("PROXY_VISION_TIMEOUT", "120")))

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def ocr(self, image: bytes) -> tuple[str, list[tuple], bool]:
        """(tên model, [(chữ, điểm, [x0, y0, x1, y1] hoặc None, từ hoặc None)] cho từng vùng chữ small_det tìm thấy,
        lấy từ cache?). Từ: [(đầu, cuối, [x0, y0, x1, y1])], đầu / cuối là vị trí ký tự trong chữ của vùng."""
        return self._cached("ocr", image, self._parse_ocr)

    def vlm(self, image: bytes) -> tuple[str, dict, bool]:
        """(tên model, {"text", "legible", "sensitive"}, lấy từ cache?)."""
        return self._cached("vlm", image, self._parse_vlm)

    def redact(self, image: bytes, boxes: list[dict]) -> tuple[str, bytes, bool]:
        """(tên model, ảnh PNG đã phủ các ô {"box": [x0, y0, x1, y1], "text": "[PHONE_1]"}, lấy từ cache?)."""
        key = hashlib.sha256(image + json.dumps(boxes, sort_keys=True).encode()).digest()
        with self._lock:
            hit = self._redacted.get(key)
            if hit:
                self._redacted.move_to_end(key)
                return hit[0], hit[1], True
        payload = self._post("/redact", image, boxes=boxes)
        encoded = payload.get("image") if isinstance(payload, dict) else None
        model = payload.get("model") if isinstance(payload, dict) else None
        if not isinstance(encoded, str) or not isinstance(model, str):
            raise ValueError("service ảnh trả sai định dạng")
        png = base64.b64decode(encoded, validate=True)
        if not png.startswith(PNG):
            raise ValueError("ảnh đã che không phải PNG")
        with self._lock:
            self._redacted[key] = (model[:100], png)
            while len(self._redacted) > self.redact_cache_size:
                self._redacted.popitem(last=False)
        return model[:100], png, False

    def resize(self, image: bytes, limits: dict | None) -> tuple[str, bytes, bool]:
        """(tên, ảnh sẽ quét và gửi đi, lấy từ cache?): ảnh thu nhỏ theo `limits` ({"max_edge", "max_patches", "patch"}
        của model, None = không thu nhỏ), xoay theo EXIF, bỏ trong suốt; chính `image` khi không phải đổi gì."""
        key = hashlib.sha256(image + json.dumps(limits, sort_keys=True).encode()).digest()
        with self._lock:
            hit = self._resized.get(key)
            if hit:
                self._resized.move_to_end(key)
                return hit[0], hit[1] if hit[1] is not None else image, True
        payload = self._post("/resize", image, limits=limits)
        model = payload.get("model") if isinstance(payload, dict) else None
        resized = payload.get("resized") if isinstance(payload, dict) else None
        if not isinstance(model, str) or not isinstance(resized, bool):
            raise ValueError("service ảnh trả sai định dạng")
        out = None
        if resized:
            encoded = payload.get("image")
            if not isinstance(encoded, str):
                raise ValueError("service ảnh trả sai định dạng")
            out = base64.b64decode(encoded, validate=True)
            if not out.startswith((PNG, JPEG)):
                raise ValueError("ảnh đã thu nhỏ không phải PNG / JPEG")
        with self._lock:
            self._resized[key] = (model[:100], out)  # None = giữ nguyên ảnh gốc (không giữ bản sao)
            while len(self._resized) > self.redact_cache_size:
                self._resized.popitem(last=False)
        return model[:100], out if out is not None else image, False

    def _cached(self, kind: str, image: bytes, parse):
        key = (kind, hashlib.sha256(image).digest())
        with self._lock:
            hit = self._cache.get(key)
            if hit:
                self._cache.move_to_end(key)
                return hit[0], hit[1], True
        payload = self._post("/" + kind, image)
        model = payload.get("model") if isinstance(payload, dict) else None
        if not isinstance(model, str) or not model:
            raise ValueError("service ảnh trả sai định dạng")
        result = parse(payload)
        with self._lock:
            self._cache[key] = (model[:100], result)
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        return model[:100], result, False

    def check_internal(self) -> None:
        """Từ chối nếu host của PROXY_VISION_URL phân giải ra địa chỉ công khai (ảnh chưa che không được ra ngoài)."""
        target = urlsplit(self.url)
        if target.scheme not in ("http", "https") or not target.hostname:
            raise ValueError("PROXY_VISION_URL không hợp lệ")
        port = target.port or (443 if target.scheme == "https" else 80)
        for *_, address in socket.getaddrinfo(target.hostname, port, proto=socket.IPPROTO_TCP):
            if ipaddress.ip_address(address[0].split("%", 1)[0]).is_global:
                raise ValueError("PROXY_VISION_URL không phải địa chỉ nội bộ, không gửi ảnh")

    def _post(self, path: str, image: bytes, **extra):
        self.check_internal()
        request = urllib.request.Request(self.url + path, method="POST",
                                         data=json.dumps({"image": base64.b64encode(image).decode(), **extra},
                                                         ensure_ascii=False).encode(),
                                         headers={"content-type": "application/json", **request_id.headers()})
        with self._opener.open(request, timeout=self.timeout) as response:
            return json.loads(response.read())

    @staticmethod
    def _parse_ocr(payload: dict) -> list[tuple]:
        regions = payload.get("regions")
        if not isinstance(regions, list):
            raise ValueError("OCR trả sai định dạng")
        out = []
        for region in regions:
            if not isinstance(region, dict):
                raise ValueError("OCR trả vùng chữ không hợp lệ")
            text, score, box = region.get("text"), region.get("score"), region.get("box")
            if not (isinstance(text, str) and len(text) <= MAX_TEXT and isinstance(score, (int, float))
                    and not isinstance(score, bool) and 0 <= score <= 1):
                raise ValueError("OCR trả vùng chữ không hợp lệ")
            if box is not None and not VisionClient._is_box(box):
                raise ValueError("OCR trả toạ độ không hợp lệ")
            out.append((text, float(score), box, VisionClient._parse_words(region.get("words"), text, box)))
        return out

    @staticmethod
    def _is_box(box) -> bool:
        return (isinstance(box, list) and len(box) == 4
                and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in box)
                and box[0] < box[2] and box[1] < box[3])

    @staticmethod
    def _parse_words(words, text: str, box) -> list[tuple[int, int, list[int]]] | None:
        """Từ của một vùng, theo thứ tự, không chồng nhau, khung nằm trong vùng. Sai thì None: scan.py che cả vùng."""
        if words is None or box is None or not isinstance(words, list) or not words:
            return None
        out, at = [], 0
        for word in words:
            if not isinstance(word, dict):
                return None
            start, end, rect = word.get("start"), word.get("end"), word.get("box")
            if not (isinstance(start, int) and isinstance(end, int) and not isinstance(start, bool)
                    and not isinstance(end, bool) and at <= start < end <= len(text) and VisionClient._is_box(rect)
                    and box[0] <= rect[0] and rect[2] <= box[2] and box[1] <= rect[1] and rect[3] <= box[3]):
                return None
            out.append((start, end, rect))
            at = end
        return out

    @staticmethod
    def _parse_vlm(payload: dict) -> dict:
        text, legible, sensitive = payload.get("text"), payload.get("legible"), payload.get("sensitive")
        if not (isinstance(text, str) and len(text) <= MAX_TEXT and isinstance(legible, bool)
                and isinstance(sensitive, bool)):
            raise ValueError("VLM trả sai định dạng")
        return {"text": text, "legible": legible, "sensitive": sensitive}
