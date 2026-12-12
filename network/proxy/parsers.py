"""Chọn phần body cần che, kiểu thông báo lỗi theo API và parser prompt người dùng (selector do admin khai báo).

Thiết kế: docs/design/2026-12-11-generic-text-masking.md. Che PII quét MỌI chuỗi trong body JSON (MaskSession._walk),
trừ khoá top-level là cấu hình request (TECHNICAL_TOP_KEYS) và khoá / block kỹ thuật lồng bên trong (SKIP_KEYS,
SKIP_TYPES, khoá *_id của detector.py). Khoá "parser" của bảng endpoint chỉ còn đọc từ version cũ để chọn kiểu lỗi.

Parser prompt (docs/design/2026-12-11-user-prompt-parser.md, 2026-12-11-configurable-parsers.md): admin khai báo trong
bảng endpoint, mỗi dòng endpoint gán nhiều parser; trả đường dẫn JSON của phần người dùng gõ (prompt). NER / OCR chỉ
chạy trên các phần đó; dictionary / regex / rule tên vẫn quét mọi chuỗi. Không parser nào dùng được (thiếu khoá, lệch
cấu trúc) -> None = NER / OCR trên mọi phần (quét rộng hơn, không bao giờ hẹp hơn).

Thuần, không phụ thuộc mitmproxy.
"""
import re
from typing import NamedTuple

# Định dạng lỗi trả về client khi chặn: đúng kiểu API để SDK / CLI hiện được thông báo.
ERROR_STYLES = ("anthropic", "openai", "plain")

# Tên parser ở version cũ -> kiểu lỗi. Không còn quyết định trường nào được che.
PARSERS = {"anthropic_messages": "anthropic", "openai_api": "openai"}

# Khoá top-level là cấu hình request, không phải nội dung người dùng: không quét. `tools` bỏ qua vì định nghĩa tool
# của Claude Code rất dài (NER chậm) và đổi mô tả tool có thể làm model gọi tool sai.
TECHNICAL_TOP_KEYS = frozenset({
    "model", "tools", "tool_choice", "metadata", "stream", "stream_options", "max_tokens", "max_output_tokens",
    "max_completion_tokens", "temperature", "top_p", "top_k", "stop_sequences", "thinking", "reasoning",
    "service_tier", "include", "store", "parallel_tool_calls", "previous_response_id", "prompt_cache_key", "text",
    "truncation", "response_format", "modalities", "seed", "n", "logprobs", "frequency_penalty", "presence_penalty",
    "context_management", "container", "mcp_servers", "user",
})

# Kiểu lỗi theo host khi không có parser cũ.
_HOST_STYLES = (("anthropic.com", "anthropic"), ("claude.ai", "anthropic"),
                ("openai.com", "openai"), ("chatgpt.com", "openai"))


def text_fields(body: dict) -> tuple[str, ...]:
    """Các khoá top-level sẽ được quét (mọi khoá trừ cấu hình request)."""
    return tuple(key for key in body if key not in TECHNICAL_TOP_KEYS and not key.endswith(("_id", "Id")))


def error_style(parser: str | None, host: str = "") -> str:
    """Kiểu lỗi (cũng là provider để tra models.json): theo parser cũ nếu có, không thì theo host."""
    if parser in PARSERS:
        return PARSERS[parser]
    host = host.lower().rstrip(".")
    for suffix, style in _HOST_STYLES:
        if host == suffix or host.endswith("." + suffix):
            return style
    return "plain"


def error_body(style: str, kind: str, message: str) -> dict:
    """Body JSON của lỗi chặn theo kiểu API."""
    if style == "openai":
        return {"error": {"message": message, "type": kind, "param": None, "code": None}}
    if style == "anthropic":
        return {"type": "error", "error": {"type": kind, "message": message}}
    return {"error": {"type": kind, "message": message}}


# --- parser prompt người dùng ---------------------------------------------------------------------------------------
# Thiết kế: docs/design/2026-12-11-configurable-parsers.md. Parser là dữ liệu trong bảng endpoint (admin điền trên
# Admin UI), không phải code: selector chỉ tới phần người dùng gõ, không có regex hay code nên không chạy được gì.
PARSER_ID = re.compile(r"[a-z0-9_]{1,40}")
PARSER_KEYS = {"id", "name", "requires", "prompts", "skip_prefixes", "note"}
MAX_PARSERS, MAX_SELECTORS, MAX_SELECTOR_LEN = 50, 20, 300
MAX_PREFIXES, MIN_PREFIX_LEN, MAX_PREFIX_LEN = 50, 3, 200
_NAME = re.compile(r"[A-Za-z0-9_-]+")  # khoá object trong selector, khoá của bộ lọc
_VALUE = re.compile(r"[^\]|]{1,100}")  # giá trị của bộ lọc; "null" = không có khoá / null

