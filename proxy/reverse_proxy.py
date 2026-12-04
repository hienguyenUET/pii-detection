#!/usr/bin/env python3
"""Reverse proxy duy nhất được phép gọi Anthropic API.

    ORG_ANTHROPIC_API_KEY=sk-ant-api... python3 proxy/reverse_proxy.py
    python3 proxy/reverse_proxy.py        # không có key -> DRY-RUN, không gửi gì ra ngoài

Luồng xử lý mỗi request:
  1. Xác thực thiết bị: client gửi device token (MDM cấp) qua x-api-key hoặc
     Authorization: Bearer. Token OAuth của gói cá nhân (sk-ant-oat...) hoặc API key
     riêng (sk-ant-api...) bị từ chối. Máy bị MDM thu hồi (status != active) bị từ chối.
  2. Lấy policy của phòng ban (policy.json). Chỉ cho phép các path của phòng đó.
  3. Che dữ liệu nhạy cảm trong system/messages theo policy của phòng ban; gặp nhãn
     trong block_labels thì chặn cả request.
  4. Thay credential bằng API key của tổ chức rồi chuyển lên api.anthropic.com
     (stream SSE trả về nguyên vẹn).
  5. Ghi một dòng JSON vào logs/audit.jsonl: ai, máy nào, phòng nào, che gì, bao nhiêu.
     Log không bao giờ chứa giá trị nhạy cảm gốc hay token.
Chỉ dùng thư viện chuẩn.
"""
import hashlib
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from detector import Detector  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
POLICY_FILE = ROOT / "proxy" / "policy.json"
DEVICES_FILE = ROOT / "mdm" / "devices.json"
AUDIT_LOG = ROOT / "logs" / "audit.jsonl"

HOST = os.environ.get("PROXY_HOST", "127.0.0.1")
PORT = int(os.environ.get("PROXY_PORT", "8080"))
UPSTREAM = os.environ.get("PROXY_UPSTREAM", "https://api.anthropic.com").rstrip("/")
ORG_KEY = os.environ.get("ORG_ANTHROPIC_API_KEY", "")
DRY_RUN = not ORG_KEY or os.environ.get("PROXY_DRY_RUN") == "1"

TLS = ssl.create_default_context()
if not TLS.cert_store_stats()["x509_ca"] and os.path.exists("/etc/ssl/cert.pem"):
    TLS.load_verify_locations("/etc/ssl/cert.pem")  # python.org build trên macOS thiếu CA

HOP = {"host", "content-length", "connection", "keep-alive", "transfer-encoding",
       "accept-encoding", "te", "upgrade", "proxy-connection"}
CREDS = {"authorization", "x-api-key"}

