#!/usr/bin/env python3
"""Inspector: lõi che dữ liệu chạy thành service riêng (docs/design/2026-12-10-inspection-service.md).

    cd network && uv run proxy                     # launcher mở inspector cùng các service khác
    cd network && uv run proxy/inspector.py        # chạy riêng, http://127.0.0.1:8092

Nhận dữ liệu CHƯA che từ addon mitmproxy, nên chỉ nghe địa chỉ nội bộ và không cần đường ra internet. Giữ policy
(Postgres), bảng endpoint, dictionary / regex, gọi NER và vision; ghi endpoint đã gặp. Không ghi audit / trace (addon
ghi, chỉ bản đã che). Không log body: mỗi request một dòng số liệu.

    POST /v1/inspect   {request_id, host, method, path, content_type, websocket, body (base64)} -> Decision (JSON)
    GET  /v1/hosts     host được giải mã HTTPS theo version đang kích hoạt
    GET  /healthz      {"ready": ..., "policy": {...}, "ner": ..., "vision": ...}

Biến môi trường: INSPECTOR_HOST (127.0.0.1), INSPECTOR_PORT (8092), INSPECTOR_MAX_BYTES (64 MiB), và các biến của lõi
(PROXY_DATABASE_URL, PROXY_NER_URL, PROXY_VISION_URL, PROXY_DATA_DIR...).
"""
import base64
import binascii
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from envfile import ENV_FILE, load_env_file  # noqa: E402

load_env_file(ENV_FILE)

# Import sau khi nạp .env: lõi đọc biến môi trường lúc import.
try:  # import từ test (package proxy)
    from . import database, pipeline
    from .images import scan as images
    from .inspection import to_wire
    from .seen import SeenRecorder
except ImportError:  # chạy trực tiếp: python proxy/inspector.py
    import database  # noqa: E402
    from images import scan as images  # noqa: E402
    import pipeline  # noqa: E402
    from inspection import to_wire  # noqa: E402
    from seen import SeenRecorder  # noqa: E402

HOST = os.environ.get("INSPECTOR_HOST", "127.0.0.1")
PORT = int(os.environ.get("INSPECTOR_PORT", "8092"))
MAX_BYTES = int(os.environ.get("INSPECTOR_MAX_BYTES", str(64 * 1024 * 1024)))
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
METHOD = re.compile(r"[A-Z]{1,16}")


class BadRequest(Exception):
    pass


def parse_request(data) -> dict:
    """Kiểm tra body của /v1/inspect; sai -> BadRequest (400), không nhắc tới nội dung."""
    if not isinstance(data, dict):
        raise BadRequest("body phải là object")
    request_id = data.get("request_id")
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise BadRequest("request_id sai")
    host, path = data.get("host"), data.get("path")
    if not isinstance(host, str) or not 0 < len(host) <= 255:
        raise BadRequest("host sai")
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 8192:
        raise BadRequest("path sai")
    method = data.get("method")
    if not isinstance(method, str) or not METHOD.fullmatch(method.upper()):
        raise BadRequest("method sai")
    content_type = data.get("content_type") or ""
    if not isinstance(content_type, str) or len(content_type) > 200:
        raise BadRequest("content_type sai")
    if not isinstance(data.get("websocket", False), bool):
        raise BadRequest("websocket sai")
    body = data.get("body")
    if body is None:
        raw = b""
    elif isinstance(body, str):
        try:
            raw = base64.b64decode(body, validate=True)
        except (binascii.Error, ValueError):
            raise BadRequest("body không phải base64") from None
    else:
        raise BadRequest("body sai")
    return {"request_id": request_id, "host": host, "method": method.upper(), "path": path,
            "content_type": content_type, "websocket": data.get("websocket", False), "raw": raw}


