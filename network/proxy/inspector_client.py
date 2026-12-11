"""Client của addon mitmproxy gọi inspector (inspector.py). Mọi lỗi -> InspectorUnavailable; addon chặn request.

- inspect(): gửi body CHƯA che, nên trước mỗi lần gọi kiểm tra PROXY_INSPECTOR_URL phân giải ra địa chỉ nội bộ.
- declared(host): host có được giải mã không, theo danh sách /v1/hosts cache HOSTS_TTL giây (như kho policy); không lấy
  được -> None (addon từ chối CONNECT).
Không đi qua HTTP_PROXY của môi trường (gọi thẳng).
"""
import base64
import ipaddress
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

try:
    from .endpoints import host_matches
    from .inspection import Decision, from_wire
except ImportError:
    from endpoints import host_matches
    from inspection import Decision, from_wire

URL = os.environ.get("PROXY_INSPECTOR_URL", "http://127.0.0.1:8092")
TIMEOUT = float(os.environ.get("PROXY_INSPECT_TIMEOUT", "300"))  # ảnh có thể qua VLM
HOSTS_TTL = 2.0


class InspectorUnavailable(Exception):
    pass


class InspectorClient:
    def __init__(self, url: str = URL, timeout: float = TIMEOUT, hosts_ttl: float = HOSTS_TTL):
        self.url, self.timeout, self.hosts_ttl = url.rstrip("/"), timeout, hosts_ttl
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._hosts, self._hosts_at = None, None
        self._lock = threading.Lock()

    def check_internal(self) -> None:
        target = urlsplit(self.url)
        if target.scheme not in ("http", "https") or not target.hostname:
            raise InspectorUnavailable("PROXY_INSPECTOR_URL không hợp lệ")
        port = target.port or (443 if target.scheme == "https" else 80)
        try:
            addresses = socket.getaddrinfo(target.hostname, port, proto=socket.IPPROTO_TCP)
        except OSError as error:
            raise InspectorUnavailable(f"không phân giải được inspector: {error}") from None
        for *_, address in addresses:
            if ipaddress.ip_address(address[0].split("%", 1)[0]).is_global:
                raise InspectorUnavailable("PROXY_INSPECTOR_URL không phải địa chỉ nội bộ, không gửi dữ liệu")

    def _call(self, method: str, path: str, payload: dict | None = None, timeout: float | None = None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.url + path, data=data, method=method,
                                         headers={"content-type": "application/json"} if data else {})
        try:
            with self._opener.open(request, timeout=timeout or self.timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise InspectorUnavailable(f"inspector trả HTTP {error.code}") from None
        except (OSError, ValueError) as error:  # URLError, timeout, JSON hỏng
            raise InspectorUnavailable(f"không gọi được inspector: {type(error).__name__}") from None

    def inspect(self, request_id: str, host: str, method: str, path: str, content_type: str, raw: bytes,
                websocket: bool) -> Decision:
        self.check_internal()
        called_at = time.monotonic()
        data = self._call("POST", "/v1/inspect", {
            "request_id": request_id, "host": host, "method": method, "path": path, "content_type": content_type,
            "websocket": websocket, "body": base64.b64encode(raw).decode() if raw else None})
        try:
            return from_wire(data, request_id, called_at, bool(raw))
        except (ValueError, KeyError, TypeError) as error:
            raise InspectorUnavailable(f"inspector trả sai định dạng: {error}") from None

    def hosts(self) -> list[str]:
        """Danh sách host được giải mã (cache); lỗi -> InspectorUnavailable."""
        now = time.monotonic()
        with self._lock:
            if self._hosts is not None and now - self._hosts_at < self.hosts_ttl:
                return self._hosts
        data = self._call("GET", "/v1/hosts", timeout=5)
        hosts = data.get("hosts") if isinstance(data, dict) else None
        if not isinstance(hosts, list) or not all(isinstance(h, dict) and isinstance(h.get("host"), str)
                                                  for h in hosts):
            raise InspectorUnavailable("inspector trả danh sách host sai định dạng")
        names = [h["host"].lower() for h in hosts]
        with self._lock:
            self._hosts, self._hosts_at = names, time.monotonic()
        return names

    def declared(self, host: str | None) -> bool | None:
        """True / False theo bảng endpoint; None nếu không hỏi được inspector."""
        try:
            hosts = self.hosts()
        except InspectorUnavailable:
            with self._lock:
                self._hosts = None  # lần sau hỏi lại ngay
            return None
        return bool(host) and any(host_matches(pattern, host) for pattern in hosts)
