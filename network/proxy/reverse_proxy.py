#!/usr/bin/env python3
"""Reverse proxy duy nhất được phép gọi Anthropic API và OpenAI API.

    cd network && uv run proxy     # key tổ chức trong network/.env; thiếu key bên nào -> bên đó DRY-RUN

Proxy là service riêng (thư mục network/), khởi tạo độc lập với backend (web API) và frontend.
Proxy chỉ đọc dữ liệu của backend: data/ (từ điển che + bảng users) và mdm/devices.json,
đường dẫn đặt bằng PROXY_DATA_DIR / PROXY_DEVICES_FILE (mặc định ../backend/...).

Đích được chọn theo path:
    /v1/...          -> Anthropic  (ANTHROPIC_BASE_URL / base_url của SDK anthropic = gốc proxy)
    /openai/v1/...   -> OpenAI     (base_url của SDK openai = <proxy>/openai/v1)
Phải tách prefix vì hai API trùng path (/v1/models).

Luồng xử lý mỗi request:
  1. Xác thực qua x-api-key hoặc Authorization: Bearer, một trong hai kiểu:
     - device token (MDM cấp cho laptop): phòng ban lấy từ mdm/devices.json, tài khoản từ
       bảng users theo device_id. Máy bị MDM thu hồi (status != active) bị từ chối.
     - service token của web backend (mdm/devices.json "services") kèm X-Auth-User = tài khoản
       đã đăng nhập trên web: phòng ban lấy từ bảng users.
     Token OAuth của gói Claude cá nhân (sk-ant-oat...), API key riêng của Anthropic
     (sk-ant-api...) hoặc của OpenAI (sk-...) bị từ chối.
  2. Lấy policy của phòng ban (policy.json). Chỉ cho phép các path của phòng đó.
  3. Che dữ liệu nhạy cảm trong các trường hội thoại (MASK_FIELDS) theo policy của phòng
     ban; gặp nhãn trong block_labels thì chặn cả request. Request có body gửi tới path
     không có trong MASK_FIELDS bị chặn, vì proxy không biết phải che chỗ nào.
  4. Thay credential bằng API key của tổ chức (bên tương ứng) rồi chuyển tiếp
     (stream SSE trả về nguyên vẹn).
  5. Ghi một dòng JSON vào logs/audit.jsonl: nguồn (device / web), tài khoản, máy nào,
     phòng nào, bên nào, che gì, bao nhiêu.
     Log không bao giờ chứa giá trị nhạy cảm gốc hay token.

GET /internal/models (chỉ service token, kèm X-Auth-User) trả danh sách model của web (models.json)
với cờ available do proxy quyết định: bên đó có key tổ chức, phòng ban của tài khoản được gọi path
chat của bên đó, và provider xác nhận model còn dùng được. Key không bao giờ rời proxy.
Chỉ dùng thư viện chuẩn.
"""
import hashlib
import json
import os
import socket
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from select import select
from threading import Event, Thread
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from detector import Detector  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent  # network/
BACKEND = ROOT.parent / "backend"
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

POLICY_FILE = ROOT / "proxy" / "policy.json"
MODELS_FILE = ROOT / "proxy" / "models.json"  # model của web, mức effort; đọc lại mỗi request
DATA_DIR = Path(os.environ.get("PROXY_DATA_DIR", BACKEND / "data"))  # catalog, company.db, CSV (chỉ đọc)
DB_FILE = DATA_DIR / "company.db"  # bảng users: phòng ban của tài khoản, tài khoản của từng máy
DEVICES_FILE = Path(os.environ.get("PROXY_DEVICES_FILE", BACKEND / "mdm" / "devices.json"))
AUDIT_LOG = Path(os.environ.get("PROXY_AUDIT_LOG", ROOT / "logs" / "audit.jsonl"))

HOST = os.environ.get("PROXY_HOST", "127.0.0.1")
PORT = int(os.environ.get("PROXY_PORT", "8080"))
FORCE_DRY_RUN = os.environ.get("PROXY_DRY_RUN") == "1"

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


def peer_closed(connection):
    try:
        return bool(select([connection], [], [], 0)[0]) and not connection.recv(1, socket.MSG_PEEK)
    except OSError:
        return True


@contextmanager
def stop_provider_on_disconnect(client, provider_socket):
    done = Event()

    def watch():
        while not done.wait(0.1):
            if peer_closed(client):
                # Đóng socket đang chờ phản hồi, kể cả khi provider chưa gửi header.
                with suppress(OSError):
                    provider_socket.shutdown(socket.SHUT_RDWR)
                return

    watcher = Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()

HOP = {"host", "content-length", "connection", "keep-alive", "transfer-encoding",
       "accept-encoding", "te", "upgrade", "proxy-connection"}
CREDS = {"authorization", "x-api-key", "openai-organization", "openai-project", "x-auth-user"}
# Path chat mà web backend gọi cho từng bên; phòng ban không được gọi path này thì model của bên đó bị tắt.
WEB_CHAT_PATHS = {"anthropic": "/v1/messages", "openai": "/openai/v1/responses"}

