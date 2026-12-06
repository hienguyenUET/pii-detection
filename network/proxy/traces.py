"""Trace từng request đi qua proxy cho trang Traces (chỉ admin) của web.

Mỗi request tới provider (kể cả bị chặn) là một trace trong logs/traces.db (PROXY_TRACE_DB):
header + body của request và response, các span (xác thực, policy, che, upstream, stream),
các lần phát hiện dữ liệu nhạy cảm (nhãn, phương pháp dictionary / regex / ner, rule, placeholder)
và số token vào / ra / cache đọc từ usage trong phản hồi của provider (JSON hoặc SSE).
Phiên (sessions): request của web gom theo hội thoại (conversation_id, id trong lịch sử chat của backend);
request không có hội thoại (laptop) là các request liên tiếp của cùng người gửi, cách nhau không quá SESSION_GAP.

Không bao giờ lưu:
  - token, key, cookie: header nhạy cảm thay bằng "***" (redact_headers);
  - body gốc chưa che: chỉ lưu body đã che, đúng thứ đã (hoặc sẽ) gửi lên provider. Request bị chặn
    sau khi quét thì lưu bản che hết mọi nhãn (bỏ qua allow_labels), vì không có gì được gửi đi;
  - giá trị gốc trong findings (chỉ có placeholder và khoá bản ghi).
Base64 của ảnh / tệp được rút gọn, body dài quá MAX_BODY bị cắt (truncated); usage ở cuối luồng
vẫn đọc được nhờ phần đuôi (TAIL byte cuối) của phản hồi.

Giữ PROXY_TRACE_KEEP trace mới nhất (mặc định 2000, 0 = tắt trace). Lỗi khi ghi trace không bao giờ làm hỏng request.
Đọc qua GET /internal/traces và /internal/traces/<id> của proxy (service token + tài khoản admin).
Chỉ dùng thư viện chuẩn.
"""
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # network/
TRACE_DB = Path(os.environ.get("PROXY_TRACE_DB", ROOT / "logs" / "traces.db"))
KEEP = int(os.environ.get("PROXY_TRACE_KEEP", "2000"))
MAX_BODY = 512 * 1024
TAIL = 64 * 1024  # đuôi phản hồi giữ riêng để đọc usage khi body bị cắt
SECRET_HEADERS = {"authorization", "x-api-key", "proxy-authorization", "cookie", "set-cookie"}
BLOB_KEYS = {"data", "file_data"}
METHODS = ("dictionary", "regex", "ner")
ACTIONS = ("forwarded", "dry_run", "rejected", "cancelled")
OUTCOMES = ("clean", "detected", "rejected", "blocked")  # thứ tự chồng cột của biểu đồ request
RANGES = {"1h": timedelta(hours=1), "24h": timedelta(days=1), "7d": timedelta(days=7), "30d": timedelta(days=30)}
BUCKETS = (60, 300, 900, 1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400, 7 * 86400)
MAX_BUCKETS = 36
TOP_GROUPS = 8  # biểu đồ token theo nhóm: còn lại gộp vào "khác"
SESSION_GAP = timedelta(minutes=30)
MAX_SESSIONS = 200
EXPORT_MAX = 200
VERSION = 3  # PRAGMA user_version: tăng khi thêm cột (ADDED_COLUMNS) hoặc cột tính từ detail đổi cách tính
TOKEN_KEYS = ("input", "output", "cache_read", "cache_write")

