"""API điều khiển của bên giám sát: dùng chung cho stack.py (máy dev) và control/docker.py (Docker)
(docs/design/2026-12-11-service-health.md).

    GET  /healthz                    {"ready": true, "mode": "stack" | "docker"}   (không cần token)
    GET  /v1/status                  {"mode", "services": {tên: {"managed", "restarting", "last"}}}
    POST /v1/restart/{tên}           {"actor": "<tài khoản admin>"} -> 202 {"service", "status": "restarting"}

tên là proxy | inspector | ner | vision (OCR và VLM chạy chung process vision). Mọi đường /v1/ cần header
`Authorization: Bearer <token>`; token nằm ở secrets/control/control.token (CONTROL_TOKEN_FILE), sinh lần đầu với quyền
0600, Admin UI đọc cùng file. Mỗi service restart tối đa một lần / MIN_INTERVAL giây; restart chạy nền, kết quả ghi
vào health.db (events). Không nhận / trả dữ liệu nào khác: actor chỉ là tên tài khoản theo mẫu ACTOR.
"""
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from . import health
except ImportError:  # chạy trực tiếp: python control/docker.py
    import health  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent  # network/
TOKEN_FILE = Path(os.environ.get("CONTROL_TOKEN_FILE") or ROOT / "secrets" / "control" / "control.token")
MIN_INTERVAL = 60.0
MAX_BODY = 4096


class ControlError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def load_or_create_token(path: Path = TOKEN_FILE) -> str:
    """Đọc token; chưa có thì sinh mới (0600, thư mục 0700). Token quá ngắn -> ValueError (không chạy với token yếu)."""
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass  # process khác vừa tạo
        else:
            with os.fdopen(fd, "w") as handle:
                handle.write(secrets.token_urlsafe(32) + "\n")
    token = path.read_text().strip()
    if len(token) < 32:
        raise ValueError(f"token trong {path.name} quá ngắn (cần ít nhất 32 ký tự)")
    return token


class Control:
    """Logic, tách khỏi HTTP để test. backend có: mode, managed(tên) -> bool, restart(tên) (chặn tới khi xong; lỗi
    -> exception), tuỳ chọn after_restart()."""

    def __init__(self, backend, log: "health.HealthLog | None", token: str, min_interval: float = MIN_INTERVAL,
                 clock=time.monotonic):
        self.backend, self.log, self.token = backend, log, token
        self.min_interval, self.clock = min_interval, clock
        self._lock = threading.Lock()
        self._running: set[str] = set()
        self._last: dict[str, float] = {}
        self._result: dict[str, str] = {}
        self.threads: list[threading.Thread] = []

    def authorized(self, header: str | None) -> bool:
        if not header or not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[7:].strip().encode(), self.token.encode())

    def status(self) -> dict:
        managed = {name: bool(self.backend.managed(name)) for name in health.TARGETS}  # Docker: gọi socket, ngoài khoá
        with self._lock:
            return {"mode": self.backend.mode,
                    "services": {name: {"managed": managed[name], "restarting": name in self._running,
                                        "last": self._result.get(name)} for name in health.TARGETS}}

    def restart(self, name: str, actor) -> dict:
        if name not in health.TARGETS:
            raise ControlError(404, "unknownService", "không có service này")
        actor = actor if isinstance(actor, str) and health.ACTOR.fullmatch(actor) else None
        if not self.backend.managed(name):
            raise ControlError(409, "notManaged", "service này không do bên giám sát quản lý")
        with self._lock:
            if name in self._running:
                raise ControlError(409, "restarting", "service đang restart")
            now = self.clock()
            if name in self._last and now - self._last[name] < self.min_interval:
                wait = int(self.min_interval - (now - self._last[name])) + 1
                raise ControlError(429, "tooSoon", f"vừa restart, thử lại sau {wait} giây")
            self._running.add(name)
            self._last[name] = now
        if self.log is not None:
            self.log.event(name, "requested", actor)
        thread = threading.Thread(target=self._run, args=(name, actor), name=f"restart-{name}", daemon=True)
        self.threads.append(thread)
        thread.start()
        return {"service": name, "status": "restarting"}

    def _run(self, name: str, actor) -> None:
        result = "ok"
        try:
            self.backend.restart(name)
        except Exception as error:
            print(f"[control] restart {name} lỗi: {type(error).__name__}", flush=True)
            result = "failed"
        finally:
            with self._lock:
                self._running.discard(name)
                self._result[name] = result
            if self.log is not None:
                self.log.event(name, result, actor)
            after = getattr(self.backend, "after_restart", None)
            if after is not None:
                after()
        print(f"[control] restart {name}: {result}", flush=True)


class Handler(BaseHTTPRequestHandler):
    control: Control = None
    protocol_version = "HTTP/1.1"
    server_version = "dept-control"
    sys_version = ""

    def log_message(self, *_):
        pass

    def json(self, status: int, obj) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            return self.json(200, {"ready": True, "mode": self.control.backend.mode})
        if path == "/v1/status":
            if not self.control.authorized(self.headers.get("authorization")):
                return self.json(401, {"error": "unauthorized"})
            try:
                return self.json(200, self.control.status())
            except Exception as error:
                print(f"[control] lỗi: {type(error).__name__}", flush=True)
                return self.json(500, {"error": "controlError"})
        self.json(404, {"error": "notFound"})

    def do_POST(self):
        match = re.fullmatch(r"/v1/restart/([a-z]{1,20})", self.path.split("?", 1)[0])
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            self.close_connection = True
            return self.json(413, {"error": "tooLarge"})
        raw = self.rfile.read(length) if length else b""
        if match is None:
            return self.json(404, {"error": "notFound"})
        if not self.control.authorized(self.headers.get("authorization")):
            return self.json(401, {"error": "unauthorized"})
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return self.json(400, {"error": "badRequest"})
        try:
            self.json(202, self.control.restart(match.group(1), data.get("actor") if isinstance(data, dict) else None))
        except ControlError as error:
            self.json(error.status, {"error": error.code, "message": str(error)})
        except Exception as error:
            print(f"[control] lỗi: {type(error).__name__}", flush=True)
            self.json(500, {"error": "controlError"})


def make_server(control: Control, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"control": control})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve_in_thread(server: ThreadingHTTPServer) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, name="control-api", daemon=True)
    thread.start()
    return thread
