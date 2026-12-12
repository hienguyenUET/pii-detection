"""Trả lại giá trị gốc trong phản hồi của provider (docs/design/2026-12-13-restore-placeholders.md).

Proxy (adapter) dùng module này làm hàm stream của mitmproxy: nhận từng đoạn phản hồi đã che, đổi placeholder có trong
bảng của request ([EMAIL_1] -> giá trị gốc) rồi trả cho client. Module thuần: không import lõi / detector / policy /
NER / vision, không ghi gì ra đĩa hay log. Bảng chỉ nằm trong bộ nhớ của request đang xử lý.

- JSON thường: đệm cả phản hồi (tối đa max_bytes), đổi placeholder trong mọi chuỗi trừ block có chữ ký.
- SSE: đọc theo sự kiện. Delta chữ (Anthropic Messages, OpenAI Chat Completions, OpenAI Responses) có thể cắt một
  placeholder ra hai sự kiện: sự kiện có đuôi giống phần đầu placeholder được giữ lại tới sự kiện cùng luồng sau đó, chữ
  được dời sang sự kiện sau, không thêm / bớt sự kiện. Sự kiện JSON khác: đổi placeholder nằm trọn trong một chuỗi.
- Mọi lỗi: phần còn lại đi nguyên văn (vẫn đã che), không cắt luồng. Khớp đúng dạng placeholder proxy sinh ra
  ([NHÃN_n], chữ hoa); dạng model viết khác chưa đổi (backlog).
"""
import json
import re
import time
from collections import Counter

PLACEHOLDER = re.compile(r"\[([A-Z][A-Z0-9_]*)_(\d+)\]")
PLACEHOLDER_FULL = re.compile(r"\[[A-Z][A-Z0-9_]*_\d+\]")
PARTIAL = re.compile(r"\[[A-Z0-9_]*")  # đuôi có thể là phần đầu của một placeholder
# Block có chữ ký / mã hoá: sửa là API từ chối khi client gửi lại (như keyrules.SKIP_TYPES phía lõi).
SKIP_TYPES = frozenset({"thinking", "redacted_thinking", "reasoning", "thinking_delta", "signature_delta"})
SKIP_KEYS = frozenset({"signature", "encrypted_content"})
MAX_TABLE = 10000
MAX_VALUE = 10000


def valid_table(table) -> dict[str, str] | None:
    """Bảng từ kho tạm: {placeholder: giá trị}. Sai định dạng -> None (không trả lại gì)."""
    if not isinstance(table, dict) or len(table) > MAX_TABLE:
        return None
    for key, value in table.items():
        if not isinstance(key, str) or not PLACEHOLDER_FULL.fullmatch(key):
            return None
        if not isinstance(value, str) or not value or len(value) > MAX_VALUE:
            return None
    return table


class Mapping:
    """Bảng của một request và bộ đếm (chỉ số, theo nhãn) cho trace."""

    def __init__(self, table: dict[str, str]):
        self.table = table
        self.longest = max(map(len, table), default=0)
        self.restored = Counter()  # nhãn -> số lần đã đổi
        self.unknown = 0           # placeholder không có trong bảng (giữ nguyên)

    def _sub(self, text: str, escape: bool) -> str:
        if "[" not in text:
            return text

        def put(m):
            value = self.table.get(m.group())
            if value is None:
                self.unknown += 1
                return m.group()
            self.restored[m.group(1)] += 1
            return json.dumps(value, ensure_ascii=False)[1:-1] if escape else value
        return PLACEHOLDER.sub(put, text)

    def text(self, text: str) -> str:
        return self._sub(text, False)

    def fragment(self, text: str) -> str:
        """Mẩu JSON chưa trọn (tham số tool): giá trị gốc được escape cho chuỗi JSON."""
        return self._sub(text, True)

    def split(self, text: str) -> int:
        """Vị trí bắt đầu đuôi có thể là phần đầu của một placeholder (chưa đủ để đổi); len(text) = không có."""
        at = text.rfind("[")
        if at < 0 or len(text) - at >= self.longest or not PARTIAL.fullmatch(text, at):
            return len(text)
        return at

    def walk(self, obj):
        """(bản đã đổi, có đổi không) cho một giá trị JSON; bỏ qua block có chữ ký."""
        if isinstance(obj, str):
            new = self.text(obj)
            return new, new != obj
        if isinstance(obj, list):
            changed, out = False, []
            for item in obj:
                new, hit = self.walk(item)
                out.append(new)
                changed |= hit
            return out, changed
        if isinstance(obj, dict):
            if obj.get("type") in SKIP_TYPES:
                return obj, False
            changed, out = False, {}
            for key, value in obj.items():
                if key in SKIP_KEYS:
                    out[key] = value
                    continue
                new, hit = self.walk(value)
                out[key] = new
                changed |= hit
            return out, changed
        return obj, False


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# --- SSE -------------------------------------------------------------------------------------------------------------
class Event:
    """Một sự kiện SSE: các dòng gốc, dữ liệu JSON (nếu có) và byte gốc (để đi nguyên văn khi lỗi)."""

    def __init__(self, raw: bytes):
        self.raw = raw
        text = raw.decode("utf-8")
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.lines = text.split(self.newline)
        data = [line[5:].removeprefix(" ") for line in self.lines if line.startswith("data:")]
        self.obj = None
        if data:
            try:
                self.obj = json.loads("\n".join(data))
            except ValueError:
                self.obj = None

    def render(self) -> bytes:
        """Byte của sự kiện với dữ liệu JSON hiện tại (một dòng data)."""
        out, done = [], False
        for line in self.lines:
            if line.startswith("data:"):
                if not done:
                    out.append("data: " + dumps(self.obj))
                    done = True
                continue
            out.append(line)
        return self.newline.join(out).encode()


