"""Client gọi service NER (network/ner/server.py) cho detector. Chỉ dùng thư viện chuẩn.

Bật khi có PROXY_NER_URL (ví dụ http://127.0.0.1:8090); không đặt thì NER tắt và detector chỉ dựa vào
dictionary + regex (ứng viên tên ở vùng "cần xác nhận" khi đó bị che luôn, xem names.py).

Lỗi, timeout hay phản hồi sai định dạng đều raise: detector không che được thì proxy chặn request (fail closed).
Gọi thẳng service, không đi qua HTTP_PROXY của môi trường: chữ gửi cho NER là chữ chưa che.

Cache theo sha256 của đoạn chữ: client gửi lại cả hội thoại mỗi lượt, các lượt cũ không phải chạy model lại.
Cache chỉ giữ hash, vị trí, nhãn và điểm, không giữ chữ.
"""
import hashlib
import json
import os
import re
import time
import urllib.request
from collections import OrderedDict
from threading import Lock

try:
    from .. import request_id
except ImportError:  # inspector chạy trực tiếp: proxy/ nằm trong sys.path
    import request_id

LABEL = re.compile(r"[A-Z][A-Z_]{1,31}")


class NerUnavailable(RuntimeError):
    """NER lỗi / timeout / trả sai định dạng: request bị chặn (fail closed), trace ghi chặn bởi ner_error."""


class NerClient:
    def __init__(self, url: str | None = None, timeout: float = 30.0, cache_size: int = 4096):
        self.url = (url or "").rstrip("/")
        self.timeout = timeout
        self.cache_size = cache_size
        self._cache: OrderedDict[bytes, tuple[str, list]] = OrderedDict()
        self._lock = Lock()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def from_env(cls) -> "NerClient":
        return cls(os.environ.get("PROXY_NER_URL"), float(os.environ.get("PROXY_NER_TIMEOUT", "30")))

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def entities(self, text: str) -> tuple[str, list[tuple[int, int, str, float]], bool]:
        """(tên model, [(start, end, nhãn, điểm)], lấy từ cache?) cho `text`."""
        key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()
        with self._lock:
            hit = self._cache.get(key)
            if hit:
                self._cache.move_to_end(key)
                return hit[0], hit[1], True
        model, spans = self._call(text)
        with self._lock:
            self._cache[key] = (model, spans)
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        return model, spans, False

    def _call(self, text: str):
        request = urllib.request.Request(self.url + "/entities", method="POST",
                                         data=json.dumps({"texts": [text]}, ensure_ascii=False).encode(),
                                         headers={"content-type": "application/json", **request_id.headers()})
        with self._opener.open(request, timeout=self.timeout) as response:
            payload = json.loads(response.read())
        model, found = payload["model"], payload["entities"]
        if not isinstance(model, str) or not isinstance(found, list) or len(found) != 1:
            raise ValueError("NER trả sai định dạng")
        spans = []
        for item in found[0]:
            start, end, label, score = item["start"], item["end"], item["label"], item["score"]
            if not (isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text)
                    and isinstance(label, str) and LABEL.fullmatch(label)
                    and isinstance(score, (int, float)) and 0 <= score <= 1):
                raise ValueError("NER trả span không hợp lệ")
            spans.append((start, end, label, float(score)))
        return model[:100], spans


class NerStats:
    """Số liệu NER của một request cho span "mask" của trace (không có chữ)."""

    def __init__(self):
        self.model, self.calls, self.cached, self.ms = None, 0, 0, 0.0

    def record(self, model: str, cached: bool, seconds: float):
        self.model = model
        self.calls += 1
        self.cached += cached
        self.ms += seconds * 1000

    def add(self, other: "NerStats"):
        self.model = other.model or self.model
        self.calls += other.calls
        self.cached += other.cached
        self.ms += other.ms

    def as_dict(self) -> dict | None:
        if not self.calls:
            return None
        return {"model": self.model, "texts": self.calls, "cached": self.cached, "ms": round(self.ms)}


def timed(client: NerClient, text: str, stats: NerStats):
    started = time.monotonic()
    try:
        model, spans, cached = client.entities(text)
    except Exception as error:  # không kèm chi tiết: có thể chứa phản hồi của service
        raise NerUnavailable(f"NER lỗi ({type(error).__name__})") from error
    stats.record(model, cached, time.monotonic() - started)
    return model, spans
