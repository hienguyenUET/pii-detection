#!/usr/bin/env python3
"""Reverse proxy duy nhất được phép gọi Anthropic API và OpenAI API.

    cd network && uv run proxy     # key tổ chức trong network/.env; thiếu key bên nào -> bên đó DRY-RUN

Proxy là service riêng (thư mục network/), khởi tạo độc lập với backend (web API) và frontend.
Proxy chỉ đọc dữ liệu của backend: data/catalog.json (cột nào nhạy cảm) và mdm/devices.json, đường dẫn đặt bằng
PROXY_DATA_DIR / PROXY_DEVICES_FILE (mặc định ../backend/...), bảng accounts.users và schema company (khách hàng,
hợp đồng cho bộ từ điển che) trong Postgres (chỉ SELECT, database.py; role của proxy không đọc được lịch sử chat).

Đích được chọn theo path:
    /v1/...          -> Anthropic  (ANTHROPIC_BASE_URL / base_url của SDK anthropic = gốc proxy)
    /openai/v1/...   -> OpenAI     (base_url của SDK openai = <proxy>/openai/v1)
Phải tách prefix vì hai API trùng path (/v1/models).

Luồng xử lý mỗi request:
  1. Xác thực qua x-api-key hoặc Authorization: Bearer, một trong hai kiểu:
     - device token (MDM cấp cho laptop): phòng ban lấy từ mdm/devices.json, tài khoản từ
       accounts.users theo device_id. Máy bị MDM thu hồi (status != active) bị từ chối.
     - service token của web backend (mdm/devices.json "services") kèm X-Auth-User = tài khoản
       đã đăng nhập trên web: phòng ban lấy từ accounts.users. X-Conversation-Id (id hội thoại trong
       lịch sử chat web) chỉ được ghi vào audit / trace; cả hai header không gửi lên provider.
     Token OAuth của gói Claude cá nhân (sk-ant-oat...), API key riêng của Anthropic
     (sk-ant-api...) hoặc của OpenAI (sk-...) bị từ chối.
  2. Lấy policy của phòng ban (policy.json). Chỉ cho phép các path của phòng đó.
  3. Che dữ liệu nhạy cảm trong các trường hội thoại (MASK_FIELDS) theo policy của phòng
     ban (detector.py: dictionary, regex, ứng viên tên; NER khi đặt PROXY_NER_URL, NER lỗi thì
     chặn); gặp nhãn trong block_labels thì chặn cả request. Request có body gửi tới path
     không có trong MASK_FIELDS bị chặn, vì proxy không biết phải che chỗ nào.
     Ảnh base64 (cả ảnh trong lịch sử) được quét bằng OCR / VLM nội bộ khi đặt PROXY_VISION_URL (images.py):
     dòng chữ có dữ liệu phải che được phủ placeholder ngay trên ảnh; nhãn bị chặn, hoặc dữ liệu không định vị
     được trên ảnh -> chặn cả request; ảnh chưa kết luận được và các tệp khác theo allow_unscanned_files.
  4. Thay credential bằng API key của tổ chức (bên tương ứng) rồi chuyển tiếp
     (stream SSE trả về nguyên vẹn). Riêng luồng chat SSE của web backend, proxy gửi trước một
     event dept.masked chứa câu hỏi cuối đã che, để backend lưu lịch sử và hiện bản đã che.
  5. Ghi một dòng JSON vào logs/audit.jsonl: nguồn (device / web), tài khoản, máy nào,
     phòng nào, bên nào, che gì, bao nhiêu.
     Log không bao giờ chứa giá trị nhạy cảm gốc hay token.
  6. Ghi trace vào logs/traces.db (traces.py): header + body đã che của request, phản hồi đã trả cho
     client, các span và từng lần phát hiện (nhãn, phương pháp dictionary / regex / ner, rule).

GET /internal/models (chỉ service token, kèm X-Auth-User) trả danh sách model của web (models.json)
với cờ available do proxy quyết định: bên đó có key tổ chức, phòng ban của tài khoản được gọi path
chat của bên đó, và provider xác nhận model còn dùng được. Key không bao giờ rời proxy.
GET /internal/traces[/<request_id>] (service token, X-Auth-User là admin) trả trace cho trang Traces của web.
GET /internal/policy[?version=N] (admin) trả bộ policy masking (policy_store.py, có version) cho trang Policy;
GET /internal/departments (service token) trả danh sách phòng ban của version đang kích hoạt.
Policy phòng ban và mọi rule che (policy.json, regex / names / dictionary.json) nằm trong kho policy_store (schema policy, Postgres):
nạp lúc khởi động, giữ trong RAM, mỗi request dùng đúng một version cho mọi lớp (chữ lẫn ảnh) và ghi version vào
audit / trace.
Ngoài thư viện chuẩn chỉ dùng psycopg (Postgres).
"""
import hashlib
import json
import os
import re
import socket
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from select import select
from threading import Event, Thread
from urllib.parse import parse_qs, quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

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