# Parser có sẵn (seed của rules/endpoints.json và bảng cũ chưa có "parsers"); admin sửa / xoá được như parser khác.
DEFAULT_PARSERS = [
    {"id": "openai_chat", "name": "OpenAI Chat Completions", "requires": ["messages"],
     "prompts": ["messages[role=user].content", "messages[role=user].content[type=text|image_url]"],
     "note": "Message role user: content dạng chuỗi, part text và ảnh image_url"},
    {"id": "openai_responses", "name": "OpenAI Responses (Codex, SDK)", "requires": ["input"],
     "prompts": ["input", "input[type=message|null][role=user].content",
                 "input[type=message|null][role=user].content[type=input_text|input_image|image_url]",
                 "prompt.variables.*"],
     "skip_prefixes": ["<environment_context>", "<user_instructions>", "# AGENTS.md instructions",
                       "<permissions instructions>"],
     "note": "Bỏ qua ngữ cảnh Codex tự chèn dưới role user"},
    {"id": "anthropic_messages", "name": "Anthropic Messages (Claude Code, SDK)", "requires": ["messages"],
     "prompts": ["messages[role=user].content", "messages[role=user].content[type=text|image]"],
     "skip_prefixes": ["<system-reminder>", "<command-name>", "<command-message>", "<local-command-stdout>",
                       "<local-command-caveat>"],
     "note": "tool_result trong message user không phải prompt; mẫu bỏ qua của Claude Code cần xác nhận bằng traffic thật"},
]


def seed_parsers(path: str) -> list[str]:
    """Parser có sẵn gán cho sub-endpoint của bảng cũ theo path (regex dạng chữ), như cách tự chọn theo path trước đây."""
    if "chat/completions" in path:
        return ["openai_chat"]
    if "responses" in path:
        return ["openai_responses"]
    if "/v1/messages" in path:
        return ["anthropic_messages"]
    return []


class Mismatch(Exception):
    """Body lệch cấu trúc parser mong đợi: parser không dùng được cho request này."""


class Step(NamedTuple):
    kind: str            # key (một khoá) / any (mọi khoá, "*") / each (mọi phần tử mảng, "[]" hoặc bộ lọc)
    key: str = ""
    filters: tuple = ()  # ((khoá, frozenset giá trị, chấp nhận null), ...): mọi bộ lọc phải đúng


class Selector(NamedTuple):
    text: str
    steps: tuple


