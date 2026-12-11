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
vùng điểm thấp. Chữ của ảnh chỉ qua dictionary, regex và rule tên (names.py), không gọi NER: NER chỉ dùng cho chữ của
body, ảnh chạy được cả khi NER lỗi / tắt. Rule tên dự phòng trên ảnh vì thế luôn che (như khi chưa bật NER). Tên chỉ NER
bắt được (không xưng hô / kính ngữ / họ Việt, ví dụ "John Smith", 太郎) và địa chỉ không có trong data thì không che
trên ảnh: giới hạn đã biết. Gặp nhãn bị chặn thì dừng, không gọi VLM. VLM (Qwen3.5-2B nội bộ) được gọi khi OCR không thấy vùng chữ,
có vùng rỗng / thiếu kết quả, một vùng có điểm dưới detection.ocr_min_score, hoặc có chữ Latin. Lý do của trường hợp
cuối: bộ chữ của PP-OCRv6 (cả small, medium) và latin_PP-OCRv5 chỉ có 23 / 67 chữ thường có dấu tiếng Việt, nên OCR
bỏ hoặc đổi chữ mà điểm vẫn cao ("Gọi chị Lan" -> "Goi ch Lan", 0,996) và tên người lọt detector. Bản chép của VLM qua
detector từng dòng; dòng có dữ liệu được khớp với vùng OCR theo bộ khung chữ (bỏ dấu, chữ thường, chỉ chữ và số).

Trước khi quét, service thu nhỏ ảnh về kích thước model đích thật sự xử lý (models.json "image", theo "detail" của
khối ảnh với OpenAI), xoay theo EXIF và bỏ kênh trong suốt (POST /resize). Proxy quét và gửi lên provider đúng ảnh đó,
kể cả khi ảnh sạch: ảnh gửi đi luôn là ảnh đã quét. Provider đằng nào cũng thu nhỏ ảnh lớn hơn mức model xử lý, nên
quét phần độ phân giải dư chỉ tốn thời gian. Thu nhỏ lỗi -> ảnh chưa kết luận (như lỗi OCR).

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
    from ..detector import MaskSession
    from .client import VisionClient
except ImportError:  # inspector chạy trực tiếp (sys.path = proxy/, images là package top-level)
    from detector import MaskSession
    from images.client import VisionClient

# Service OCR / VLM nội bộ. Không đặt PROXY_VISION_URL thì tắt.
VISION = VisionClient.from_env()

IMAGE_TYPES = {"image", "input_image", "image_url"}
# Lý do ảnh chưa kết luận do service vision lỗi (không phải do ảnh): trace ghi chặn bởi vision_error.
SERVICE_ERRORS = ("resize_error", "ocr_error", "vlm_error")
MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")
DATA_URL = re.compile(r"data:image/[\w.+-]+;base64,(.*)", re.S)
LATIN = re.compile(r"[A-Za-zđĐ]")
PLACEHOLDER = re.compile(r"\[[A-Z][A-Z0-9_]*_\d+\]")
# Khớp dòng VLM với vùng OCR: vùng được coi là thuộc dòng khi ít nhất REGION_MATCH khung chữ của vùng nằm trong dòng,
# và các vùng đó phủ ít nhất LINE_COVER khung chữ của dòng. Giá trị tạm, chưa có benchmark.
REGION_MATCH, LINE_COVER = 0.6, 0.6
# Che theo từ một giá trị VLM tìm thấy khi ít nhất WORD_MATCH ký tự khung của nó dóng được sang chữ OCR (và cả ký tự
# đầu, cuối). Giá trị tạm, chưa có benchmark; không đủ thì che cả dòng.
WORD_MATCH = 0.5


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


