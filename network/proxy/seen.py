"""Gom các endpoint proxy đã gặp trên host được giải mã, để Admin UI cho biết endpoint nào chưa được cấu hình.

Chỉ giữ host, method, path đã chuẩn hoá (đoạn giống id thay bằng {id}, bỏ query) và tên khoá cấp một của body JSON.
Không bao giờ giữ giá trị của body, header hay query. Gom trong RAM rồi ghi theo lô (policy_store.record_seen) mỗi
FLUSH_EVERY giây ở luồng riêng; lỗi khi ghi chỉ in cảnh báo, không ảnh hưởng request.
"""
import re
import threading
from datetime import datetime, timezone

FLUSH_EVERY = 5.0
MAX_PENDING = 2000  # số dòng khác nhau giữ trong RAM giữa hai lần ghi
KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,40}")
MAX_KEYS = 30
ID_SEGMENT = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"  # uuid
    r"|\d+"                                                                         # số
    r"|[0-9a-fA-F]{16,}"                                                            # hex dài
    r"|(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}"                                      # mã dài có chữ số
    r"|[A-Za-z]+_[A-Za-z0-9]{12,}")                                                 # msg_..., resp_...


def normalize_path(path: str) -> str:
    path = path.split("?", 1)[0] or "/"
    return "/".join("{id}" if segment and ID_SEGMENT.fullmatch(segment) else segment[:80]
                    for segment in path.split("/"))[:300]


def body_keys(body) -> list[str]:
    """Tên khoá cấp một của body JSON (đúng dạng tên trường API), không có giá trị."""
    if not isinstance(body, dict):
        return []
    return sorted(key for key in body if isinstance(key, str) and KEY.fullmatch(key))[:MAX_KEYS]


def path_regex(path: str) -> str:
    """Path đã chuẩn hoá -> regex cho bảng endpoint (Admin UI gợi ý khi thêm endpoint từ dòng đã gặp)."""
    return "/".join("[^/]+" if part == "{id}" else re.escape(part) for part in path.split("/"))


class SeenRecorder:
    def __init__(self, store, every: float = FLUSH_EVERY):
        self.store, self.every = store, every
        self._pending: dict[tuple, dict] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def add(self, host: str, method: str, path: str, endpoint_id: str | None, action: str, blocked: bool,
            status: int | None, content_type: str = "", keys=()) -> None:
        key = (host.lower(), method.upper(), normalize_path(path))
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            row = self._pending.get(key)
            if row is None:
                if len(self._pending) >= MAX_PENDING:
                    return
                row = self._pending[key] = {"host": key[0], "method": key[1], "path": key[2], "count": 0,
                                            "blocked": 0, "content_type": "", "body_keys": []}
            row.update(endpoint_id=endpoint_id, action=action, last_status=status, at=at)
            row["count"] += 1
            row["blocked"] += int(blocked)
            if content_type:
                row["content_type"] = content_type.split(";", 1)[0].strip()[:100]
            if keys:
                row["body_keys"] = list(keys)

    def flush(self) -> None:
        with self._lock:
            rows, self._pending = list(self._pending.values()), {}
        try:
            self.store.record_seen(rows)
        except Exception as error:  # chỉ là thống kê: không làm hỏng request
            print(f"[proxy] không ghi được endpoint đã gặp: {error}", flush=True)

    def start(self) -> None:
        def loop():
            while not self._stop.wait(self.every):
                self.flush()
        self._thread = threading.Thread(target=loop, name="seen-endpoints", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.every + 5)
        self.flush()