def parse_selector(text) -> Selector:
    """`messages[role=user].content[type=text|image]`, `prompt.variables.*`, `input[]`. Sai cú pháp -> ValueError."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_SELECTOR_LEN:
        raise ValueError(f"selector phải là chuỗi không rỗng, tối đa {MAX_SELECTOR_LEN} ký tự")
    text = text.strip()
    steps, i, n = [], 0, len(text)
    while True:
        if text.startswith("*", i):
            steps.append(Step("any"))
            i += 1
        else:
            name = _NAME.match(text, i)
            if name is None:
                raise ValueError(f"selector {text!r}: thiếu tên khoá ở ký tự {i + 1}")
            steps.append(Step("key", name.group()))
            i = name.end()
        group = []
        while i < n and text[i] == "[":
            end = text.find("]", i)
            if end < 0:
                raise ValueError(f"selector {text!r}: thiếu ]")
            group.append(text[i + 1:end])
            i = end + 1
        if group == [""]:
            steps.append(Step("each"))
        elif group:
            filters = []
            for inner in group:
                key, eq, values = inner.partition("=")
                parts = values.split("|")
                if not eq or not _NAME.fullmatch(key) or not all(_VALUE.fullmatch(v) for v in parts):
                    raise ValueError(f"selector {text!r}: [{inner}] phải là [] hoặc [khoá=giá trị|giá trị]")
                filters.append((key, frozenset(v for v in parts if v != "null"), "null" in parts))
            steps.append(Step("each", filters=tuple(filters)))
        if i == n:
            return Selector(text, tuple(steps))
        if text[i] != "." or i + 1 == n:
            raise ValueError(f"selector {text!r}: ký tự lạ {text[i]!r} ở vị trí {i + 1}")
        i += 1


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key  # cùng dạng đường dẫn với MaskSession._walk


def _passes(item: dict, rule) -> bool:
    key, values, allow_null = rule
    value = item.get(key)
    if value is None:
        return allow_null
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, (int, float, str)):
        value = str(value)
    else:
        raise Mismatch  # giá trị khoá lọc là object / mảng
    return value in values


def _walk(node, steps, path: str):
    """(đường dẫn, nút) cuối của selector. Thiếu khoá / gặp chuỗi, số, null ở giữa đường: nhánh không khớp; gặp mảng
    ở chỗ cần object (hoặc ngược lại), phần tử có bộ lọc không phải object: Mismatch."""
    if not steps:
        yield path, node
        return
    step, rest = steps[0], steps[1:]
    if node is None or isinstance(node, (str, int, float, bool)):
        return
    if step.kind == "each":
        if not isinstance(node, list):
            raise Mismatch
        for i, item in enumerate(node):
            if step.filters:
                if not isinstance(item, dict):
                    raise Mismatch
                if not all(_passes(item, rule) for rule in step.filters):
                    continue
            yield from _walk(item, rest, f"{path}[{i}]")
        return
    if not isinstance(node, dict):
        raise Mismatch
    if step.kind == "key":
        if step.key in node:
            yield from _walk(node[step.key], rest, _join(path, step.key))
        return
    for key, value in node.items():
        yield from _walk(value, rest, _join(path, key))


class Parser(NamedTuple):
    id: str
    name: str
    requires: tuple
    prompts: tuple
    skip_prefixes: tuple

    def find(self, body: dict) -> frozenset[str] | None:
        """Đường dẫn các phần prompt; None = parser không dùng được cho body này (thiếu khoá bắt buộc, lệch cấu trúc,
        hoặc không tìm được phần prompt nào)."""
        try:
            for selector in self.requires:
                if not any(node is not None for _, node in _walk(body, selector.steps, "")):
                    return None
            found = set()
            for selector in self.prompts:
                for path, node in _walk(body, selector.steps, ""):
                    if isinstance(node, str):
                        text = node
                    elif isinstance(node, dict):
                        text = node.get("text")
                    else:
                        continue  # mảng / số / null: không lấy cả cụm, dùng [] hoặc bộ lọc để đi vào
                    if isinstance(text, str) and text.lstrip().startswith(self.skip_prefixes):
                        continue
                    found.add(path)
        except Mismatch:
            return None
        return frozenset(found) or None


def _text(where: str, value, limit: int, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise ValueError(f"{where}: phải là chuỗi{' không rỗng' if required else ''}, tối đa {limit} ký tự")
    return value.strip()


def _lines(where: str, value, parse, limit: int) -> tuple:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"{where}: phải là danh sách, tối đa {limit} dòng")
    out = []
    for item in value:
        try:
            out.append(parse(item))
        except ValueError as error:
            raise ValueError(f"{where}: {error}") from None
    return tuple(out)


def _prefix(value) -> str:
    if not isinstance(value, str) or not MIN_PREFIX_LEN <= len(value.strip()) <= MAX_PREFIX_LEN:
        raise ValueError(f"mỗi chuỗi bỏ qua dài {MIN_PREFIX_LEN}–{MAX_PREFIX_LEN} ký tự")
    return value.strip()


def parse_parsers(data) -> dict[str, Parser]:
    """Danh sách parser của bảng endpoint -> {id: Parser}. Sai -> ValueError (không lưu được bảng sai)."""
    if not isinstance(data, list) or len(data) > MAX_PARSERS:
        raise ValueError(f"parsers: phải là danh sách, tối đa {MAX_PARSERS} parser")
    out = {}
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"parsers[{i}]: phải là object")
        parser_id = item.get("id")
        if not isinstance(parser_id, str) or not PARSER_ID.fullmatch(parser_id):
            raise ValueError(f"parsers[{i}]: id thiếu hoặc có ký tự lạ (a-z 0-9 _, tối đa 40)")
        where = f"parser {parser_id}"
        if parser_id in out:
            raise ValueError(f"{where}: id bị trùng")
        unknown = {k for k in item if not k.startswith("_")} - PARSER_KEYS
        if unknown:
            raise ValueError(f"{where}: khoá lạ {', '.join(sorted(unknown))}")
        name = _text(f"{where}.name", item.get("name"), 80)
        _text(f"{where}.note", item.get("note"), 300)
        requires = _lines(f"{where}.requires", item.get("requires"), parse_selector, MAX_SELECTORS)
        prompts = _lines(f"{where}.prompts", item.get("prompts"), parse_selector, MAX_SELECTORS)
        if not prompts:
            raise ValueError(f"{where}: cần ít nhất một selector prompt")
        skips = _lines(f"{where}.skip_prefixes", item.get("skip_prefixes"), _prefix, MAX_PREFIXES)
        out[parser_id] = Parser(parser_id, name or parser_id, requires, prompts, skips)
    return out


def select_prompts(parsers, body: dict) -> tuple[frozenset[str] | None, tuple[str, ...]]:
    """Gộp phần prompt của mọi parser dùng được -> (đường dẫn, id parser đã dùng). Không parser nào dùng được:
    (None, ()) = NER / OCR trên mọi phần. Gộp chỉ làm phạm vi rộng ra, không bao giờ hẹp đi."""
    found, used = set(), []
    for parser in parsers:
        part = parser.find(body)
        if part is not None:
            found |= part
            used.append(parser.id)
    return (frozenset(found) if used else None), tuple(used)


def in_prompt(path: str, prompts: frozenset[str] | None) -> bool:
    """`path` nằm trong một phần prompt (hoặc không giới hạn phạm vi: prompts None)."""
    if prompts is None:
        return True
    return any(path == p or path.startswith((p + "[", p + ".")) for p in prompts)
