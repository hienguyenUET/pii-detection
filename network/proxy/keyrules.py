"""Rule theo khoá JSON: thấy khoá là che cả giá trị (docs/design/2026-12-11-json-key-rules.md).

Admin khai báo tên khoá (`cmnd`, `so dien thoai`) hoặc chuỗi khoá ngăn bằng "." (`customer.name`) cùng nhãn và action.
Tên khoá trong rule và trong body được chuẩn hoá trước khi so (norm_key): NFKC, viết thường, bỏ dấu tiếng Việt, bỏ
"_", "-", khoảng trắng; so bằng nhau, không so chuỗi con. Một tên khoá khớp khoá đó ở mọi độ sâu; chuỗi khoá khớp khi
đường dẫn kết thúc bằng các khoá đó liên tiếp (phần tử mảng không tính).

Rule theo khoá chỉ cộng thêm phạm vi che: không có action pass, tên khoá kỹ thuật / cấu trúc message đứng một mình bị
từ chối (RESERVED), nên rule không đổi được tên tool, id giao thức hay cấu trúc message. Việc che nằm ở
detector.MaskSession (_walk); module này chỉ parse và so khớp, thuần, không phụ thuộc detector.
"""
import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple

try:
    from .parsers import TECHNICAL_TOP_KEYS
except ImportError:
    from parsers import TECHNICAL_TOP_KEYS

KEY_ACTIONS = ("mask", "block")
MAX_RULES, MAX_KEYS, MAX_KEY_LEN, MAX_SEGMENTS = 200, 100, 80, 5

# Khoá không phải nội dung: id, tên tool, dữ liệu base64 / URL / file (sửa sẽ hỏng ảnh, file). detector.MaskSession
# dùng chính các danh sách này (Admin UI nhận qua /api/rules cho ô Thử).
DETECTOR_SKIP_KEYS = frozenset({
    "type", "id", "tool_use_id", "name", "media_type", "data", "signature", "cache_control", "role", "url", "file_id",
    "tool_call_id", "call_id", "image_url", "file_data", "file_url", "encrypted_content"})
# Block có chữ ký / mã hoá, sửa là bị API từ chối.
SKIP_TYPES = frozenset({"thinking", "redacted_thinking", "reasoning"})
# Khoá cấu trúc message của các API AI: không làm khoá đơn của rule.
STRUCTURE_KEYS = frozenset({
    "messages", "message", "content", "contents", "text", "input", "output", "system", "instructions", "parts",
    "prompt", "variables", "arguments", "function", "tool_calls", "source", "image", "document", "file", "value",
    "thinking", "reasoning", "summary", "status", "index", "key", "items", "body"})

_CJK = re.compile(r"[぀-ヿ㐀-鿿ｦ-ﾟ]")  # hiragana, katakana, kanji: không bỏ "dấu" (NFD tách ダ thành タ + ゙)
_SEP = re.compile(r"[\s_\-]+")


@lru_cache(maxsize=8192)
def norm_key(text: str) -> str:
    """`Số điện thoại`, `so_dien_thoai`, `soDienThoai`, `SO-DIEN-THOAI` -> `sodienthoai`."""
    text = unicodedata.normalize("NFKC", text).lower().replace("đ", "d")
    out = []
    for char in text:
        if _CJK.match(char):
            out.append(char)
        else:
            out.append("".join(c for c in unicodedata.normalize("NFD", char) if unicodedata.category(c) != "Mn"))
    return _SEP.sub("", unicodedata.normalize("NFC", "".join(out)))


# Dạng chuẩn hoá của mọi khoá không được làm khoá đơn (khoá *_id, *Id khác vẫn khai báo được: detector bỏ qua chúng,
# rule theo khoá là cách duy nhất để che, ví dụ employee_id).
RESERVED = frozenset(norm_key(k) for k in DETECTOR_SKIP_KEYS | STRUCTURE_KEYS | TECHNICAL_TOP_KEYS)


def meta() -> dict:
    """Danh sách cho bản JS của ô Thử (Admin UI): khoá không làm khoá đơn được (đã chuẩn hoá), khoá kỹ thuật, block có
    chữ ký, khoá cấu hình top-level."""
    return {"reserved": sorted(RESERVED), "skip_keys": sorted(DETECTOR_SKIP_KEYS), "skip_types": sorted(SKIP_TYPES),
            "top_keys": sorted(TECHNICAL_TOP_KEYS)}