# Import sau khi nạp .env: traces, detector, rules_loader, ner_client, images đọc biến môi trường ngay lúc import
# (PROXY_TRACE_DB, PROXY_DATA_DIR, PROXY_RULES_DIR, PROXY_NER_URL, PROXY_VISION_URL...). Import trước thì các biến chỉ đặt
# trong .env bị bỏ qua, ví dụ NER luôn tắt khi chạy local.
import images  # noqa: E402
import traces  # noqa: E402
import database  # noqa: E402
from company_records import CompanyRecords  # noqa: E402
from detector import Detector, MaskSession  # noqa: E402
from policy_store import PolicyStore  # noqa: E402
from rules_loader import DETECTION_DEFAULTS  # noqa: E402

MODELS_FILE = ROOT / "proxy" / "models.json"  # model của web, mức effort; đọc lại mỗi request
DATA_DIR = Path(os.environ.get("PROXY_DATA_DIR", BACKEND / "data"))  # catalog.json (chỉ đọc)
# Postgres: schema policy (ghi), accounts.users (chỉ đọc: phòng ban, quyền, tài khoản của máy), company (chỉ đọc:
# khách hàng / hợp đồng cho bộ từ điển che)
DB = database.DB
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
CREDS = {"authorization", "x-api-key", "openai-organization", "openai-project", "x-auth-user", "x-conversation-id"}
# Id hội thoại web (chat.conversations của backend) trong X-Conversation-Id: trace gom phiên theo id này.
CONVERSATION_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
# Path chat mà web backend gọi cho từng bên; phòng ban không được gọi path này thì model của bên đó bị tắt.
WEB_CHAT_PATHS = {"anthropic": "/v1/messages", "openai": "/openai/v1/responses"}
TRACE_ROUTE = re.compile(r"/internal/traces(?:/([0-9a-f]{12}|sessions|export))?")
INTERNAL_ROUTES = {"/internal/models", "/internal/policy", "/internal/departments"}

POLICY = PolicyStore(DB)  # schema policy trong Postgres (PROXY_DATABASE_URL / secrets/database.url)
DETECTOR = Detector(DATA_DIR, source=POLICY, records=CompanyRecords(DB))  # bản ghi: schema company


def active_policy():
    """(Snapshot, policy.json của version đó). Kho lỗi -> ValueError."""
    snapshot = DETECTOR.snapshot()
    return snapshot, snapshot.policy


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_models() -> dict:
    config = load_json(MODELS_FILE)
    default = config["defaultEffort"]
    for model, conf in config["models"].items():
        if conf["provider"] not in PROVIDERS or default not in conf["efforts"]:
            raise ValueError(f"models.json: {model} sai provider hoặc không hỗ trợ defaultEffort {default}")
        if "image" in conf:
            try:
                images.check_image_config(conf["image"])
            except ValueError as error:
                raise ValueError(f"models.json: {model}: {error}") from None
    return config


def image_config(provider: str, model) -> dict | None:
    """models.json "image" (kích thước ảnh model xử lý) của model trong body, None nếu model không có trong danh
    sách, thuộc provider khác hoặc không khai báo: ảnh không bị thu nhỏ."""
    conf = load_models()["models"].get(model) if isinstance(model, str) else None
    return conf.get("image") if conf and conf["provider"] == provider else None


def path_allowed(policy: dict, path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in policy.get("allowed_paths", []))


def provider_auth_headers(provider: str, key: str) -> dict[str, str]:
    if provider == "openai":
        return {"authorization": "Bearer " + key}
    return {"x-api-key": key}


