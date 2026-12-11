"""Tab Logs của Admin UI: đọc gộp log của các service (docs/design/2026-12-11-service-logs.md).

Mỗi service tự ghi file JSONL của mình (servicelog.py; audit.jsonl do proxy ghi). File nào xoay vòng thì có thêm .1 ...
.5. Module này chỉ đọc: đọc ngược từ cuối từng file (không nạp cả file), gộp theo thời gian (mới trước), lọc theo
service / mức / request_id / khoảng thời gian, trả từng trang kèm cursor.

Log là dữ liệu không tin cậy (do process khác ghi): mỗi service chỉ hiện các trường trong FIELDS, giá trị phải đúng
kiểu, chuỗi bị cắt ngắn. Dòng JSON hỏng hay thiếu ts thì bỏ qua và đếm. Trường trong ADMIN_ONLY (preview đã che, IP
máy gửi) chỉ admin thấy, giống tab Traces.
"""
import heapq
import json
import os
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # network/
LOG_DIR = Path(os.environ.get("ADMIN_LOG_DIR", ROOT / "logs"))
KEEP = 5  # số bản xoay vòng tối đa được đọc (servicelog.KEEP)
# service -> đường dẫn file (tương đối với thư mục log), theo thứ tự luồng của một request.
SOURCES = {"proxy": "audit.jsonl", "inspector": "inspector/inspector.jsonl", "ner": "ner/ner.jsonl",
           "ocr": "vision/ocr.jsonl", "vlm": "vision/vlm.jsonl", "vision": "vision/vision.jsonl"}
LEVELS = ("info", "warn", "error")
COMMON = {"request_id": "str", "status": "int", "duration_ms": "num", "model": "str", "error": "str"}
FIELDS = {
    "proxy": {"method": "str", "host": "str", "path": "str", "endpoint": "str", "rule": "str", "blocked_by": "str",
              "reason": "str", "masked": "counts", "allowed_unmasked": "counts", "policy_version": "int",
              "provider": "str", "client_app": "str", "unscanned_files": "int", "prompt_preview": "str",
              "client_ip": "str", "client_addr": "str"},
    "inspector": {"action": "str", "rule": "str", "blocked_by": "str", "endpoint": "str", "host": "str",
                  "method": "str", "masked": "int", "labels": "counts", "policy_version": "int",
                  "unscanned_files": "int"},
    "ner": {"texts": "int", "chars": "int", "spans": "int", "labels": "counts", "load_ms": "int"},
    "ocr": {"width": "int", "height": "int", "chars": "int", "regions": "int", "empty_regions": "int",
            "load_ms": "int"},
    "vlm": {"width": "int", "height": "int", "chars": "int", "legible": "bool", "sensitive": "bool",
            "load_ms": "int"},
    "vision": {"width": "int", "height": "int", "chars": "int", "endpoint": "str", "out_width": "int",
               "out_height": "int", "resized": "bool", "boxes": "int", "device": "str", "load_ms": "int"},
}
ADMIN_ONLY = ("prompt_preview", "client_ip", "client_addr")
# action của audit.jsonl -> mức
AUDIT_LEVELS = {"forwarded": "info", "ignored": "info", "rejected": "warn", "blocked": "warn", "cancelled": "warn",
                "error": "error"}
MAX_STR = 500
MAX_LIMIT = 500
BLOCK = 64 * 1024


