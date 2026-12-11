"""Đổi kết quả kiểm tra thành trạng thái của từng panel (dùng chung cho stack.py và control/docker.py).

Chỉ đọc các khoá ready / vlm của /healthz; không đọc / ghi gì khác.
"""
import json
import socket
import time
import urllib.request

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # gọi thẳng, không qua HTTP_PROXY
TIMEOUT = 3.0  # quá thời gian này coi là down


def get_health(url: str, timeout: float = TIMEOUT) -> tuple[dict | None, int | None]:
    """(JSON của /healthz hoặc None nếu lỗi / quá giờ / không phải object, thời gian trả lời ms)."""
    started = time.monotonic()
    try:
        with OPENER.open(url, timeout=timeout) as response:
            payload = json.loads(response.read(65536))
    except (OSError, ValueError):
        return None, None
    latency = int((time.monotonic() - started) * 1000)
    return (payload if isinstance(payload, dict) else None), latency


def ready(payload) -> bool:
    return isinstance(payload, dict) and payload.get("ready") is True


def tcp_open(host: str, port: int, timeout: float = TIMEOUT) -> tuple[bool, int | None]:
    started = time.monotonic()
    try:
        socket.create_connection((host, port), timeout).close()
    except OSError:
        return False, None
    return True, int((time.monotonic() - started) * 1000)


class Vision:
    """OCR và VLM từ healthz của vision: {"ready", "vlm": tên | null} (Docker: {"ready", "vlm": bool}).
    vision không trả lời thì không biết VLM có bị tắt không: dùng lần trả lời gần nhất (mặc định: đang bật)."""

    def __init__(self, vlm_enabled: bool | None = None):
        self.vlm_enabled = vlm_enabled

    def statuses(self, payload, latency=None) -> list[tuple[str, str, int | None]]:
        if isinstance(payload, dict) and "vlm" in payload:
            self.vlm_enabled = bool(payload["vlm"])
        status = "up" if ready(payload) else "down"
        vlm = "disabled" if self.vlm_enabled is False else status
        return [("ocr", status, latency), ("vlm", vlm, latency if vlm != "disabled" else None)]
