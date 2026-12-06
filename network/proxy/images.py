"""Quét và che ảnh trong body request trước khi gửi lên provider, gồm cả ảnh của các lượt cũ mà client gửi lại.

Mỗi ảnh có một trong các kết quả:
- clean: đã đọc chắc chữ trong ảnh và detector không thấy gì phải che -> ảnh được gửi nguyên văn;
- masked: đã đọc chắc chữ, có dữ liệu phải che -> service vision phủ một ô trắng ghi placeholder ([PHONE_1]...) lên
  cả dòng chữ chứa dữ liệu (vùng OCR), ảnh đã che (PNG) thay ảnh gốc trong body. Placeholder lấy từ cùng MaskSession
  với phần chữ của request, nên cùng một giá trị trong chữ và trong ảnh có cùng placeholder;
- blocked: nhãn trong block_labels (policy: có là chặn cả request), hoặc có dữ liệu phải che mà không che được: VLM
  thấy dữ liệu nhưng không khớp được dòng đó với vùng chữ nào của OCR (không biết che chỗ nào), vùng chữ không có toạ
  độ, hoặc service lỗi khi che -> chặn cả request (fail closed);
- inconclusive: chưa kết luận được (ảnh không giải mã được, lỗi OCR / VLM, VLM tắt, đọc không rõ hoặc nghi là giấy tờ
  nhạy cảm). Tính như tệp proxy không quét được: allow_unscanned_files quyết định. Lỗi scanner không bao giờ được coi
  là ảnh sạch. Dữ liệu đã tìm thấy trong ảnh vẫn được che trước khi gửi (nếu policy cho gửi).

Mỗi ảnh: OCR (PP-OCRv6 Small, chữ + điểm + toạ độ từng vùng) -> detector + policy hiện có trên chữ của từng vùng, kể cả
vùng điểm thấp. Gặp nhãn bị chặn thì dừng, không gọi VLM. VLM (Qwen3.5-2B nội bộ) được gọi khi OCR không thấy vùng chữ,
có vùng rỗng / thiếu kết quả, một vùng có điểm dưới detection.ocr_min_score, hoặc có chữ Latin. Lý do của trường hợp
cuối: bộ chữ của PP-OCRv6 (cả small, medium) và latin_PP-OCRv5 chỉ có 23 / 67 chữ thường có dấu tiếng Việt, nên OCR
bỏ hoặc đổi chữ mà điểm vẫn cao ("Gọi chị Lan" -> "Goi ch Lan", 0,996) và tên người lọt detector. Bản chép của VLM qua
detector từng dòng; dòng có dữ liệu được khớp với vùng OCR theo bộ khung chữ (bỏ dấu, chữ thường, chỉ chữ và số).

Chữ nhận dạng không vào audit, trace hay log: chỉ có số ảnh, số lần gọi, thời gian, model và findings (nhãn, rule,
placeholder; field có hậu tố #ocr / #vlm) giống chữ thường.
"""
import base64
import re
import time
import unicodedata
from collections import Counter
from difflib import SequenceMatcher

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
LATIN = re.compile(r"[A-Za-zđĐ]")
PLACEHOLDER = re.compile(r"\[[A-Z][A-Z0-9_]*_\d+\]")
# Khớp dòng VLM với vùng OCR: vùng được coi là thuộc dòng khi ít nhất REGION_MATCH khung chữ của vùng nằm trong dòng,
# và các vùng đó phủ ít nhất LINE_COVER khung chữ của dòng. Giá trị tạm, chưa có benchmark.
REGION_MATCH, LINE_COVER = 0.6, 0.6


def has_latin(text: str) -> bool:
    return bool(LATIN.search(unicodedata.normalize("NFD", text)))


def skeleton(text: str) -> str:
    """Khung chữ để so dòng VLM với vùng OCR: bỏ dấu (OCR làm rơi dấu tiếng Việt), chữ thường, chỉ chữ và số.
    Chỉ dùng để so khớp, không dùng để che (unaccent không được chạy trên chữ sẽ gửi đi)."""
    plain = "".join(c for c in unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
                    if not unicodedata.combining(c))
    return "".join(c for c in plain if c.isalnum())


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