def parse_key(text) -> tuple[str, ...]:
    """`customer.name` -> ("customer", "name") đã chuẩn hoá. Sai -> ValueError (thông báo cho admin)."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_KEY_LEN:
        raise ValueError(f"khoá phải là chuỗi không rỗng, tối đa {MAX_KEY_LEN} ký tự")
    segments = tuple(norm_key(part) for part in text.strip().split("."))
    if len(segments) > MAX_SEGMENTS:
        raise ValueError(f"khoá {text!r}: tối đa {MAX_SEGMENTS} cấp")
    if any(not s for s in segments):
        raise ValueError(f"khoá {text!r}: có cấp rỗng (thừa dấu chấm?)")
    if len(segments) == 1:
        if len(segments[0]) < 2:
            raise ValueError(f"khoá {text!r}: quá ngắn")
        if segments[0] in RESERVED:
            raise ValueError(f"khoá {text!r} là khoá kỹ thuật / cấu trúc message, không dùng một mình được: "
                             f"ghi kèm khoá cha, ví dụ customer.{text.strip()}")
    elif all(s in RESERVED for s in segments):
        raise ValueError(f"khoá {text!r} chỉ gồm khoá kỹ thuật / cấu trúc message")
    return segments


class KeyRule(NamedTuple):
    label: str
    rule: str
    action: str                       # KEY_ACTIONS
    keys: tuple[tuple[str, ...], ...]  # các khoá đã chuẩn hoá


class KeyRules:
    """Bộ rule theo khoá đang bật của một Snapshot. match(đường khoá) -> rule hoặc None."""

    def __init__(self, rules=()):
        self.rules = tuple(rules)
        self._single: dict[str, KeyRule] = {}
        self._multi: dict[str, list[tuple[tuple[str, ...], KeyRule]]] = {}
        for rule in self.rules:
            for key in rule.keys:
                if len(key) == 1:
                    self._single[key[0]] = rule
                else:
                    self._multi.setdefault(key[-1], []).append((key, rule))
        for items in self._multi.values():
            items.sort(key=lambda item: -len(item[0]))  # chuỗi khoá dài (cụ thể hơn) trước

    def __bool__(self) -> bool:
        return bool(self.rules)

    def match(self, keys: tuple[str, ...]) -> KeyRule | None:
        """`keys`: các khoá (đã chuẩn hoá) từ gốc body tới khoá đang xét, không có chỉ số mảng."""
        if not keys:
            return None
        for key, rule in self._multi.get(keys[-1], ()):
            if keys[-len(key):] == key:
                return rule
        return self._single.get(keys[-1])


EMPTY = KeyRules()


def parse_key_rules(entries) -> KeyRules:
    """Danh sách rule đã qua rules_loader._entries (label / rule / enabled đã kiểm tra), gồm cả rule đang tắt: một khoá
    chỉ thuộc một rule, kể cả rule đang tắt. Chỉ rule bật được dùng để che."""
    if len(entries) > MAX_RULES:
        raise ValueError(f"tối đa {MAX_RULES} rule")
    owner: dict[tuple[str, ...], str] = {}
    rules = []
    for entry in entries:
        where = f"rule {entry['rule']}"
        action = entry.get("action", "mask")
        if action not in KEY_ACTIONS:
            raise ValueError(f"{where}: action chỉ nhận mask / block")
        keys = entry.get("keys")
        if not isinstance(keys, list) or not keys or len(keys) > MAX_KEYS:
            raise ValueError(f"{where}: keys phải là danh sách 1–{MAX_KEYS} khoá")
        parsed = []
        for text in keys:
            try:
                key = parse_key(text)
            except ValueError as error:
                raise ValueError(f"{where}: {error}") from None
            if key in owner:
                other = owner[key]
                raise ValueError(f"{where}: khoá {text!r} (so khớp như {'.'.join(key)}) đã có ở rule {other}"
                                 if other != entry["rule"] else f"{where}: khoá {text!r} bị trùng")
            owner[key] = entry["rule"]
            parsed.append(key)
        if entry.get("enabled", True):
            rules.append(KeyRule(entry["label"], entry["rule"], action, tuple(parsed)))
    return KeyRules(rules)
