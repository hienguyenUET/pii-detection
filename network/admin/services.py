"""Monitoring › Service của Admin UI: uptime / downtime và restart (docs/design/2026-12-11-service-health.md).

- Đọc logs/health/health.db CHỈ ĐỌC (control/health.py). Bên giám sát (stack.py trên máy dev, container control trong
  Docker) là bên ghi; Admin không gọi thẳng service nào.
- Restart: gọi API điều khiển của bên giám sát (ADMIN_CONTROL_URL, mặc định http://127.0.0.1:8093; Docker:
  http://control:8093) với token trong secrets/control/control.token (ADMIN_CONTROL_TOKEN_FILE). URL phải là địa chỉ
  nội bộ: không gửi token ra ngoài.
"""
import ipaddress
import json
import os
import socket
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from control import health

ROOT = Path(__file__).resolve().parent.parent  # network/
CONTROL_URL = os.environ.get("ADMIN_CONTROL_URL", "http://127.0.0.1:8093").rstrip("/")
TOKEN_FILE = Path(os.environ.get("ADMIN_CONTROL_TOKEN_FILE") or ROOT / "secrets" / "control" / "control.token")
RANGES = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400}
DEFAULT_RANGE = "7d"
TIMEOUT = 3.0
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServiceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def parse_time(value: str) -> float:
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("thiếu múi giờ")
    return parsed.timestamp()


def window(params: dict, now: float) -> tuple[float, float, str, int]:
    """(start, end, range, số ô).

    - from + days: thanh theo ngày như trang status (mỗi ô một ngày, UI gửi from = 0 giờ theo giờ máy). end = from +
      days ngày, không cắt ở bây giờ: phần chưa tới là ô "chưa tới". Khoảng phải chạm thời gian lưu (90 ngày).
    - range 24h / 7d / 30d / 90d, hoặc from + to (ISO 8601 có múi giờ), tối đa 90 ngày: health.CELLS ô.
    """
    if params.get("days"):
        try:
            days = int(params["days"])
            start = parse_time(params.get("from") or "")
        except (ValueError, KeyError):
            raise ServiceError(400, "days là số ngày, from dạng ISO 8601 có múi giờ") from None
        if not 1 <= days <= health.KEEP_DAYS:
            raise ServiceError(400, f"days từ 1 đến {health.KEEP_DAYS}")
        end = start + days * 86400
        if start > now or end < now - health.KEEP - 86400:
            raise ServiceError(400, f"chỉ xem được {health.KEEP_DAYS} ngày gần nhất")
        return start, end, "days", days
    if params.get("from") or params.get("to"):
        try:
            start = parse_time(params.get("from") or "")
            end = min(parse_time(params["to"]), now) if params.get("to") else now
        except (ValueError, KeyError):
            raise ServiceError(400, "thời gian dạng ISO 8601 có múi giờ") from None
        if not end > start:
            raise ServiceError(400, "thời điểm bắt đầu phải trước thời điểm kết thúc")
        if end - start > health.KEEP + 60:
            raise ServiceError(400, f"khoảng thời gian tối đa {health.KEEP_DAYS} ngày")
        return start, end, "custom", health.CELLS
    name = params.get("range") or DEFAULT_RANGE
    if name not in RANGES:
        raise ServiceError(400, "range là 24h, 7d, 30d hoặc 90d")
    return now - RANGES[name], now, name, health.CELLS


