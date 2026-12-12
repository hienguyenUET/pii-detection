"""Trace từng request đi qua proxy cho trang Traces (chỉ admin) của web.

Mỗi request tới provider (kể cả bị chặn) là một trace trong logs/traces.db (PROXY_TRACE_DB):
header + body của request và response, các span (xác thực, policy, che, upstream, stream),
các lần phát hiện dữ liệu nhạy cảm (nhãn, phương pháp dictionary / regex / ner, rule, placeholder)
và số token vào / ra / cache đọc từ usage trong phản hồi của provider (JSON hoặc SSE).
Giữ schema và các hàm đọc trace cũ để tương thích dữ liệu đã lưu; các trường danh tính/hội thoại
không được điền cho request network mới. Không dùng session để xác định thiết bị/người gửi.

Không bao giờ lưu:
  - token, key, cookie: header nhạy cảm thay bằng "***" (redact_headers);
  - body gốc chưa che: chỉ lưu body đã che, đúng thứ đã (hoặc sẽ) gửi lên provider. Request bị chặn
    sau khi quét thì lưu bản che hết mọi nhãn (bỏ qua allow_labels), vì không có gì được gửi đi;
  - giá trị gốc trong findings (chỉ có placeholder và khoá bản ghi).
Base64 của ảnh / tệp được rút gọn, body dài quá MAX_BODY bị cắt (truncated); usage ở cuối luồng
vẫn đọc được nhờ phần đuôi (TAIL byte cuối) của phản hồi.

Giữ PROXY_TRACE_KEEP trace mới nhất (mặc định 2000, 0 = tắt trace). Lỗi khi ghi trace không bao giờ làm hỏng request.

Cùng lúc ghi trace, proxy cộng số liệu của request vào bảng `metrics` (theo giờ, version policy, endpoint, kết quả,
bước đã chặn, ứng dụng, model) cho trang Monitoring (docs/design/2026-12-11-admin-monitoring.md). Bảng này chỉ có số và
tên (nhãn, rule, service, model), không có body, giá trị hay placeholder, và KHÔNG tự xoá: xoá bằng tay khi cần
(DELETE FROM metrics WHERE hour < '...'). Bảng `traces` có thêm người gửi: ứng dụng (đoán từ User-Agent) và IP của máy.

Bảng `hosts_seen` (docs/design/2026-12-11-api-history-all-traffic.md) gom traffic KHÔNG giải mã cho Traces › Traffic:
kết nối HTTPS đi tunnel (chỉ biết host, cổng), request HTTP thường (thêm method, path đã chuẩn hoá, bỏ query) và CONNECT
bị từ chối; kèm IP máy và ứng dụng. Không có header, body hay query. Giữ PROXY_HOSTS_SEEN_KEEP dòng (mặc định 5000).
Đọc bằng các hàm activity/search/get/export của module này hoặc mở SQLite cục bộ; không mở API HTTP quản trị.
Chỉ dùng thư viện chuẩn.
"""
import base64
import json
import os
import re
import sqlite3
import threading
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # network/
TRACE_DB = Path(os.environ.get("PROXY_TRACE_DB", ROOT / "logs" / "traces.db"))
KEEP = int(os.environ.get("PROXY_TRACE_KEEP", "2000"))
MAX_BODY = 512 * 1024
TAIL = 64 * 1024  # đuôi phản hồi giữ riêng để đọc usage khi body bị cắt
SECRET_HEADERS = {"authorization", "x-api-key", "proxy-authorization", "cookie", "set-cookie", "chatgpt-account-id",
                  "openai-organization", "openai-project", "x-csrf-token", "x-xsrf-token"}
SECRET_PARTS = ("key", "token", "secret", "auth", "cookie", "session", "signature", "password")  # tên header chứa chuỗi này
BLOB_KEYS = {"data", "file_data"}
METHODS = ("dictionary", "regex", "ner")
ACTIONS = ("forwarded", "dry_run", "rejected", "cancelled", "upstream_error")  # dry_run: trace cũ
OUTCOMES = ("clean", "detected", "rejected", "blocked")  # thứ tự chồng cột của biểu đồ request
RANGES = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7), "30d": timedelta(days=30)}
BUCKETS = (60, 300, 900, 1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400, 7 * 86400)
MAX_BUCKETS = 36
TOP_GROUPS = 8  # biểu đồ token theo nhóm: còn lại gộp vào "khác"
SESSION_GAP = timedelta(minutes=30)
MAX_SESSIONS = 200
EXPORT_MAX = 200
VERSION = 8  # PRAGMA user_version: tăng khi thêm cột (ADDED_COLUMNS) hoặc cột tính từ detail đổi cách tính
# 8: kết quả failed tách thành error (lỗi upstream) và cancelled (client huỷ); migrate() tách dòng metrics cũ.
TOKEN_KEYS = ("input", "output", "cache_read", "cache_write")
HOSTS_KEEP = int(os.environ.get("PROXY_HOSTS_SEEN_KEEP", "5000"))
HOST_KINDS = ("tunnel", "http", "refused")
HOSTS_FLUSH_EVERY = 5.0
HOSTS_MAX_PENDING = 2000  # số dòng khác nhau giữ trong RAM giữa hai lần ghi
# PROXY_HOSTS_SEEN_DETAIL=1: request HTTP thường tới host chưa khai báo được ghi từng request (bảng http_seen) thay vì
# gộp vào hosts_seen (docs/design/2026-12-12-trace-filters-capture.md mục 4.2). Tắt mặc định. Tunnel luôn gộp.
HOSTS_DETAIL = os.environ.get("PROXY_HOSTS_SEEN_DETAIL", "").strip() == "1"
CAPTURES = ("forward", "reverse")  # cách request tới proxy: HTTP(S) proxy (forward) hoặc base URL (reverse)

SCHEMA = """CREATE TABLE IF NOT EXISTS traces (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    id          TEXT NOT NULL UNIQUE,      -- request_id, trùng audit.jsonl
    ts          TEXT NOT NULL,
    method      TEXT, path TEXT, provider TEXT, source TEXT, username TEXT, device_id TEXT,
    user        TEXT, department TEXT, model TEXT,
    conversation_id TEXT,                   -- hội thoại web (X-Conversation-Id); NULL với laptop
    action      TEXT, status INTEGER, reason TEXT, duration_ms REAL,
    endpoint    TEXT,                       -- id dòng của bảng endpoint khớp request (NULL: không khớp / bản cũ)
    policy_version INTEGER,                 -- version policy đã dùng (NULL: chặn trước khi đọc policy)
    blocked_by  TEXT NOT NULL DEFAULT '',   -- bước đã chặn (inspection.BLOCKED_BY), '' nếu không chặn
    services    TEXT NOT NULL DEFAULT '',   -- ,dictionary,ner,ocr, các service đã tìm thấy dữ liệu
    client_app  TEXT NOT NULL DEFAULT '',   -- ứng dụng gửi (claude-code, codex, browser...), đoán từ User-Agent
    client_addr TEXT NOT NULL DEFAULT '',   -- IP của máy gửi (chỉ admin xem)
    capture     TEXT NOT NULL DEFAULT '',   -- forward / reverse ('' = trace trước VERSION 7, là forward)
    masked      INTEGER NOT NULL DEFAULT 0, -- số giá trị đã che
    allowed     INTEGER NOT NULL DEFAULT 0, -- số giá trị phát hiện nhưng policy cho gửi nguyên văn
    blocked     TEXT NOT NULL DEFAULT '',   -- ,NHÃN, các nhãn làm request bị chặn
    methods     TEXT NOT NULL DEFAULT '',   -- ,dictionary,regex, phương pháp đã phát hiện
    labels      TEXT NOT NULL DEFAULT '',   -- ,EMAIL,PHONE,
    preview     TEXT NOT NULL DEFAULT '',   -- câu hỏi cuối, đã che
    input_tokens  INTEGER,                  -- NULL: phản hồi không có usage (bị từ chối, lỗi...)
    output_tokens INTEGER,
    cache_read_tokens  INTEGER,             -- phần token vào đọc từ cache (đã tính trong input_tokens)
    cache_write_tokens INTEGER,             -- phần token vào ghi vào cache (Anthropic)
    detections  TEXT NOT NULL DEFAULT '{}', -- JSON {"phương pháp:NHÃN:rule": số lần} cho biểu đồ
    detail      TEXT NOT NULL               -- JSON: request, response, spans, findings, policy
)"""
SUMMARY = ("id, ts, method, path, provider, source, username, device_id, user, department, model, conversation_id, "
           "action, status, endpoint, policy_version, blocked_by, services, client_app, client_addr, "
           "reason, duration_ms, masked, allowed, blocked, methods, labels, preview, input_tokens, output_tokens, "
           "cache_read_tokens, cache_write_tokens, capture")
ADDED_COLUMNS = {"input_tokens": "INTEGER", "output_tokens": "INTEGER", "cache_read_tokens": "INTEGER",
                 "cache_write_tokens": "INTEGER", "detections": "TEXT NOT NULL DEFAULT '{}'",
                 "conversation_id": "TEXT", "endpoint": "TEXT", "policy_version": "INTEGER",
                 "blocked_by": "TEXT NOT NULL DEFAULT ''", "services": "TEXT NOT NULL DEFAULT ''",
                 "client_app": "TEXT NOT NULL DEFAULT ''", "client_addr": "TEXT NOT NULL DEFAULT ''",
                 "capture": "TEXT NOT NULL DEFAULT ''"}