DETECTOR = Detector(DATA_DIR)


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_models() -> dict:
    config = load_json(MODELS_FILE)
    default = config["defaultEffort"]
    for model, conf in config["models"].items():
        if conf["provider"] not in PROVIDERS or default not in conf["efforts"]:
            raise ValueError(f"models.json: {model} sai provider hoặc không hỗ trợ defaultEffort {default}")
    return config


def path_allowed(policy: dict, path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in policy.get("allowed_paths", []))


def provider_auth_headers(provider: str, key: str) -> dict[str, str]:
    if provider == "openai":
        return {"authorization": "Bearer " + key}
    return {"x-api-key": key}


def audit(entry: dict) -> None:
    entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    AUDIT_LOG.parent.mkdir(exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    who = f"{entry.get('username') or '-'}@{entry.get('device_id') or entry.get('source', '-')}/{entry.get('department', '-')}"
    print(f"[proxy] {entry['action']:<9} {who:<24} {entry.get('path', '')} "
          f"masked={entry.get('masked', {})} {entry.get('reason', '')}", flush=True)


def user_row(column: str, value: str) -> sqlite3.Row | None:
    """Một dòng bảng users theo username hoặc device_id. None nếu không có, hoặc chưa seed / chưa có bảng."""
    assert column in ("username", "device_id")
    try:
        con = sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            return con.execute(f"SELECT username, full_name, department FROM users WHERE {column} = ?",
                               (value,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None


def account_for(device_id: str) -> str | None:
    """Tài khoản (bảng users) gắn với máy này. Laptop xác thực bằng device token chứ không đăng nhập,
    nên đây là cách audit log biết prompt do tài khoản nào gửi."""
    row = user_row("device_id", device_id)
    return row["username"] if row else None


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
        self.handle_request()

    def do_POST(self):
        self.handle_request()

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

    def token(self) -> str:
        token = self.headers.get("x-api-key") or ""
        auth = self.headers.get("authorization") or ""
        if not token and auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        return token

    @staticmethod
    def is_service(token_hash: str, inventory: dict) -> bool:
        return any(s.get("token_sha256") == token_hash for s in inventory.get("services", []))

    def identify(self) -> tuple[dict | None, int, str]:
        """(danh tính, mã lỗi, lý do). Mã lỗi 0 = hợp lệ.
        Danh tính: source (device / web), username, device_id, user, department."""
        token = self.token()
        if not token:
            return None, 401, "Thiếu device token"
        if token.startswith("sk-ant-oat"):
            return None, 403, "Tài khoản Claude cá nhân (Pro/Max) không được phép. Chỉ dùng qua proxy của công ty."
        if token.startswith("sk-ant-"):
            return None, 403, "Không được dùng API key Anthropic riêng. Proxy sẽ dùng key của tổ chức."
        if token.startswith("sk-"):
            return None, 403, "Không được dùng API key OpenAI riêng. Proxy sẽ dùng key của tổ chức."
        h = hashlib.sha256(token.encode()).hexdigest()
        inventory = load_json(DEVICES_FILE)
        if self.is_service(h, inventory):
            return self.web_identity()
        dev = next((d for d in inventory["devices"] if d["token_sha256"] == h), None)
        if dev is None:
            return None, 401, "Device token không hợp lệ hoặc máy chưa đăng ký MDM"
        identity = {"source": "device", "username": account_for(dev["device_id"]), "device_id": dev["device_id"],
                    "user": dev["user"], "department": dev["department"]}
        if dev.get("status") != "active" or not dev.get("managed"):
            return identity, 403, f"Thiết bị {dev['device_id']} đã bị thu hồi trên MDM"
        return identity, 0, ""

    def web_identity(self) -> tuple[dict | None, int, str]:
        """Web backend đã kiểm tra mật khẩu và gửi tài khoản đang đăng nhập trong X-Auth-User."""
        username = (self.headers.get("x-auth-user") or "").strip()
        if not username:
            return None, 401, "Thiếu X-Auth-User: web backend phải gửi tài khoản đã đăng nhập"
        row = user_row("username", username)
        if row is None:
            return None, 403, f"Tài khoản {username} không tồn tại"
        return {"source": "web", "username": row["username"], "device_id": None,
                "user": row["full_name"], "department": row["department"]}, 0, ""

    # ---------- main flow ----------
    def handle_request(self):
        started = time.monotonic()
        path = self.path.split("?", 1)[0]
        if path.startswith("/internal/"):
            return self.handle_internal(path)
        identity, code, why = self.identify()
        if code:
            ctx = self.request_context(path, route(path)[0], identity or {})
            return self.reject(code, "authentication_error" if code == 401 else "permission_error", why, ctx)
        self.handle_provider(path, identity, started)

    def handle_internal(self, path: str):
        """API nội bộ cho web backend (chỉ service token): model nào dùng được, không lộ key."""
        token = self.token()
        if self.command != "GET":
            return self.reply_json(405, {"error": "methodNotAllowed"})
        if not token or not self.is_service(hashlib.sha256(token.encode()).hexdigest(), load_json(DEVICES_FILE)):
            return self.reply_json(401, {"error": "serviceTokenRequired"})
        if path != "/internal/models":
            return self.reply_json(404, {"error": "notFound"})
        identity, code, why = self.web_identity()
        if code:
            return self.reply_json(code, {"error": why})
        try:
            models = self.web_models(identity["department"])
        except (OSError, ValueError, KeyError, TypeError) as error:  # models.json / policy.json hỏng
            print(f"[proxy] /internal/models lỗi cấu hình: {error}", flush=True)
            return self.reply_json(500, {"error": "modelConfigInvalid"})
        self.reply_json(200, {"models": models})

    def web_models(self, department: str) -> list[dict]:
        """Model của web cho một phòng ban. available: bên đó có key tổ chức (dry-run với key giả vẫn
        tính), phòng ban được gọi path chat của bên đó, và provider xác nhận model (dry-run: bỏ qua)."""
        config = load_models()
        policies = load_json(POLICY_FILE)
        policy = policies["departments"].get(department, policies["default"])
        usable = {name for name, p in PROVIDERS.items()
                  if p["key"].strip() and path_allowed(policy, WEB_CHAT_PATHS[name])}
        with ThreadPoolExecutor(max_workers=4) as executor:
            checks = {model: executor.submit(self.model_available, conf["provider"], model)
                      for model, conf in config["models"].items() if conf["provider"] in usable}
            return [{"id": model, "label": conf["label"], "provider": conf["provider"], "efforts": conf["efforts"],
                     "defaultEffort": config["defaultEffort"], "available": model in checks and checks[model].result()}
                    for model, conf in config["models"].items()]

    def request_context(self, path, provider, identity):
        return {"request_id": uuid.uuid4().hex[:12], "method": self.command, "path": path,
                "provider": provider, "client_ip": self.client_address[0], **identity}

    def handle_provider(self, path, identity, started):
        provider, upath = route(path)
        ctx = self.request_context(path, provider, identity)
        department = identity["department"]

        policies = load_json(POLICY_FILE)
        policy = policies["departments"].get(department, policies["default"])
        if not path_allowed(policy, path):
            return self.reject(403, "permission_error",
                               f"Phòng {department} không được gọi path {path}", ctx)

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
        streaming_web = identity["source"] == "web" and (body or {}).get("stream") is True
        self.forward(provider, upath, raw, ctx, started, streaming_web)

    def forward(self, provider: str, upath: str, raw: bytes, ctx: dict, started: float, streaming_web: bool):
        conf = PROVIDERS[provider]
        query = self.path[len(ctx["path"]):]
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP | CREDS}
        headers.update(provider_auth_headers(provider, conf["key"]))
        req = urllib.request.Request(conf["upstream"] + upath + query,
                                     data=raw if self.command == "POST" else None,
                                     headers=headers, method=self.command)
        with ExitStack() as resources:
            try:
                if streaming_web:
                    if peer_closed(self.connection):
                        raise ConnectionAbortedError()
                    target = urlsplit(req.full_url)
                    transport = (HTTPSConnection(target.hostname, target.port, timeout=600, context=TLS)
                                 if target.scheme == "https" else HTTPConnection(target.hostname, target.port, timeout=600))
                    resources.callback(transport.close)
                    transport.connect()
                    if peer_closed(self.connection):
                        raise ConnectionAbortedError()
                    resources.enter_context(stop_provider_on_disconnect(self.connection, transport.sock))
                    transport.request(req.method, req.selector, req.data, dict(req.header_items()))
                    resp = transport.getresponse()
                else:
                    resp = urllib.request.urlopen(req, context=TLS, timeout=600)
            except urllib.error.HTTPError as error:
                resp = error
            except Exception as error:
                if streaming_web and peer_closed(self.connection):
                    audit({**ctx, "action": "cancelled", "status": 499,
                           "latency_ms": int((time.monotonic() - started) * 1000)})
                else:
                    self.reject(502, "api_error", f"Không kết nối được upstream: {error}", ctx)
                return

            resources.enter_context(resp)
            audit({**ctx, "action": "forwarded", "status": resp.status,
                   "latency_ms": int((time.monotonic() - started) * 1000)})
            with suppress(OSError, HTTPException):
                self.send_response(resp.status)
                for k, v in resp.headers.items():
                    if k.lower() not in HOP:
                        self.send_header(k, v)
                self.end_headers()
                read = getattr(resp, "read1", resp.read)
                while chunk := read(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()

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


def main():
    for name, p in PROVIDERS.items():
        mode = "DRY-RUN (không gửi gì ra ngoài)" if p["dry_run"] else "LIVE -> " + p["upstream"]
        print(f"[proxy] {name:<9} {p['prefix']}/v1/...  {mode}", flush=True)
    print(f"[proxy] listening on http://{HOST}:{PORT}  audit log: {AUDIT_LOG}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
