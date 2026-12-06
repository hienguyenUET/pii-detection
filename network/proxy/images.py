"""Quét ảnh trong body request trước khi gửi lên provider, gồm cả ảnh của các lượt cũ mà client gửi lại.

Proxy không sửa được ảnh, nên mỗi ảnh chỉ có ba kết quả:
- clean: đã đọc chắc chữ trong ảnh và detector không thấy gì phải che -> ảnh được gửi nguyên văn;
- blocked: chữ trong ảnh có nhãn phải che (không thuộc allow_labels) hoặc thuộc block_labels -> chặn cả request;
- inconclusive: chưa kết luận được (ảnh không giải mã được, lỗi OCR / VLM, OCR chưa đủ căn cứ mà VLM tắt, đọc không
  rõ hoặc nghi là giấy tờ nhạy cảm). Tính như tệp proxy không quét được: policy allow_unscanned_files quyết định.
  Lỗi scanner không bao giờ được coi là ảnh sạch.

Mỗi ảnh: OCR (PP-OCRv6 Small) -> detector + policy hiện có trên chữ OCR đọc được, kể cả vùng điểm thấp. Đã đủ căn cứ
chặn thì dừng, không gọi VLM. VLM (Qwen3.5-2B nội bộ) chỉ được gọi khi OCR không thấy vùng chữ, có vùng rỗng / thiếu
kết quả, một vùng có điểm dưới detection.ocr_min_score, hoặc chữ OCR có dấu tiếng Việt; bản chép của VLM lại qua
detector. Lý do của trường hợp cuối: PP-OCRv6 Small hay làm rơi dấu tiếng Việt mà điểm vẫn cao (thử thật: "Gọi chị Lan"
-> "Goi ch Lan", điểm 0,996), nên tên người lọt detector; ngưỡng điểm không bắt được lỗi này.
Ảnh đầu tiên bị chặn thì các ảnh sau không quét nữa (request đã bị chặn).

Chữ nhận dạng không vào audit, trace hay log: chỉ có số ảnh, số lần gọi, thời gian, model và findings (nhãn, rule,
placeholder; field có hậu tố #ocr / #vlm) giống chữ thường.
"""
import base64
import re
import time
import unicodedata
from collections import Counter

try:
    from .detector import MaskSession
    from .vision_client import VisionClient
except ImportError:  # import từ reverse_proxy (sys.path = proxy/)
    from detector import MaskSession
    from vision_client import VisionClient

# Service OCR / VLM nội bộ. Không đặt PROXY_VISION_URL thì tắt.
VISION = VisionClient.from_env()

IMAGE_TYPES = {"image", "input_image", "image_url"}
MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")
DATA_URL = re.compile(r"data:image/[\w.+-]+;base64,(.*)", re.S)
# Chữ Latin có dấu (sau NFD: chữ cái + dấu kết hợp) hoặc đ: dấu hiệu chữ tiếng Việt. Dấu của kana (U+3099) không thuộc
# khoảng này, nên chữ Nhật không khớp.
VIETNAMESE = re.compile(r"[đĐ]|[A-Za-z][\u0300-\u036f]")


def has_vietnamese(text: str) -> bool:
    return bool(VIETNAMESE.search(unicodedata.normalize("NFD", text)))


def is_image(data: bytes) -> bool:
    return data.startswith(MAGIC) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


def image_data(block: dict) -> bytes | None:
    """Bytes của ảnh base64 trong một khối Anthropic (image), Responses (input_image) hoặc Chat Completions
    (image_url). None = không quét được: URL, file id, base64 hỏng hoặc không phải PNG / JPEG / GIF / WebP."""
    encoded = None
    if block.get("type") == "image":
        source = block.get("source")
        if isinstance(source, dict) and source.get("type") == "base64":
            encoded = source.get("data")
    else:
        url = block.get("image_url")
        url = url.get("url") if isinstance(url, dict) else url
        match = DATA_URL.fullmatch(url) if isinstance(url, str) else None
        encoded = match and match.group(1)
    if not isinstance(encoded, str):
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        return None
    return data if is_image(data) else None