TOKEN_COLUMNS = dict(zip(TOKEN_KEYS, ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")))

# --- service, kết quả, độ trễ, luồng (cho Traces và Monitoring) ------------------------------------------------------
# Service tìm thấy dữ liệu: lớp detector trên chữ của body (key: rule theo khoá JSON), hoặc OCR / VLM với chữ đọc từ ảnh.
SERVICES = ("dictionary", "regex", "names", "ner", "key", "ocr", "vlm")
# passed: gửi đi, không che gì; filtered: đã che rồi gửi; blocked: không gửi; error: lỗi upstream; cancelled: client
# huỷ. Bản trước gộp hai loại cuối thành failed: link cũ result=failed vẫn lọc được (RESULT_SQL), metrics cũ được tách.
RESULTS = ("passed", "filtered", "blocked", "error", "cancelled")
FAILED_RESULTS = ("error", "cancelled")
BLOCKED_BY = ("endpoint", "label", "keyword", "key", "image", "file", "format", "policy_error", "detection_error",
              "ner_error", "vision_error", "inspector_error", "proxy_error")  # như inspection.BLOCKED_BY (module này không import nó)
# Các bước đo độ trễ: tổng, inspector, các span của inspector, lớp detector, ảnh, provider.
STEPS = ("total", "inspect", "policy", "mask", "dictionary", "regex", "ner", "names", "images", "resize", "ocr",
         "image_detect", "vlm", "redact", "recheck", "upstream")
LATENCY_BOUNDS = (1, 2, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000, 60000, 120000, 600000)  # ms
# Nút của đồ thị luồng một request, theo thứ tự đi qua.
FLOW_NODES = ("client", "proxy", "inspector", "endpoint", "dictionary", "regex", "names", "ner", "resize", "ocr",
              "image_detect", "vlm", "redact", "recheck", "provider", "result")
METRIC_KEYS = ("hour", "policy_version", "endpoint", "result", "blocked_by", "client_app", "model")
METRIC_SUMS = ("requests", "masked", "allowed", "input_tokens", "output_tokens", "cache_read_tokens",
               "cache_write_tokens", "requests_with_usage", "duration_ms")
METRICS_SCHEMA = """CREATE TABLE IF NOT EXISTS metrics (
    hour        TEXT NOT NULL,              -- đầu giờ UTC, ISO 8601
    policy_version INTEGER NOT NULL,        -- 0: không rõ (chặn trước khi đọc policy)
    endpoint    TEXT NOT NULL,              -- '' = không khớp dòng nào
    result      TEXT NOT NULL,              -- passed / filtered / blocked / error / cancelled
    blocked_by  TEXT NOT NULL,
    client_app  TEXT NOT NULL,
    model       TEXT NOT NULL,
    requests    INTEGER NOT NULL DEFAULT 0,
    masked      INTEGER NOT NULL DEFAULT 0,
    allowed     INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    requests_with_usage INTEGER NOT NULL DEFAULT 0,
    duration_ms REAL NOT NULL DEFAULT 0,
    data        TEXT NOT NULL DEFAULT '{}', -- JSON: service, nhãn, rule, độ trễ, luồng, model (không có chữ của body)
    PRIMARY KEY (hour, policy_version, endpoint, result, blocked_by, client_app, model)
)"""


HOSTS_KEYS = ("kind", "host", "port", "method", "path", "client_addr", "client_app")
HOSTS_SCHEMA = """CREATE TABLE IF NOT EXISTS hosts_seen (
    kind        TEXT NOT NULL,              -- tunnel (HTTPS không giải mã) / http (HTTP thường) / refused (CONNECT bị từ chối)
    host        TEXT NOT NULL,
    port        INTEGER NOT NULL,
    method      TEXT NOT NULL DEFAULT '',   -- chỉ http
    path        TEXT NOT NULL DEFAULT '',   -- chỉ http: đã chuẩn hoá ({id}), không có query
    client_addr TEXT NOT NULL DEFAULT '',   -- IP của máy gửi (chỉ admin xem)
    client_app  TEXT NOT NULL DEFAULT '',   -- ứng dụng, đoán từ User-Agent
    count       INTEGER NOT NULL DEFAULT 0, -- số kết nối (tunnel, refused) hoặc số request (http)
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (kind, host, port, method, path, client_addr, client_app)
)"""
HTTP_SEEN_KEYS = ("ts", "host", "port", "method", "path", "client_addr", "client_app")
HTTP_SEEN_SCHEMA = """CREATE TABLE IF NOT EXISTS http_seen (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,              -- lúc proxy thấy request
    host        TEXT NOT NULL,
    port        INTEGER NOT NULL,
    method      TEXT NOT NULL,
    path        TEXT NOT NULL,              -- đã chuẩn hoá ({id}), không có query
    client_addr TEXT NOT NULL DEFAULT '',   -- IP của máy gửi (chỉ admin xem)
    client_app  TEXT NOT NULL DEFAULT ''
)"""  # một dòng một request HTTP thường (chỉ khi PROXY_HOSTS_SEEN_DETAIL=1); không header / body / query


def layer_of(finding: dict) -> str:
    """Lớp detector đã tìm thấy: dictionary / regex / names (rule tên, ghi là regex name_*) / ner."""
    method = finding.get("method") or "other"
    return "names" if method == "regex" and str(finding.get("rule") or "").startswith("name_") else method


def sources_of(finding: dict) -> set:
    """Nơi giá trị xuất hiện: text (chữ của body), ocr / vlm (chữ đọc từ ảnh, field có hậu tố #ocr / #vlm)."""
    out = {"ocr" if f.endswith("#ocr") else "vlm" if f.endswith("#vlm") else "text" for f in finding.get("fields") or ()}
    return out or {"text"}


def service_of(finding: dict) -> str:
    """Service chính của một phát hiện (màu trên UI, số liệu theo service): có trong chữ của body thì theo lớp
    detector, chỉ có trên ảnh thì OCR (hoặc VLM nếu chỉ VLM đọc thấy)."""
    found = sources_of(finding)
    if "text" in found:
        return layer_of(finding)
    return "ocr" if "ocr" in found else "vlm"


def services_of(findings) -> set:
    """Mọi service đã tìm thấy dữ liệu trong request: lớp detector và OCR / VLM nếu có trên ảnh."""
    out = set()
    for finding in findings:
        out.add(layer_of(finding))
        out |= sources_of(finding) - {"text"}
    return out


def result_of(action: str | None, masked: int) -> str:
    if action == "rejected":
        return "blocked"
    if action == "cancelled":
        return "cancelled"
    if action == "upstream_error":
        return "error"
    return "filtered" if masked else "passed"


def guess_blocked_by(action: str | None, blocked: str, reason: str | None) -> str:
    """Trace của bản trước (chưa ghi blocked_by): đoán từ câu chữ reason. Trace mới ghi lúc quyết định."""
    if action != "rejected":
        return ""
    if blocked:
        return "label"
    text = (reason or "").lower()
    for needle, by in (("endpoint", "endpoint"), ("websocket", "endpoint"), ("ảnh đính kèm", "image"),
                       ("ảnh / tệp", "file"), ("policy lỗi", "policy_error"), ("models.json", "policy_error"),
                       ("lỗi detection", "detection_error"), ("không kiểm tra được", "inspector_error"),
                       ("body", "format"), ("host header", "format"), ("không che được request", "format")):
        if needle in text:
            return by
    return "proxy_error"


def app_of_headers(headers) -> str:
    """Ứng dụng từ header User-Agent đã lưu (trace cũ chưa có client_app)."""
    agent = next((value for name, value in headers or () if str(name).lower() == "user-agent"), "")
    try:
        from .inspection import client_app
    except ImportError:
        from inspection import client_app
    return client_app(agent)


def steps_of(spans, total: float | None, action: str | None) -> dict[str, float]:
    """{bước: ms} từ span của trace: tổng, inspector (tới hết span cuối của inspector), từng span / bước con, provider
    (phần còn lại của tổng khi request được gửi đi, gồm cả thời gian stream)."""
    out: dict[str, float] = {}
    if total is not None:
        out["total"] = total
    parent, inspect_end = None, None
    for span in spans or ():
        name, depth, ms_ = span.get("name"), span.get("depth"), span.get("duration_ms") or 0
        if depth == 1:
            parent = name
            if name in STEPS:
                out[name] = out.get(name, 0) + ms_
            if name != "upstream":
                inspect_end = max(inspect_end or 0, (span.get("start_ms") or 0) + ms_)
        elif depth == 2 and parent in ("mask", "images"):
            key = name
            if parent == "images" and name in ("dictionary", "regex", "names"):
                key = "image_detect"
            if key in STEPS and key not in ("mask", "images"):
                out[key] = out.get(key, 0) + ms_
    if inspect_end is not None:
        out["inspect"] = inspect_end
        if action in ("forwarded", "dry_run", "upstream_error") and total is not None and "upstream" not in out:
            out["upstream"] = max(total - inspect_end, 0)
    return out


def bucket_of(ms_: float) -> int:
    return next((i for i, bound in enumerate(LATENCY_BOUNDS) if ms_ <= bound), len(LATENCY_BOUNDS) - 1)


BLOCK_NODE = {"endpoint": "endpoint", "image": "redact", "file": "result", "policy_error": "inspector",
              "ner_error": "ner", "vision_error": "ocr", "inspector_error": "inspector", "proxy_error": "proxy"}


def flow_of(row: dict, detail: dict) -> dict:
    """Đồ thị luồng của một request: mỗi nút (FLOW_NODES) có state ok / error / skip, thời gian, số giá trị tìm thấy.
    `row` là các cột của trace, `detail` là JSON chi tiết (spans, findings). Không có chữ của body."""
    spans = detail.get("spans") or []
    findings = detail.get("findings") or []
    root = (spans[0].get("attributes") or {}) if spans else {}
    steps = steps_of(spans, row.get("duration_ms"), row.get("action"))
    ran = {span.get("name") for span in spans if span.get("depth") == 1}
    children = {}
    parent = None
    for span in spans:
        if span.get("depth") == 1:
            parent = span.get("name")
        elif span.get("depth") == 2:
            key = span.get("name")
            if parent == "images" and key in ("dictionary", "regex", "names"):
                key = "image_detect"
            if parent == "mask" and key == "prepare":
                continue
            item = children.setdefault(key, {"hits": 0, "attributes": {}})
            item["hits"] += (span.get("attributes") or {}).get("hits") or 0
            item["attributes"] = span.get("attributes") or {}
    hits = {}
    for finding in findings:
        hits[service_of(finding)] = hits.get(service_of(finding), 0) + (finding.get("count") or 0)
    nodes = {name: {"id": name, "state": "skip"} for name in FLOW_NODES}
    nodes["client"].update(state="ok", app=row.get("client_app") or "")
    nodes["proxy"]["state"] = "ok"
    if ran:
        nodes["inspector"].update(state="ok", ms=steps.get("inspect"), version=row.get("policy_version"))
        nodes["endpoint"].update(state="ok", rule=root.get("rule"), endpoint=row.get("endpoint"))
    for name in ("dictionary", "regex", "names", "ner", "resize", "ocr", "image_detect", "vlm", "redact", "recheck"):
        if name in children:
            nodes[name].update(state="ok", ms=steps.get(name))
            found = hits.get(name, 0) if name in SERVICES else 0
            if found:
                nodes[name]["hits"] = found
    if hits.get("vlm") and nodes["vlm"]["state"] == "skip":
        nodes["vlm"].update(state="ok", hits=hits["vlm"])
    action = row.get("action")
    result = result_of(action, row.get("masked") or 0)
    if action in ("forwarded", "dry_run", "upstream_error", "cancelled"):
        nodes["provider"].update(state="error" if action != "forwarded" and action != "dry_run" else "ok",
                                 ms=steps.get("upstream"), status=row.get("status"))
    nodes["result"].update(state="error" if result in ("blocked", *FAILED_RESULTS) else "ok", result=result,
                           status=row.get("status"))
    by = row.get("blocked_by") or ""
    at = None
    if result == "blocked":
        if by in ("label", "keyword"):
            blocked = [f for f in findings if f.get("blocked")] or findings
            at = service_of(blocked[0]) if blocked else "result"
            at = at if at in nodes else "result"  # rule theo khoá không có nút riêng trên sơ đồ luồng
        elif by == "format":
            at = "endpoint" if ran else "proxy"
        elif by == "detection_error":
            at = "image_detect" if "images" in ran else "dictionary"
        else:
            at = BLOCK_NODE.get(by, "result")
        nodes[at]["state"] = "error"
        nodes[at]["blocked_by"] = by
    return {"nodes": [nodes[name] for name in FLOW_NODES], "blocked_at": at, "result": result, "blocked_by": by}


def metric_of(row: dict, detail: dict) -> tuple[tuple, dict, dict]:
    """(khoá, các cột cộng dồn, data) của một request cho bảng metrics. Chỉ có số và tên, không có chữ của body."""
    stamp = datetime.fromisoformat(row["ts"]).astimezone(timezone.utc)
    result = result_of(row.get("action"), row.get("masked") or 0)
    key = (stamp.replace(minute=0, second=0, microsecond=0).isoformat(timespec="seconds"),
           row.get("policy_version") or 0, row.get("endpoint") or "", result, row.get("blocked_by") or "",
           row.get("client_app") or "", (row.get("model") or "")[:100])
    usage = any(row.get(c) is not None for c in ("input_tokens", "output_tokens"))
    sums = {"requests": 1, "masked": row.get("masked") or 0, "allowed": row.get("allowed") or 0,
            **{c: row.get(c) or 0 for c in TOKEN_COLUMNS.values()}, "requests_with_usage": int(usage),
            "duration_ms": row.get("duration_ms") or 0}
    findings = detail.get("findings") or []
    spans = detail.get("spans") or []
    services, labels, rules = Counter(), Counter(), Counter()
    for finding in findings:
        service = service_of(finding)
        services[service] += finding.get("count") or 0
        labels[f"{service}:{finding.get('label')}:{finding.get('action')}"] += finding.get("count") or 0
        rules[f"{service}:{finding.get('label')}:{finding.get('rule') or ''}"] += finding.get("count") or 0
    latency = {}
    for step, value in steps_of(spans, row.get("duration_ms"), row.get("action")).items():
        hist = [0] * len(LATENCY_BOUNDS)
        hist[bucket_of(value)] = 1
        latency[step] = {"n": 1, "sum": value, "min": value, "max": value, "hist": hist}
    flow = flow_of(row, detail)
    root = (spans[0].get("attributes") or {}) if spans else {}
    rule = (root.get("rule") or "unknown") if any(s.get("depth") == 1 for s in spans) else "proxy"
    app = row.get("client_app") or "other"
    end = f"by:{flow['blocked_by']}" if result == "blocked" else f"result:{result}"
    edges = Counter({f"app:{app}|rule:{rule}": 1, f"rule:{rule}|{end}": 1})
    ran = Counter(f"node:{n['id']}" for n in flow["nodes"] if n["state"] != "skip")
    if flow["blocked_at"]:
        ran[f"blocked:{flow['blocked_at']}"] += 1
    models, ner, vision, images = defaultdict(Counter), Counter(), Counter(), Counter()
    for span in spans:
        attributes = span.get("attributes") or {}
        if span.get("name") == "mask" and isinstance(attributes.get("ner"), dict):
            info = attributes["ner"]
            ner.update(calls=info.get("texts") or 0, cached=info.get("cached") or 0)
            if info.get("model"):
                models["ner"][str(info["model"])[:100]] += 1
        if span.get("name") == "images":
            for kind, model in (attributes.get("models") or {}).items():
                models[kind][str(model)[:100]] += 1
            for kind, n in (attributes.get("calls") or {}).items():
                if isinstance(n, int):
                    vision[kind] += n
            for kind in ("clean", "masked", "blocked", "inconclusive"):
                images[kind] += attributes.get(kind) or 0
    data = {"services": dict(services), "service_requests": {s: 1 for s in services_of(findings)},
            "labels": dict(labels), "rules": dict(rules), "latency": latency, "edges": dict(edges),
            "nodes": dict(ran), "models": {k: dict(v) for k, v in models.items()}, "ner": dict(ner),
            "vision": dict(vision), "images": {k: v for k, v in images.items() if v}}
    # Chỉ tính phản hồi từ upstream, không lẫn 403 do proxy chặn hay 502 do lỗi kết nối.
    status = row.get("status")
    if row.get("action") == "forwarded" and isinstance(status, int) and 100 <= status < 600:
        data["http"] = {f"{status // 100}xx": 1}
    if result in FAILED_RESULTS:
        data["failures"] = {row["action"]: 1}
    return key, sums, data


def merge_counts(into: dict, other: dict) -> dict:
    """Cộng `other` vào `into` (dict lồng nhau, list số cộng theo vị trí, số cộng; khoá min / max lấy nhỏ / lớn nhất)."""
    for key, value in other.items():
        if key in ("min", "max") and not isinstance(value, (dict, list)):
            into[key] = value if key not in into else (min if key == "min" else max)(into[key], value)
        elif isinstance(value, dict):
            merge_counts(into.setdefault(key, {}), value)
        elif isinstance(value, list):
            current = into.setdefault(key, [])
            current.extend([0] * (len(value) - len(current)))
            for i, n in enumerate(value):
                current[i] += n
        else:
            into[key] = into.get(key, 0) + value
    return into


def add_metric(con: sqlite3.Connection, key: tuple, sums: dict, data: dict) -> None:
    """Cộng một request vào dòng metrics của khoá (trong transaction của người gọi)."""
    where = " AND ".join(f"{k} = ?" for k in METRIC_KEYS)
    found = con.execute(f"SELECT data FROM metrics WHERE {where}", key).fetchone()
    if found is None:
        con.execute(f"INSERT INTO metrics ({', '.join(METRIC_KEYS + METRIC_SUMS)}, data) "
                    f"VALUES ({', '.join('?' * (len(METRIC_KEYS) + len(METRIC_SUMS) + 1))})",
                    (*key, *(sums[k] for k in METRIC_SUMS), json.dumps(data)))
        return
    merged = merge_counts(json.loads(found["data"]), data)
    con.execute(f"UPDATE metrics SET {', '.join(f'{k} = {k} + ?' for k in METRIC_SUMS)}, data = ? WHERE {where}",
                (*(sums[k] for k in METRIC_SUMS), json.dumps(merged), *key))


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")  # proxy ghi từ nhiều luồng trong lúc admin đọc
    con.execute(SCHEMA)
    con.execute(METRICS_SCHEMA)
    con.execute(HOSTS_SCHEMA)
    con.execute(HTTP_SEEN_SCHEMA)
    migrate(con)
    return con


def migrate(con: sqlite3.Connection) -> None:
    """traces.db của bản trước: thêm cột còn thiếu, rồi tính lại token / cache / detections từ detail.
    Khoá ghi trước khi kiểm tra lại, để hai luồng mở DB cùng lúc không cùng ALTER."""
    if con.execute("PRAGMA user_version").fetchone()[0] >= VERSION:
        return
    con.execute("BEGIN IMMEDIATE")
    try:
        if con.execute("PRAGMA user_version").fetchone()[0] < VERSION:
            have = {row["name"] for row in con.execute("PRAGMA table_info(traces)")}
            for name, kind in ADDED_COLUMNS.items():
                if name not in have:
                    con.execute(f"ALTER TABLE traces ADD COLUMN {name} {kind}")
            fill_metrics = con.execute("SELECT 1 FROM metrics LIMIT 1").fetchone() is None
            for row in con.execute("SELECT * FROM traces ORDER BY seq").fetchall():
                detail = json.loads(row["detail"])
                response = detail.get("response") or {}
                usage = usage_of(response.get("content_type") or "", response.get("body") or "")
                spans = detail.get("spans") or [{}]
                endpoint = (spans[0].get("attributes") or {}).get("endpoint")
                findings = detail.get("findings") or []
                version = (detail.get("policy") or {}).get("version")
                version = version if isinstance(version, int) and not isinstance(version, bool) else None
                blocked_by = row["blocked_by"] or guess_blocked_by(row["action"], row["blocked"], row["reason"])
                app = row["client_app"] or app_of_headers((detail.get("request") or {}).get("headers"))
                values = {**{TOKEN_COLUMNS[k]: usage[k] for k in TOKEN_KEYS},
                          "detections": json.dumps(detection_counts(findings)),
                          "endpoint": endpoint if isinstance(endpoint, str) else None,
                          "policy_version": row["policy_version"] if row["policy_version"] is not None else version,
                          "blocked_by": blocked_by, "services": tagged(services_of(findings)), "client_app": app}
                con.execute(f"UPDATE traces SET {', '.join(f'{k} = ?' for k in values)} WHERE seq = ?",
                            (*values.values(), row["seq"]))
                if fill_metrics:  # lần đầu có bảng metrics: cộng các trace đang giữ để Monitoring không trống
                    add_metric(con, *metric_of({**dict(row), **values}, detail))
            split_failed_metrics(con)
            con.execute(f"PRAGMA user_version = {VERSION}")
        con.commit()
    except BaseException:
        con.rollback()
        raise


def split_failed_metrics(con: sqlite3.Connection) -> None:
    """Dòng metrics cũ có result failed (gộp lỗi upstream + client huỷ) -> error / cancelled theo data.failures.
    Dòng có cả hai loại: số request chia theo failures; cột cộng dồn khác và data chi tiết giữ ở phần nhiều hơn."""
    for row in con.execute("SELECT rowid, * FROM metrics WHERE result = 'failed'").fetchall():
        data = json.loads(row["data"] or "{}")
        failures = data.get("failures") or {}
        cancelled = min(int(failures.get("cancelled") or 0), row["requests"])
        error = row["requests"] - cancelled  # upstream_error và phần không rõ
        main, other = ("cancelled", "error") if cancelled > error else ("error", "cancelled")
        other_count = error if other == "error" else cancelled
        if other_count:
            failures.pop("upstream_error" if other == "error" else "cancelled", None)
            con.execute("UPDATE metrics SET requests = requests - ?, data = ? WHERE rowid = ?",
                        (other_count, json.dumps(data), row["rowid"]))
            key = tuple(other if k == "result" else row[k] for k in METRIC_KEYS)
            add_metric(con, key, {**dict.fromkeys(METRIC_SUMS, 0), "requests": other_count},
                       {"failures": {"upstream_error" if other == "error" else "cancelled": other_count}})
        con.execute("UPDATE metrics SET result = ? WHERE rowid = ?", (main, row["rowid"]))


class NoTraces(Exception):
    """Chưa có traces.db (proxy chưa ghi trace nào)."""


class OldTraces(Exception):
    """traces.db của bản cũ, chưa nâng cấp: proxy nâng cấp ở lần ghi trace kế tiếp."""


def reader(path: Path) -> sqlite3.Connection:
    """Kết nối CHỈ ĐỌC cho trang Traces (Admin UI): không tạo file, không sửa / xoá được trace. Thư mục chứa DB vẫn
    phải ghi được (SQLite WAL cần file -shm)."""
    if not path.is_file():
        raise NoTraces(str(path))
    con = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA query_only = ON")
        if con.execute("PRAGMA user_version").fetchone()[0] < VERSION:
            raise OldTraces(str(path))
    except BaseException:
        con.close()
        raise
    return con


def secret_header(name: str) -> bool:
    """Header có chứa bí mật: tên trong SECRET_HEADERS, hoặc tên chứa một chuỗi trong SECRET_PARTS (không phân biệt hoa thường)."""
    lower = name.lower()
    return lower in SECRET_HEADERS or any(part in lower for part in SECRET_PARTS)


def redact_headers(items) -> list[list[str]]:
    """[[tên, giá trị]] giữ thứ tự; header bí mật chỉ còn "***" (Authorization kiểu Bearer / Basic giữ kiểu xác thực).
    Chỉ dùng cho bản ghi trace: header chuyển tiếp tới provider không đi qua đây."""
    out = []
    for name, value in items:
        if secret_header(name):
            scheme, _, _ = str(value).partition(" ")
            if name.lower() in ("authorization", "proxy-authorization") and scheme.lower() in ("bearer", "basic"):
                value = f"{scheme} ***"
            else:
                value = "***"
        out.append([name, value])
    return out


def shrink_blobs(obj):
    """Rút gọn base64 của ảnh / tệp (trace để xem, không để tải lại tệp)."""
    if isinstance(obj, list):
        return [shrink_blobs(x) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for key, value in obj.items():
        if isinstance(value, str) and len(value) > 256 and (key in BLOB_KEYS or value.startswith("data:")):
            head = value.split(",", 1)[0] + "," if value.startswith("data:") else ""
            value = f"{head}<base64 · {len(value):,} ký tự>"
        out[key] = shrink_blobs(value)
    return out


def clip(text: str) -> tuple[str, bool]:
    return (text[:MAX_BODY], True) if len(text) > MAX_BODY else (text, False)


def body_text(body) -> tuple[str | None, bool]:
    if body is None:
        return None, False
    return clip(json.dumps(shrink_blobs(body), ensure_ascii=False, indent=2))


def split_response(raw: bytes, total: int) -> dict:
    """Phản hồi HTTP thô proxy đã gửi cho client (dòng trạng thái, header, body) -> dict cho trace."""
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = [line.split(":", 1) for line in lines[1:] if ":" in line]
    text = body.decode("utf-8", errors="replace")
    content_type = next((v.strip() for k, v in headers if k.lower() == "content-type"), "")
    return {"status_line": lines[0] if lines else "", "headers": redact_headers((k, v.strip()) for k, v in headers),
            "content_type": content_type, "body": text, "size": max(total - len(head) - 4, 0),
            "truncated": total > len(raw)}


def no_usage() -> dict:
    return dict.fromkeys(TOKEN_KEYS)


def read_usage(usage) -> dict:
    """{input, output, cache_read, cache_write} từ một khối usage của Messages, Responses hoặc Chat Completions.
    Token vào của Anthropic cộng cả phần ghi / đọc cache, cho bằng nghĩa với input_tokens của OpenAI
    (OpenAI đã tính phần đọc cache trong input và báo riêng ở *_tokens_details.cached_tokens)."""
    out = no_usage()
    if not isinstance(usage, dict):
        return out
    number = lambda value: value if isinstance(value, int) and not isinstance(value, bool) else None  # noqa: E731
    tokens_in = number(usage.get("input_tokens", usage.get("prompt_tokens")))
    out["output"] = number(usage.get("output_tokens", usage.get("completion_tokens")))
    out["cache_write"] = number(usage.get("cache_creation_input_tokens"))
    out["cache_read"] = number(usage.get("cache_read_input_tokens"))
    if tokens_in is not None:
        tokens_in += (out["cache_write"] or 0) + (out["cache_read"] or 0)
        details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details")
        if out["cache_read"] is None and isinstance(details, dict):
            out["cache_read"] = number(details.get("cached_tokens"))
    out["input"] = tokens_in
    return out


def usage_of(content_type: str, body: str, tail: str = "") -> dict:
    """Token của một phản hồi ({input, output, cache_read, cache_write}, None nếu không có): usage trong JSON,
    hoặc trong các event SSE (message_start + message_delta của Anthropic, response.completed của Responses,
    chunk cuối của Chat Completions). tail: đuôi luồng khi body bị cắt, để không mất event usage ở cuối."""
    if not content_type.startswith("text/event-stream"):
        try:
            data = json.loads(body)
        except ValueError:
            return no_usage()
        return read_usage(data.get("usage")) if isinstance(data, dict) else no_usage()
    total = no_usage()
    frames = re.split(r"\r?\n\r?\n", body)
    if tail:
        frames += re.split(r"\r?\n\r?\n", tail)[1:]  # khung đầu của đuôi có thể bị cắt giữa chừng
    for frame in frames:
        data = "\n".join(line[5:].lstrip() for line in frame.splitlines() if line.startswith("data:"))
        try:
            event = json.loads(data) if data else None
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "message_start":
            usage = (event.get("message") or {}).get("usage")
        elif kind in ("response.completed", "response.incomplete", "response.failed"):
            usage = (event.get("response") or {}).get("usage")
        else:
            usage = event.get("usage")
        # Các con số trong luồng là luỹ kế: lấy lớn nhất.
        for key, value in read_usage(usage).items():
            if value is not None:
                total[key] = max(total[key] or 0, value)
    return total


def detection_counts(findings) -> dict:
    counts = Counter()
    for finding in findings:
        counts[f"{finding['method']}:{finding['label']}:{finding.get('rule') or ''}"] += finding["count"]
    return dict(counts)


def detection_keys(detections: str):
    """(phương pháp, nhãn, rule, số lần) từ cột detections; trace cũ không có rule."""
    for key, count in json.loads(detections or "{}").items():
        method, label, rule = (key.split(":", 2) + ["", ""])[:3]
        yield method, label, rule, count


def tagged(values) -> str:
    return "," + ",".join(sorted(values)) + "," if values else ""


def record(trace: dict, path: Path | None = None) -> None:
    """Ghi một trace (dict từ inspection.finish) rồi bỏ trace cũ quá KEEP."""
    if KEEP <= 0:
        return
    findings = trace.get("findings") or []
    entry = trace["entry"]
    usage = trace.get("usage") or no_usage()
    version = entry.get("policy_version")
    detail = {k: trace.get(k) for k in ("request", "response", "spans", "findings", "policy", "unscanned_files")}
    row = {
        **{k: entry.get(k) for k in ("ts", "method", "path", "provider", "source", "username", "device_id", "user",
                                     "department", "model", "conversation_id", "action", "status", "reason",
                                     "endpoint")},
        "policy_version": version if isinstance(version, int) and not isinstance(version, bool) else None,
        "blocked_by": entry.get("blocked_by") or "",
        "services": tagged(services_of(findings)),
        "client_app": str(entry.get("client_app") or "")[:40],
        "client_addr": str(entry.get("client_addr") or "")[:64],
        "capture": entry.get("capture") if entry.get("capture") in CAPTURES else "",
        "id": entry["request_id"],
        "duration_ms": trace["duration_ms"],
        "masked": sum(f["count"] for f in findings if f["action"] == "masked"),
        "allowed": sum(f["count"] for f in findings if f["action"] == "allowed"),
        "blocked": tagged(trace.get("blocked_labels") or ()),
        "methods": tagged({f["method"] for f in findings}),
        "labels": tagged({f["label"] for f in findings}),
        "preview": trace.get("preview") or "",
        **{TOKEN_COLUMNS[key]: usage.get(key) for key in TOKEN_KEYS},
        "detections": json.dumps(detection_counts(findings)),
        "detail": json.dumps(detail, ensure_ascii=False),
    }
    metric = metric_of(row, detail)
    with closing(connect(path or TRACE_DB)) as con:
        con.execute("BEGIN IMMEDIATE")  # metrics: đọc rồi cộng, không để hai luồng cùng chen
        try:
            con.execute(f"INSERT OR REPLACE INTO traces ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                        tuple(row.values()))
            con.execute("DELETE FROM traces WHERE seq <= (SELECT MAX(seq) FROM traces) - ?", (KEEP,))
            add_metric(con, *metric)  # không bao giờ xoá theo KEEP: số liệu Monitoring giữ tới khi xoá bằng tay
            con.commit()
        except BaseException:
            con.rollback()
            raise


# --- traffic không giải mã (Traces › Traffic) ----------------------------------------------------------------------
def record_hosts(rows: list[dict], path: Path | None = None, events: list[dict] = ()) -> None:
    """Cộng các dòng đã gom (HostRecorder) vào hosts_seen, thêm từng request HTTP thường (events, chỉ khi
    PROXY_HOSTS_SEEN_DETAIL=1) vào http_seen, rồi bỏ dòng cũ nhất quá HOSTS_KEEP ở mỗi bảng."""
    if KEEP <= 0 or HOSTS_KEEP <= 0 or not (rows or events):
        return
    keys = ", ".join(HOSTS_KEYS)
    with closing(connect(path or TRACE_DB)) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            con.executemany(f"INSERT INTO http_seen ({', '.join(HTTP_SEEN_KEYS)}) "
                            f"VALUES ({', '.join('?' * len(HTTP_SEEN_KEYS))})",
                            [tuple(event[k] for k in HTTP_SEEN_KEYS) for event in events])
            if events:
                con.execute("DELETE FROM http_seen WHERE id <= (SELECT MAX(id) FROM http_seen) - ?", (HOSTS_KEEP,))
            for row in rows:
                con.execute(f"INSERT INTO hosts_seen ({keys}, count, first_seen, last_seen) "
                            f"VALUES ({', '.join('?' * (len(HOSTS_KEYS) + 3))}) "
                            f"ON CONFLICT ({keys}) DO UPDATE SET count = count + excluded.count, "
                            "last_seen = MAX(last_seen, excluded.last_seen)",
                            (*(row[k] for k in HOSTS_KEYS), row["count"], row["first_seen"], row["last_seen"]))
            con.execute("DELETE FROM hosts_seen WHERE rowid IN (SELECT rowid FROM hosts_seen "
                        "ORDER BY last_seen DESC LIMIT -1 OFFSET ?)", (HOSTS_KEEP,))
            con.commit()
        except BaseException:
            con.rollback()
            raise


class HostRecorder:
    """Gom traffic không giải mã trong RAM, ghi theo lô mỗi `every` giây ở luồng riêng. Lỗi khi ghi chỉ in cảnh báo,
    không làm hỏng kết nối. add() không bao giờ ném lỗi."""

    def __init__(self, path: Path | None = None, every: float = HOSTS_FLUSH_EVERY, detail: bool | None = None):
        self.path, self.every = path, every
        self.detail = HOSTS_DETAIL if detail is None else detail  # True: HTTP thường ghi từng request (http_seen)
        self._pending: dict[tuple, dict] = {}
        self._events: list[dict] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def add(self, kind: str, host: str, port: int, method: str = "", path: str = "", client_addr: str = "",
            client_app: str = "") -> None:
        try:
            if kind not in HOST_KINDS or not host:
                return
            key = (kind, str(host).lower().rstrip(".")[:253], int(port or 0), str(method or "").upper()[:16],
                   str(path or "")[:300], str(client_addr or "")[:64], str(client_app or "")[:40])
            at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if kind == "http" and self.detail:
                with self._lock:
                    if len(self._events) < HOSTS_MAX_PENDING:
                        self._events.append({"ts": at, **dict(zip(HOSTS_KEYS[1:], key[1:]))})
                return
            with self._lock:
                row = self._pending.get(key)
                if row is None:
                    if len(self._pending) >= HOSTS_MAX_PENDING:
                        return
                    row = self._pending[key] = {**dict(zip(HOSTS_KEYS, key)), "count": 0, "first_seen": at}
                row["count"] += 1
                row["last_seen"] = at
        except Exception as error:
            print(f"[proxy] không gom được host đã gặp: {type(error).__name__}", flush=True)

    def flush(self) -> None:
        with self._lock:
            rows, self._pending = list(self._pending.values()), {}
            events, self._events = self._events, []
        try:
            record_hosts(rows, self.path, events)
        except Exception as error:  # chỉ là thống kê
            print(f"[proxy] không ghi được host đã gặp: {type(error).__name__}: {error}", flush=True)

    def start(self) -> "HostRecorder":
        def loop():
            while not self._stop.wait(self.every):
                self.flush()
        self._thread = threading.Thread(target=loop, name="hosts-seen", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.every + 5)
        self.flush()


# hosts_seen cộng với http_seen đã gộp (cùng khoá), để Endpoint › Đã gặp vẫn là danh sách gộp khi ghi từng request.
SEEN_UNION = ("SELECT kind, host, port, method, path, client_addr, client_app, count, first_seen, last_seen "
              "FROM hosts_seen UNION ALL SELECT 'http', host, port, method, path, client_addr, client_app, COUNT(*), "
              "MIN(ts), MAX(ts) FROM http_seen GROUP BY host, port, method, path, client_addr, client_app")


def hosts(path: Path | None = None, full: bool = True) -> list[dict]:
    """Traffic không giải mã cho Endpoint › Đã gặp, mới nhất trước. full=False (viewer): bỏ IP, gộp các máy lại."""
    group = "kind, host, port, method, path" + (", client_addr" if full else "") + ", client_app"
    with closing(reader(path or TRACE_DB)) as con:
        rows = con.execute(f"SELECT {group}, SUM(count) AS count, MIN(first_seen) AS first_seen, "
                           f"MAX(last_seen) AS last_seen FROM ({SEEN_UNION}) GROUP BY {group} "
                           "ORDER BY last_seen DESC, host LIMIT ?", (HOSTS_KEEP,))
        return [dict(row) for row in rows]


def clear_hosts(path: Path | None = None) -> int:
    """Xoá hosts_seen và http_seen (nút Xoá lịch sử của Endpoint › Đã gặp, chỉ admin). Thao tác ghi duy nhất của Admin UI
    vào traces.db: không tạo file, không nâng cấp, không đụng bảng khác."""
    path = path or TRACE_DB
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(f"file:{path.resolve()}?mode=rw", uri=True, timeout=5)) as con:
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                                "AND name IN ('hosts_seen', 'http_seen')")}
        with con:
            return sum(con.execute(f"DELETE FROM {table}").rowcount for table in sorted(tables))


def summary(row: sqlite3.Row) -> dict:
    out = {k: row[k] for k in row.keys() if k not in ("detail", "seq")}
    for key in ("blocked", "methods", "labels", "services"):
        out[key] = [v for v in (row[key] or "").split(",") if v]
    out["result"] = result_of(row["action"], row["masked"])
    return out


def instant(value: str) -> datetime:
    """Mốc thời gian của bộ lọc from / to: ISO 8601 có múi giờ (vd. 2026-12-06T02:00:00+00:00 hoặc ...Z)."""
    text = value.strip()
    if text[-1:] in ("Z", "z"):  # Python 3.10 chưa đọc được hậu tố Z
        text = text[:-1] + "+00:00"
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        raise ValueError("thiếu múi giờ")
    return stamp.astimezone(timezone.utc)


def filters(params: dict, now: datetime, full: bool = True) -> tuple[list[str], list, tuple[datetime | None,
                                                                                             datetime | None]]:
    """Điều kiện WHERE dùng chung cho bảng và biểu đồ (bộ lọc áp cho mọi thứ bên dưới nó), kèm khung thời gian
    (start, end) cho trục biểu đồ: None = lấy theo trace đầu / cuối của tập đã lọc.
    full=False (người chỉ được xem số liệu): q chỉ tìm id, path, model, endpoint; không tìm trong nội dung."""
    where, args = [], []
    if q := params.get("q", "").strip():
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        # deep=1: tìm cả trong toàn bộ nội dung đã lưu (body request / response đã che, tool, header đã ẩn key).
        columns = ("id", "username", "user", "device_id", "conversation_id", "path", "model", "preview", "reason",
                   "endpoint", "client_addr", "client_app")
        columns += ("detail",) if params.get("deep") == "1" else ()
        if not full:
            columns = ("id", "path", "model", "endpoint", "client_app")
        where.append("(" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in columns) + ")")
        args += [like] * len(columns)
    for key in ("action", "department", "source", "provider", "path", "model", "endpoint"):
        if value := params.get(key):
            where.append(f"{key} = ?")
            args.append(value)
    if value := params.get("host"):
        where.append("path LIKE ? ESCAPE '\\'")
        args.append(value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%")
    if value := params.get("conversation"):
        where.append("conversation_id = ?")
        args.append(value)
    if value := params.get("method"):
        where.append("methods LIKE ?")
        args.append(f"%,{value},%")
    if value := params.get("label"):
        where.append("labels LIKE ?")
        args.append(f"%,{value},%")
    for key, column in (("blocked_by", "blocked_by"), ("app", "client_app"), ("client", "client_addr")):
        if value := params.get(key):
            where.append(f"{column} = ?")
            args.append(value)
    if value := params.get("service"):
        where.append("services LIKE ?")
        args.append(f"%,{value},%")
    if value := params.get("version"):
        where.append("COALESCE(policy_version, 0) = ?")
        args.append(int(value))
    result = params.get("result")
    if result in RESULT_SQL:  # RESULT_SQL khai báo sau, dùng lúc gọi
        where.append(RESULT_SQL[result])
    elif result:
        raise ValueError("result lạ")
    outcome = params.get("outcome")
    if outcome == "masked":
        where.append("masked > 0")
    elif outcome == "blocked":
        where.append("blocked != ''")
    elif outcome == "clean":
        where.append("masked = 0 AND allowed = 0")
    # Khoảng tự chọn (from / to, được bỏ trống một đầu) thay cho range có sẵn; range có sẵn tính tới hiện tại.
    since = instant(params["from"]) if params.get("from") else None
    until = instant(params["to"]) if params.get("to") else None
    if since and until and since > until:
        raise ValueError("from sau to")
    if until:
        where.append("ts <= ?")
        args.append(until.isoformat(timespec="seconds"))
    elif since is None and (span := RANGES.get(params.get("range", ""))):
        since = now - span
        until = now  # chỉ để vẽ trục biểu đồ tới hiện tại, không lọc
    if since:
        where.append("ts >= ?")
        args.append(since.isoformat(timespec="seconds"))
    return where, args, (since, until)


def outcome_of(row) -> str:
    if row["blocked"]:
        return "blocked"
    if row["action"] in ("rejected", "cancelled"):
        return "rejected"
    return "detected" if row["masked"] or row["allowed"] else "clean"


def tokens_of(row) -> dict:
    return {key: row[column] for key, column in TOKEN_COLUMNS.items()}


def has_usage(row) -> bool:
    return row["input_tokens"] is not None or row["output_tokens"] is not None


def grouped(rows, key) -> list[dict]:
    """Token theo nhóm (model / phòng ban / người dùng), nhiều nhất trước; quá TOP_GROUPS thì gộp phần còn lại."""
    groups = defaultdict(lambda: {**dict.fromkeys(TOKEN_KEYS, 0), "requests": 0})
    for row in rows:
        if not has_usage(row):
            continue
        group = groups[key(row) or "—"]
        for name, value in tokens_of(row).items():
            group[name] += value or 0
        group["requests"] += 1
    ranked = sorted(({"key": name, **values} for name, values in groups.items()),
                    key=lambda g: g["input"] + g["output"], reverse=True)
    if len(ranked) > TOP_GROUPS:
        rest = ranked[TOP_GROUPS - 1:]
        ranked = ranked[:TOP_GROUPS - 1] + [{"key": "__other__", **{k: sum(g[k] for g in rest)
                                                                     for k in (*TOKEN_KEYS, "requests")}}]
    return ranked


def sender_of(row) -> str:
    return row["user"] or row["username"] or row["device_id"] or ""


def by_method(counter_rows) -> list[dict]:
    """[{key, dictionary, regex, ner, total}] nhiều nhất trước."""
    return sorted(({"key": key, **{m: counts.get(m, 0) for m in METHODS}, "total": sum(counts.values())}
                   for key, counts in counter_rows.items()), key=lambda item: item["total"], reverse=True)


def analytics(rows, window: tuple[datetime | None, datetime | None]) -> dict:
    """Số liệu cho các biểu đồ, tính trên đúng tập trace đang lọc."""
    stamps = [datetime.fromisoformat(row["ts"]) for row in rows]
    totals = {"requests": len(rows), "detected_requests": 0, "blocked_requests": 0, "rejected": 0,
              "masked_values": 0, "allowed_values": 0, "input_tokens": 0, "output_tokens": 0,
              "cache_read_tokens": 0, "cache_write_tokens": 0, "requests_with_usage": 0}
    by_label, by_department = defaultdict(Counter), defaultdict(Counter)
    rules = {}
    timeline = None
    if rows:
        since, until = window
        start = (since or min(stamps)).timestamp()
        end = (until or max(stamps)).timestamp()
        step = next((s for s in BUCKETS if (end - start) / s <= MAX_BUCKETS), BUCKETS[-1])
        first = int(start // step) * step
        size = int(end // step) - int(start // step) + 1
        buckets = [{"t": (first + i * step) * 1000, **{o: 0 for o in OUTCOMES},
                    **{column: 0 for column in TOKEN_COLUMNS.values()}} for i in range(size)]
        timeline = {"bucket_seconds": step, "buckets": buckets}
    for row, stamp in zip(rows, stamps):
        outcome = outcome_of(row)
        totals["detected_requests"] += bool(row["masked"] or row["allowed"])
        totals["blocked_requests"] += outcome == "blocked"
        totals["rejected"] += row["action"] in ("rejected", "cancelled")
        totals["masked_values"] += row["masked"]
        totals["allowed_values"] += row["allowed"]
        totals["requests_with_usage"] += has_usage(row)
        index = int(stamp.timestamp() // step) - first // step
        bucket = timeline["buckets"][min(max(index, 0), size - 1)]
        bucket[outcome] += 1
        for column in TOKEN_COLUMNS.values():
            totals[column] += row[column] or 0
            bucket[column] += row[column] or 0
        for method, label, rule, count in detection_keys(row["detections"]):
            by_label[label][method] += count
            by_department[row["department"] or "—"][method] += count
            item = rules.setdefault((method, label, rule), {"rule": rule or None, "label": label, "method": method,
                                                            "count": 0, "requests": 0})
            item["count"] += count
            item["requests"] += 1
    labels = [{"label": item.pop("key"), **item} for item in by_method(by_label)]
    return {
        "totals": totals,
        "timeline": timeline,
        "detections": {"by_label": labels,
                       "by_method": {m: sum(item[m] for item in labels) for m in METHODS},
                       "by_department": by_method(by_department),
                       "by_rule": sorted(rules.values(), key=lambda item: (-item["count"], item["label"]))},
        "tokens_by": {
            "model": grouped(rows, lambda row: row["model"]),
            "department": grouped(rows, lambda row: row["department"]),
            "user": grouped(rows, sender_of),
        },
    }


ANALYTICS_COLUMNS = ("ts, action, masked, allowed, blocked, model, department, user, username, device_id, "
                     "input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, detections")


def clause(conditions) -> str:
    return " WHERE " + " AND ".join(conditions) if conditions else ""


def facets(con) -> dict:
    rows = con.execute("SELECT DISTINCT department, labels, model, path, endpoint, policy_version, client_app, "
                       "client_addr FROM traces").fetchall()
    return {
        "versions": sorted({r["policy_version"] for r in rows if r["policy_version"] is not None}, reverse=True),
        "apps": sorted({r["client_app"] for r in rows if r["client_app"]}),
        "addrs": sorted({r["client_addr"] for r in rows if r["client_addr"]}),
        "services": list(SERVICES), "results": list(RESULTS), "blocked_by": list(BLOCKED_BY),
        "departments": sorted({r["department"] for r in rows if r["department"]}),
        "labels": sorted({v for r in rows for v in (r["labels"] or "").split(",") if v}),
        "models": sorted({r["model"] for r in rows if r["model"]}),
        "hosts": sorted({r["path"].split("/", 1)[0] for r in rows if r["path"] and not r["path"].startswith("/")}),
        "endpoints": sorted({r["endpoint"] for r in rows if r["endpoint"]}),
        "methods": list(METHODS), "actions": list(ACTIONS), "ranges": list(RANGES),
    }


def search(params: dict, path: Path | None = None, now: datetime | None = None, full: bool = True) -> dict:
    """Danh sách trace mới nhất trước, lọc theo params (q [+ deep=1], action, method, label, department,
    source, provider, path, model, outcome = masked / blocked / clean, range = 1h / 24h / 7d / 30d hoặc from / to),
    phân trang bằng cursor; kèm số liệu biểu đồ (analytics) trên cùng tập đã lọc. Chỉ đọc (reader)."""
    now = now or datetime.now(timezone.utc)
    where, args, window = filters(params, now, full)
    page_where, page_args = list(where), list(args)
    if cursor := params.get("cursor"):
        page_where.append("seq < ?")
        page_args.append(int(cursor))
    limit = min(max(int(params.get("limit") or 50), 1), 200)
    with closing(reader(path or TRACE_DB)) as con:
        rows = con.execute(f"SELECT seq, {SUMMARY} FROM traces{clause(page_where)} ORDER BY seq DESC LIMIT ?",
                           (*page_args, limit + 1)).fetchall()
        stats = None
        if not params.get("cursor"):  # trang sau chỉ cần thêm dòng, biểu đồ không đổi
            stats = analytics(con.execute(f"SELECT {ANALYTICS_COLUMNS} FROM traces{clause(where)} ORDER BY seq",
                                          args).fetchall(), window)
        found = facets(con)
    more = len(rows) > limit
    rows = rows[:limit]
    return {"traces": [summary(r) for r in rows], "next": str(rows[-1]["seq"]) if more else None,
            "analytics": stats, "facets": found}


def sender_key(row) -> tuple:
    return row["source"], row["username"], row["device_id"]


def session_key(row) -> tuple:
    """Hội thoại web nếu có, còn lại theo người gửi (tách phiên theo SESSION_GAP)."""
    return ("conversation", row["conversation_id"]) if row["conversation_id"] else ("sender", *sender_key(row))


def sessions(params: dict, path: Path | None = None, now: datetime | None = None) -> dict:
    """Phiên: mọi request của một hội thoại web (conversation_id), dù cách nhau bao lâu; request không có
    hội thoại thì là các request liên tiếp (theo thời gian) của cùng người gửi (nguồn + tài khoản + thiết bị),
    request sau cách request trước không quá SESSION_GAP. Mới nhất trước, tối đa MAX_SESSIONS phiên,
    mỗi phiên kèm danh sách request theo thứ tự thời gian. Bộ lọc giống search (áp trước khi gom)."""
    now = now or datetime.now(timezone.utc)
    where, args, _ = filters(params, now)
    with closing(reader(path or TRACE_DB)) as con:
        rows = con.execute(f"SELECT {SUMMARY} FROM traces{clause(where)} ORDER BY seq", args).fetchall()
        found = facets(con)
    open_sessions, done = {}, []
    for row in rows:
        stamp = datetime.fromisoformat(row["ts"])
        key = session_key(row)
        current = open_sessions.get(key)
        if current is None or (key[0] == "sender" and stamp - current["last"] > SESSION_GAP):
            if current is not None:
                done.append(current)
            current = open_sessions[key] = {"rows": [], "last": stamp}
        current["rows"].append(row)
        current["last"] = stamp
    done += open_sessions.values()
    done.sort(key=lambda item: item["last"], reverse=True)
    out = []
    for item in done[:MAX_SESSIONS]:
        members = item["rows"]
        first, last = members[0], members[-1]
        out.append({
            "id": first["id"], "conversation_id": first["conversation_id"], "start": first["ts"], "end": last["ts"],
            "duration_ms": (item["last"] - datetime.fromisoformat(first["ts"])).total_seconds() * 1000,
            **{k: next((m[k] for m in reversed(members) if m[k]), None)
               for k in ("source", "username", "device_id", "user", "department")},
            "requests": len(members),
            "rejected": sum(m["action"] in ("rejected", "cancelled") for m in members),
            "blocked": sum(bool(m["blocked"]) for m in members),
            "detected": sum(bool(m["masked"] or m["allowed"]) for m in members),
            "masked": sum(m["masked"] for m in members),
            "models": sorted({m["model"] for m in members if m["model"]}),
            "paths": sorted({m["path"] for m in members if m["path"]}),
            **{column: sum(m[column] or 0 for m in members) for column in TOKEN_COLUMNS.values()},
            "requests_with_usage": sum(has_usage(m) for m in members),
            "traces": [summary(m) for m in members],
        })
    return {"sessions": out, "total": len(done), "facets": found}


def get(trace_id: str, path: Path | None = None) -> dict | None:
    """Một trace đầy đủ, kèm previous_id / next_id: request trước / sau của cùng hội thoại (web) hoặc
    cùng người gửi (ứng dụng + máy) tới cùng path (để so sánh hai request liên tiếp như diff của claude-tap)."""
    with closing(reader(path or TRACE_DB)) as con:
        row = con.execute(f"SELECT seq, {SUMMARY}, detail FROM traces WHERE id = ?", (trace_id,)).fetchone()
        if row is None:
            return None
        # Traffic network không có username / device_id: cùng ứng dụng và cùng máy gửi thay cho người gửi.
        same = ("path IS ? AND provider IS ? AND source IS ? AND username IS ? AND device_id IS ? "
                "AND conversation_id IS ? AND client_app IS ? AND client_addr IS ?",
                (row["path"], row["provider"], row["source"], row["username"], row["device_id"],
                 row["conversation_id"], row["client_app"], row["client_addr"]))
        neighbour = lambda op, order: con.execute(  # noqa: E731
            f"SELECT id FROM traces WHERE seq {op} ? AND {same[0]} ORDER BY seq {order} LIMIT 1",
            (row["seq"], *same[1])).fetchone()
        previous, following = neighbour("<", "DESC"), neighbour(">", "ASC")
    detail = json.loads(row["detail"])
    out = summary(row)
    flow = flow_of({**dict(row), "blocked": row["blocked"]}, detail)
    for finding in detail.get("findings") or []:
        finding["service"] = service_of(finding)
        finding["sources"] = sorted(sources_of(finding))
        finding["layer"] = layer_of(finding)
    return {**out, **detail, "result": result_of(row["action"], row["masked"]), "flow": flow,
            "previous_id": previous["id"] if previous else None, "next_id": following["id"] if following else None}


def export(params: dict, path: Path | None = None, now: datetime | None = None) -> dict:
    """Trace đầy đủ (mới nhất trước, tối đa EXPORT_MAX) theo cùng bộ lọc, để tải về dạng JSONL."""
    now = now or datetime.now(timezone.utc)
    where, args, _ = filters(params, now)
    with closing(reader(path or TRACE_DB)) as con:
        rows = con.execute(f"SELECT seq, {SUMMARY}, detail FROM traces{clause(where)} ORDER BY seq DESC LIMIT ?",
                           (*args, EXPORT_MAX + 1)).fetchall()
    return {"traces": [{**summary(r), **json.loads(r["detail"])} for r in rows[:EXPORT_MAX]],
            "truncated": len(rows) > EXPORT_MAX, "limit": EXPORT_MAX}


# --- danh sách Traces: mỗi request đã xử lý một dòng (GET /api/activity) ---------------------------------------------
# docs/design/2026-12-12-traces-monitoring-redesign.md mục 4. Chỉ đọc (reader); không gọi search() (tính analytics).
ACTIVITY_RANGES = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7),
                   "30d": timedelta(days=30), "90d": timedelta(days=90)}  # all: không giới hạn thời gian
ACTIVITY_KINDS = ("trace",)  # Traces chỉ còn trace; cursor cũ của dòng gộp bị từ chối
ACTIVITY_LIMIT = 50
ACTIVITY_CURSOR_MAX = 4096  # ký tự của cursor (base64url); server cắt tham số ở mức này
RESULT_SQL = {"blocked": "action = 'rejected'", "error": "action = 'upstream_error'", "cancelled": "action = 'cancelled'",
              "failed": "action IN ('cancelled', 'upstream_error')",  # link cũ (trước khi tách Lỗi / Huỷ)
              "filtered": "action NOT IN ('rejected', 'cancelled', 'upstream_error') AND masked > 0",
              "passed": "action NOT IN ('rejected', 'cancelled', 'upstream_error') AND masked = 0"}


def activity_window(params: dict, now: datetime) -> tuple[datetime | None, datetime | None]:
    """Khoảng [từ, đến) của danh sách. from / to (ISO 8601 có múi giờ) được ưu tiên; không có thì range (mặc định
    24h; all = không giới hạn). Range không có đến thì đến = bây giờ."""
    since = instant(params["from"]) if params.get("from") else None
    until = instant(params["to"]) if params.get("to") else None
    if since is None and until is None:
        span = params.get("range") or "24h"
        if span == "all":
            return None, None
        if span not in ACTIVITY_RANGES:
            raise ValueError("range lạ")
        since, until = now - ACTIVITY_RANGES[span], now
    if since and until and since > until:
        raise ValueError("from sau to")
    return since, until


ACTIVITY_SORTS = ("time", "duration", "tokens")
ACTIVITY_LIST_MAX = 20     # số giá trị tối đa của một bộ lọc nhiều giá trị
ACTIVITY_VALUE_MAX = 300   # ký tự tối đa của một giá trị
STATUS_CLASSES = {"2xx": (200, 299), "3xx": (300, 399), "4xx": (400, 499), "5xx": (500, 599)}
TOKENS_SQL = ("CASE WHEN input_tokens IS NULL AND output_tokens IS NULL THEN -1 "
              "ELSE COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0) END")
SORT_SQL = {"duration": "COALESCE(duration_ms, -1)", "tokens": TOKENS_SQL}
FACET_LIMIT = 50


def encode_cursor(row: dict, sort: str = "time") -> str:
    """Cursor: base64url (không đệm) của mảng JSON [ts, kind, key] của dòng cuối trang; khi sắp theo độ trễ / token
    thêm [sort, giá trị] (-1 = không có). Không chứa IP."""
    data = [row["ts"], row["kind"], row["key"]]
    if sort != "time":
        value = row["duration_ms"] if sort == "duration" else row["tokens"]
        data += [sort, -1 if value is None else value]
    raw = json.dumps(data, ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(text: str) -> tuple:
    """Ngược lại encode_cursor: (ts, kind, key) hoặc (ts, kind, key, sort, giá trị). Sai định dạng / kiểu / thành phần
    -> ValueError."""
    if len(text) > ACTIVITY_CURSOR_MAX or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise ValueError("cursor hỏng")
    try:
        data = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except (ValueError, RecursionError):  # gồm lỗi base64 và lỗi JSON / UTF-8
        raise ValueError("cursor hỏng") from None
    if not (isinstance(data, list) and len(data) in (3, 5) and all(isinstance(v, str) for v in data[:3])):
        raise ValueError("cursor hỏng")
    ts, kind, key = data[:3]
    if kind not in ACTIVITY_KINDS or len(key) > ACTIVITY_CURSOR_MAX:
        raise ValueError("cursor hỏng")
    try:
        stamp = instant(ts)
    except ValueError:
        raise ValueError("cursor hỏng") from None
    out = (stamp.isoformat(timespec="seconds"), kind, key)  # dạng lưu trong DB (giây, UTC)
    if len(data) == 3:
        return out
    sort, value = data[3:]
    if sort not in SORT_SQL or isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise ValueError("cursor hỏng")
    return (*out, sort, value)


def split_target(value: str | None) -> tuple[str | None, str | None]:
    """Cột path của trace ("host/path") -> (host, path). Không có host (path bắt đầu bằng /) thì host là None."""
    if not value:
        return None, None
    if value.startswith("/"):
        return None, value
    host, slash, rest = value.partition("/")
    return host, (slash + rest) if slash else None


def activity_tokens(row) -> int | None:
    """input + output của trace; NULL khi cả hai đều NULL (phản hồi không có usage)."""
    values = [row["input_tokens"], row["output_tokens"]]
    if values[0] is None and values[1] is None:
        return None
    return sum(v or 0 for v in values)


def activity_row(row, full: bool) -> dict:
    """Một dòng của danh sách Traces. Viewer (full=False) không có client_addr và preview."""
    host, path = split_target(row["path"])
    out = {"kind": "trace", "key": row["key"], "ts": row["ts"], "host": host, "port": None,
           "method": row["method"] or None, "path": path, "client_app": row["client_app"],
           "result": result_of(row["action"], row["masked"] or 0), "status": row["status"],
           "duration_ms": row["duration_ms"], "blocked_by": row["blocked_by"], "endpoint": row["endpoint"],
           "policy_version": row["policy_version"], "tokens": activity_tokens(row), "model": row["model"],
           "capture": row["capture"] or "forward"}
    if full:  # câu hỏi cuối đã che và IP máy gửi: chỉ admin (viewer không có khoá này)
        out["preview"] = row["preview"] or ""
        out["client_addr"] = row["client_addr"]
    return out


def escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def listed(params: dict, key: str, allowed=None, case=None) -> list[str]:
    """Bộ lọc nhiều giá trị (cách nhau bằng dấu phẩy, OR trong cùng trường). Quá nhiều / quá dài / ngoài danh sách
    cho phép -> ValueError."""
    values = [v.strip() for v in (params.get(key) or "").split(",") if v.strip()]
    if len(values) > ACTIVITY_LIST_MAX or any(len(v) > ACTIVITY_VALUE_MAX for v in values):
        raise ValueError(f"{key} quá dài")
    if case is not None:
        values = [case(v) for v in values]
    if allowed is not None and any(v not in allowed for v in values):
        raise ValueError(f"{key} lạ")
    return list(dict.fromkeys(values))


def at_least(params: dict, key: str) -> float | None:
    """Ngưỡng ≥ (số không âm); không có -> None, sai -> ValueError."""
    if not params.get(key):
        return None
    value = float(params[key])
    if not 0 <= value < 1e12:  # NaN cũng không qua
        raise ValueError(f"{key} ngoài khoảng")
    return value


def either(conditions: list[str]) -> str:
    return conditions[0] if len(conditions) == 1 else "(" + " OR ".join(conditions) + ")"


def trace_filters(params: dict) -> tuple[list[str], list]:
    """Điều kiện theo kết quả, version, bước chặn, endpoint, model, status, nhãn, service, cách bắt, hội thoại, ngưỡng
    độ trễ / token (không gồm thời gian / q / host / method / path / ứng dụng)."""
    where, args = [], []
    result = params.get("result") or ""
    if result and result not in RESULT_SQL:
        raise ValueError("result lạ")
    if result:
        where.append(RESULT_SQL[result])
    if version := params.get("version"):
        where.append("COALESCE(policy_version, 0) = ?")
        args.append(int(version))
    for column, values in (("blocked_by", listed(params, "blocked_by", BLOCKED_BY)),
                           ("endpoint", listed(params, "endpoint")), ("model", listed(params, "model"))):
        if values:
            where.append(f"{column} IN ({', '.join('?' * len(values))})")
            args += values
    if statuses := listed(params, "status"):
        conditions = []
        for value in statuses:
            if value.lower() in STATUS_CLASSES:
                conditions.append("status BETWEEN ? AND ?")
                args += STATUS_CLASSES[value.lower()]
            elif re.fullmatch(r"[1-5][0-9]{2}", value):
                conditions.append("status = ?")
                args.append(int(value))
            else:
                raise ValueError("status lạ")
        where.append(either(conditions))
    for column, values in (("labels", listed(params, "label")), ("services", listed(params, "service", SERVICES))):
        if values:
            where.append(either([f"{column} LIKE ? ESCAPE '\\'"] * len(values)))
            args += [f"%,{escape_like(v)},%" for v in values]
    if captures := listed(params, "capture", CAPTURES):
        where.append(either(["capture IN ('', 'forward')" if c == "forward" else "capture = 'reverse'"
                             for c in captures]))
    if conversation := (params.get("conversation") or "").strip():
        if len(conversation) > ACTIVITY_VALUE_MAX:
            raise ValueError("conversation quá dài")
        where.append("conversation_id = ?")
        args.append(conversation)
    if (value := at_least(params, "min_ms")) is not None:
        where.append("duration_ms >= ?")
        args.append(value)
    if (value := at_least(params, "min_tokens")) is not None:
        where.append(f"{TOKENS_SQL} >= ?")
        args.append(value)
    return where, args


def shared_filters(params: dict) -> dict:
    """Host, method, path (tiền tố hoặc chính xác), ứng dụng: kiểm tra và chuẩn hoá giá trị."""
    hosts_ = listed(params, "host", case=lambda v: v.lower().rstrip("."))
    methods = listed(params, "method", case=str.upper)
    if any(not re.fullmatch(r"[A-Z]{1,16}", m) for m in methods):
        raise ValueError("method lạ")
    paths = listed(params, "path")
    if any(not p.startswith("/") for p in paths):
        raise ValueError("path phải bắt đầu bằng /")
    exact = (params.get("path_match") or "prefix") == "exact"
    if params.get("path_match") not in (None, "", "prefix", "exact"):
        raise ValueError("path_match lạ")
    return {"hosts": hosts_, "methods": methods, "paths": paths, "exact": exact, "apps": listed(params, "app")}


def shared_sql(shared: dict) -> tuple[list[str], list]:
    """Điều kiện của host / method / path / ứng dụng trên bảng traces (cột path lưu "host/path")."""
    where, args = [], []
    if shared["hosts"]:
        where.append(either(["(path = ? OR path LIKE ? ESCAPE '\\')"] * len(shared["hosts"])))
        for host in shared["hosts"]:
            args += [host, escape_like(host) + "/%"]
    if shared["methods"]:
        where.append(f"method IN ({', '.join('?' * len(shared['methods']))})")
        args += shared["methods"]
    if shared["paths"]:
        column = "substr(path, instr(path, '/'))"
        if shared["exact"]:
            where.append(either([f"{column} = ?"] * len(shared["paths"])))
            args += shared["paths"]
        else:
            where.append(either([f"{column} LIKE ? ESCAPE '\\'"] * len(shared["paths"])))
            args += [escape_like(p) + "%" for p in shared["paths"]]
    if shared["apps"]:
        where.append(f"client_app IN ({', '.join('?' * len(shared['apps']))})")
        args += shared["apps"]
    return where, args


def activity(params: dict, path: Path | None = None, now: datetime | None = None, full: bool = True) -> dict:
    """Danh sách Traces (mới nhất trước): mỗi request proxy đã xử lý qua inspector một dòng, như mitmweb / MLflow
    (docs/design/2026-12-12-trace-filters-capture.md, mục "Traces chỉ còn trace"). Traffic không giải mã (hosts_seen,
    http_seen) không nằm ở đây mà ở Endpoint › Đã gặp (hosts()). Phân trang bằng cursor (đọc limit + 1 dòng); total là
    số trace khớp bộ lọc trong cửa sổ (không tính cursor), để UI hiện số trang.
    full=False (viewer): không có client_addr, preview. sort=duration / tokens sắp theo độ trễ / token. content=1
    (chỉ admin): q tìm cả trong preview và detail (bản đã che). Tham số sai -> ValueError. Không có traces.db thì trả
    danh sách rỗng và không tạo file."""
    now = now or datetime.now(timezone.utc)
    limit = int(params.get("limit") or ACTIVITY_LIMIT)
    if not 1 <= limit <= 200:
        raise ValueError("limit ngoài 1–200")
    q = (params.get("q") or "").strip()
    if len(q) > 200:
        raise ValueError("q quá 200 ký tự")
    content = params.get("content") == "1"
    if params.get("content") not in (None, "", "0", "1"):
        raise ValueError("content lạ")
    if content and not full:
        raise ValueError("chỉ admin tìm trong nội dung")
    sort = params.get("sort") or "time"
    if sort not in ACTIVITY_SORTS:
        raise ValueError("sort lạ")
    where, args = trace_filters(params)
    sw, sa = shared_sql(shared_filters(params))
    where += sw
    args += sa
    since, until = activity_window(params, now)
    after = decode_cursor(params["cursor"]) if params.get("cursor") else None
    if after is not None and after[3:4] != (() if sort == "time" else (sort,)):
        raise ValueError("cursor không khớp cách sắp xếp")
    window = {"from": since.isoformat() if since else None, "to": until.isoformat() if until else None}
    if since:
        where.append("ts >= ?")
        args.append(since.isoformat())
    if until:
        where.append("ts < ?")
        args.append(until.isoformat())
    if q:
        columns = ("id", "path", "client_app") + (("preview", "detail") if content else ())
        where.append(either([f"{c} LIKE ? ESCAPE '\\'" for c in columns]))
        args += ["%" + escape_like(q) + "%"] * len(columns)
    count_sql, count_args = f"SELECT COUNT(*) FROM traces{clause(where)}", list(args)  # total: mọi trang, không cursor
    sortv = SORT_SQL.get(sort, "NULL")
    sql = (f"SELECT * FROM (SELECT ts, 'trace' AS kind, id AS key, path, method, client_app, client_addr, action, "
           f"status, masked, duration_ms, blocked_by, endpoint, policy_version, preview, input_tokens, output_tokens, "
           f"model, capture, {sortv} AS sortv FROM traces{clause(where)})")
    if sort == "time":
        if after is not None:  # (ts, key) nhỏ hơn dòng cuối trang trước (cùng thứ tự với ORDER BY)
            sql += " WHERE (ts, key) < (?, ?)"
            args += [after[0], after[2]]
        sql += " ORDER BY ts DESC, key DESC LIMIT ?"
    else:
        if after is not None:
            sql += " WHERE (sortv, ts, key) < (?, ?, ?)"
            args += [after[4], after[0], after[2]]
        sql += " ORDER BY sortv DESC, ts DESC, key DESC LIMIT ?"
    try:
        con = reader(path or TRACE_DB)
    except NoTraces:  # chưa có DB: không tạo file, không có dòng nào
        return {"rows": [], "next": None, "window": window, "total": 0}
    with closing(con):
        found = con.execute(sql, (*args, limit + 1)).fetchall()
        total = con.execute(count_sql, count_args).fetchone()[0]
    rows = [activity_row(row, full) for row in found[:limit]]
    return {"rows": rows, "next": encode_cursor(rows[-1], sort) if len(found) > limit else None, "window": window,
            "total": total}


def activity_facets(params: dict, path: Path | None = None, now: datetime | None = None) -> dict:
    """Giá trị có trong trace của khoảng thời gian (range / from / to) kèm số dòng, cho menu Bộ lọc của Traces:
    [[giá trị, số]] nhiều nhất trước, tối đa FACET_LIMIT mỗi trường. Không có IP, không có nội dung (nhãn là tên nhãn)."""
    now = now or datetime.now(timezone.utc)
    since, until = activity_window(params, now)
    counters = {name: Counter() for name in ("host", "method", "path", "model", "app", "status", "label", "service",
                                             "endpoint", "blocked_by", "version", "capture")}
    window = {"from": since.isoformat() if since else None, "to": until.isoformat() if until else None}
    try:
        con = reader(path or TRACE_DB)
    except NoTraces:
        return {name: [] for name in counters} | {"window": window}

    def add(name: str, value) -> None:
        if value not in (None, ""):
            counters[name][value] += 1

    where = [*(["ts >= ?"] if since else []), *(["ts < ?"] if until else [])]
    args = [*([since.isoformat()] if since else []), *([until.isoformat()] if until else [])]
    with closing(con):
        for row in con.execute("SELECT path, method, model, client_app, status, labels, services, endpoint, blocked_by, "
                               f"policy_version, capture FROM traces{clause(where)}", args):
            host, target = split_target(row["path"])
            for name, value in (("host", host), ("method", row["method"]), ("path", target), ("model", row["model"]),
                                ("app", row["client_app"]), ("status", row["status"]), ("endpoint", row["endpoint"]),
                                ("blocked_by", row["blocked_by"]), ("version", row["policy_version"]),
                                ("capture", row["capture"] or "forward")):
                add(name, value)
            for label in (row["labels"] or "").split(","):
                add("label", label)
            for service in (row["services"] or "").split(","):
                add("service", service)
    out = {name: [[value, n] for value, n in counter.most_common(FACET_LIMIT)] for name, counter in counters.items()}
    return {**out, "window": window}


# --- Monitoring: đọc bảng metrics (chỉ đọc) ---------------------------------------------------------------------------
MONITOR_RANGES = {"24h": timedelta(days=1), "7d": timedelta(days=7), "30d": timedelta(days=30),
                  "90d": timedelta(days=90)}
MONITOR_FILTERS = (("endpoint", "endpoint"), ("app", "client_app"), ("model", "model"),
                   ("result", "result"), ("blocked_by", "blocked_by"))


def hour_floor(stamp: datetime) -> str:
    return stamp.replace(minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def metric_filters(params: dict, now: datetime) -> tuple[list[str], list, tuple]:
    """WHERE cho bảng metrics: endpoint, app, model, result, blocked_by; khoảng thời gian range (24h / 7d /
    30d / 90d / all, mặc định 7d) hoặc from / to (ISO 8601 có múi giờ). Đơn vị là giờ."""
    where, args = [], []
    for key, column in MONITOR_FILTERS:
        if not (value := params.get(key)):
            continue
        where.append(f"{column} = ?")
        args.append(value)
    since = instant(params["from"]) if params.get("from") else None
    until = instant(params["to"]) if params.get("to") else None
    if since and until and since > until:
        raise ValueError("from sau to")
    if since is None and until is None:
        span = params.get("range") or "7d"
        if span != "all":
            if span not in MONITOR_RANGES:
                raise ValueError("range lạ")
            since, until = now - MONITOR_RANGES[span], now
    if since:
        where.append("hour >= ?")
        args.append(hour_floor(since))
    if until:
        where.append("hour <= ?")
        args.append(until.isoformat(timespec="seconds"))
    return where, args, (since, until)


def percentile(hist: list[int], p: float, low_at: float | None = None, high_at: float | None = None) -> float | None:
    """Ước lượng phân vị từ histogram LATENCY_BOUNDS (nội suy tuyến tính trong ô), kẹp trong [min, max] đã gặp."""
    total = sum(hist)
    if not total:
        return None
    target, seen, value = p * total, 0, float(LATENCY_BOUNDS[-1])
    for i, count in enumerate(hist):
        if count and seen + count >= target:
            low = LATENCY_BOUNDS[i - 1] if i else 0
            value = low + (LATENCY_BOUNDS[i] - low) * (target - seen) / count
            break
        seen += count
    if low_at is not None:
        value = max(value, low_at)
    if high_at is not None:
        value = min(value, high_at)
    return round(value, 1)


def latency_of(entry: dict) -> dict:
    hist = entry.get("hist") or []
    n = entry.get("n") or 0
    bounds = (entry.get("min"), entry.get("max"))
    return {"n": n, "avg": round(entry.get("sum", 0) / n, 1) if n else None,
            "min": bounds[0], "max": bounds[1], "p50": percentile(hist, .5, *bounds),
            "p95": percentile(hist, .95, *bounds), "p99": percentile(hist, .99, *bounds)}


def aggregate(rows) -> dict:
    """Số liệu của một tập dòng metrics: tổng, theo kết quả, chặn bởi, service, nhãn, rule, độ trễ từng bước, luồng,
    model, NER / vision. Không có chữ của body."""
    totals = dict.fromkeys(METRIC_SUMS, 0)
    results, blocked_by, apps, endpoints, models_used = Counter(), Counter(), Counter(), Counter(), Counter()
    passed_scanned = 0
    data: dict = {}
    first = last = None
    for row in rows:
        for key in METRIC_SUMS:
            totals[key] += row[key] or 0
        results[row["result"]] += row["requests"]
        if row["result"] == "blocked":
            blocked_by[row["blocked_by"]] += row["requests"]
        apps[row["client_app"] or "other"] += row["requests"]
        endpoints[row["endpoint"] or ""] += row["requests"]
        if row["model"]:
            models_used[row["model"]] += row["requests"]
        detail = json.loads(row["data"] or "{}")
        if row["result"] == "passed":
            passed_scanned += detail.get("latency", {}).get("mask", {}).get("n", 0)
        merge_counts(data, detail)
        first = min(first or row["hour"], row["hour"])
        last = max(last or row["hour"], row["hour"])
    labels = []
    for key, count in (data.get("labels") or {}).items():
        service, label, action = (key.split(":", 2) + ["", ""])[:3]
        labels.append({"service": service, "label": label, "action": action, "count": count})
    rules = []
    for key, count in (data.get("rules") or {}).items():
        service, label, rule = (key.split(":", 2) + ["", ""])[:3]
        rules.append({"service": service, "label": label, "rule": rule or None, "count": count})
    latency = {step: latency_of(entry) for step, entry in (data.get("latency") or {}).items() if step in STEPS}
    return {
        "totals": totals, "first_hour": first, "last_hour": last,
        "http": data.get("http", {}), "failures": data.get("failures", {}), "passed_scanned": passed_scanned,
        "results": {r: results.get(r, 0) for r in RESULTS}, "blocked_by": dict(blocked_by.most_common()),
        "services": {s: (data.get("services") or {}).get(s, 0) for s in SERVICES},
        "service_requests": {s: (data.get("service_requests") or {}).get(s, 0) for s in SERVICES},
        "labels": sorted(labels, key=lambda x: -x["count"]), "rules": sorted(rules, key=lambda x: -x["count"]),
        "latency": {step: latency[step] for step in STEPS if step in latency},
        "edges": data.get("edges") or {}, "nodes": data.get("nodes") or {}, "models": data.get("models") or {},
        "ner": data.get("ner") or {}, "vision": data.get("vision") or {}, "images": data.get("images") or {},
        "apps": dict(apps.most_common()), "endpoints": dict(endpoints.most_common()),
        "request_models": dict(models_used.most_common(TOP_GROUPS)),
    }


def metric_timeline(rows, window: tuple) -> dict | None:
    """Theo thời gian (ô >= 1 giờ): số request theo kết quả, giá trị đã che, token, độ trễ p95 của tổng và inspector."""
    if not rows:
        return None
    hours = [datetime.fromisoformat(row["hour"]) for row in rows]
    start = (window[0] or min(hours)).timestamp()
    end = (window[1] or max(hours)).timestamp()
    step = next((s for s in BUCKETS if s >= 3600 and (end - start) / s <= MAX_BUCKETS), BUCKETS[-1])
    first = int(start // step) * step
    size = int(end // step) - int(start // step) + 1
    buckets = [{"t": (first + i * step) * 1000, **dict.fromkeys(RESULTS, 0), "masked": 0, "input_tokens": 0,
                "output_tokens": 0, "_lat": {}} for i in range(size)]
    for row, stamp in zip(rows, hours):
        bucket = buckets[min(max(int(stamp.timestamp() // step) - first // step, 0), size - 1)]
        bucket[row["result"]] += row["requests"]
        for key in ("masked", "input_tokens", "output_tokens"):
            bucket[key] += row[key] or 0
        latency = (json.loads(row["data"] or "{}").get("latency") or {})
        merge_counts(bucket["_lat"], {k: v for k, v in latency.items() if k in ("total", "inspect")})
    for bucket in buckets:
        lat = bucket.pop("_lat")
        for name in ("total", "inspect"):
            entry = lat.get(name) or {}
            bucket[f"p95_{name}"] = percentile(entry.get("hist") or [], .95, entry.get("min"), entry.get("max"))
    return {"bucket_seconds": step, "buckets": buckets}


def metric_facets(con) -> dict:
    rows = con.execute("SELECT DISTINCT endpoint, client_app, model FROM metrics").fetchall()
    return {"endpoints": sorted({r["endpoint"] for r in rows if r["endpoint"]}),
            "apps": sorted({r["client_app"] for r in rows if r["client_app"]}),
            "models": sorted({r["model"] for r in rows if r["model"]}),
            "results": list(RESULTS), "blocked_by": list(BLOCKED_BY), "services": list(SERVICES),
            "steps": list(STEPS), "ranges": [*MONITOR_RANGES, "all"], "latency_bounds": list(LATENCY_BOUNDS)}


def result_groups(rows, column: str) -> list[dict]:
    """Các nguồn nhiều request nhất, mỗi request chỉ thuộc một kết quả trong từng nhóm."""
    groups = defaultdict(Counter)
    for row in rows:
        groups[row[column]][row["result"]] += row["requests"]
    return [{"name": key, "requests": counts.total(), "results": dict(counts)}
            for key, counts in sorted(groups.items(), key=lambda item: -item[1].total())[:TOP_GROUPS]]


def monitoring(params: dict, path: Path | None = None, now: datetime | None = None) -> dict:
    """Số liệu request theo thời gian và nguồn, chỉ đọc bảng metrics."""
    where, args, window = metric_filters(params, now or datetime.now(timezone.utc))
    with closing(reader(path or TRACE_DB)) as con:
        rows = con.execute(f"SELECT * FROM metrics{clause(where)} ORDER BY hour", args).fetchall()
        found = metric_facets(con)
    return {"overview": aggregate(rows), "timeline": metric_timeline(rows, window),
            "groups": {key: result_groups(rows, column) for key, column in
                       (("app", "client_app"), ("endpoint", "endpoint"), ("model", "model"))},
            "facets": found, "window": [w.isoformat(timespec="seconds") if w else None for w in window]}