class Services:
    def __init__(self, health_db: Path | None = None, control_url: str = CONTROL_URL,
                 token_file: Path = TOKEN_FILE, clock=time.time):
        self.health_db, self.control_url, self.token_file, self.clock = health_db, control_url, token_file, clock

    # --- uptime --------------------------------------------------------------------------------------------------
    def health(self, params: dict) -> dict:
        now = self.clock()
        start, end, name, cells = window(params, now)
        try:
            data = health.summary(start, end, self.health_db or health.HEALTH_DB, now=now, cells=cells)
            data["empty"] = False
        except health.NoHealth:
            data = {"window": {"start": health.iso(start), "end": health.iso(end), "cells": cells,
                               "cell_seconds": (end - start) / cells}, "services": None, "events": [],
                    "empty": True}
        data["window"]["range"] = name
        data["window"]["max_days"] = health.KEEP_DAYS
        data["now"] = health.iso(now)
        data["targets"] = dict(health.TARGET_OF)
        data["control"] = self.control_status()
        return data

    # --- điều khiển ----------------------------------------------------------------------------------------------
    def _token(self) -> str | None:
        try:
            token = self.token_file.read_text().strip()
        except OSError:
            return None
        return token if len(token) >= 32 else None

    def _internal(self) -> bool:
        target = urlsplit(self.control_url)
        if target.scheme != "http" or not target.hostname:
            return False
        try:
            addresses = socket.getaddrinfo(target.hostname, target.port or 80, proto=socket.IPPROTO_TCP)
        except OSError:
            return False
        return all(not ipaddress.ip_address(a[0].split("%", 1)[0]).is_global for *_, a in addresses)

    def _call(self, method: str, path: str, payload: dict | None = None):
        token = self._token()
        if token is None:
            raise ServiceError(503, "chưa có token điều khiển (bên giám sát chưa chạy lần nào)")
        if not self._internal():
            raise ServiceError(503, "ADMIN_CONTROL_URL không phải địa chỉ nội bộ")
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"authorization": f"Bearer {token}"}
        if data is not None:
            headers["content-type"] = "application/json"
        request = urllib.request.Request(self.control_url + path, data=data, method=method, headers=headers)
        try:
            with OPENER.open(request, timeout=TIMEOUT) as response:
                return response.status, json.loads(response.read(65536) or b"null")
        except urllib.error.HTTPError as error:
            try:
                body = json.loads(error.read(65536) or b"null")
            except ValueError:
                body = None
            return error.code, body if isinstance(body, dict) else {}
        except (OSError, ValueError):
            raise ServiceError(503, "không kết nối được bên giám sát (stack.py / container control)") from None

    def control_status(self) -> dict:
        try:
            status, body = self._call("GET", "/v1/status")
        except ServiceError as error:
            return {"available": False, "reason": str(error)}
        if status != 200 or not isinstance(body, dict) or not isinstance(body.get("services"), dict):
            return {"available": False, "reason": "bên giám sát từ chối (token sai?)" if status == 401 else
                    "bên giám sát trả lời sai"}
        services = {}
        for name in health.TARGETS:
            item = body["services"].get(name) if isinstance(body["services"].get(name), dict) else {}
            services[name] = {"managed": item.get("managed") is True, "restarting": item.get("restarting") is True,
                              "last": item.get("last") if item.get("last") in health.RESULTS else None}
        mode = body.get("mode") if body.get("mode") in ("stack", "docker") else "unknown"
        return {"available": True, "mode": mode, "services": services}

    def restart(self, name: str, actor: str) -> dict:
        if name not in health.TARGETS:
            raise ServiceError(404, "không có service này")
        status, body = self._call("POST", f"/v1/restart/{name}", {"actor": actor})
        if status == 202:
            return {"service": name, "status": "restarting"}
        messages = {401: "bên giám sát từ chối token", 404: "không có service này",
                    409: "service không do bên giám sát quản lý hoặc đang restart",
                    429: "vừa restart, thử lại sau 1 phút"}
        code = body.get("error") if isinstance(body, dict) else None
        if status == 409 and code == "restarting":
            raise ServiceError(409, "service đang restart")
        if status == 409 and code == "notManaged":
            raise ServiceError(409, "service này không do bên giám sát mở (dùng lại service đang chạy sẵn), "
                                    "không restart được")
        raise ServiceError(status if status in messages else 502, messages.get(status, "bên giám sát trả lời lỗi"))