DETECTOR = Detector()


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def audit(entry: dict) -> None:
    entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    AUDIT_LOG.parent.mkdir(exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    who = f"{entry.get('device_id', '-')}/{entry.get('department', '-')}"
    print(f"[proxy] {entry['action']:<9} {who:<16} {entry.get('path', '')} "
          f"masked={entry.get('masked', {})} {entry.get('reason', '')}", flush=True)


def last_user_text(body: dict, limit: int = 300) -> str:
    for msg in reversed(body.get("messages", [])):
        if msg.get("role") != "user":
            continue
        c = msg.get("content")
        if isinstance(c, str):
            return c[:limit]
        texts = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        if texts:
            return " ".join(texts)[:limit]
    return ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # đóng kết nối = hết body, đủ cho streaming SSE

    def log_message(self, *_):  # đã có audit()
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    # ---------- helpers ----------
    def reply_json(self, status: int, obj: dict, headers: dict | None = None):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def reject(self, status: int, kind: str, reason: str, ctx: dict):
        audit({**ctx, "action": "rejected", "status": status, "reason": reason})
        self.reply_json(status, {"type": "error", "error": {"type": kind, "message": reason}})

    def identify(self) -> tuple[dict | None, int, str]:
        """(thiết bị, mã lỗi, lý do). Mã lỗi 0 = hợp lệ."""
        token = self.headers.get("x-api-key") or ""
        auth = self.headers.get("authorization") or ""
        if not token and auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        if not token:
            return None, 401, "Thiếu device token"
        if token.startswith("sk-ant-oat"):
            return None, 403, "Tài khoản Claude cá nhân (Pro/Max) không được phép. Chỉ dùng qua proxy của công ty."
        if token.startswith("sk-ant-"):
            return None, 403, "Không được dùng API key riêng. Proxy sẽ dùng key của tổ chức."
        h = hashlib.sha256(token.encode()).hexdigest()
        dev = next((d for d in load_json(DEVICES_FILE)["devices"] if d["token_sha256"] == h), None)
        if dev is None:
            return None, 401, "Device token không hợp lệ hoặc máy chưa đăng ký MDM"
        if dev.get("status") != "active" or not dev.get("managed"):
            return dev, 403, f"Thiết bị {dev['device_id']} đã bị thu hồi trên MDM"
        return dev, 0, ""

    # ---------- main flow ----------
    def handle_request(self):
        started = time.monotonic()
        path = self.path.split("?", 1)[0]
        ctx = {"request_id": uuid.uuid4().hex[:12], "method": self.command, "path": path,
               "client_ip": self.client_address[0]}

        dev, code, why = self.identify()
        if dev:
            ctx.update(device_id=dev["device_id"], user=dev["user"], department=dev["department"])
        if code:
            return self.reject(code, "authentication_error" if code == 401 else "permission_error", why, ctx)

        policies = load_json(POLICY_FILE)
        policy = policies["departments"].get(dev["department"], policies["default"])
        if not any(path == p or path.startswith(p + "/") for p in policy.get("allowed_paths", [])):
            return self.reject(403, "permission_error",
                               f"Phòng {dev['department']} không được gọi path {path}", ctx)

        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        body, masked, allowed = None, {}, {}
        if raw and path.startswith("/v1/messages"):
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                return self.reject(400, "invalid_request_error", "Body không phải JSON", ctx)
            try:
                sess = DETECTOR.session(policy.get("allow_labels", []))
                body = sess.mask_messages_body(body)
            except Exception as e:  # lỗi khi che -> không gửi đi (fail closed)
                return self.reject(500, "api_error", f"Lỗi detection, request bị chặn: {e}", ctx)
            masked, allowed = dict(sess.masked), dict(sess.allowed)
            blocked = sorted((set(masked) | set(allowed)) & set(policy.get("block_labels", [])))
            if blocked:
                ctx.update(masked=masked)
                return self.reject(403, "permission_error",
                                   f"Phòng {dev['department']} không được gửi dữ liệu loại {', '.join(blocked)}", ctx)
            raw = json.dumps(body, ensure_ascii=False).encode()
        ctx.update(model=(body or {}).get("model"), masked=masked, allowed_unmasked=allowed,
                   prompt_preview=last_user_text(body or {}))

        if DRY_RUN:
            return self.dry_run(body or {}, ctx, started)
        self.forward(raw, ctx, started)

    def forward(self, raw: bytes, ctx: dict, started: float):
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP | CREDS}
        headers["x-api-key"] = ORG_KEY
        req = urllib.request.Request(UPSTREAM + self.path, data=raw if self.command == "POST" else None,
                                     headers=headers, method=self.command)
        try:
            resp = urllib.request.urlopen(req, context=TLS, timeout=600)
        except urllib.error.HTTPError as e:
            resp = e
        except Exception as e:
            return self.reject(502, "api_error", f"Không kết nối được upstream: {e}", ctx)

        audit({**ctx, "action": "forwarded", "status": resp.status,
               "latency_ms": int((time.monotonic() - started) * 1000)})
        self.send_response(resp.status)
        for k, v in resp.headers.items():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.end_headers()
        try:
            read = getattr(resp, "read1", resp.read)
            while chunk := read(65536):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def dry_run(self, body: dict, ctx: dict, started: float):
        """Không có API key: trả lời giả, cho thấy nội dung sẽ được gửi lên Anthropic."""
        audit({**ctx, "action": "dry_run", "status": 200,
               "latency_ms": int((time.monotonic() - started) * 1000)})
        if self.path.startswith("/v1/models"):
            return self.reply_json(200, {"data": [], "has_more": False})
        if self.path.startswith("/v1/messages/count_tokens"):
            return self.reply_json(200, {"input_tokens": 0})
        text = (f"[DRY-RUN] Proxy đã che {sum(ctx['masked'].values())} giá trị {ctx['masked']}. "
                f"Đây là câu hỏi cuối cùng sẽ được gửi lên Anthropic:\n\n{last_user_text(body, 4000)}")
        msg = {"id": "msg_dryrun_" + ctx["request_id"], "type": "message", "role": "assistant",
               "model": body.get("model", "dry-run"), "content": [], "stop_reason": None,
               "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}
        if not body.get("stream"):
            msg.update(content=[{"type": "text", "text": text}], stop_reason="end_turn")
            return self.reply_json(200, msg)
        events = [
            ("message_start", {"type": "message_start", "message": msg}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": text}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": 0}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for name, data in events:
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode())


if __name__ == "__main__":
    print(f"[proxy] {'DRY-RUN (không gửi gì lên Anthropic)' if DRY_RUN else 'LIVE -> ' + UPSTREAM}", flush=True)
    print(f"[proxy] listening on http://{HOST}:{PORT}  audit log: {AUDIT_LOG}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
