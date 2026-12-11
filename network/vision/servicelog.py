"""Log vận hành của một service, ghi ra file JSONL có xoay vòng (docs/design/2026-12-11-service-logs.md).

Bản này được chép giống hệt ở network/ner/, network/vision/ và network/proxy/ (mỗi service là một uv project / image
riêng). Có test kiểm tra ba bản giống nhau: sửa một bản thì chép sang hai bản còn lại.

NER và vision nhận dữ liệu CHƯA che, nên một dòng log chỉ có các trường được khai báo trước. Giá trị chỉ được là số
nguyên không âm, bool, chuỗi ngắn theo mẫu WORD (tên model, mã lỗi, nhãn) hoặc từ điển {WORD: số}. Khoá lạ và giá
trị sai kiểu đều bị bỏ, không bao giờ ghi chữ, ảnh hay message của exception.

Ghi file lỗi (đĩa đầy, không có quyền) chỉ in cảnh báo: đây là log vận hành, không phải đường quyết định che / chặn.

Biến môi trường theo tiền tố của service (ví dụ NER): NER_LOG_DIR (rỗng = không ghi file, chỉ in stdout),
NER_LOG_MAX_BYTES (10 MB), NER_LOG_KEEP (5 bản cũ: ner.jsonl.1 ... ner.jsonl.5).
"""
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

MAX_BYTES = 10 * 1024 * 1024
KEEP = 5
LEVELS = ("info", "warn", "error")
EVENTS = ("start", "ready", "call", "reject", "error", "stop")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
WORD = re.compile(r"[A-Za-z0-9_.:/+@-]{1,100}")
# Trường dùng chung cho mọi service; mỗi service khai báo thêm trường riêng.
COMMON = {"request_id": "id", "status": "int", "duration_ms": "int", "model": "word", "error": "word"}
KINDS = ("int", "bool", "word", "counts", "id")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def clean(kind: str, value):
    """Giá trị hợp lệ theo kiểu khai báo, hoặc None (bỏ trường)."""
    if kind == "int":
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
    if kind == "bool":
        return value if isinstance(value, bool) else None
    if kind == "word":
        return value if isinstance(value, str) and WORD.fullmatch(value) else None
    if kind == "id":
        return value if isinstance(value, str) and REQUEST_ID.fullmatch(value) else None
    if kind == "counts":
        if not isinstance(value, dict) or len(value) > 50:
            return None
        out = {k: v for k, v in value.items() if isinstance(k, str) and WORD.fullmatch(k)
               and isinstance(v, int) and not isinstance(v, bool) and v >= 0}
        return out if len(out) == len(value) else None
    return None


def env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


class RotatingFile:
    """Một file JSONL chỉ do một process ghi; đầy max_bytes thì đổi tên thành .1, .2 ... (giữ keep bản)."""

    def __init__(self, path, max_bytes: int = MAX_BYTES, keep: int = KEEP):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.keep = keep
        self._lock = threading.Lock()

    def write_line(self, line: str) -> None:
        data = (line.rstrip("\n") + "\n").encode("utf-8")
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                size = self.path.stat().st_size
            except FileNotFoundError:
                size = 0
            if size and self.max_bytes and size + len(data) > self.max_bytes:
                self._rotate()
            with self.path.open("ab") as f:
                f.write(data)

    def _rotate(self) -> None:
        if self.keep <= 0:
            self.path.unlink(missing_ok=True)
            return
        self.path.with_name(f"{self.path.name}.{self.keep}").unlink(missing_ok=True)
        for n in range(self.keep - 1, 0, -1):
            older = self.path.with_name(f"{self.path.name}.{n}")
            if older.exists():
                os.replace(older, self.path.with_name(f"{self.path.name}.{n + 1}"))
        os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))


class ServiceLog:
    """Ghi các dòng {ts, service, level, event, ...trường đã khai báo} của một service."""

    def __init__(self, service: str, fields: dict, directory=None, filename: str | None = None,
                 max_bytes: int = MAX_BYTES, keep: int = KEEP, echo: bool = True):
        if not WORD.fullmatch(service):
            raise ValueError("tên service không hợp lệ")
        fields = {**COMMON, **fields}
        if any(kind not in KINDS for kind in fields.values()):
            raise ValueError("kiểu trường không hợp lệ")
        self.service = service
        self.fields = fields
        self.echo = echo
        self.file = (RotatingFile(Path(directory) / (filename or f"{service}.jsonl"), max_bytes, keep)
                     if directory else None)

    @classmethod
    def from_env(cls, service: str, prefix: str, fields: dict, default_dir, filename: str | None = None,
                 echo: bool = True) -> "ServiceLog":
        directory = os.environ.get(f"{prefix}_LOG_DIR")
        directory = default_dir if directory is None else directory or None
        return cls(service, fields, directory, filename, env_int(f"{prefix}_LOG_MAX_BYTES", MAX_BYTES),
                   env_int(f"{prefix}_LOG_KEEP", KEEP), echo)

    def entry(self, event: str, level: str = "info", **values) -> dict:
        entry = {"ts": now_iso(), "service": self.service,
                 "level": level if level in LEVELS else "error", "event": event if event in EVENTS else "error"}
        for key, value in values.items():
            kind = self.fields.get(key)
            cleaned = clean(kind, value) if kind else None
            if cleaned is not None:
                entry[key] = cleaned
        return entry

    def write(self, event: str, level: str = "info", **values) -> dict:
        entry = self.entry(event, level, **values)
        if self.echo:
            extra = " ".join(f"{k}={v}" for k, v in entry.items() if k not in ("ts", "service", "level", "event"))
            print(f"[{self.service}] {entry['level']} {entry['event']} {extra}".rstrip(), flush=True)
        if self.file is not None:
            try:
                self.file.write_line(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))
            except OSError as error:
                print(f"[{self.service}] không ghi được log: {type(error).__name__}", flush=True)
        return entry