def _get(obj, path):
    for key in path:
        obj = obj[key]
    return obj


def _set(obj, path, value):
    for key in path[:-1]:
        obj = obj[key]
    obj[path[-1]] = value


def deltas(obj) -> list[tuple[tuple, tuple, bool]]:
    """[(khoá luồng, đường tới chuỗi delta, là mẩu JSON)] trong một sự kiện; [] = không phải delta chữ."""
    if not isinstance(obj, dict):
        return []
    kind = obj.get("type")
    if kind == "content_block_delta":  # Anthropic Messages
        delta = obj.get("delta")
        if isinstance(delta, dict):
            if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                return [(("a", obj.get("index")), ("delta", "text"), False)]
            if delta.get("type") == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                return [(("a", obj.get("index")), ("delta", "partial_json"), True)]
        return []
    if kind == "response.output_text.delta" and isinstance(obj.get("delta"), str):  # OpenAI Responses
        return [(("r", obj.get("item_id"), obj.get("content_index")), ("delta",), False)]
    if kind == "response.function_call_arguments.delta" and isinstance(obj.get("delta"), str):
        return [(("r", obj.get("item_id"), None), ("delta",), True)]
    if obj.get("object") == "chat.completion.chunk" and isinstance(obj.get("choices"), list):  # Chat Completions
        found = []
        for i, choice in enumerate(obj["choices"]):
            delta = choice.get("delta") if isinstance(choice, dict) else None
            if not isinstance(delta, dict):
                continue
            if isinstance(delta.get("content"), str):
                found.append((("c", choice.get("index", i), "content"), ("choices", i, "delta", "content"), False))
            for j, call in enumerate(delta.get("tool_calls") or ()):
                function = call.get("function") if isinstance(call, dict) else None
                if isinstance(function, dict) and isinstance(function.get("arguments"), str):
                    found.append((("c", choice.get("index", i), "tool", call.get("index", j)),
                                  ("choices", i, "delta", "tool_calls", j, "function", "arguments"), True))
        return found
    return []


def neutral(event: Event) -> bool:
    """Sự kiện không mang chữ, không có thứ tự (ping, comment, keep-alive): được đi trước sự kiện đang giữ."""
    if event.obj is None:
        return not any(line.startswith("data:") for line in event.lines)
    return isinstance(event.obj, dict) and event.obj.get("type") == "ping"


