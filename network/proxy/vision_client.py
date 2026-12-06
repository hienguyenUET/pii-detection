"""Client gọi service quét ảnh nội bộ (network/vision/server.py): OCR PP-OCRv6 Small và VLM Qwen3.5-2B.
Chỉ dùng thư viện chuẩn.

Bật khi có PROXY_VISION_URL (ví dụ http://127.0.0.1:8091). Không đặt thì proxy không quét ảnh: mọi ảnh là
"không quét được" như trước, policy allow_unscanned_files quyết định.

Ảnh gửi cho service là ảnh CHƯA che, nên:
- chỉ gọi địa chỉ nội bộ: host phân giải ra IP công khai thì từ chối, không gửi gì (không dùng OCR / VLM bên ngoài);
- gọi thẳng service, không đi qua HTTP_PROXY của môi trường.
Lỗi, timeout hay phản hồi sai định dạng đều raise; images.py coi ảnh đó là chưa kết luận, không bao giờ là ảnh sạch.

Cache theo sha256 của ảnh: lịch sử hội thoại gửi lại ảnh của các lượt cũ mỗi lượt. Cache chỉ nằm trong RAM của
proxy và giữ chữ nhận dạng (phải quét lại theo policy của từng phòng ban), không ghi ra đĩa, log hay trace.
Lỗi không được cache.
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

MAX_TEXT = 50_000  # ký tự tối đa của một vùng OCR / bản chép của VLM


class VisionClient:
    def __init__(self, url: str | None = None, timeout: float = 120.0, cache_size: int = 256):
        self.url = (url or "").rstrip("/")
        self.timeout = timeout
        self.cache_size = cache_size
        self._cache: OrderedDict[tuple[str, bytes], tuple[str, object]] = OrderedDict()
        self._lock = Lock()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def from_env(cls) -> "VisionClient":
        return cls(os.environ.get("PROXY_VISION_URL"), float(os.environ.get("PROXY_VISION_TIMEOUT", "120")))

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def ocr(self, image: bytes) -> tuple[str, list[tuple[str, float]], bool]:
        """(tên model, [(chữ, điểm)] cho từng vùng chữ small_det tìm thấy, lấy từ cache?)."""
        return self._cached("ocr", image, self._parse_ocr)

    def vlm(self, image: bytes) -> tuple[str, dict, bool]:
        """(tên model, {"text", "legible", "sensitive"}, lấy từ cache?)."""
        return self._cached("vlm", image, self._parse_vlm)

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

    def _post(self, path: str, image: bytes):
        self.check_internal()
        request = urllib.request.Request(self.url + path, method="POST",
                                         data=json.dumps({"image": base64.b64encode(image).decode()}).encode(),
                                         headers={"content-type": "application/json"})
        with self._opener.open(request, timeout=self.timeout) as response:
            return json.loads(response.read())

    @staticmethod
    def _parse_ocr(payload: dict) -> list[tuple[str, float]]:
        regions = payload.get("regions")
        if not isinstance(regions, list):
            raise ValueError("OCR trả sai định dạng")
        out = []
        for region in regions:
            if not isinstance(region, dict):
                raise ValueError("OCR trả vùng chữ không hợp lệ")
            text, score = region.get("text"), region.get("score")
            if not (isinstance(text, str) and len(text) <= MAX_TEXT and isinstance(score, (int, float))
                    and not isinstance(score, bool) and 0 <= score <= 1):
                raise ValueError("OCR trả vùng chữ không hợp lệ")
            out.append((text, float(score)))
        return out

    @staticmethod
    def _parse_vlm(payload: dict) -> dict:
        text, legible, sensitive = payload.get("text"), payload.get("legible"), payload.get("sensitive")
        if not (isinstance(text, str) and len(text) <= MAX_TEXT and isinstance(legible, bool)
                and isinstance(sensitive, bool)):
            raise ValueError("VLM trả sai định dạng")
        return {"text": text, "legible": legible, "sensitive": sensitive}
