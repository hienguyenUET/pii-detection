#!/usr/bin/env python3
"""Reverse proxy duy nhất được phép gọi Anthropic API và OpenAI API.

    ORG_ANTHROPIC_API_KEY=sk-ant-api... ORG_OPENAI_API_KEY=sk-... uv run backend
    uv run backend        # thiếu key của bên nào -> bên đó chạy DRY-RUN, không gửi gì ra ngoài

Đích được chọn theo path:
    /v1/...          -> Anthropic  (ANTHROPIC_BASE_URL / base_url của SDK anthropic = gốc proxy)
    /openai/v1/...   -> OpenAI     (base_url của SDK openai = <proxy>/openai/v1)
Phải tách prefix vì hai API trùng path (/v1/models).

Luồng xử lý mỗi request:
  1. Xác thực thiết bị: client gửi device token (MDM cấp) qua x-api-key hoặc
     Authorization: Bearer. Token OAuth của gói Claude cá nhân (sk-ant-oat...), API key
     riêng của Anthropic (sk-ant-api...) hoặc của OpenAI (sk-...) bị từ chối. Máy bị MDM
     thu hồi (status != active) bị từ chối.
  2. Lấy policy của phòng ban (policy.json). Chỉ cho phép các path của phòng đó.
  3. Che dữ liệu nhạy cảm trong các trường hội thoại (MASK_FIELDS) theo policy của phòng
     ban; gặp nhãn trong block_labels thì chặn cả request. Request có body gửi tới path
     không có trong MASK_FIELDS bị chặn, vì proxy không biết phải che chỗ nào.
  4. Thay credential bằng API key của tổ chức (bên tương ứng) rồi chuyển tiếp
     (stream SSE trả về nguyên vẹn).
  5. Ghi một dòng JSON vào logs/audit.jsonl: tài khoản nào (bảng users, theo máy), máy nào,
     phòng nào, bên nào, che gì, bao nhiêu.
     Log không bao giờ chứa giá trị nhạy cảm gốc hay token.
Chỉ dùng thư viện chuẩn.
"""
import hashlib
import json
import os
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from detector import Detector  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from web.app import WebApp  # noqa: E402

POLICY_FILE = ROOT / "proxy" / "policy.json"
DEVICES_FILE = ROOT / "mdm" / "devices.json"
DB_FILE = ROOT / "data" / "company.db"  # bảng users: tài khoản gắn với từng máy
AUDIT_LOG = ROOT / "logs" / "audit.jsonl"
ENV_FILE = ROOT / ".env"