def norm_ts(value) -> str | None:
    """ISO 8601 có múi giờ -> UTC, mili giây (để so sánh / sắp xếp như chuỗi). Sai -> None."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def clean(kind: str, value):
    if kind == "int":
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    if kind == "num":
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    if kind == "bool":
        return value if isinstance(value, bool) else None
    if kind == "str":
        return value[:MAX_STR] if isinstance(value, str) else None
    if kind == "counts":
        if not isinstance(value, dict):
            return None
        return {str(k)[:100]: v for k, v in list(value.items())[:50]
                if isinstance(v, int) and not isinstance(v, bool)}
    return None


def shape(service: str, raw: dict, full: bool) -> dict | None:
    """Một dòng log đã lọc theo FIELDS của service, hoặc None nếu thiếu ts."""
    ts = norm_ts(raw.get("ts"))
    if ts is None:
        return None
    if service == "proxy":  # audit.jsonl: mỗi request đã xong một dòng, action là sự kiện
        action = raw.get("action") if isinstance(raw.get("action"), str) else "?"
        raw = {**raw, "event": action, "level": AUDIT_LEVELS.get(action, "info")}
        if "duration_ms" not in raw:
            raw["duration_ms"] = raw.get("latency_ms")
    level = raw.get("level") if raw.get("level") in LEVELS else "info"
    event = clean("str", raw.get("event")) or "?"
    entry = {"ts": ts, "service": service, "level": level, "event": event[:40]}
    for key, kind in {**COMMON, **FIELDS[service]}.items():
        if not full and key in ADMIN_ONLY:
            continue
        value = clean(kind, raw.get(key))
        if value is not None:
            entry[key] = value
    return entry


def files_of(directory: Path, service: str) -> list[tuple[int, Path]]:
    """[(thế hệ, file)]: 0 = file đang ghi, 1..KEEP = bản đã xoay vòng (cũ dần)."""
    base = directory / SOURCES[service]
    return [(gen, path) for gen in range(KEEP + 1)
            if (path := base if gen == 0 else base.with_name(f"{base.name}.{gen}")).is_file()]


def reverse_lines(path: Path):
    """(offset, bytes) của từng dòng, từ cuối file lên đầu. File biến mất giữa chừng (xoay vòng) -> dừng."""
    try:
        f = path.open("rb")
    except OSError:
        return
    with f:
        end = f.seek(0, os.SEEK_END)
        tail = b""
        while end > 0:
            start = max(0, end - BLOCK)
            f.seek(start)
            chunk = f.read(end - start) + tail
            end = start
            parts = chunk.split(b"\n")
            tail = parts.pop(0) if start > 0 else b""
            offset = start + len(tail) + (1 if start > 0 else 0)
            positions = []
            for part in parts:
                positions.append((offset, part))
                offset += len(part) + 1
            for offset, part in reversed(positions):
                if part.strip():
                    yield offset, part
        if tail.strip():
            yield 0, tail


class Search:
    def __init__(self, directory: Path, filters: dict, full: bool):
        self.directory = directory
        self.full = full
        self.services = filters.get("services") or list(SOURCES)
        self.levels = set(filters.get("levels") or LEVELS)
        self.request_id = filters.get("request_id")
        self.since = filters.get("from")
        self.until = filters.get("to")
        self.before = filters.get("before")  # (ts, service, gen, offset) của dòng cuối trang trước
        self.skipped = 0

    def stream(self, service: str):
        """Dòng của một service, mới trước: (khoá sắp xếp, entry). Khoá giảm dần trong cùng service."""
        order = list(SOURCES).index(service)
        for gen, path in files_of(self.directory, service):
            for offset, line in reverse_lines(path):
                try:
                    raw = json.loads(line)
                except ValueError:
                    self.skipped += 1
                    continue
                entry = shape(service, raw, self.full) if isinstance(raw, dict) else None
                if entry is None:
                    self.skipped += 1
                    continue
                key = (entry["ts"], order, -gen, offset)
                if self.before is not None and key >= self.before:
                    continue
                if self.since and entry["ts"] < self.since:
                    return  # file ghi theo thời gian: các dòng phía trên còn cũ hơn
                if self.until and entry["ts"] > self.until:
                    continue
                if entry["level"] not in self.levels:
                    continue
                if self.request_id and entry.get("request_id") != self.request_id:
                    continue
                yield key, entry

    def run(self, limit: int) -> dict:
        merged = heapq.merge(*(self.stream(s) for s in self.services if s in SOURCES),
                             key=lambda item: item[0], reverse=True)
        items, last = [], None
        for key, entry in merged:
            if len(items) == limit:
                break
            items.append(entry)
            last = key
        more = len(items) == limit and last is not None
        return {"logs": items, "next": encode_cursor(last) if more else None, "skipped": self.skipped}


def encode_cursor(key) -> str:
    ts, order, gen, offset = key
    return f"{ts}|{order}|{-gen}|{offset}"


def decode_cursor(value: str):
    try:
        ts, order, gen, offset = value.split("|")
        if norm_ts(ts) != ts:
            raise ValueError
        return ts, int(order), -int(gen), int(offset)
    except ValueError:
        raise ValueError("cursor không hợp lệ") from None


def parse_filters(params: dict) -> dict:
    """params: {khoá: chuỗi} từ query. Sai -> ValueError."""
    filters = {}
    if params.get("service"):
        services = [s for s in params["service"].split(",") if s]
        if any(s not in SOURCES for s in services):
            raise ValueError("service không hợp lệ")
        filters["services"] = services
    if params.get("level"):
        levels = [s for s in params["level"].split(",") if s]
        if any(s not in LEVELS for s in levels):
            raise ValueError("mức không hợp lệ")
        filters["levels"] = levels
    if params.get("request_id"):
        filters["request_id"] = params["request_id"][:64]
    for key in ("from", "to"):
        if params.get(key):
            value = norm_ts(params[key])
            if value is None:
                raise ValueError("thời gian không hợp lệ")
            filters[key] = value
    if filters.get("from") and filters.get("to") and filters["from"] > filters["to"]:
        raise ValueError("from sau to")
    if params.get("before"):
        filters["before"] = decode_cursor(params["before"])
    return filters


def search(params: dict, full: bool, directory: Path | None = None) -> dict:
    try:
        limit = min(MAX_LIMIT, max(1, int(params.get("limit") or 200)))
    except ValueError:
        raise ValueError("limit không hợp lệ") from None
    return Search(directory or LOG_DIR, parse_filters(params), full).run(limit)


def sources(directory: Path | None = None) -> list[dict]:
    """Mỗi service: số file, tổng dung lượng, lần ghi cuối. Không có nội dung."""
    directory = directory or LOG_DIR
    out = []
    for service in SOURCES:
        files = files_of(directory, service)
        stats = [path.stat() for _, path in files]
        out.append({"service": service, "path": SOURCES[service], "files": len(files),
                    "bytes": sum(s.st_size for s in stats),
                    "modified": (datetime.fromtimestamp(max(s.st_mtime for s in stats), timezone.utc)
                                 .isoformat(timespec="seconds") if stats else None)})
    return out
