#!/usr/bin/env python3
"""Inspector: lõi che dữ liệu chạy thành service riêng (docs/design/2026-12-10-inspection-service.md).

    cd network && uv run proxy                     # launcher mở inspector cùng các service khác
    cd network && uv run proxy/inspector.py        # chạy riêng, http://127.0.0.1:8092

Nhận dữ liệu CHƯA che từ addon mitmproxy, nên chỉ nghe địa chỉ nội bộ và không cần đường ra internet. Giữ policy
(Postgres), bảng endpoint, dictionary / regex, gọi NER và vision; ghi endpoint đã gặp. Không ghi audit / trace (addon
ghi, chỉ bản đã che). Không log body: mỗi request một dòng số liệu trong logs/inspector/inspector.jsonl
(servicelog.py; INSPECTOR_LOG_DIR rỗng = chỉ in stdout, INSPECTOR_LOG_MAX_BYTES, INSPECTOR_LOG_KEEP). Khi gọi NER /
vision, request_id được gửi kèm header X-Request-Id để log của các service đó nối được với request.

    POST /v1/inspect   {request_id, host, method, path, content_type, websocket, body (base64)} -> Decision (JSON)
    GET  /v1/hosts     host được giải mã HTTPS theo version đang kích hoạt
    GET  /healthz      {"ready": ..., "policy": {...}, "ner": ..., "vision": ...}

Trả lại giá trị gốc (docs/design/2026-12-13-restore-placeholders.md): dòng endpoint bật restore thì bảng placeholder
-> chữ gốc được ghi vào kho tạm Redis (restore_store.py, INSPECTOR_RESTORE_REDIS_URL, quyền ghi), Decision chỉ mang
khoá. Kho tắt / lỗi: request vẫn được che và gửi, chỉ không trả lại.

Biến môi trường: INSPECTOR_HOST (127.0.0.1), INSPECTOR_PORT (8092), INSPECTOR_MAX_BYTES (64 MiB),
INSPECTOR_RESTORE_REDIS_URL (hoặc _FILE; rỗng = tắt trả lại), và các biến của lõi (PROXY_DATABASE_URL, PROXY_NER_URL,
PROXY_VISION_URL, PROXY_DATA_DIR...).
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
    from . import database, pipeline, request_id, restore_store
    from .images import scan as images
    from .inspection import to_wire
    from .seen import SeenRecorder
    from .servicelog import ServiceLog
except ImportError:  # chạy trực tiếp: python proxy/inspector.py
    import database  # noqa: E402
    from images import scan as images  # noqa: E402
    import pipeline  # noqa: E402
    import request_id  # noqa: E402
    import restore_store  # noqa: E402
    from inspection import to_wire  # noqa: E402
    from seen import SeenRecorder  # noqa: E402
    from servicelog import ServiceLog  # noqa: E402

HOST = os.environ.get("INSPECTOR_HOST", "127.0.0.1")
PORT = int(os.environ.get("INSPECTOR_PORT", "8092"))
MAX_BYTES = int(os.environ.get("INSPECTOR_MAX_BYTES", str(64 * 1024 * 1024)))
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
METHOD = re.compile(r"[A-Z]{1,16}")
# Một dòng cho mỗi request: quyết định và số liệu, không body, không path (path nằm trong audit.jsonl của proxy).
LOG = ServiceLog.from_env("inspector", "INSPECTOR", {
    "action": "word", "rule": "word", "blocked_by": "word", "endpoint": "word", "host": "word", "method": "word",
    "masked": "int", "labels": "counts", "policy_version": "int", "unscanned_files": "int"},
    Path(__file__).resolve().parent.parent / "logs" / "inspector")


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

    def __init__(self, recorder: SeenRecorder | None = None, store=None):
        self.recorder, self.store = recorder, store

    def save_restore(self, decision) -> None:
        """Đưa bảng trả lại giá trị gốc vào kho tạm, Decision chỉ giữ khoá. Ghi trạng thái (không có giá trị) vào span
        mask. Lỗi kho không chặn request: chỉ không trả lại."""
        table, decision.restore = decision.restore, None
        state = "on"
        if not table:
            state = "empty"
        elif self.store is None:
            state = "store_off"
        else:
            key = restore_store.new_key()
            try:
                self.store.put(key, table)
                decision.restore_key = key
            except restore_store.StoreError as error:
                state = "store_error"
                print(f"[inspector] không ghi được bảng trả lại vào kho tạm: {error}", flush=True)
        for span in decision.trace.get("spans", ()):
            if span["name"] == "mask":
                span["attributes"]["restore"] = state

    def inspect(self, request: dict) -> dict:
        started = time.monotonic()
        headers = [("content-type", request["content_type"])] if request["content_type"] else []
        token = request_id.CURRENT.set(request["request_id"])
        try:
            decision = pipeline.inspect(request["host"], request["method"], request["path"], headers, request["raw"],
                                        request["websocket"], request["request_id"])
        finally:
            request_id.CURRENT.reset(token)
        if decision.restore is not None:
            self.save_restore(decision)
        if decision.action != "ignore" and self.recorder is not None:
            ctx = decision.ctx
            self.recorder.add(ctx["host"], ctx["method"], ctx["path"], decision.endpoint, decision.rule_action,
                              decision.action == "block", decision.status if decision.action == "block" else None,
                              request["content_type"], decision.keys)
        ctx = decision.ctx
        labels = ctx.get("masked") or {}
        LOG.write("call", "warn" if decision.action == "block" else "info", request_id=request["request_id"],
                  status=decision.status, duration_ms=int((time.monotonic() - started) * 1000),
                  action=decision.action, rule=decision.rule_action, blocked_by=decision.blocked_by or None,
                  endpoint=decision.endpoint, host=request["host"], method=request["method"],
                  masked=sum(labels.values()), labels=labels, policy_version=ctx.get("policy_version"),
                  unscanned_files=ctx.get("unscanned_files"))
        return to_wire(decision)

    def hosts(self) -> dict:
        snapshot = pipeline.DETECTOR.snapshot()
        if snapshot.endpoints is None:
            raise ValueError("kho policy chưa có bảng endpoint")
        return {"version": snapshot.version, "sha256": snapshot.sha256, "endpoints_revision": snapshot.endpoints_revision,
                "hosts": [{"host": h.host} for h in snapshot.endpoints.hosts]}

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
            LOG.write("reject", "warn", status=413, error="tooLarge")
            return self.json(413, {"error": "tooLarge"})
        try:
            request = parse_request(json.loads(self.rfile.read(length) or b"null"))
            if len(request["raw"]) > MAX_BYTES:
                LOG.write("reject", "warn", request_id=request["request_id"], status=413, error="tooLarge")
                return self.json(413, {"error": "tooLarge"})
            self.json(200, self.inspector.inspect(request))
        except (BadRequest, ValueError) as error:  # JSONDecodeError là ValueError
            LOG.write("reject", "warn", status=400, error="badRequest")
            self.json(400, {"error": "badRequest", "detail": str(error) if isinstance(error, BadRequest) else "json"})
        except Exception as error:  # không trả chi tiết: có thể chứa nội dung request
            LOG.write("error", "error", status=500, error=type(error).__name__)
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
        print(f"[inspector] đã tạo và kích hoạt bản sửa rule r{created}", flush=True)
    hosts = ", ".join(h.host for h in snapshot.endpoints.hosts) or "(không có)"
    print(f"[inspector] rule r{snapshot.version}, bảng endpoint lần sửa {snapshot.endpoints_revision} "
          f"({snapshot.sha256[:12]}) từ {where}", flush=True)
    print(f"[inspector] host được giải mã: {hosts}", flush=True)


def main() -> None:
    load_policy()
    recorder = SeenRecorder(pipeline.POLICY)
    recorder.start()
    store = restore_store.from_env("INSPECTOR_RESTORE_REDIS_URL")
    if store is not None:
        print("[inspector] trả lại giá trị gốc: dùng kho tạm Redis", flush=True)
    server = make_server(Inspector(recorder, store))
    LOG.write("ready", policy_version=pipeline.DETECTOR.snapshot().version)
    print(f"[inspector] sẵn sàng tại http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        recorder.stop()
        LOG.write("stop")


if __name__ == "__main__":
    main()