def load_env_file(path: Path) -> None:
    """Nạp KEY=VALUE từ .env (không commit file này). Biến đã đặt sẵn trong shell được ưu tiên."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_env_file(ENV_FILE)

HOST =os.environ.get("PROXY_HOST", "127.0.0.1")
PORT = int(os.environ.get("PROXY_PORT", "8080"))
FORCE_DRY_RUN = os.environ.get("PROXY_DRY_RUN") == "1"
WEB_ENABLED = os.environ.get("WEB_ENABLED") == "1"
WEB_DIST = ROOT.parent / "frontend" / "dist"

PROVIDERS = {
    "anthropic": {
        "prefix": "",
        "upstream": os.environ.get("PROXY_UPSTREAM", "https://api.anthropic.com").rstrip("/"),
        "key": os.environ.get("ORG_ANTHROPIC_API_KEY", ""),
    },
    "openai": {
        "prefix": "/openai",
        "upstream": os.environ.get("PROXY_OPENAI_UPSTREAM", "https://api.openai.com").rstrip("/"),
        "key": os.environ.get("ORG_OPENAI_API_KEY", ""),
    },
}
for _p in PROVIDERS.values():
    _p["dry_run"] = FORCE_DRY_RUN or not _p["key"]

# (bên, path phía upstream) -> các trường top-level của body chứa nội dung cần che.
MASK_FIELDS = {
    ("anthropic", "/v1/messages"): ("system", "messages"),
    ("anthropic", "/v1/messages/count_tokens"): ("system", "messages"),
    ("openai", "/v1/chat/completions"): ("messages",),
    ("openai", "/v1/responses"): ("instructions", "input", "prompt"),
    ("openai", "/v1/responses/input_tokens"): ("instructions", "input", "prompt"),
}

TLS = ssl.create_default_context()
if not TLS.cert_store_stats()["x509_ca"] and os.path.exists("/etc/ssl/cert.pem"):
    TLS.load_verify_locations("/etc/ssl/cert.pem")  # python.org build trên macOS thiếu CA

HOP = {"host", "content-length", "connection", "keep-alive", "transfer-encoding",
       "accept-encoding", "te", "upgrade", "proxy-connection"}
CREDS = {"authorization", "x-api-key", "openai-organization", "openai-project"}

DETECTOR = Detector()


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def provider_auth_headers(provider: str, key: str) -> dict[str, str]:
    if provider == "openai":
        return {"authorization": "Bearer " + key}
    return {"x-api-key": key}


def audit(entry: dict) -> None:
    entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    AUDIT_LOG.parent.mkdir(exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    who = f"{entry.get('username') or '-'}@{entry.get('device_id', '-')}/{entry.get('department', '-')}"
    print(f"[proxy] {entry['action']:<9} {who:<24} {entry.get('path', '')} "
          f"masked={entry.get('masked', {})} {entry.get('reason', '')}", flush=True)


def account_for(device_id: str) -> str | None:
    """Tài khoản (bảng users) gắn với máy này. Client xác thực bằng device token chứ chưa đăng nhập,
    nên đây là cách audit log biết prompt do tài khoản nào gửi."""
    try:
        con = sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True)
        try:
            row = con.execute("SELECT username FROM users WHERE device_id = ?", (device_id,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:  # chưa seed / chưa có bảng users: vẫn xử lý request, chỉ thiếu username
        return None
    return row[0] if row else None


def route(path: str) -> tuple[str, str]:
    """(bên, path phía upstream) từ path client gọi tới proxy."""
    prefix = PROVIDERS["openai"]["prefix"]
    if path == prefix or path.startswith(prefix + "/"):
        return "openai", path[len(prefix):]
    return "anthropic", path


def last_user_text(body: dict, limit: int = 300) -> str:
    """Câu hỏi cuối của user: messages (Anthropic, Chat Completions) hoặc input (Responses)."""
    if isinstance(body.get("input"), str):
        return body["input"][:limit]
    for msg in reversed(body.get("messages") or body.get("input") or []):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        c = msg.get("content")
        if isinstance(c, str):
            return c[:limit]
        if not isinstance(c, list):
            continue
        texts = [b.get("text", "") for b in c
                 if isinstance(b, dict) and b.get("type") in ("text", "input_text")]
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
        if not self.handle_web():
            self.handle_request()

    def do_POST(self):
        if not self.handle_web():
            self.handle_request()

    def do_PUT(self):
        if not self.handle_web():
            self.send_error(501)

    def do_DELETE(self):
        if not self.handle_web():
            self.send_error(501)

    def handle_web(self):
        if not WEB_ENABLED:
            return False
        available_providers = {name for name, config in PROVIDERS.items() if config["key"].strip()}
        return WebApp(self, DB_FILE, POLICY_FILE, WEB_DIST, available_providers).serve()

    def model_available(self, provider: str, model: str) -> bool:
        conf = PROVIDERS[provider]
        if conf["dry_run"]:
            return True
        req = urllib.request.Request(f"{conf['upstream']}/v1/models/{quote(model, safe='')}")
        if provider == "anthropic":
            req.add_header("anthropic-version", "2023-06-01")
        for name, value in provider_auth_headers(provider, conf["key"]).items():
            req.add_unredirected_header(name, value)
        try:
            with urllib.request.urlopen(req, context=TLS, timeout=4) as response:
                info = json.loads(response.read(1024 * 1024))
        except urllib.error.HTTPError as error:
            error.close()
            return False
        except (OSError, HTTPException, ValueError):
            return False
        kind = "object" if provider == "openai" else "type"
        return (isinstance(info, dict) and info.get(kind) == "model"
                and isinstance(info.get("id"), str) and bool(info["id"]) and info.get("lifecycle") != "retired")

    # ---------- helpers ----------
    def reply_json(self, status: int, obj: dict, headers: dict | None = None):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        if self.path.startswith("/api/"):
            self.send_header("cache-control", "no-store")
            self.send_header("x-content-type-options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_sse(self, events: list[tuple[str | None, dict | str]]):
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for name, data in events:
            payload = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
            event = f"event: {name}\n" if name else ""
            self.wfile.write(f"{event}data: {payload}\n\n".encode())

    def reject(self, status: int, kind: str, reason: str, ctx: dict):
        audit({**ctx, "action": "rejected", "status": status, "reason": reason})
        if ctx.get("provider") == "openai":
            err = {"error": {"message": reason, "type": kind, "param": None, "code": None}}
        else:
            err = {"type": "error", "error": {"type": kind, "message": reason}}
        self.reply_json(status, err)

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
            return None, 403, "Không được dùng API key Anthropic riêng. Proxy sẽ dùng key của tổ chức."
        if token.startswith("sk-"):
            return None, 403, "Không được dùng API key OpenAI riêng. Proxy sẽ dùng key của tổ chức."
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
        dev, code, why = self.identify()
        identity = {}
        if dev:
            identity.update(username=account_for(dev["device_id"]), device_id=dev["device_id"],
                            user=dev["user"], department=dev["department"])
        if code:
            ctx = self.request_context(path, route(path)[0], identity)
            return self.reject(code, "authentication_error" if code == 401 else "permission_error", why, ctx)
        self.handle_provider(path, identity, started)

    def request_context(self, path, provider, identity):
        return {"request_id": uuid.uuid4().hex[:12], "method": self.command, "path": path,
                "provider": provider, "client_ip": self.client_address[0], **identity}

    def handle_provider(self, path, identity, started, raw=None, upstream_headers=None):
        provider, upath = route(path)
        ctx = self.request_context(path, provider, identity)
        department = identity["department"]

        policies = load_json(POLICY_FILE)
        policy = policies["departments"].get(department, policies["default"])
        if not any(path == p or path.startswith(p + "/") for p in policy.get("allowed_paths", [])):
            return self.reject(403, "permission_error",
                               f"Phòng {department} không được gọi path {path}", ctx)

        if raw is None:
            raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        body, masked, allowed = None, {}, {}
        if raw:
            fields = MASK_FIELDS.get((provider, upath))
            if fields is None:  # không biết che chỗ nào -> không gửi đi (fail closed)
                return self.reject(403, "permission_error",
                                   f"Proxy chưa hỗ trợ che dữ liệu cho path {path}, request bị chặn", ctx)
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = None
            if not isinstance(body, dict):
                return self.reject(400, "invalid_request_error", "Body không phải JSON object", ctx)
            try:
                sess = DETECTOR.session(policy.get("allow_labels", []))
                body = sess.mask_fields(body, fields)
            except Exception as e:  # lỗi khi che -> không gửi đi (fail closed)
                return self.reject(500, "api_error", f"Lỗi detection, request bị chặn: {e}", ctx)
            masked, allowed = dict(sess.masked), dict(sess.allowed)
            blocked = sorted((set(masked) | set(allowed)) & set(policy.get("block_labels", [])))
            if blocked:
                ctx.update(masked=masked)
                return self.reject(403, "permission_error",
                                   f"Phòng {department} không được gửi dữ liệu loại {', '.join(blocked)}", ctx)
            raw = json.dumps(body, ensure_ascii=False).encode()
        ctx.update(model=(body or {}).get("model"), masked=masked, allowed_unmasked=allowed,
                   prompt_preview=last_user_text(body or {}))

        if PROVIDERS[provider]["dry_run"]:
            return self.dry_run(provider, upath, body or {}, ctx, started)
        self.forward(provider, upath, raw, ctx, started, upstream_headers)

    def forward(self, provider: str, upath: str, raw: bytes, ctx: dict, started: float, upstream_headers=None):
        conf = PROVIDERS[provider]
        web = upstream_headers is not None
        query = "" if web else self.path[len(ctx["path"]):]
        headers = dict(upstream_headers) if web else {
            k: v for k, v in self.headers.items() if k.lower() not in HOP | CREDS}
        headers.update(provider_auth_headers(provider, conf["key"]))
        req = urllib.request.Request(conf["upstream"] + upath + query,
                                     data=raw if self.command == "POST" else None,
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
        if web:
            self.send_header("content-type", "application/json")
            self.send_header("cache-control", "no-store")
            self.send_header("x-content-type-options", "nosniff")
        else:
            for k, v in resp.headers.items():
                if k.lower() not in HOP:
                    self.send_header(k, v)
        self.end_headers()
        try:
            with resp:
                read = getattr(resp, "read1", resp.read)
                while chunk := read(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---------- dry-run: không có key, trả lời giả cho thấy nội dung sẽ được gửi đi ----------
    def dry_run(self, provider: str, upath: str, body: dict, ctx: dict, started: float):
        audit({**ctx, "action": "dry_run", "status": 200,
               "latency_ms": int((time.monotonic() - started) * 1000)})
        text = (f"[DRY-RUN] Proxy đã che {sum(ctx['masked'].values())} giá trị {ctx['masked']}. "
                f"Đây là câu hỏi cuối cùng sẽ được gửi lên {provider}:\n\n{last_user_text(body, 4000)}")
        if provider == "openai":
            return self.dry_run_openai(upath, body, ctx, text)
        if upath.startswith("/v1/models"):
            return self.reply_json(200, {"data": [], "has_more": False})
        if upath.startswith("/v1/messages/count_tokens"):
            return self.reply_json(200, {"input_tokens": 0})
        msg = {"id": "msg_dryrun_" + ctx["request_id"], "type": "message", "role": "assistant",
               "model": body.get("model", "dry-run"), "content": [], "stop_reason": None,
               "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}
        if not body.get("stream"):
            msg.update(content=[{"type": "text", "text": text}], stop_reason="end_turn")
            return self.reply_json(200, msg)
        self.send_sse([
            ("message_start", {"type": "message_start", "message": msg}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": text}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": 0}}),
            ("message_stop", {"type": "message_stop"}),
        ])

    def dry_run_openai(self, upath: str, body: dict, ctx: dict, text: str):
        rid, now, model = ctx["request_id"], int(time.time()), body.get("model", "dry-run")
        if upath.startswith("/v1/models"):
            return self.reply_json(200, {"object": "list", "data": []})
        if upath.startswith("/v1/responses/input_tokens"):
            return self.reply_json(200, {"object": "response.input_tokens", "input_tokens": 0})

        if upath.startswith("/v1/chat/completions"):
            if not body.get("stream"):
                return self.reply_json(200, {
                    "id": "chatcmpl-dryrun" + rid, "object": "chat.completion", "created": now, "model": model,
                    "choices": [{"index": 0, "logprobs": None, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": text, "refusal": None}}],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}})
            base = {"id": "chatcmpl-dryrun" + rid, "object": "chat.completion.chunk", "created": now, "model": model}
            return self.send_sse([
                (None, {**base, "choices": [{"index": 0, "finish_reason": None,
                                             "delta": {"role": "assistant", "content": text}}]}),
                (None, {**base, "choices": [{"index": 0, "finish_reason": "stop", "delta": {}}]}),
                (None, "[DONE]"),
            ])

        # /v1/responses
        part = {"type": "output_text", "text": text, "annotations": [], "logprobs": []}
        item = {"type": "message", "id": "msg_dryrun" + rid, "status": "completed", "role": "assistant",
                "content": [part]}
        resp = {"id": "resp_dryrun" + rid, "object": "response", "created_at": now, "status": "completed",
                "model": model, "output": [item], "error": None, "incomplete_details": None,
                "instructions": None, "metadata": {}, "parallel_tool_calls": True, "temperature": None,
                "top_p": None, "tool_choice": "auto", "tools": [],
                "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                          "input_tokens_details": {"cached_tokens": 0},
                          "output_tokens_details": {"reasoning_tokens": 0}}}
        if not body.get("stream"):
            return self.reply_json(200, resp)
        ids = {"item_id": item["id"], "output_index": 0, "content_index": 0}
        events = [
            ("response.created", {"response": {**resp, "status": "in_progress", "output": []}}),
            ("response.output_item.added", {"output_index": 0,
                                            "item": {**item, "status": "in_progress", "content": []}}),
            ("response.content_part.added", {**ids, "part": {**part, "text": ""}}),
            ("response.output_text.delta", {**ids, "delta": text, "logprobs": []}),
            ("response.output_text.done", {**ids, "text": text, "logprobs": []}),
            ("response.content_part.done", {**ids, "part": part}),
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": resp}),
        ]
        self.send_sse([(name, {"type": name, "sequence_number": i, **data})
                       for i, (name, data) in enumerate(events)])


def main(*, web_default=True):
    global WEB_ENABLED
    if web_default and HOST in ("127.0.0.1", "localhost"):
        WEB_ENABLED = os.environ.get("WEB_ENABLED", "1") == "1"
    for name, p in PROVIDERS.items():
        mode = "DRY-RUN (không gửi gì ra ngoài)" if p["dry_run"] else "LIVE -> " + p["upstream"]
        print(f"[proxy] {name:<9} {p['prefix']}/v1/...  {mode}", flush=True)
    print(f"[proxy] listening on http://{HOST}:{PORT}  audit log: {AUDIT_LOG}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main(web_default=False)