def replace_image(block: dict, png: bytes) -> None:
    """Thay ảnh của khối bằng ảnh PNG đã che. Gán đối tượng mới (không sửa tại chỗ): image_url của body đã che có
    thể còn trỏ chung với body gốc."""
    encoded = base64.b64encode(png).decode()
    if block.get("type") == "image":
        block["source"] = {"type": "base64", "media_type": "image/png", "data": encoded}
        return
    url = "data:image/png;base64," + encoded
    block["image_url"] = {**block["image_url"], "url": url} if isinstance(block.get("image_url"), dict) else url


def image_blocks(obj, path: str) -> list[tuple[str, bytes | None, dict]]:
    """[(đường dẫn JSON, bytes hoặc None, khối)] của mọi khối ảnh, duyệt giống reverse_proxy.unscanned_files."""
    if isinstance(obj, list):
        return [found for i, item in enumerate(obj) for found in image_blocks(item, f"{path}[{i}]")]
    if not isinstance(obj, dict) or obj.get("type") in MaskSession.SKIP_TYPES:
        return []
    if obj.get("type") in IMAGE_TYPES:
        return [(path, image_data(obj), obj)]
    return [found for key, value in obj.items() for found in image_blocks(value, f"{path}.{key}")]


class ImageScan:
    """Quét và che các ảnh của một request với detector và policy của phòng ban. `sess` là MaskSession của chính
    request (allow_labels của phòng, placeholder dùng chung với phần chữ)."""

    def __init__(self, sess: MaskSession, block_labels, client: VisionClient | None = None):
        self.sess, self.block, self.client = sess, set(block_labels), client or VISION
        self.min_score = sess.detection["ocr_min_score"]
        self.results = Counter()   # clean / masked / blocked / inconclusive
        self.reasons = Counter()   # vì sao gọi VLM, chưa kết luận hoặc không che được
        self.calls = Counter()     # ocr, vlm, redact, cached, errors
        self.seconds = Counter()   # ocr, vlm, redact
        self.models: dict[str, str] = {}
        self.regions = 0           # số vùng chữ đã che
        self.blocked_labels: set[str] = set()    # nhãn trong block_labels
        self.unmaskable: set[str] = set()        # nhãn phải che nhưng không che được trên ảnh

    @property
    def blocked(self) -> bool:
        return bool(self.blocked_labels or self.unmaskable)

    def check(self, path: str, data: bytes | None) -> tuple[str, bytes | None]:
        """(kết quả, ảnh PNG đã che hoặc None)."""
        status, image = self._check(path, data)
        self.results[status] += 1
        return status, image

    def _call(self, kind: str, *args):
        started = time.monotonic()
        try:
            model, result, cached = getattr(self.client, kind)(*args)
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

    def _scan(self, text: str, field: str) -> tuple[list[str], set[str]]:
        """(placeholder phải phủ lên ảnh, nhãn bị chặn) của một đoạn chữ đọc từ ảnh.
        Lỗi detector (kể cả NER) raise lên handler như với chữ thường: request bị chặn (fail closed)."""
        if not text.strip():
            return [], set()
        masked, allowed = Counter(self.sess.masked), Counter(self.sess.allowed)
        out = self.sess.scan_text(text, field)
        found = set(self.sess.masked - masked) | set(self.sess.allowed - allowed)
        blocked = found & self.block
        self.blocked_labels |= blocked
        return (PLACEHOLDER.findall(out) if self.sess.masked - masked else []), blocked

    @staticmethod
    def _locate(line: str, regions) -> list[int] | None:
        """Các vùng OCR thuộc dòng `line` của VLM; None nếu không khớp đủ chắc (không biết che chỗ nào)."""
        line_s = skeleton(line)
        if not line_s:
            return None
        found, covered = [], 0
        for i, (text, _, box) in enumerate(regions):
            region_s = skeleton(text)
            if box is None or not region_s:
                continue
            matched = sum(block.size for block in
                          SequenceMatcher(None, line_s, region_s, autojunk=False).get_matching_blocks())
            if matched / len(region_s) >= REGION_MATCH:
                found.append(i)
                covered += matched
        return found if found and covered / len(line_s) >= LINE_COVER else None

    def _check(self, path: str, data: bytes | None) -> tuple[str, bytes | None]:
        if data is None:
            self.reasons["unsupported"] += 1
            return "inconclusive", None
        regions = self._call("ocr", data)
        if regions is None:
            self.reasons["ocr_error"] += 1
            return "inconclusive", None
        cover: dict[int, list[str]] = {}  # vùng OCR -> placeholder phủ lên vùng đó
        for i, (text, _, _) in enumerate(regions):
            tokens, blocked = self._scan(text, path + "#ocr")
            if blocked:
                return "blocked", None  # nhãn bị chặn: không gọi VLM
            if tokens:
                cover.setdefault(i, []).extend(tokens)
        status, need_vlm = "clean", True
        if not regions:
            self.reasons["no_text"] += 1
        elif any(not text.strip() for text, _, _ in regions):
            self.reasons["empty_region"] += 1
        elif any(score < self.min_score for _, score, _ in regions):
            self.reasons["low_score"] += 1
        elif any(has_latin(text) for text, _, _ in regions):
            self.reasons["latin_text"] += 1
        else:
            need_vlm = False  # OCR đủ chắc
        if need_vlm:
            seen = self._call("vlm", data)
            if seen is None:
                self.reasons["vlm_error"] += 1
                status = "inconclusive"
            else:
                for line in seen["text"].splitlines():
                    tokens, blocked = self._scan(line, path + "#vlm")
                    if blocked:
                        return "blocked", None
                    if not tokens:
                        continue
                    where = self._locate(line, regions)
                    if where is None:  # có dữ liệu mà không biết nằm ở vùng nào: không che được
                        self.reasons["unlocated"] += 1
                        self.unmaskable |= {t[1:t.rindex("_")] for t in tokens}
                        return "blocked", None
                    for i in where:
                        cover.setdefault(i, []).extend(tokens)
                if not seen["legible"]:
                    self.reasons["vlm_unreadable"] += 1
                    status = "inconclusive"
                elif seen["sensitive"]:  # VLM thấy giấy tờ / thẻ / ảnh người mà detector không có nhãn cho
                    self.reasons["vlm_sensitive"] += 1
                    status = "inconclusive"
        if not cover:
            return status, None
        boxes = []
        for i, tokens in sorted(cover.items()):
            box = regions[i][2]
            if box is None:
                self.reasons["no_box"] += 1
                self.unmaskable |= {t[1:t.rindex("_")] for t in tokens}
                return "blocked", None
            boxes.append({"box": box, "text": " ".join(dict.fromkeys(tokens))})
        redacted = self._call("redact", data, boxes)
        if redacted is None:  # có dữ liệu phải che mà che không được: không gửi ảnh gốc
            self.reasons["redact_error"] += 1
            self.unmaskable |= {t[1:t.rindex("_")] for b in boxes for t in b["text"].split()}
            return "blocked", None
        self.regions += len(boxes)
        return ("masked" if status == "clean" else status), redacted

    def summary(self) -> dict:
        """Cho audit và span "images" của trace. Không có chữ nhận dạng."""
        return {"images": sum(self.results.values()),
                **{k: self.results[k] for k in ("clean", "masked", "blocked", "inconclusive")},
                "regions_masked": self.regions, "reasons": dict(self.reasons), "calls": dict(self.calls),
                "ms": {k: round(v * 1000) for k, v in self.seconds.items()}, "models": dict(self.models),
                "blocked_labels": sorted(self.blocked_labels), "unmaskable_labels": sorted(self.unmaskable)}