def audit(entry: dict) -> dict:
    entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    AUDIT_LOG.parent.mkdir(exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    who = f"{entry.get('username') or '-'}@{entry.get('device_id') or entry.get('source', '-')}/{entry.get('department', '-')}"
    print(f"[proxy] {entry['action']:<9} {who:<24} {entry.get('path', '')} "
          f"masked={entry.get('masked', {})} {entry.get('reason', '')}", flush=True)
    return entry


class AccountsUnavailable(Exception):
    """Không đọc được accounts.users (Postgres lỗi / chưa dựng)."""


def user_row(column: str, value: str) -> dict | None:
    """Một dòng accounts.users theo username hoặc device_id, None nếu không có. Postgres lỗi -> AccountsUnavailable
    (không coi là "không có tài khoản")."""
    assert column in ("username", "device_id")
    try:
        with DB.connect() as con:
            return con.execute(f"SELECT username, full_name, department, role FROM accounts.users "
                               f"WHERE {column} = %s LIMIT 1", (value,)).fetchone()
    except (database.Error, RuntimeError) as error:
        print(f"[proxy] không đọc được accounts.users: {error}", flush=True)
        raise AccountsUnavailable from error


def account_for(device_id: str) -> str | None:
    """Tài khoản (accounts.users) gắn với máy này. Laptop xác thực bằng device token chứ không đăng nhập,
    nên đây là cách audit log biết prompt do tài khoản nào gửi. Chỉ để ghi log: lỗi DB thì None."""
    try:
        row = user_row("device_id", device_id)
    except AccountsUnavailable:
        return None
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


# Khối chứa tệp / ảnh / âm thanh: nội dung là base64, URL hoặc file id, detector không quét được.
UNSCANNED_TYPES = {"image", "document", "input_image", "input_file", "input_audio", "image_url", "file"}


def unscanned_files(obj) -> int:
    """Số khối tệp trong body (cả lịch sử) mà proxy gửi đi nguyên văn."""
    if isinstance(obj, list):
        return sum(map(unscanned_files, obj))
    if not isinstance(obj, dict) or obj.get("type") in MaskSession.SKIP_TYPES:
        return 0
    return (obj.get("type") in UNSCANNED_TYPES) + sum(map(unscanned_files, obj.values()))


def masked_question_event(body: dict) -> bytes | None:
    """Event SSE đầu luồng cho web backend: các khối chữ (đã che) của câu hỏi cuối trong body chat do backend
    dựng, messages (Anthropic) hoặc input (Responses), theo thứ tự. Nội dung là chuỗi thì chỉ có một khối."""
    items = body.get("messages") or body.get("input")
    last = items[-1] if isinstance(items, list) and items else None
    content = last.get("content") if isinstance(last, dict) and last.get("role") == "user" else None
    if isinstance(content, str):
        texts = [content]
    elif isinstance(content, list):
        texts = [block["text"] for block in content if isinstance(block, dict)
                 and block.get("type") in ("text", "input_text") and isinstance(block.get("text"), str)]
    else:
        return None
    event = {"type": "dept.masked", "texts": texts}
    return f"event: dept.masked\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


class Tee:
    """Bọc wfile: ghi cho client như cũ, đồng thời giữ tối đa `limit` byte đầu (dòng trạng thái, header,
    body) cho trace. Đây đúng là thứ client nhận được, kể cả event dept.masked và phản hồi dry-run / lỗi.
    Khi vượt `limit`, giữ thêm `tail` byte cuối để vẫn đọc được usage (token) ở cuối luồng SSE."""

    def __init__(self, raw, limit: int, tail: int = traces.TAIL):
        self.raw, self.limit, self.tail_limit = raw, limit, tail
        self.buffer, self.tail, self.size = bytearray(), bytearray(), 0

    def write(self, data) -> int:
        written = self.raw.write(data)
        if (room := self.limit - len(self.buffer)) > 0:
            self.buffer += bytes(data[:room])
        if self.size + len(data) > self.limit:
            self.tail += bytes(data[-self.tail_limit:])
            del self.tail[:-self.tail_limit]
        self.size += len(data)
        return written

    def usage(self, response: dict) -> dict:
        tail = self.tail.decode("utf-8", errors="replace") if response["truncated"] else ""
        return traces.usage_of(response["content_type"], response["body"], tail)

    def __getattr__(self, name):
        return getattr(self.raw, name)


def ms(seconds: float) -> float:
    return round(seconds * 1000, 1)


def layer_steps(at: float, stages, texts: int, ner: dict | None, candidates) -> list[dict]:
    """Bước con cho từng lớp của detector (dictionary, regex, ner, names) theo thứ tự chạy, bắt đầu từ `at`.

    Mỗi lớp chạy lần lượt trên từng đoạn chữ, nên thời gian của một lớp là tổng qua mọi đoạn và các bước được xếp
    nối nhau (aggregated: true), không phải thời điểm thật của từng lần chạy."""
    steps, ner = [], ner or {}
    for name, seconds, hits in stages:
        attributes = {"aggregated": True, "texts": texts}
        if name == "ner":  # NER chỉ trả span; giá trị được che ở bước names (gộp với ứng viên tên)
            attributes.update(model=ner.get("model"), requests=ner.get("texts", 0), cached=ner.get("cached", 0))
        else:
            attributes["hits"] = hits
        if name == "names":
            attributes["candidates"] = dict(candidates)
        steps.append({"name": name, "start": at, "end": at + seconds, "attributes": attributes})
        at += seconds
    return steps


def mask_steps(started: float, prepared: float, sess: MaskSession) -> list[dict]:
    """Bước con của span "mask" cho trace: nạp rule / từ điển, rồi từng lớp của detector (layer_steps)."""
    return [{"name": "prepare", "start": started, "end": prepared, "attributes": {}},
            *layer_steps(prepared, sess.stages, sess.texts, sess.ner_stats.as_dict(), sess.name_stats)]


def image_steps(started: float, scan: "images.ImageScan") -> list[dict]:
    """Bước con của span "images": thu nhỏ / chuẩn bị ảnh (resize), OCR, các lớp detector trên chữ OCR / VLM (có NER), VLM, che (/redact), kiểm tra
    lại ảnh đã che (_recheck: OCR + detector + NER). Cộng qua mọi ảnh, xếp nối nhau (aggregated: true); thứ tự chạy
    thật của một ảnh là resize -> OCR -> detector -> VLM -> detector -> redact -> recheck (-> redact cả dòng)."""
    steps, at = [], started

    def add(name: str, seconds: float, **attributes):
        nonlocal at
        steps.append({"name": name, "start": at, "end": at + seconds, "attributes": {"aggregated": True, **attributes}})
        at += seconds

    if scan.calls["resize"] or scan.seconds["resize"]:
        add("resize", scan.seconds["resize"], calls=scan.calls["resize"], resized=scan.resized)
    if scan.calls["ocr"] or scan.seconds["ocr"]:
        add("ocr", scan.seconds["ocr"], calls=scan.calls["ocr"], model=scan.models.get("ocr"))
    layers = scan.layers
    for step in layer_steps(at, layers.stages, layers.texts, layers.ner.as_dict(), layers.names):
        step["attributes"]["source"] = "image"
        steps.append(step)
        at = step["end"]
    if scan.calls["vlm"] or scan.seconds["vlm"]:
        add("vlm", scan.seconds["vlm"], calls=scan.calls["vlm"], model=scan.models.get("vlm"))
    if scan.calls["redact"] or scan.seconds["redact"]:
        add("redact", scan.seconds["redact"], calls=scan.calls["redact"], fallback=scan.reasons["word_fallback"])
    if scan.recheck_runs:
        rechecks = scan.rechecks
        detect = sum(seconds for name, seconds, _ in rechecks.stages if name != "ner")
        ner = rechecks.ner.as_dict() or {}
        add("recheck", scan.recheck_seconds, runs=scan.recheck_runs, failed=scan.reasons["word_fallback"],
            ocr_ms=ms(scan.seconds["recheck_ocr"]), detect_ms=ms(detect), texts=rechecks.texts,
            ner_ms=ner.get("ms", 0), ner_requests=ner.get("texts", 0), ner_cached=ner.get("cached", 0))
    return steps


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # đóng kết nối = hết body, đủ cho streaming SSE
    trace = None  # dict của request đang xử lý; None với /internal và HEAD
    detection = None  # "detection" của policy.json cho request đang xử lý
    snapshot = None  # bộ policy masking (rules_loader.Snapshot) của request đang xử lý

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

    def send_sse(self, events: list[tuple[str | None, dict | str]], prelude: bytes | None = None):
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        if prelude:
            self.wfile.write(prelude)
        for name, data in events:
            payload = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
            event = f"event: {name}\n" if name else ""
            self.wfile.write(f"{event}data: {payload}\n\n".encode())

    def audit(self, entry: dict) -> None:
        entry = audit(entry)
        if self.trace is not None:
            self.trace["entry"] = entry

    def reject(self, status: int, kind: str, reason: str, ctx: dict):
        self.audit({**ctx, "action": "rejected", "status": status, "reason": reason})
        if self.trace and self.trace["spans"]:
            self.trace["spans"][-1].update(status="error", error=reason)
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
        Danh tính: source (device / web), username, device_id, user, department, conversation_id (chỉ web)."""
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
                    "user": dev["user"], "department": dev["department"], "conversation_id": None}
        if dev.get("status") != "active" or not dev.get("managed"):
            return identity, 403, f"Thiết bị {dev['device_id']} đã bị thu hồi trên MDM"
        return identity, 0, ""

    def web_identity(self) -> tuple[dict | None, int, str]:
        """Web backend đã kiểm tra mật khẩu và gửi tài khoản đang đăng nhập trong X-Auth-User."""
        username = (self.headers.get("x-auth-user") or "").strip()
        if not username:
            return None, 401, "Thiếu X-Auth-User: web backend phải gửi tài khoản đã đăng nhập"
        try:
            row = user_row("username", username)
        except AccountsUnavailable:
            return None, 503, "Không đọc được tài khoản web (Postgres)"
        if row is None:
            return None, 403, f"Tài khoản {username} không tồn tại"
        conversation = (self.headers.get("x-conversation-id") or "").strip()
        return {"source": "web", "username": row["username"], "device_id": None,
                "user": row["full_name"], "department": row["department"],
                "conversation_id": conversation if CONVERSATION_ID.fullmatch(conversation) else None}, 0, ""

    # ---------- trace ----------
    def begin(self, name: str, **attributes) -> dict:
        """Mở span kế tiếp của trace. Các bước của proxy chạy nối tiếp nên span trước tự đóng."""
        now = time.monotonic()
        spans = self.trace["spans"]
        if spans and spans[-1]["end"] is None:
            spans[-1]["end"] = now
        span = {"name": name, "start": now, "end": None, "status": "ok", "attributes": attributes}
        spans.append(span)
        return span

    def start_trace(self):
        self.trace = {"spans": [], "findings": [], "entry": None, "body": None, "body_note": None,
                      "request": {"method": self.command, "url": self.path,
                                  "headers": traces.redact_headers(self.headers.items())}}
        self.wfile = Tee(self.wfile, traces.MAX_BODY + 64 * 1024)

    def trace_unsent(self, original: dict, fields, blocked=()):
        """Request bị chặn sau khi quét: không gửi gì đi, lưu bản che hết mọi nhãn (kể cả allow_labels)."""
        self.trace["blocked_labels"] = list(blocked)
        for finding in self.trace["findings"]:
            finding["blocked"] = finding["label"] in blocked
        try:
            self.trace["body"] = DETECTOR.session(detection=self.detection,
                                                  snapshot=self.snapshot).mask_fields(original, fields)
        except Exception:  # không che được thì không lưu body
            self.trace["body"] = None
        self.trace["body_note"] = "unsent"

    def finish_trace(self, started: float):
        trace, end = self.trace, time.monotonic()
        entry = trace["entry"]
        if entry is None:
            return
        try:
            body, truncated = traces.body_text(trace["body"])
            spans = [{"name": "proxy", "start_ms": 0, "duration_ms": ms(end - started), "depth": 0,
                      "status": "error" if entry["action"] in ("rejected", "cancelled") else "ok",
                      "attributes": {"action": entry["action"], "status": entry.get("status"),
                                     "source": entry.get("source"), "provider": entry.get("provider")}}]
            for span in trace["spans"]:
                spans.append({"name": span["name"], "start_ms": ms(span["start"] - started),
                              "duration_ms": ms((span["end"] or end) - span["start"]), "depth": 1,
                              "status": span["status"], "error": span.get("error"),
                              "attributes": span["attributes"]})
                spans += [{"name": child["name"], "start_ms": ms(child["start"] - started),
                           "duration_ms": ms(child["end"] - child["start"]), "depth": 2, "status": "ok",
                           "error": None, "attributes": child["attributes"]} for child in span.get("children", ())]
            tee = self.wfile
            response = traces.split_response(bytes(tee.buffer), tee.size) if isinstance(tee, Tee) else None
            traces.record({
                "entry": entry, "duration_ms": ms(end - started), "spans": spans,
                "findings": trace["findings"], "blocked_labels": trace.get("blocked_labels"),
                "policy": trace.get("policy"), "unscanned_files": entry.get("unscanned_files", 0),
                "preview": entry.get("prompt_preview") or last_user_text(trace["body"] or {}),
                "request": {**trace["request"], "body": body, "body_truncated": truncated,
                            "body_note": trace["body_note"]},
                "response": response,
                "usage": tee.usage(response) if response else None,
            })
        except Exception as error:  # trace hỏng không được làm hỏng request
            print(f"[proxy] không ghi được trace {entry.get('request_id')}: {error}", flush=True)

    # ---------- main flow ----------
    def handle_request(self):
        started = time.monotonic()
        path = self.path.split("?", 1)[0]
        if path.startswith("/internal/"):
            return self.handle_internal(path)
        self.start_trace()
        try:
            self.begin("authenticate")
            identity, code, why = self.identify()
            if code:
                ctx = self.request_context(path, route(path)[0], identity or {})
                return self.reject(code, "authentication_error" if code == 401 else "permission_error", why, ctx)
            self.trace["spans"][-1]["attributes"].update(
                source=identity["source"], username=identity["username"], device_id=identity["device_id"])
            self.handle_provider(path, identity, started)
        finally:
            self.finish_trace(started)

    def handle_internal(self, path: str):
        """API nội bộ cho web backend (chỉ service token): model nào dùng được, trace cho admin. Không lộ key."""
        token = self.token()
        if self.command != "GET":
            return self.reply_json(405, {"error": "methodNotAllowed"})
        if not token or not self.is_service(hashlib.sha256(token.encode()).hexdigest(), load_json(DEVICES_FILE)):
            return self.reply_json(401, {"error": "serviceTokenRequired"})
        if path not in INTERNAL_ROUTES and not TRACE_ROUTE.fullmatch(path):
            return self.reply_json(404, {"error": "notFound"})
        if path == "/internal/departments":  # backend cần khi tạo / sửa tài khoản; không cần X-Auth-User
            try:
                return self.reply_json(200, {"departments": list(active_policy()[1]["departments"]),
                                             "version": active_policy()[0].version})
            except ValueError as error:
                print(f"[proxy] /internal/departments: {error}", flush=True)
                return self.reply_json(503, {"error": "serviceUnavailable"})
        identity, code, why = self.web_identity()
        if code:
            return self.reply_json(code, {"error": why})
        if path == "/internal/policy":
            return self.handle_policy(identity["username"])
        if path != "/internal/models":
            return self.handle_traces(path, identity["username"])
        try:
            models = self.web_models(identity["department"])
        except (OSError, ValueError, KeyError, TypeError) as error:  # models.json / policy.json hỏng
            print(f"[proxy] /internal/models lỗi cấu hình: {error}", flush=True)
            return self.reply_json(500, {"error": "modelConfigInvalid"})
        self.reply_json(200, {"models": models})

    def handle_traces(self, path: str, username: str):
        """Trace của mọi request qua proxy: chỉ tài khoản admin (kiểm tra lại ở đây, không chỉ ở backend)."""
        try:
            row = user_row("username", username)
        except AccountsUnavailable:
            return self.reply_json(503, {"error": "serviceUnavailable"})
        if row is None or row["role"] != "admin":
            return self.reply_json(403, {"error": "forbidden"})
        target = TRACE_ROUTE.fullmatch(path)[1]
        params = {k: v[-1] for k, v in parse_qs(urlsplit(self.path).query).items()}
        if target in (None, "sessions"):
            # Bộ lọc phòng ban luôn có đủ các phòng trong policy.json, kể cả phòng chưa có request nào.
            try:
                departments = list(active_policy()[1]["departments"])
            except (OSError, ValueError, KeyError, TypeError) as error:
                print(f"[proxy] /internal/traces lỗi cấu hình: {error}", flush=True)
                return self.reply_json(500, {"error": "serviceUnavailable"})
        try:
            if target in (None, "sessions"):
                found = (traces.search if target is None else traces.sessions)(params)
                found["facets"]["departments"] = departments
                return self.reply_json(200, found)
            if target == "export":
                return self.reply_json(200, traces.export(params))
            found = traces.get(target)
        except ValueError:
            return self.reply_json(400, {"error": "invalidRequest"})
        except sqlite3.Error as error:
            print(f"[proxy] không đọc được trace: {error}", flush=True)
            return self.reply_json(503, {"error": "serviceUnavailable"})
        if found is None:
            return self.reply_json(404, {"error": "notFound"})
        self.reply_json(200, {"trace": found})

    def handle_policy(self, username: str):
        """Bộ policy masking cho trang Policy (chỉ admin: dictionary.json có thể chứa từ khoá nhạy cảm). ?version=N
        xem một version cũ; mặc định version đang kích hoạt. Kèm danh sách version và lịch sử kích hoạt."""
        try:
            row = user_row("username", username)
        except AccountsUnavailable:
            return self.reply_json(503, {"error": "serviceUnavailable"})
        if row is None or row["role"] != "admin":
            return self.reply_json(403, {"error": "forbidden"})
        raw = parse_qs(urlsplit(self.path).query).get("version", [None])[-1]
        if raw is not None and not re.fullmatch(r"[1-9][0-9]{0,8}", raw):
            return self.reply_json(400, {"error": "invalidRequest"})
        try:
            item = POLICY.get(int(raw) if raw else None)
            versions, events = POLICY.versions(), POLICY.events()
            try:
                loaded = DETECTOR.snapshot().version  # version proxy đang dùng (đã nạp vào RAM)
            except ValueError:
                loaded = None
        except (ValueError, RuntimeError, database.Error) as error:
            print(f"[proxy] /internal/policy: {error}", flush=True)
            return self.reply_json(503, {"error": "serviceUnavailable"})
        if item is None:
            return self.reply_json(404, {"error": "notFound"})
        self.reply_json(200, {"policy": item, "versions": versions, "events": events, "loaded_version": loaded,
                              "detection_defaults": dict(DETECTION_DEFAULTS)})

    def web_models(self, department: str) -> list[dict]:
        """Model của web cho một phòng ban. available: bên đó có key tổ chức (dry-run với key giả vẫn
        tính), phòng ban được gọi path chat của bên đó, và provider xác nhận model (dry-run: bỏ qua)."""
        config = load_models()
        policies = active_policy()[1]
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

        policy_span = self.begin("policy", department=department)
        try:
            # Một version cho cả request: policy phòng ban, ngưỡng và mọi lớp che (chữ lẫn ảnh).
            self.snapshot, policies = active_policy()
        except ValueError as e:  # kho policy hỏng / chưa có version -> không gửi gì (fail closed)
            return self.reject(500, "api_error", f"Policy masking lỗi, request bị chặn: {e}", ctx)
        policy = policies["departments"].get(department, policies["default"])
        self.detection = policies.get("detection")  # ngưỡng ứng viên tên / NER, dùng chung mọi phòng
        ctx["policy_version"] = self.snapshot.version
        policy_span["attributes"].update(policy=department if department in policies["departments"] else "default",
                                         version=self.snapshot.version)
        self.trace["policy"] = {key: policy.get(key) for key in ("allow_labels", "block_labels",
                                                                 "allow_unscanned_files")}
        self.trace["policy"].update(version=self.snapshot.version, sha256=self.snapshot.sha256)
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
            mask_span = self.begin("mask", fields=list(fields))
            try:
                sess = DETECTOR.session(policy.get("allow_labels", []), self.detection, snapshot=self.snapshot)
                prepared = time.monotonic()
                original, body = body, sess.mask_fields(body, fields)
            except Exception as e:  # lỗi khi che -> không gửi đi (fail closed)
                return self.reject(500, "api_error", f"Lỗi detection, request bị chặn: {e}", ctx)
            mask_span["children"] = mask_steps(mask_span["start"], prepared, sess)
            masked, allowed = dict(sess.masked), dict(sess.allowed)
            self.trace["findings"] = sess.findings
            methods = Counter()
            for finding in self.trace["findings"]:
                methods[finding["method"]] += finding["count"]
            mask_span["attributes"].update(masked=masked, allowed=allowed, methods=dict(methods),
                                           name_candidates=dict(sess.name_stats), ner=sess.ner_stats.as_dict())
            files = sum(unscanned_files(body.get(field)) for field in fields)
            blocked = sorted((set(masked) | set(allowed)) & set(policy.get("block_labels", [])))
            if blocked:
                ctx.update(masked=masked)
                self.trace_unsent(original, fields, blocked)
                return self.reject(403, "permission_error",
                                   f"Phòng {department} không được gửi dữ liệu loại {', '.join(blocked)}", ctx)
            allow_files = policy.get("allow_unscanned_files") is True  # thiếu khoá = chặn (fail closed)
            found = ([image for field in fields for image in images.image_blocks(body.get(field), field)]
                     if images.VISION.enabled else [])
            # Còn PDF / tệp khác mà phòng không được gửi thì request đã đủ căn cứ chặn: không quét ảnh.
            if found and (allow_files or len(found) == files):
                image_span = self.begin("images", images=len(found))
                try:
                    sizes = image_config(provider, body.get("model"))
                except Exception as e:  # models.json lỗi: không biết thu nhỏ thế nào -> không gửi (fail closed)
                    ctx.update(masked=masked)
                    return self.reject(500, "api_error", f"models.json lỗi, request có ảnh bị chặn: {e}", ctx)
                try:
                    # Cùng session với phần chữ: cùng giá trị -> cùng placeholder trong chữ và trên ảnh.
                    scan = images.ImageScan(sess, policy.get("block_labels", []))
                    for image_path, data, block in found:
                        status, replaced = scan.check(image_path, data, images.image_limits(sizes, block))
                        if status == "blocked":
                            break  # một ảnh bị chặn là cả request bị chặn: không quét / gọi VLM thêm
                        if replaced is not None:  # ảnh đã che hoặc đã thu nhỏ: gửi đúng ảnh đã quét
                            images.replace_image(block, replaced)
                except Exception as e:  # lỗi detector trên chữ của ảnh -> không gửi đi (fail closed)
                    ctx.update(masked=masked)
                    return self.reject(500, "api_error", f"Lỗi detection trên ảnh, request bị chặn: {e}", ctx)
                summary = scan.summary()
                image_span["attributes"].update(summary)
                image_span["children"] = image_steps(image_span["start"], scan)
                masked, allowed = dict(sess.masked), dict(sess.allowed)  # gồm cả dữ liệu che / cho qua trên ảnh
                self.trace["findings"] = sess.findings
                ctx.update(images=summary)
                if scan.blocked:
                    ctx.update(masked=masked)
                    labels = sorted(scan.blocked_labels | scan.unmaskable)
                    self.trace_unsent(original, fields, labels)
                    why = (f"phòng {department} không được gửi dữ liệu loại {', '.join(sorted(scan.blocked_labels))}"
                           if scan.blocked_labels else
                           f"có dữ liệu loại {', '.join(sorted(scan.unmaskable))} mà proxy không xác định được vị trí "
                           "để che trên ảnh")
                    return self.reject(403, "permission_error", f"Ảnh đính kèm bị chặn: {why}", ctx)
                files -= scan.results["clean"] + scan.results["masked"]
            if files and not allow_files:
                ctx.update(masked=masked, unscanned_files=files)
                self.trace_unsent(original, fields)
                return self.reject(403, "permission_error",
                                   f"Phòng {department} không được gửi ảnh / tệp mà proxy không quét được", ctx)
            ctx.update(unscanned_files=files)
            mask_span["attributes"]["unscanned_files"] = files
            self.trace["body"] = body
            raw = json.dumps(body, ensure_ascii=False).encode()
        ctx.update(model=(body or {}).get("model"), masked=masked, allowed_unmasked=allowed,
                   prompt_preview=last_user_text(body or {}))

        streaming_web = identity["source"] == "web" and (body or {}).get("stream") is True
        prelude = masked_question_event(body) if streaming_web else None
        if PROVIDERS[provider]["dry_run"]:
            self.begin("dry_run", provider=provider)
            return self.dry_run(provider, upath, body or {}, ctx, started, prelude)
        self.forward(provider, upath, raw, ctx, started, streaming_web, prelude)

    def forward(self, provider: str, upath: str, raw: bytes, ctx: dict, started: float, streaming_web: bool,
                prelude: bytes | None = None):
        conf = PROVIDERS[provider]
        query = self.path[len(ctx["path"]):]
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP | CREDS}
        headers.update(provider_auth_headers(provider, conf["key"]))
        req = urllib.request.Request(conf["upstream"] + upath + query,
                                     data=raw if self.command == "POST" else None,
                                     headers=headers, method=self.command)
        self.trace["request"].update(upstream_url=req.full_url, upstream_headers=traces.redact_headers(headers.items()))
        self.begin("upstream", url=req.full_url, streaming=streaming_web)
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
                    self.audit({**ctx, "action": "cancelled", "status": 499,
                                "latency_ms": int((time.monotonic() - started) * 1000)})
                else:
                    self.reject(502, "api_error", f"Không kết nối được upstream: {error}", ctx)
                return

            resources.enter_context(resp)
            self.audit({**ctx, "action": "forwarded", "status": resp.status,
                        "latency_ms": int((time.monotonic() - started) * 1000)})
            self.begin("response", status=resp.status, content_type=resp.headers.get("content-type"))
            with suppress(OSError, HTTPException):
                self.send_response(resp.status)
                for k, v in resp.headers.items():
                    if k.lower() not in HOP:
                        self.send_header(k, v)
                self.end_headers()
                if prelude and resp.status == 200 and resp.headers.get_content_type() == "text/event-stream":
                    self.wfile.write(prelude)
                read = getattr(resp, "read1", resp.read)
                while chunk := read(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()

    # ---------- dry-run: không có key, trả lời giả cho thấy nội dung sẽ được gửi đi ----------
    def dry_run(self, provider: str, upath: str, body: dict, ctx: dict, started: float, prelude: bytes | None = None):
        self.audit({**ctx, "action": "dry_run", "status": 200,
                    "latency_ms": int((time.monotonic() - started) * 1000)})
        text = (f"[DRY-RUN] Proxy đã che {sum(ctx['masked'].values())} giá trị {ctx['masked']}. "
                f"Đây là câu hỏi cuối cùng sẽ được gửi lên {provider}:\n\n{last_user_text(body, 4000)}")
        if provider == "openai":
            return self.dry_run_openai(upath, body, ctx, text, prelude)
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
        ], prelude)

    def dry_run_openai(self, upath: str, body: dict, ctx: dict, text: str, prelude: bytes | None = None):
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
            ], prelude)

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
                       for i, (name, data) in enumerate(events)], prelude)


def load_policy() -> None:
    """Lúc khởi động: kho trống -> import proxy/policy.json + proxy/rules/ thành version 1; rồi nạp version đang kích
    hoạt vào RAM. Không nạp được -> dừng (không chạy với policy thiếu)."""
    try:
        created = POLICY.bootstrap()
        snapshot = DETECTOR.snapshot()
        where = POLICY.describe()
    except (ValueError, OSError, RuntimeError, database.Error) as error:
        sys.exit(f"[proxy] không nạp được policy masking (Postgres, schema policy): {error}")
    try:
        DETECTOR.dictionary(snapshot)
    except (ValueError, OSError, RuntimeError, database.Error) as error:
        sys.exit(f"[proxy] không nạp được bộ từ điển che (Postgres schema company + data/catalog.json): {error}")
    if created:
        print(f"[proxy] kho policy trống: đã nạp policy.json + rules/ thành v{created}", flush=True)
    print(f"[proxy] policy masking v{snapshot.version} ({snapshot.sha256[:12]}) từ {where}", flush=True)


def main():
    load_policy()
    for name, p in PROVIDERS.items():
        mode = "DRY-RUN (không gửi gì ra ngoài)" if p["dry_run"] else "LIVE -> " + p["upstream"]
        print(f"[proxy] {name:<9} {p['prefix']}/v1/...  {mode}", flush=True)
    print(f"[proxy] listening on http://{HOST}:{PORT}  audit log: {AUDIT_LOG}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