def media_type(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def replace_image(block: dict, data: bytes) -> None:
    """Thay ảnh của khối bằng ảnh đã thu nhỏ / đã che (PNG hoặc JPEG). Gán đối tượng mới (không sửa tại chỗ): image_url
    của body đã che có thể còn trỏ chung với body gốc."""
    encoded, kind = base64.b64encode(data).decode(), media_type(data)
    if block.get("type") == "image":
        block["source"] = {"type": "base64", "media_type": kind, "data": encoded}
        return
    url = f"data:{kind};base64," + encoded
    block["image_url"] = {**block["image_url"], "url": url} if isinstance(block.get("image_url"), dict) else url


def check_image_config(config) -> None:
    """models.json "image" của một model: {"patch": 28, "sizes": {"<detail>": {"max_edge": 2576, "max_patches": 4784}}}.
    Khoá của sizes là giá trị "detail" của khối ảnh (OpenAI: low / high / original / auto); khối không có detail
    (Anthropic, hoặc OpenAI không ghi) dùng "auto". Sai -> ValueError (models.json lỗi, request có ảnh bị chặn)."""
    def positive(value, least=1):
        return isinstance(value, int) and not isinstance(value, bool) and value >= least

    if not (isinstance(config, dict) and set(config) <= {"patch", "sizes"} and positive(config.get("patch", 1))
            and isinstance(config.get("sizes"), dict) and config["sizes"]):
        raise ValueError("image phải có patch và sizes")
    for detail, size in config["sizes"].items():
        if not (isinstance(size, dict) and set(size) <= {"max_edge", "max_patches"} and positive(size.get("max_edge"), 16)
                and ("max_patches" not in size or positive(size["max_patches"]))):
            raise ValueError(f"image.sizes.{detail} phải có max_edge (>= 16) và max_patches tuỳ chọn")


def image_limits(config: dict | None, block: dict) -> dict | None:
    """Giới hạn kích thước cho POST /resize của một khối ảnh, theo "detail" của khối; None = không thu nhỏ (model
    không có trong models.json, detail lạ)."""
    if not config:
        return None
    url = block.get("image_url")
    detail = block.get("detail") or (url.get("detail") if isinstance(url, dict) else None) or "auto"
    size = config["sizes"].get(detail) if isinstance(detail, str) else None
    return {**size, "patch": config.get("patch", 1)} if size else None


def image_blocks(obj, path: str) -> list[tuple[str, bytes | None, dict]]:
    """[(đường dẫn JSON, bytes hoặc None, khối)] của mọi khối ảnh, duyệt giống pipeline.unscanned_files."""
    if isinstance(obj, list):
        return [found for i, item in enumerate(obj) for found in image_blocks(item, f"{path}[{i}]")]
    if not isinstance(obj, dict) or obj.get("type") in MaskSession.SKIP_TYPES:
        return []
    if obj.get("type") in IMAGE_TYPES:
        return [(path, image_data(obj), obj)]
    return [found for key, value in obj.items() for found in image_blocks(value, f"{path}.{key}")]


class Layers:
    """Thời gian và số giá trị của từng lớp detector (dictionary, regex, names), số đoạn chữ và ứng viên tên, cộng
    qua các session đã quét chữ đọc từ ảnh. Cho các bước con của span "images" (không có chữ)."""

    def __init__(self):
        self._stages: dict[str, list] = {}  # lớp -> [giây, số giá trị], theo thứ tự chạy
        self.texts = 0
        self.names = Counter()

    @property
    def stages(self) -> list[tuple[str, float, int]]:
        """[(lớp, giây, số giá trị)] như MaskSession.stages."""
        return [(name, seconds, hits) for name, (seconds, hits) in self._stages.items()]

    def add(self, sess: MaskSession) -> None:
        self.texts += sess.texts
        for name, seconds, hits in sess.stages:
            entry = self._stages.setdefault(name, [0.0, 0])
            entry[0] += seconds
            entry[1] += hits
        self.names.update(sess.name_stats)


class ImageScan:
    """Quét và che các ảnh của một request với detector và policy của phòng ban. `sess` là MaskSession của chính
    request (allow_labels của phòng, placeholder dùng chung với phần chữ)."""

    def __init__(self, sess: MaskSession, block_labels, client: VisionClient | None = None):
        self.sess, self.block, self.client = sess, set(block_labels), client or VISION
        self.min_score = sess.detection["ocr_min_score"]
        self.results = Counter()   # clean / masked / blocked / inconclusive
        self.reasons = Counter()   # vì sao gọi VLM, chưa kết luận, không che được, phải che cả dòng
        self.calls = Counter()     # ocr, vlm, redact, recheck_ocr, cached, errors
        self.seconds = Counter()   # ocr, vlm, redact, recheck_ocr
        self.layers = Layers()     # detector trên chữ OCR / VLM của ảnh gốc
        self.rechecks = Layers()   # detector trên chữ OCR đọc lại ảnh đã che theo từ (_recheck)
        self.recheck_runs, self.recheck_seconds = 0, 0.0
        self.resized = 0           # số ảnh đã thu nhỏ / xoay / bỏ trong suốt trước khi quét
        self.models: dict[str, str] = {}
        self.covered = Counter()   # số ô đã phủ: word (theo từ) / line (cả vùng chữ)
        self.blocked_labels: set[str] = set()    # nhãn trong block_labels
        self.blocked_rules: set[str] = set()     # keyword action block (dictionary.json:<rule>)
        self.unmaskable: set[str] = set()        # nhãn phải che nhưng không che được trên ảnh

    @property
    def blocked(self) -> bool:
        return bool(self.blocked_labels or self.blocked_rules or self.unmaskable)

    def check(self, path: str, data: bytes | None, limits: dict | None = None) -> tuple[str, bytes | None]:
        """(kết quả, ảnh phải thay vào body hoặc None = giữ ảnh gốc). Ảnh thay vào là ảnh đã che, hoặc ảnh đã thu nhỏ
        (POST /resize theo `limits`) khi không có gì phải che: ảnh gửi đi luôn là ảnh đã quét. Findings và bộ đếm của
        ảnh được cộng vào session của request."""
        img = _Image(self.sess.fork(ner=False))  # ảnh không gọi NER
        try:
            status, image = self._check(img, path, data, limits)
            if status != "blocked" and image is None:
                image = img.prepared
        finally:  # chặn giữa chừng: cộng số lần thô (request không được gửi)
            self.sess.merge(img.sess, img.counts() if img.final else img.sess.finding_counts())
            self.sess.name_stats.update(img.sess.name_stats)
            self.layers.add(img.sess)
        self.results[status] += 1
        return status, image

    def _call(self, kind: str, *args, step: str | None = None):
        """Gọi service vision; `step` là tên ghi vào calls / seconds (mặc định = kind)."""
        started, step = time.monotonic(), step or kind
        try:
            model, result, cached = getattr(self.client, kind)(*args)
        except Exception as error:  # không in chi tiết: có thể chứa phản hồi của service
            self.calls["errors"] += 1
            print(f"[proxy] quét ảnh lỗi ({kind}): {type(error).__name__}", flush=True)
            return None
        finally:
            self.seconds[step] += time.monotonic() - started
        self.calls[step] += 1
        self.calls["cached"] += cached
        self.models[kind] = model
        return result

    def _scan(self, img: "_Image", text: str, field: str, unit) -> tuple[list | None, list[str], set]:
        """([(đầu, cuối, placeholder)] của dữ liệu phải che trong `text`, các placeholder, nhãn bị chặn và keyword
        action block đã gặp: khác rỗng = chặn). Danh sách None = có dữ liệu mà không tách được vị trí (che cả vùng).
        `unit` ghi lại cho việc đếm theo vị trí.
        Lỗi detector raise lên handler như với chữ thường: request bị chặn (fail closed)."""
        if not text.strip():
            return [], [], set()
        sess = img.sess
        sess.set_source(unit[0])
        before, masked, allowed = sess.finding_counts(), Counter(sess.masked), Counter(sess.allowed)
        out = sess.scan_text(text, field)
        after = sess.finding_counts()
        delta = {key: n - before.get(key, 0) for key, n in after.items() if n > before.get(key, 0)}
        if delta:
            img.units.append((unit, delta))
        blocked = (set(sess.masked - masked) | set(sess.allowed - allowed)) & self.block
        self.blocked_labels |= blocked
        self.blocked_rules |= sess.blocked_rules
        blocked = blocked | sess.blocked_rules
        if not sess.masked - masked:
            return [], [], blocked
        return masked_spans(text, out), list(dict.fromkeys(PLACEHOLDER.findall(out))), blocked

    def _check(self, img: "_Image", path: str, data: bytes | None, limits: dict | None) -> tuple[str, bytes | None]:
        if data is None:
            self.reasons["unsupported"] += 1
            return "inconclusive", None
        prepared = self._call("resize", data, limits)
        if prepared is None:  # không chuẩn bị được ảnh: không quét ảnh gốc thay (gửi đi sẽ khác ảnh đã quét)
            self.reasons["resize_error"] += 1
            return "inconclusive", None
        if prepared != data:
            self.resized += 1
            img.prepared = data = prepared
        regions = self._call("ocr", data)
        if regions is None:
            self.reasons["ocr_error"] += 1
            return "inconclusive", None
        img.regions = regions
        for i, (text, _, _, _) in enumerate(regions):
            spans, tokens, blocked = self._scan(img, text, path + "#ocr", ("ocr", frozenset([i])))
            if blocked:
                return "blocked", None  # nhãn bị chặn: không gọi VLM
            if spans is None:
                img.cover(i, None, *tokens)
            for start, end, token in spans or []:
                img.cover(i, words_at(regions[i][3], start, end), token)
        status, need_vlm = "clean", True
        if not regions:
            self.reasons["no_text"] += 1
        elif any(not text.strip() for text, _, _, _ in regions):
            self.reasons["empty_region"] += 1
        elif any(score < self.min_score for _, score, _, _ in regions):
            self.reasons["low_score"] += 1
        elif any(has_latin(text) for text, _, _, _ in regions):
            self.reasons["latin_text"] += 1
        else:
            need_vlm = False  # OCR đủ chắc
        if need_vlm:
            seen = self._call("vlm", data)
            if seen is None:
                self.reasons["vlm_error"] += 1
                status = "inconclusive"
            else:
                for n, line in enumerate(seen["text"].splitlines()):
                    where = locate(line, regions)
                    unit = ("vlm", frozenset(where) if where else frozenset([("line", n)]))
                    spans, tokens, blocked = self._scan(img, line, path + "#vlm", unit)
                    if blocked:
                        return "blocked", None
                    if not tokens:
                        continue
                    if where is None:  # có dữ liệu mà không biết nằm ở vùng nào: không che được
                        self.reasons["unlocated"] += 1
                        self.unmaskable |= {label_of(token) for token in tokens}
                        return "blocked", None
                    for start, end, token in spans if spans is not None else [(0, 0, t) for t in tokens]:
                        found = spans is not None and map_span(line, start, end, regions, where)
                        if found:
                            img.cover(found[0], found[1], token)
                        else:  # vị trí của giá trị trong dòng không chắc: che cả các vùng của dòng
                            for i in where:
                                img.cover(i, None, token)
                if not seen["legible"]:
                    self.reasons["vlm_unreadable"] += 1
                    status = "inconclusive"
                elif seen["sensitive"]:  # VLM thấy giấy tờ / thẻ / ảnh người mà detector không có nhãn cho
                    self.reasons["vlm_sensitive"] += 1
                    status = "inconclusive"
        img.final = True
        if not img.covers:
            return status, None
        if any(regions[i][2] is None for i in img.covers):
            self.reasons["no_box"] += 1
            self.unmaskable |= {label_of(t) for i in img.covers if regions[i][2] is None for t in img.tokens(i)}
            return "blocked", None
        kinds, boxes = img.boxes(by_word=True)
        redacted = self._call("redact", data, boxes)
        if redacted is not None and "word" in kinds and not self._recheck(img, redacted):
            # Che theo từ chưa chắc (OCR đọc lại ảnh đã che vẫn thấy dữ liệu, hoặc lỗi): che lại cả dòng.
            self.reasons["word_fallback"] += 1
            kinds, boxes = img.boxes(by_word=False)
            redacted = self._call("redact", data, boxes)
        if redacted is None:  # có dữ liệu phải che mà che không được: không gửi ảnh gốc
            self.reasons["redact_error"] += 1
            self.unmaskable |= {label_of(t) for i in img.covers for t in img.tokens(i)}
            return "blocked", None
        self.covered.update(kinds)
        return ("masked" if status == "clean" else status), redacted

    def _recheck(self, img: "_Image", redacted: bytes) -> bool:
        """OCR đọc lại ảnh đã che theo từ: còn thấy bất kỳ dữ liệu phải che nào (dictionary, regex, rule tên; ngoài
        các placeholder) thì False, ảnh được che lại cả dòng. Không có NER nên không cần phân biệt tên mới với phần còn
        lại của tên vừa phủ: thấy gì cũng tính (che rộng hơn chứ không lọt).
        Session riêng (sibling của session ảnh, cũng không NER): không thêm placeholder hay findings vào request. Thời
        gian (OCR, từng lớp detector) ghi riêng vào recheck_* / rechecks, không lẫn với lần quét ảnh gốc."""
        started, probe = time.monotonic(), None
        try:
            regions = self._call("ocr", redacted, step="recheck_ocr")
            if regions is None:
                return False
            probe = img.sess.sibling()
            sources = ["ocr"]
            rules = [*probe.snapshot.patterns, *probe.snapshot.terms, probe.name_rules]
            if any("vlm" in rule.sources and "ocr" not in rule.sources for rule in rules):
                sources.append("vlm")
            for text, _, _, _ in regions:
                # OCR đọc lại phải kiểm tra cả rule VLM để không lọt phần còn lại của dữ liệu VLM vừa che.
                for source in sources:
                    probe.set_source(source)
                    probe.scan_text(BRACKETED.sub(" ", text), "")
            # Chỉ còn giá trị được cho gửi (allow_labels, keyword action pass) thì ảnh đã che sạch.
            return all(probe.finding_of(key)["action"] == "allowed" for key in probe.finding_counts())
        finally:
            self.recheck_runs += 1
            self.recheck_seconds += time.monotonic() - started
            if probe is not None:
                self.rechecks.add(probe)

    def summary(self) -> dict:
        """Cho audit và span "images" của trace. Không có chữ nhận dạng."""
        return {"images": sum(self.results.values()), "resized": self.resized,
                **{k: self.results[k] for k in ("clean", "masked", "blocked", "inconclusive")},
                "regions_masked": sum(self.covered.values()), "covered": dict(self.covered),
                "reasons": dict(self.reasons), "calls": dict(self.calls),
                "ms": {k: round(v * 1000) for k, v in self.seconds.items()}, "models": dict(self.models),
                "recheck": {"runs": self.recheck_runs, "failed": self.reasons["word_fallback"],
                            "ms": round(self.recheck_seconds * 1000)},
                "blocked_labels": sorted(self.blocked_labels), "unmaskable_labels": sorted(self.unmaskable)}


class _Image:
    """Trạng thái quét một ảnh: session phụ, các ô cần phủ và các lần phát hiện để đếm theo vị trí."""

    def __init__(self, sess: MaskSession):
        self.sess, self.regions, self.final = sess, [], False
        self.prepared: bytes | None = None  # ảnh đã thu nhỏ (POST /resize), None = quét và gửi ảnh gốc
        self.covers: dict[int, list[tuple[tuple[int, int] | None, str]]] = {}  # vùng -> [(từ đầu..cuối | cả vùng, placeholder)]
        self.units: list[tuple[tuple, dict]] = []  # [((ocr | vlm, các vùng), {khoá finding: số lần})]

    def cover(self, region: int, words: tuple[int, int] | None, *tokens: str) -> None:
        for token in tokens:
            self.covers.setdefault(region, []).append((words, token))

    def tokens(self, region: int) -> list[str]:
        return [t for _, t in self.covers[region]]

    def boxes(self, by_word: bool) -> tuple[list[str], list[dict]]:
        """([word | line], ô phủ gửi cho /redact): theo từ (các đoạn từ chồng / liền nhau gộp lại), cả vùng khi có
        một lần không biết từ hoặc khi by_word False."""
        out = []
        for i, items in sorted(self.covers.items()):
            _, _, box, words = self.regions[i]
            if not by_word or any(w is None for w, _ in items):
                out.append(({"box": box, "text": " ".join(dict.fromkeys(t for _, t in items))}, "line"))
                continue
            groups: list[list] = []
            for (a, b), token in sorted(items):
                if groups and a <= groups[-1][1]:
                    groups[-1][1] = max(groups[-1][1], b)
                    groups[-1][2].append(token)
                else:
                    groups.append([a, b, [token]])
            pad = max(2, round((box[3] - box[1]) * 0.15))  # như service: chỉ nới ở hai đầu dòng
            for a, b, tokens in groups:
                x0 = max(0, words[a][2][0] - (pad if a == 0 else 0))
                x1 = words[b - 1][2][2] + (pad if b == len(words) else 0)
                # Ô theo từ đã tới giữa khoảng trống với từ bên cạnh: service không nới ngang thêm (lấn chữ bên cạnh).
                out.append(({"box": [x0, box[1], x1, box[3]], "text": " ".join(dict.fromkeys(tokens)), "pad_x": False},
                            "word"))
        return [kind for _, kind in out], [box for box, _ in out]

    def counts(self) -> dict[tuple, int]:
        """Số lần của từng finding theo vị trí trên ảnh: OCR và VLM cùng đọc thấy một giá trị ở cùng chỗ thì tính
        một lần, cùng giá trị ở hai chỗ thì tính hai. Chỗ = nhóm vùng OCR nối với nhau qua các dòng VLM khớp với
        chúng. Trong mỗi nhóm, với mỗi giá trị (placeholder, hoặc nhãn + giá trị chuẩn hoá nếu được phép gửi), lấy
        lần đọc (OCR hay VLM) thấy nhiều hơn."""
        parent: dict = {}

        def find(x):
            while parent.setdefault(x, x) != x:
                x = parent[x]
            return x

        for (_, nodes), _ in self.units:
            first, *rest = nodes
            for node in rest:
                parent[find(node)] = find(first)
        totals: dict[tuple, Counter] = {}  # (nhóm, giá trị, ocr | vlm) -> {khoá: số lần}
        for (kind, nodes), delta in self.units:
            group = find(next(iter(nodes)))
            for key, n in delta.items():
                finding = self.sess.finding_of(key)
                value = finding["placeholder"] or (key[0], key[1])
                totals.setdefault((group, value, kind), Counter())[key] += n
        counts = dict.fromkeys(self.sess.finding_counts(), 0)
        for (group, value, kind), keys in totals.items():
            other = totals.get((group, value, "vlm" if kind == "ocr" else "ocr"), Counter())
            mine, theirs = sum(keys.values()), sum(other.values())
            if mine > theirs or (mine == theirs and kind == "ocr"):
                for key, n in keys.items():
                    counts[key] += n
        return counts


# Placeholder trên ảnh đã che, OCR có thể đọc thiếu ngoặc: bỏ đi trước khi kiểm tra lại.
BRACKETED = re.compile(r"\[?[A-Z]+(?:_[A-Z]+)*_\d+\]?")


def label_of(token: str) -> str:
    return token[1:token.rindex("_")]


def masked_spans(text: str, out: str) -> list[tuple[int, int, str]] | None:
    """[(đầu, cuối, placeholder)] trong `text` của từng chỗ detector thay bằng placeholder trong `out`.
    None khi phần còn lại của `out` không khớp nguyên văn `text` (không tách được vị trí)."""
    parts = PLACEHOLDER.split(out)
    tokens = PLACEHOLDER.findall(out)
    pattern = "".join(re.escape(part) + ("(.+?)" if k < len(tokens) else "") for k, part in enumerate(parts))
    match = re.fullmatch(pattern, text, re.S)
    if not match:
        return None
    return [(match.start(k + 1), match.end(k + 1), token) for k, token in enumerate(tokens)]


def words_at(words, start: int, end: int) -> tuple[int, int] | None:
    """(từ đầu, từ cuối + 1) phủ đoạn ký tự [start, end) của vùng; None = không có từ (che cả vùng)."""
    if not words:
        return None
    hit = [k for k, (a, b, _) in enumerate(words) if a < end and b > start]
    return (hit[0], hit[-1] + 1) if hit else None


def skeleton_map(text: str) -> tuple[str, list[int]]:
    """skeleton() kèm vị trí trong `text` của từng ký tự khung."""
    chars, where = [], []
    for k, c in enumerate(text):
        for d in unicodedata.normalize("NFD", c.lower().replace("đ", "d")):
            if not unicodedata.combining(d) and d.isalnum():
                chars.append(d)
                where.append(k)
    return "".join(chars), where


def locate(line: str, regions) -> list[int] | None:
    """Các vùng OCR thuộc dòng `line` của VLM; None nếu không khớp đủ chắc (không biết che chỗ nào)."""
    line_s = skeleton(line)
    if not line_s:
        return None
    found, covered = [], 0
    for i, (text, _, box, _) in enumerate(regions):
        region_s = skeleton(text)
        if box is None or not region_s:
            continue
        matched = sum(block.size for block in
                      SequenceMatcher(None, line_s, region_s, autojunk=False).get_matching_blocks())
        if matched / len(region_s) >= REGION_MATCH:
            found.append(i)
            covered += matched
    return found if found and covered / len(line_s) >= LINE_COVER else None


def map_span(line: str, start: int, end: int, regions, where: list[int]) -> tuple[int, tuple[int, int]] | None:
    """Vùng và các từ OCR của đoạn [start, end) trong dòng VLM, dóng theo khung chữ (OCR có thể rơi dấu, rơi chữ).
    Chỉ trả khi chắc: ký tự khung đầu và cuối của giá trị dóng được, ít nhất WORD_MATCH số ký tự khung dóng được, tất
    cả trong cùng một vùng có từ. Từ OCR được nới tới khoảng trắng hai bên nên chữ bị rơi ở giữa vẫn bị phủ."""
    line_s, line_at = skeleton_map(line)
    wanted = [q for q, k in enumerate(line_at) if start <= k < end]
    if not wanted:
        return None
    region_s, region_at = "", []
    for i in where:
        text_s, at = skeleton_map(regions[i][0])
        region_s += text_s
        region_at += [(i, k) for k in at]
    mapping = {}
    for a, b, size in SequenceMatcher(None, line_s, region_s, autojunk=False).get_matching_blocks():
        mapping.update({a + d: region_at[b + d] for d in range(size)})
    hit = [mapping[q] for q in wanted if q in mapping]
    if wanted[0] not in mapping or wanted[-1] not in mapping or len(hit) < WORD_MATCH * len(wanted):
        return None
    if len({i for i, _ in hit}) != 1:
        return None
    region = hit[0][0]
    chars = [k for _, k in hit]
    words = words_at(regions[region][3], min(chars), max(chars) + 1)
    return (region, words) if words else None
