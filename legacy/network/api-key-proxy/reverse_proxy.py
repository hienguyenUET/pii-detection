#!/usr/bin/env python3
"""Reverse proxy network: che dữ liệu nhạy cảm trước khi gọi Anthropic / OpenAI.

    cd network && uv run proxy

Không xác thực thiết bị/tài khoản. Mọi request dùng policy `default` của version đang kích hoạt.
Chỉ triển khai trong mạng tin cậy; mặc định nghe trên loopback. Credential của client bị bỏ,
proxy dùng key tổ chức trong .env; thiếu key thì DRY-RUN, không gọi provider.

Dictionary đọc catalog.json và các CSV trong network/data/ (PROXY_DATA_DIR).
Policy và rule có version trong Postgres (schema policy); lỗi policy/detection thì chặn request.
NER và OCR/VLM chạy ở service nội bộ. Audit và trace chỉ lưu request đã che;
trace vẫn có thể chứa dữ liệu policy cho phép và câu trả lời của provider.
Các API /internal/* của web cũ đã chuyển sang legacy và luôn trả 404.
"""
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from select import select
from threading import Event, Thread
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from envfile import ENV_FILE, load_env_file  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent  # network/

load_env_file(ENV_FILE)

# Import sau khi nạp .env: traces, detector, rules_loader, ner_client, images đọc biến môi trường ngay lúc import
# (PROXY_TRACE_DB, PROXY_DATA_DIR, PROXY_RULES_DIR, PROXY_NER_URL, PROXY_VISION_URL...). Import trước thì các biến chỉ đặt
# trong .env bị bỏ qua, ví dụ NER luôn tắt khi chạy local.
import images  # noqa: E402
import traces  # noqa: E402
import database  # noqa: E402
from detector import Detector, MaskSession  # noqa: E402
from policy_store import PolicyStore  # noqa: E402

MODELS_FILE = ROOT / "proxy" / "models.json"  # giới hạn ảnh theo model, đọc lại mỗi request
DATA_DIR = Path(os.environ.get("PROXY_DATA_DIR", ROOT / "data"))
DB = database.DB  # chỉ kho policy của network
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
CREDS = {"authorization", "x-api-key", "openai-organization", "openai-project", "x-auth-user", "x-conversation-id", "x-department"}
POLICY = PolicyStore(DB)  # schema policy trong Postgres (PROXY_DATABASE_URL / secrets/database.url)
DETECTOR = Detector(DATA_DIR, source=POLICY)  # dùng CsvRecords có sẵn, không phụ thuộc backend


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
        if self.path.split("?", 1)[0].startswith("/internal/"):
            return self.send_error(404)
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

    def send_sse(self, events: list[tuple[str | None, dict | str]]):
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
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
            return self.reply_json(404, {"error": "notFound"})
        self.start_trace()
        try:
            self.handle_provider(path, started)
        finally:
            self.finish_trace(started)

    def request_context(self, path, provider):
        return {"request_id": uuid.uuid4().hex[:12], "method": self.command, "path": path,
                "provider": provider, "client_ip": self.client_address[0], "source": "network",
                "department": "default"}

    def handle_provider(self, path, started):
        provider, upath = route(path)
        ctx = self.request_context(path, provider)
        department = "default"

        policy_span = self.begin("policy", department=department)
        try:
            # Một version cho cả request: policy phòng ban, ngưỡng và mọi lớp che (chữ lẫn ảnh).
            self.snapshot, policies = active_policy()
        except ValueError as e:  # kho policy hỏng / chưa có version -> không gửi gì (fail closed)
            return self.reject(500, "api_error", f"Policy masking lỗi, request bị chặn: {e}", ctx)
        policy = policies["default"]
        self.detection = policies.get("detection")  # ngưỡng ứng viên tên / NER, dùng chung mọi phòng
        ctx["policy_version"] = self.snapshot.version
        policy_span["attributes"].update(policy="default",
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

        streaming = (body or {}).get("stream") is True
        if PROVIDERS[provider]["dry_run"]:
            self.begin("dry_run", provider=provider)
            return self.dry_run(provider, upath, body or {}, ctx, started)
        self.forward(provider, upath, raw, ctx, started, streaming)

    def forward(self, provider: str, upath: str, raw: bytes, ctx: dict, started: float, streaming: bool):
        conf = PROVIDERS[provider]
        query = self.path[len(ctx["path"]):]
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP | CREDS}
        headers.update(provider_auth_headers(provider, conf["key"]))
        req = urllib.request.Request(conf["upstream"] + upath + query,
                                     data=raw if self.command == "POST" else None,
                                     headers=headers, method=self.command)
        self.trace["request"].update(upstream_url=req.full_url, upstream_headers=traces.redact_headers(headers.items()))
        self.begin("upstream", url=req.full_url, streaming=streaming)
        with ExitStack() as resources:
            try:
                if streaming:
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
                if streaming and peer_closed(self.connection):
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
                read = getattr(resp, "read1", resp.read)
                while chunk := read(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()

    # ---------- dry-run: không có key, trả lời giả cho thấy nội dung sẽ được gửi đi ----------
    def dry_run(self, provider: str, upath: str, body: dict, ctx: dict, started: float):
        self.audit({**ctx, "action": "dry_run", "status": 200,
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
        sys.exit(f"[proxy] không nạp được bộ từ điển che (data/catalog.json + CSV): {error}")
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