class SseRestorer:
    def __init__(self, mapping: Mapping):
        self.mapping = mapping
        self.buf = b""
        # Sự kiện delta đang giữ: (sự kiện, khoá, đường, là mẩu JSON, chữ gốc chưa đổi, vị trí đuôi giữ lại).
        self.held = None
        self.carry: dict[tuple, str] = {}  # khoá -> đuôi dời từ sự kiện trước sang sự kiện sau cùng luồng

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        out = []
        while True:
            cut = self._boundary()
            if cut is None:
                return out
            end, size = cut
            raw, self.buf = self.buf[:end + size], self.buf[end + size:]
            out += self._event(raw)

    def finish(self) -> list[bytes]:
        out = []
        if self.buf:
            raw, self.buf = self.buf, b""
            out += self._event(raw)
        out += self._release()
        return out

    def raw_rest(self) -> bytes:
        """Phần chưa gửi, nguyên văn (khi lỗi): sự kiện đang giữ và byte còn trong bộ đệm."""
        held = self.held[0].raw if self.held else b""
        self.held, self.carry = None, {}
        rest, self.buf = self.buf, b""
        return held + rest

    def _boundary(self):
        found = [(i, len(sep)) for sep in (b"\r\n\r\n", b"\n\n") if (i := self.buf.find(sep)) >= 0]
        return min(found) if found else None

    def _release(self) -> list[bytes]:
        """Gửi sự kiện đang giữ, kể cả đuôi (không còn sự kiện nào cùng luồng để ghép)."""
        if self.held is None:
            return []
        event, key, path, fragment, text, _ = self.held
        self.held = None
        self.carry.pop(key, None)
        _set(event.obj, path, (self.mapping.fragment if fragment else self.mapping.text)(text))
        return [event.render()]

    def _event(self, raw: bytes) -> list[bytes]:
        event = Event(raw)
        if neutral(event):
            return [raw]
        found = deltas(event.obj)
        if len(found) == 1:
            return self._delta(event, *found[0])
        out = self._release()
        if found:  # nhiều delta trong một sự kiện: không giữ, đổi từng chuỗi
            for key, path, fragment in found:
                text = self.carry.pop(key, "") + _get(event.obj, path)
                _set(event.obj, path, (self.mapping.fragment if fragment else self.mapping.text)(text))
            return out + [event.render()]
        self.carry.clear()
        if event.obj is None:
            return out + [raw]
        new, changed = self.mapping.walk(event.obj)
        if not changed:
            return out + [raw]
        event.obj = new
        return out + [event.render()]

    def _delta(self, event: Event, key, path, fragment) -> list[bytes]:
        out = []
        if self.held is not None:
            held, held_key, held_path, held_fragment, held_text, at = self.held
            if held_key == key:  # sự kiện sau cùng luồng: đuôi dời sang đây
                self.held = None
                change = self.mapping.fragment if held_fragment else self.mapping.text
                _set(held.obj, held_path, change(held_text[:at]))
                out.append(held.render())
                self.carry[key] = held_text[at:]
            else:
                out += self._release()
        text = self.carry.pop(key, "") + _get(event.obj, path)
        at = self.mapping.split(text)
        if at < len(text):
            self.held = (event, key, path, fragment, text, at)
            return out
        _set(event.obj, path, (self.mapping.fragment if fragment else self.mapping.text)(text))
        return out + [event.render()]


# --- hàm stream ------------------------------------------------------------------------------------------------------
class Restore:
    """Hàm stream của mitmproxy cho một phản hồi: nhận đoạn đã che, trả danh sách đoạn đã trả lại giá trị gốc.
    Trả list (có thể rỗng) chứ không trả b"": mitmproxy gửi b"" như một chunk rỗng, client HTTP/1 chunked coi là hết."""

    def __init__(self, table: dict[str, str], content_type: str, max_bytes: int):
        self.mapping = Mapping(table)
        content_type = (content_type or "").lower()
        if "text/event-stream" in content_type:
            self.format, self.sse = "sse", SseRestorer(self.mapping)
        elif "json" in content_type:
            self.format, self.sse = "json", None
        else:
            self.format, self.sse = "none", None
        self.max_bytes = max_bytes
        self.body = bytearray()
        self.error: str | None = None
        self.skipped: str | None = None if self.format != "none" else "content_type"
        self.seconds = 0.0
        self.done = False

    @property
    def passthrough(self) -> bool:
        return self.error is not None or self.skipped is not None or self.done

    def __call__(self, data: bytes) -> list[bytes]:
        started = time.monotonic()
        try:
            return self._step(data)
        except Exception as error:  # không cắt luồng: phần chưa gửi đi nguyên văn (đã che)
            self.error = type(error).__name__
            rest = self.sse.raw_rest() if self.sse is not None else bytes(self.body)
            self.body = bytearray()
            return [chunk for chunk in (rest, data) if chunk]
        finally:
            self.seconds += time.monotonic() - started

    def _step(self, data: bytes) -> list[bytes]:
        if self.passthrough:
            return [data] if data else []
        end = data == b""  # mitmproxy gọi với b"" khi phản hồi hết
        if self.format == "sse":
            out = self.sse.feed(data) if data else []
            if end:
                out += self.sse.finish()
                self.done = True
            return out
        if not end:
            self.body += data
            if len(self.body) > self.max_bytes:  # quá lớn: phần còn lại đi nguyên văn
                self.skipped = "size"
                rest, self.body = bytes(self.body), bytearray()
                return [rest]
            return []
        raw = bytes(self.body)
        if not raw:
            self.done = True
            return []
        new, changed = self.mapping.walk(json.loads(raw.decode("utf-8")))  # lỗi: __call__ gửi nguyên self.body
        self.done, self.body = True, bytearray()
        return [dumps(new).encode()] if changed else [raw]

    def summary(self) -> dict:
        """Số liệu cho span "restore" của trace: không có giá trị gốc."""
        return {"format": self.format, "placeholders": len(self.mapping.table),
                "restored": dict(self.mapping.restored), "unknown": self.mapping.unknown,
                "skipped": self.skipped, "error": self.error}