class Inspector:
    """Logic của service, tách khỏi HTTP để test."""

    def __init__(self, recorder: SeenRecorder | None = None):
        self.recorder = recorder

    def inspect(self, request: dict) -> dict:
        started = time.monotonic()
        headers = [("content-type", request["content_type"])] if request["content_type"] else []
        decision = pipeline.inspect(request["host"], request["method"], request["path"], headers, request["raw"],
                                    request["websocket"], request["request_id"])
        if decision.action != "ignore" and self.recorder is not None:
            ctx = decision.ctx
            self.recorder.add(ctx["host"], ctx["method"], ctx["path"], decision.endpoint, decision.rule_action,
                              decision.action == "block", decision.status if decision.action == "block" else None,
                              request["content_type"], decision.keys)
        masked = sum((decision.ctx.get("masked") or {}).values())
        print(f"[inspector] {request['request_id']} {decision.action} {decision.rule_action} "
              f"masked={masked} {int((time.monotonic() - started) * 1000)}ms", flush=True)
        return to_wire(decision)

    def hosts(self) -> dict:
        snapshot = pipeline.DETECTOR.snapshot()
        if snapshot.endpoints is None:
            raise ValueError("version policy không có bảng endpoint")
        return {"version": snapshot.version, "sha256": snapshot.sha256,
                "hosts": [{"host": h.host, "unknown": h.unknown} for h in snapshot.endpoints.hosts]}

    def health(self) -> tuple[int, dict]:
        detector_module = sys.modules[pipeline.Detector.__module__]
        services = {"ner": "enabled" if detector_module.NER.url else "disabled",
                    "vision": "enabled" if images.VISION.enabled else "disabled"}
        try:
            snapshot = pipeline.DETECTOR.snapshot()
        except Exception as error:
            return 503, {"ready": False, "error": f"policy: {type(error).__name__}", **services}
        return 200, {"ready": True, "policy": {"version": snapshot.version, "sha256": snapshot.sha256}, **services}


class Handler(BaseHTTPRequestHandler):
    inspector: Inspector = None
    protocol_version = "HTTP/1.1"
    server_version = "dept-inspector"
    sys_version = ""

    def log_message(self, *_):  # một dòng số liệu trong Inspector.inspect là đủ
        pass

    def json(self, status: int, obj) -> None:
        data = json.dumps(obj, ensure_ascii=False, default=str).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        try:
            if path == "/healthz":
                return self.json(*self.inspector.health())
            if path == "/v1/hosts":
                try:
                    return self.json(200, self.inspector.hosts())
                except Exception as error:
                    return self.json(503, {"error": "policy", "detail": type(error).__name__})
            self.json(404, {"error": "notFound"})
        except Exception as error:
            print(f"[inspector] lỗi: {type(error).__name__}", flush=True)
            self.json(500, {"error": "inspectorError"})

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/v1/inspect":
            self.close_connection = True
            return self.json(404, {"error": "notFound"})
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BYTES * 4 // 3 + 4096:  # base64 + phần JSON
            self.close_connection = True
            return self.json(413, {"error": "tooLarge"})
        try:
            request = parse_request(json.loads(self.rfile.read(length) or b"null"))
            if len(request["raw"]) > MAX_BYTES:
                return self.json(413, {"error": "tooLarge"})
            self.json(200, self.inspector.inspect(request))
        except (BadRequest, ValueError) as error:  # JSONDecodeError là ValueError
            self.json(400, {"error": "badRequest", "detail": str(error) if isinstance(error, BadRequest) else "json"})
        except Exception as error:  # không trả chi tiết: có thể chứa nội dung request
            print(f"[inspector] lỗi: {type(error).__name__}", flush=True)
            self.json(500, {"error": "inspectorError"})


def make_server(inspector: Inspector, host: str = HOST, port: int = PORT) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"inspector": inspector})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def load_policy() -> None:
    """Kho trống -> import file thành version 1; version kích hoạt thiếu phần mới (endpoints) -> nâng cấp; rồi nạp
    vào RAM. Không nạp được -> dừng (không chạy với policy thiếu)."""
    try:
        created = pipeline.POLICY.bootstrap()
        snapshot = pipeline.DETECTOR.snapshot()
        where = pipeline.POLICY.describe()
    except (ValueError, OSError, RuntimeError, database.Error) as error:
        sys.exit(f"[inspector] không nạp được policy (Postgres, schema policy): {error}")
    try:
        pipeline.DETECTOR.dictionary(snapshot)
    except (ValueError, OSError, RuntimeError, database.Error) as error:
        sys.exit(f"[inspector] không nạp được bộ từ điển che (data/catalog.json + CSV): {error}")
    if created:
        print(f"[inspector] đã tạo và kích hoạt policy v{created}", flush=True)
    hosts = ", ".join(h.host for h in snapshot.endpoints.hosts) or "(không có)"
    print(f"[inspector] policy v{snapshot.version} ({snapshot.sha256[:12]}) từ {where}", flush=True)
    print(f"[inspector] host được giải mã: {hosts}", flush=True)


def main() -> None:
    load_policy()
    recorder = SeenRecorder(pipeline.POLICY)
    recorder.start()
    server = make_server(Inspector(recorder))
    print(f"[inspector] sẵn sàng tại http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        recorder.stop()


if __name__ == "__main__":
    main()