SCHEMA = """CREATE TABLE IF NOT EXISTS traces (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    id          TEXT NOT NULL UNIQUE,      -- request_id, trùng audit.jsonl
    ts          TEXT NOT NULL,
    method      TEXT, path TEXT, provider TEXT, source TEXT, username TEXT, device_id TEXT,
    user        TEXT, department TEXT, model TEXT,
    conversation_id TEXT,                   -- hội thoại web (X-Conversation-Id); NULL với laptop
    action      TEXT, status INTEGER, reason TEXT, duration_ms REAL,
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
           "action, status, "
           "reason, duration_ms, masked, allowed, blocked, methods, labels, preview, input_tokens, output_tokens, "
           "cache_read_tokens, cache_write_tokens")
ADDED_COLUMNS = {"input_tokens": "INTEGER", "output_tokens": "INTEGER", "cache_read_tokens": "INTEGER",
                 "cache_write_tokens": "INTEGER", "detections": "TEXT NOT NULL DEFAULT '{}'",
                 "conversation_id": "TEXT"}
TOKEN_COLUMNS = dict(zip(TOKEN_KEYS, ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")))


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")  # proxy ghi từ nhiều luồng trong lúc admin đọc
    con.execute(SCHEMA)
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
            for row in con.execute("SELECT seq, detail FROM traces").fetchall():
                detail = json.loads(row["detail"])
                response = detail.get("response") or {}
                usage = usage_of(response.get("content_type") or "", response.get("body") or "")
                con.execute("UPDATE traces SET input_tokens = ?, output_tokens = ?, cache_read_tokens = ?, "
                            "cache_write_tokens = ?, detections = ? WHERE seq = ?",
                            (*(usage[k] for k in TOKEN_KEYS),
                             json.dumps(detection_counts(detail.get("findings") or [])), row["seq"]))
            con.execute(f"PRAGMA user_version = {VERSION}")
        con.commit()
    except BaseException:
        con.rollback()
        raise


def redact_headers(items) -> list[list[str]]:
    """[[tên, giá trị]] giữ thứ tự; header chứa token / key / cookie chỉ còn kiểu xác thực."""
    out = []
    for name, value in items:
        if name.lower() in SECRET_HEADERS:
            scheme = value.split(" ", 1)[0] if " " in value and name.lower().endswith("authorization") else ""
            value = f"{scheme} ***".strip()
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
    """Ghi một trace (dict từ reverse_proxy.Handler.finish_trace) rồi bỏ trace cũ quá KEEP."""
    if KEEP <= 0:
        return
    findings = trace.get("findings") or []
    entry = trace["entry"]
    usage = trace.get("usage") or no_usage()
    row = {
        **{k: entry.get(k) for k in ("ts", "method", "path", "provider", "source", "username", "device_id", "user",
                                     "department", "model", "conversation_id", "action", "status", "reason")},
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
        "detail": json.dumps({k: trace.get(k) for k in ("request", "response", "spans", "findings", "policy",
                                                         "unscanned_files")}, ensure_ascii=False),
    }
    with closing(connect(path or TRACE_DB)) as con, con:
        con.execute(f"INSERT OR REPLACE INTO traces ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                    tuple(row.values()))
        con.execute("DELETE FROM traces WHERE seq <= (SELECT MAX(seq) FROM traces) - ?", (KEEP,))


def summary(row: sqlite3.Row) -> dict:
    out = {k: row[k] for k in row.keys() if k not in ("detail", "seq")}
    for key in ("blocked", "methods", "labels"):
        out[key] = [v for v in (row[key] or "").split(",") if v]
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


def filters(params: dict, now: datetime) -> tuple[list[str], list, tuple[datetime | None, datetime | None]]:
    """Điều kiện WHERE dùng chung cho bảng và biểu đồ (bộ lọc áp cho mọi thứ bên dưới nó), kèm khung thời gian
    (start, end) cho trục biểu đồ: None = lấy theo trace đầu / cuối của tập đã lọc."""
    where, args = [], []
    if q := params.get("q", "").strip():
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        # deep=1: tìm cả trong toàn bộ nội dung đã lưu (body request / response đã che, tool, header đã ẩn key).
        columns = ("id", "username", "user", "device_id", "conversation_id", "path", "model", "preview", "reason")
        columns += ("detail",) if params.get("deep") == "1" else ()
        where.append("(" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in columns) + ")")
        args += [like] * len(columns)
    for key in ("action", "department", "source", "provider", "path", "model"):
        if value := params.get(key):
            where.append(f"{key} = ?")
            args.append(value)
    if value := params.get("conversation"):
        where.append("conversation_id = ?")
        args.append(value)
    if value := params.get("method"):
        where.append("methods LIKE ?")
        args.append(f"%,{value},%")
    if value := params.get("label"):
        where.append("labels LIKE ?")
        args.append(f"%,{value},%")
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
    rows = con.execute("SELECT DISTINCT department, labels, model FROM traces").fetchall()
    return {
        "departments": sorted({r["department"] for r in rows if r["department"]}),
        "labels": sorted({v for r in rows for v in (r["labels"] or "").split(",") if v}),
        "models": sorted({r["model"] for r in rows if r["model"]}),
        "methods": list(METHODS), "actions": list(ACTIONS), "ranges": list(RANGES),
    }


def search(params: dict, path: Path | None = None, now: datetime | None = None) -> dict:
    """Danh sách trace mới nhất trước, lọc theo params (q [+ deep=1], action, method, label, department,
    source, provider, path, model, outcome = masked / blocked / clean, range = 1h / 24h / 7d / 30d hoặc from / to),
    phân trang bằng cursor; kèm số liệu biểu đồ (analytics) trên cùng tập đã lọc."""
    now = now or datetime.now(timezone.utc)
    where, args, window = filters(params, now)
    page_where, page_args = list(where), list(args)
    if cursor := params.get("cursor"):
        page_where.append("seq < ?")
        page_args.append(int(cursor))
    limit = min(max(int(params.get("limit") or 50), 1), 200)
    with closing(connect(path or TRACE_DB)) as con:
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
    with closing(connect(path or TRACE_DB)) as con:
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
    cùng người gửi (laptop) tới cùng path (để so sánh hai request liên tiếp như diff của claude-tap)."""
    with closing(connect(path or TRACE_DB)) as con:
        row = con.execute(f"SELECT seq, {SUMMARY}, detail FROM traces WHERE id = ?", (trace_id,)).fetchone()
        if row is None:
            return None
        same = ("path IS ? AND provider IS ? AND source IS ? AND username IS ? AND device_id IS ? "
                "AND conversation_id IS ?", (row["path"], row["provider"], row["source"], row["username"],
                                             row["device_id"], row["conversation_id"]))
        neighbour = lambda op, order: con.execute(  # noqa: E731
            f"SELECT id FROM traces WHERE seq {op} ? AND {same[0]} ORDER BY seq {order} LIMIT 1",
            (row["seq"], *same[1])).fetchone()
        previous, following = neighbour("<", "DESC"), neighbour(">", "ASC")
    return {**summary(row), **json.loads(row["detail"]),
            "previous_id": previous["id"] if previous else None, "next_id": following["id"] if following else None}


def export(params: dict, path: Path | None = None, now: datetime | None = None) -> dict:
    """Trace đầy đủ (mới nhất trước, tối đa EXPORT_MAX) theo cùng bộ lọc, để tải về dạng JSONL."""
    now = now or datetime.now(timezone.utc)
    where, args, _ = filters(params, now)
    with closing(connect(path or TRACE_DB)) as con:
        rows = con.execute(f"SELECT seq, {SUMMARY}, detail FROM traces{clause(where)} ORDER BY seq DESC LIMIT ?",
                           (*args, EXPORT_MAX + 1)).fetchall()
    return {"traces": [{**summary(r), **json.loads(r["detail"])} for r in rows[:EXPORT_MAX]],
            "truncated": len(rows) > EXPORT_MAX, "limit": EXPORT_MAX}