def image_blocks(obj, path: str) -> list[tuple[str, bytes | None]]:
    """[(đường dẫn JSON, bytes hoặc None)] của mọi khối ảnh, duyệt giống reverse_proxy.unscanned_files."""
    if isinstance(obj, list):
        return [found for i, item in enumerate(obj) for found in image_blocks(item, f"{path}[{i}]")]
    if not isinstance(obj, dict) or obj.get("type") in MaskSession.SKIP_TYPES:
        return []
    if obj.get("type") in IMAGE_TYPES:
        return [(path, image_data(obj))]
    return [found for key, value in obj.items() for found in image_blocks(value, f"{path}.{key}")]


class ImageScan:
    """Quét các ảnh của một request với detector và policy của phòng ban (allow_labels qua `sess`)."""

    def __init__(self, sess: MaskSession, block_labels, client: VisionClient | None = None):
        self.sess, self.block, self.client = sess, set(block_labels), client or VISION
        self.min_score = sess.detection["ocr_min_score"]
        self.results = Counter()   # clean / blocked / inconclusive
        self.reasons = Counter()   # vì sao gọi VLM hoặc chưa kết luận
        self.calls = Counter()     # ocr, vlm, cached, errors
        self.seconds = Counter()   # ocr, vlm
        self.models: dict[str, str] = {}
        self.blocked_labels: set[str] = set()

    def check(self, path: str, data: bytes | None) -> str:
        status = self._check(path, data)
        self.results[status] += 1
        return status

    def _call(self, kind: str, data: bytes):
        started = time.monotonic()
        try:
            model, result, cached = getattr(self.client, kind)(data)
        except Exception as error:  # không in chi tiết: có thể chứa phản hồi của service
            self.calls["errors"] += 1
            print(f"[proxy] quét ảnh lỗi ({kind}): {type(error).__name__}", flush=True)
            return None
        finally:
            self.seconds[kind] += time.monotonic() - started
        self.calls[kind] += 1
        self.calls["cached"] += cached
        self.models[kind] = model
        return result

    def _hits(self, text: str, field: str) -> set[str]:
        """Nhãn khiến ảnh bị chặn: nhãn phải che (ảnh không che được) và nhãn trong block_labels.
        Lỗi detector (kể cả NER) raise lên handler như với chữ thường: request bị chặn (fail closed)."""
        if not text.strip():
            return set()
        masked, allowed = Counter(self.sess.masked), Counter(self.sess.allowed)
        self.sess.scan_text(text, field)
        hits = set(self.sess.masked - masked) | (set(self.sess.allowed - allowed) & self.block)
        self.blocked_labels |= hits
        return hits

    def _check(self, path: str, data: bytes | None) -> str:
        if data is None:
            self.reasons["unsupported"] += 1
            return "inconclusive"
        regions = self._call("ocr", data)
        if regions is None:
            self.reasons["ocr_error"] += 1
            return "inconclusive"
        if self._hits("\n".join(text for text, _ in regions), path + "#ocr"):
            return "blocked"  # đủ căn cứ chặn: không gọi VLM
        if not regions:
            self.reasons["no_text"] += 1
        elif any(not text.strip() for text, _ in regions):
            self.reasons["empty_region"] += 1
        elif any(score < self.min_score for _, score in regions):
            self.reasons["low_score"] += 1
        elif any(has_vietnamese(text) for text, _ in regions):
            self.reasons["vietnamese"] += 1
        else:
            return "clean"
        seen = self._call("vlm", data)
        if seen is None:
            self.reasons["vlm_error"] += 1
            return "inconclusive"
        if self._hits(seen["text"], path + "#vlm"):
            return "blocked"
        if not seen["legible"]:
            self.reasons["vlm_unreadable"] += 1
            return "inconclusive"
        if seen["sensitive"]:  # VLM thấy giấy tờ / thẻ / ảnh người mà detector không có nhãn cho
            self.reasons["vlm_sensitive"] += 1
            return "inconclusive"
        return "clean"

    def summary(self) -> dict:
        """Cho audit và span "images" của trace. Không có chữ nhận dạng."""
        return {"images": sum(self.results.values()), **{k: self.results[k] for k in ("clean", "blocked", "inconclusive")},
                "reasons": dict(self.reasons), "calls": dict(self.calls),
                "ms": {k: round(v * 1000) for k, v in self.seconds.items()}, "models": dict(self.models),
                "blocked_labels": sorted(self.blocked_labels), "allowed": dict(self.sess.allowed)}
