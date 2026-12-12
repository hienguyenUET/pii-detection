#!/usr/bin/env python3
"""Admin UI của proxy: cấu hình bảng endpoint (host nào được giải mã, endpoint nào che / cho qua / chặn), xem endpoint
proxy đã gặp, xem / kích hoạt version policy, xem trace request (docs/design/2026-12-10-admin-traces.md) và
Monitoring: số liệu tổng hợp theo version, so sánh version kiểu MLflow (docs/design/2026-12-11-admin-monitoring.md),
và Monitoring › Service: uptime / downtime, restart service (docs/design/2026-12-11-service-health.md, admin/services.py).

    cd network && uv run admin/server.py                              # http://127.0.0.1:8070
    cd network && uv run admin/users.py add <tên> --role admin       # tạo tài khoản (hỏi mật khẩu)

Đăng nhập bằng accounts.users (role dept_admin). Schema policy dùng chung chuỗi kết nối với proxy
(docs/design/2026-12-11-live-rules-endpoint-config.md): sửa bảng endpoint là ghi ngay (không thuộc version); mỗi thao
tác sửa rule PII tạo một bản sửa và kích hoạt ngay; version là bản chụp rule hiện có, tạo lúc nào cũng được. Người sửa
ghi vào author; proxy nhận thay đổi trong vài giây. Role viewer chỉ xem; admin được sửa, tạo / kích hoạt version, xoá
danh sách đã gặp.

Không chạm dữ liệu chưa che: endpoint đã gặp chỉ có host, method, path đã chuẩn hoá và tên khoá của body; trace chỉ có
body đã che (đọc traces.db CHỈ ĐỌC, PROXY_TRACE_DB; thao tác ghi duy nhất là admin xoá bảng hosts_seen ở Traces › Traffic). Trace có phản hồi của provider và giá trị policy cho gửi nguyên
văn, nên viewer chỉ xem số liệu + danh sách (không câu hỏi xem trước, không tìm trong nội dung, không thấy IP của
máy gửi); chi tiết và xuất chỉ admin. Monitoring chỉ có số liệu (bảng metrics, không có IP): mọi tài khoản xem được.
Chạy riêng với proxy: `uv run admin` (admin/dev.py, tự tải lại khi sửa code; đặt ADMIN_DEV_RELOAD=1 để mở GET
/dev/reload cho trang theo dõi thay đổi). Không đặt biến này ở production.
Nghe loopback theo mặc định (ADMIN_HOST, ADMIN_PORT). Cookie phiên HttpOnly + SameSite=Strict; mọi POST phải có
header X-Dept-Admin và body JSON (chặn CSRF từ form của trang khác).
"""
import json
import mimetypes
import os
import re
import sqlite3
import sys
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parent.parent  # network/
sys.path.insert(0, str(ROOT))

from proxy.envfile import ENV_FILE, load_env_file  # noqa: E402

load_env_file(ENV_FILE)

from admin import logs as service_logs  # noqa: E402
from admin import monitoring as version_params  # noqa: E402
from admin.services import ServiceError, Services  # noqa: E402
from admin.accounts import Accounts  # noqa: E402
from proxy import database, traces  # noqa: E402
from proxy.endpoints import ACTIONS, METHODS, parse_endpoints  # noqa: E402
from proxy.policy_store import Conflict, PolicyStore  # noqa: E402
from proxy.seen import path_regex  # noqa: E402
from proxy.rules_loader import DETECTION_DEFAULTS  # noqa: E402
from proxy import keyrules  # noqa: E402

HOST = os.environ.get("ADMIN_HOST", "127.0.0.1")
PORT = int(os.environ.get("ADMIN_PORT", "8070"))
STATIC = Path(__file__).resolve().parent / "static"
BOOT_ID = os.urandom(8).hex()  # đổi mỗi lần server khởi động: trang ở chế độ dev biết để tải lại
COOKIE = "dept_admin"
MAX_BODY = 1024 * 1024
LOGIN_LIMIT, LOGIN_WINDOW = 5, 300  # quá 5 lần sai trong 5 phút (theo username hoặc IP) -> tạm khoá
HEADERS = {
    "content-security-policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
}


TRACE_FILTERS = ("q", "deep", "action", "method", "label", "model", "outcome", "range", "from", "to", "cursor", "limit",
                 "host", "endpoint", "path", "provider", "result", "service", "version", "app", "client", "blocked_by")
ACTIVITY_FILTERS = ("type", "range", "from", "to", "q", "result", "version", "blocked_by", "endpoint", "app",
                    "limit", "cursor")  # GET /api/activity
ADMIN_ONLY_FILTERS = ("client",)  # lọc theo IP của máy: viewer không thấy IP nên không lọc được
MONITOR_FILTERS = ("range", "from", "to", "version", "endpoint", "app", "model", "result", "blocked_by")
TRACE_ID = re.compile(r"[0-9a-f]{12}")
NO_FACETS = {"departments": [], "labels": [], "models": [], "hosts": [], "endpoints": [],
             "methods": list(traces.METHODS), "actions": list(traces.ACTIONS), "ranges": list(traces.RANGES),
             "versions": [], "apps": [], "addrs": [], "services": list(traces.SERVICES),
             "results": list(traces.RESULTS), "blocked_by": list(traces.BLOCKED_BY)}


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class LoginThrottle:
    def __init__(self):
        self.failures, self.lock = defaultdict(list), threading.Lock()

    def blocked(self, *keys) -> bool:
        cutoff = time.monotonic() - LOGIN_WINDOW
        with self.lock:
            for key in keys:
                self.failures[key] = [t for t in self.failures[key] if t > cutoff]
            return any(len(self.failures[key]) >= LOGIN_LIMIT for key in keys)

    def fail(self, *keys) -> None:
        with self.lock:
            for key in keys:
                self.failures[key].append(time.monotonic())

    def clear(self, *keys) -> None:
        with self.lock:
            for key in keys:
                self.failures.pop(key, None)


def describe_rule(endpoints, host: str, method: str, path: str, has_body: bool = True) -> dict:
    """Proxy sẽ làm gì với request này theo bảng endpoint (cột "Hiện tại" của Traces › Traffic)."""
    declared = endpoints.host(host)
    if declared is None:
        return {"decision": "tunnel", "endpoint": None, "label": "Không giải mã (tunnel)"}
    rule = endpoints.match(host, method, path)
    if rule is not None:
        labels = {"mask": "Che PII", "pass": "Cho qua, không quét", "block": "Chặn"}
        label = labels[rule.action] + ("" if rule.sub else " (theo host)")
        return {"decision": rule.action, "endpoint": rule.id, "label": label}
    if not has_body:
        return {"decision": "nobody", "endpoint": None, "label": "Cho qua (không có body)"}
    return {"decision": "default", "endpoint": None, "label": "Cho qua (theo host, không quét)"}


class Admin:
    """Logic API, tách khỏi HTTP để test."""

    def __init__(self, accounts: Accounts, policy: PolicyStore, trace_db: Path | None = None, dev_reload: bool = False,
                 services: Services | None = None):
        self.accounts, self.policy, self._trace_db = accounts, policy, trace_db
        self.dev_reload = dev_reload
        self.throttle = LoginThrottle()
        self.services = services or Services()

    # --- trạng thái service (health.db chỉ đọc + API điều khiển của bên giám sát) -------------------------------
    def service_health(self, query: str) -> dict:
        params = {key: values[-1][:100] for key, values in parse_qs(query).items() if key in ("range", "from", "to")}
        try:
            return self.services.health(params)
        except ServiceError as error:
            raise HttpError(error.status, str(error)) from None
        except sqlite3.Error as error:
            print(f"[admin] lỗi đọc health.db: {type(error).__name__}", flush=True)
            raise HttpError(503, "không đọc được health.db") from None

    def restart_service(self, user: dict, name: str) -> dict:
        try:
            result = self.services.restart(name, user["username"])
        except ServiceError as error:
            raise HttpError(error.status, str(error)) from None
        print(f"[admin] restart {name} theo yêu cầu của {user['username']}", flush=True)
        return result

    # --- trace (chỉ đọc) -----------------------------------------------------------------------------------------
    def trace_db(self) -> Path:
        return self._trace_db or traces.TRACE_DB

    def read_traces(self, call):
        try:
            return call()
        except traces.OldTraces:
            raise HttpError(503, "traces.db là bản cũ: proxy nâng cấp ở lần ghi trace kế tiếp") from None
        except sqlite3.Error as error:
            print(f"[admin] lỗi đọc traces.db: {type(error).__name__}", flush=True)
            raise HttpError(503, "không đọc được traces.db") from None
        except ValueError:
            raise HttpError(400, "bộ lọc không hợp lệ (thời gian dạng ISO 8601 có múi giờ, from trước to)") from None

    @staticmethod
    def trace_params(query: str) -> dict:
        parsed = parse_qs(query, keep_blank_values=False)
        return {key: values[-1][:500] for key, values in parsed.items() if key in TRACE_FILTERS}

    def activity(self, user: dict, query: str) -> dict:
        """Danh sách hợp nhất trace + traffic không giải mã (docs/design/2026-12-12-traces-monitoring-redesign.md).
        Admin và viewer đều xem; viewer không có client_addr. Cursor dài nên cắt ở mức riêng."""
        full = user["role"] == "admin"
        params = {key: values[-1][:traces.ACTIVITY_CURSOR_MAX]
                  for key, values in parse_qs(query, keep_blank_values=False).items() if key in ACTIVITY_FILTERS}
        return self.read_traces(lambda: traces.activity(params, self.trace_db(), full=full))

    def traces(self, user: dict, query: str) -> dict:
        full = user["role"] == "admin"
        params = self.trace_params(query)
        if not full:
            for key in ADMIN_ONLY_FILTERS:
                params.pop(key, None)
        try:
            data = self.read_traces(lambda: traces.search(params, self.trace_db(), full=full))
        except traces.NoTraces:
            return {"traces": [], "next": None, "analytics": None, "facets": NO_FACETS, "full": full, "empty": True}
        if not full:
            for row in data["traces"]:
                row.pop("preview", None)
                row.pop("client_addr", None)
            data["facets"]["addrs"] = []
        return {**data, "full": full}

    # --- logs của các service (chỉ đọc, docs/design/2026-12-11-service-logs.md) -----------------------------------
    log_dir: Path | None = None  # None = admin/logs.LOG_DIR (test đặt thư mục tạm)

    def logs(self, user: dict, query: str) -> dict:
        params = {key: values[-1][:500] for key, values in parse_qs(query).items()}
        full = user["role"] == "admin"
        try:
            return {**service_logs.search(params, full, self.log_dir), "full": full}
        except ValueError as error:
            raise HttpError(400, str(error)) from None

    def log_sources(self) -> dict:
        return {"sources": service_logs.sources(self.log_dir)}

    # --- monitoring (chỉ đọc: bảng metrics + nội dung version) --------------------------------------------------
    @staticmethod
    def monitor_params(query: str) -> dict:
        parsed = parse_qs(query, keep_blank_values=False)
        return {key: values[-1][:100] for key, values in parsed.items() if key in MONITOR_FILTERS}

    def policy_meta(self) -> dict | None:
        """Version (người tạo, ghi chú, đang kích hoạt) và các lần kích hoạt, để đánh dấu trên biểu đồ. Kho policy
        không đọc được thì None: Monitoring vẫn hiện số liệu."""
        try:
            versions = self.policy.versions()
            events = self.policy.events(500)
        except (database.Error, RuntimeError) as error:
            print(f"[admin] không đọc được version policy cho Monitoring: {type(error).__name__}", flush=True)
            return None
        return {"versions": [{k: v.get(k) for k in ("version", "created_at", "author", "note", "active", "tags")}
                             for v in versions],
                "activations": [{"at": e["at"], "version": e["version"], "author": e["author"]}
                                for e in events if e["action"] == "activate"]}

    def monitoring(self, query: str) -> dict:
        params = self.monitor_params(query)
        try:
            data = self.read_traces(lambda: traces.monitoring(params, self.trace_db()))
        except traces.NoTraces:
            data = {"overview": None, "timeline": None, "versions": [], "facets": None, "window": None,
                    "empty": True}
        return {**data, "policy": self.policy_meta()}

    def compare(self, query: str) -> dict:
        parsed = parse_qs(query)
        try:
            versions = list(dict.fromkeys(int(v) for v in (parsed.get("v") or [""])[-1].split(",") if v.strip()))
        except ValueError:
            raise HttpError(400, "v là danh sách version, ví dụ v=3,4") from None
        if not 1 <= len(versions) <= traces.MAX_COMPARE:
            raise HttpError(400, f"chọn 1–{traces.MAX_COMPARE} version để so sánh")
        params = self.monitor_params(query)
        try:
            data = self.read_traces(lambda: traces.compare(versions, params, self.trace_db()))
        except traces.NoTraces:
            data = {"versions": [{"version": v, "totals": None} for v in versions], "window": None, "empty": True}
        contents, meta = {}, {}
        try:
            tags = {v["version"]: v["tags"] for v in self.policy.versions()}
            for version in versions:
                found = self.policy.get(version)
                if found is not None:
                    contents[version] = {k: v for k, v in found["content"].items() if k != "endpoints"}
                    meta[version] = {k: found.get(k) for k in ("created_at", "author", "note", "active", "sha256")}
                    meta[version]["tags"] = tags.get(version, [])
        except (database.Error, RuntimeError) as error:
            print(f"[admin] không đọc được version policy để so sánh: {type(error).__name__}", flush=True)
            contents = None
        for item in data["versions"]:
            version = item["version"]
            item["meta"] = (meta or {}).get(version)
            item["params"] = version_params.params(contents[version]) if contents and version in contents else None
        data["diff"] = version_params.diff(contents) if contents and len(contents) > 1 else None
        return data

    def trace(self, trace_id: str) -> dict:
        try:
            found = self.read_traces(lambda: traces.get(trace_id, self.trace_db()))
        except traces.NoTraces:
            found = None
        if found is None:
            raise HttpError(404, "không có trace này (có thể đã bị xoá vì quá số trace giữ lại)")
        return found

    def export_traces(self, query: str) -> tuple[bytes, bool]:
        try:
            data = self.read_traces(lambda: traces.export(self.trace_params(query), self.trace_db()))
        except traces.NoTraces:
            return b"", False
        lines = (json.dumps(trace, ensure_ascii=False) for trace in data["traces"])
        return ("\n".join(lines) + ("\n" if data["traces"] else "")).encode(), data["truncated"]

    def active(self) -> dict:
        current = self.policy.get()
        if current is None:
            raise HttpError(503, "kho policy chưa có version nào (chạy proxy một lần để nạp)")
        return current

    # Tab PII gửi một phần rule mỗi lần (POST /api/rules); "detection" (tab NER / OCR) nằm trong phần policy.
    RULE_PARTS = ("dictionary", "regex", "names", "keys", "detection")

    def endpoints(self) -> dict:
        """Bảng endpoint proxy đang dùng (không thuộc version)."""
        try:
            table = self.policy.endpoints()
        except ValueError as error:
            raise HttpError(503, f"kho policy: {error}") from None
        return {"endpoints": table["content"], "revision": table["revision"], "updated_at": table["updated_at"],
                "updated_by": table["updated_by"], "actions": list(ACTIONS), "methods": list(METHODS)}

    @staticmethod
    def number(data: dict, key: str, what: str) -> int:
        value = data.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            raise HttpError(400, f"thiếu {key} ({what})")
        return value

    def save_endpoints(self, user: dict, data: dict) -> dict:
        """Ghi cả bảng endpoint, proxy dùng ngay."""
        value = data.get("endpoints")
        try:
            parse_endpoints(value)
        except ValueError as error:
            raise HttpError(400, f"Bảng endpoint không hợp lệ: {error}") from None
        revision = self.number(data, "revision", "lần sửa bảng endpoint đang xem")
        note = str(data.get("note") or "").strip()[:300]
        try:
            revision = self.policy.save_endpoints(value, user["username"], revision, note)
        except Conflict as error:
            raise HttpError(409, f"Bảng endpoint vừa được người khác sửa ({error}). Đã tải lại, sửa lại nếu cần.") from None
        except ValueError as error:
            raise HttpError(400, str(error)) from None
        return {"revision": revision}

    def rules(self) -> dict:
        current = self.active()
        content = current["content"]
        # keys: bản sửa cũ chưa có phần này = chưa có rule theo khoá. key_meta: danh sách khoá kỹ thuật cho ô Thử (chạy
        # trong trình duyệt, cùng danh sách với inspector).
        return {"revision": current["version"], "rules": {key: content[key] for key in ("regex", "dictionary", "names")}
                | {"keys": content.get("keys") or {"rules": []}},
                "detection": {**DETECTION_DEFAULTS, **content["policy"].get("detection", {})},
                "key_meta": keyrules.meta()}

    def save_rule(self, user: dict, data: dict) -> dict:
        """Một thao tác sửa rule = một bản sửa mới, kích hoạt ngay."""
        section, value = data.get("section"), data.get("value")
        if section not in self.RULE_PARTS:
            raise HttpError(400, f"section phải là một trong {', '.join(self.RULE_PARTS)}")
        base = self.number(data, "revision", "bản sửa rule đang xem")
        current = self.active()
        if current["version"] != base:
            raise HttpError(409, "Rule vừa được người khác sửa. Đã tải lại, sửa lại nếu cần.")
        if section == "detection":
            if not isinstance(value, dict):
                raise HttpError(400, "ngưỡng detection không hợp lệ")
            section, value = "policy", {**current["content"]["policy"], "detection": value}
        note = str(data.get("note") or "").strip()[:300] or f"sửa {data['section']} qua Admin UI"
        try:
            revision, _ = self.policy.save_sections({section: value}, user["username"], note, base, activate=True)
        except Conflict as error:
            raise HttpError(409, f"Rule vừa được người khác sửa ({error}). Đã tải lại, sửa lại nếu cần.") from None
        except ValueError as error:
            raise HttpError(400, str(error)) from None
        return {"revision": revision}

    def seen(self, full: bool = True) -> dict:
        """Traces › Traffic (API History cũ): endpoint đã gặp trên host được giải mã (Postgres) và traffic không giải mã (traces.db,
        hosts_seen; viewer không thấy IP). traces.db chưa có / bản cũ / lỗi thì danh sách host rỗng kèm lý do."""
        current = self.active()
        try:
            endpoints = parse_endpoints(self.policy.endpoints()["content"])
        except ValueError:
            endpoints = None
        rows = []
        for row in self.policy.seen():
            item = {k: row[k] for k in ("host", "method", "path", "count", "blocked", "last_status", "content_type",
                                        "body_keys", "first_seen", "last_seen")}
            item["seen_as"] = {"endpoint": row["endpoint_id"], "action": row["action"]}
            # Path đã chuẩn hoá ({id}) khớp regex như path thật: thay {id} bằng một đoạn mẫu.
            sample = row["path"].replace("{id}", "0")
            has_body = row["action"] != "nobody" or bool(row["body_keys"])
            item["now"] = describe_rule(endpoints, row["host"], row["method"], sample, has_body) if endpoints else None
            item["suggest_path"] = path_regex(row["path"])
            rows.append(item)
        hosts, hosts_error = [], None
        try:
            hosts = self.read_traces(lambda: traces.hosts(self.trace_db(), full=full))
        except traces.NoTraces:
            pass
        except HttpError as error:
            hosts_error = str(error)
        return {"version": current["version"], "rows": rows, "hosts": hosts, "hosts_error": hosts_error}

    def clear_seen(self) -> dict:
        """Xoá Traces › Traffic: endpoint đã gặp (Postgres) và traffic không giải mã (hosts_seen trong traces.db)."""
        deleted = self.policy.forget_seen()
        try:
            hosts = traces.clear_hosts(self.trace_db())
        except sqlite3.Error as error:
            print(f"[admin] không xoá được hosts_seen: {type(error).__name__}", flush=True)
            raise HttpError(503, f"Đã xoá {deleted} endpoint, nhưng không xoá được danh sách host trong traces.db") from None
        return {"deleted": deleted, "hosts_deleted": hosts}

    def versions(self) -> dict:
        """Version (bản chụp rule), bản sửa đang chạy và lịch sử."""
        current = self.active()
        tags = self.policy.tags()
        latest = tags[0]["version"] if tags else None
        return {"versions": tags, "events": self.policy.events(30), "revision": current["version"],
                "tagged": any(t["version"] == current["version"] for t in tags), "latest_revision": latest}

    def create_version(self, user: dict, data: dict) -> dict:
        note = str(data.get("note") or "").strip()[:300]
        try:
            return {"version": self.policy.tag(user["username"], note)}
        except ValueError as error:
            raise HttpError(400, str(error)) from None

    def activate(self, user: dict, tag: int, data: dict) -> dict:
        note = str(data.get("note") or "").strip()[:300]
        try:
            revision = self.policy.activate_tag(tag, user["username"], note)
        except ValueError as error:
            raise HttpError(400, str(error)) from None
        return {"version": tag, "revision": revision, "activated": True}


class Handler(BaseHTTPRequestHandler):
    admin: Admin = None
    server_version = "dept-admin"
    sys_version = ""

    def log_message(self, fmt, *args):  # chỉ method + path, không có body / cookie
        print(f"[admin] {self.address_string()} {fmt % args}", flush=True)

    # --- trả lời -------------------------------------------------------------------------------------------------
    def send(self, status: int, data: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(data)))
        for key, value in {**HEADERS, **(extra or {})}.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def json(self, status: int, obj, extra: dict | None = None) -> None:
        self.send(status, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json", extra)

    def cookie(self, value: str, max_age: int) -> dict:
        return {"set-cookie": f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"}

    # --- đọc -----------------------------------------------------------------------------------------------------
    def session(self) -> dict | None:
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("cookie", ""))
        except Exception:
            return None
        morsel = jar.get(COOKIE)
        return self.admin.accounts.verify(morsel.value) if morsel else None

    def body(self) -> dict:
        if self.headers.get("x-dept-admin") != "1" or not self.headers.get("content-type", "").startswith(
                "application/json"):
            raise HttpError(403, "thiếu header X-Dept-Admin / body JSON")
        length = int(self.headers.get("content-length") or 0)
        if length > MAX_BODY:
            raise HttpError(413, "body quá lớn")
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise HttpError(400, "body không phải JSON") from None
        if not isinstance(data, dict):
            raise HttpError(400, "body phải là object")
        return data

    def need(self, role: str | None = None) -> dict:
        user = self.session()
        if user is None:
            raise HttpError(401, "chưa đăng nhập")
        if role == "admin" and user["role"] != "admin":
            raise HttpError(403, "chỉ admin được làm việc này")
        return user

    # --- định tuyến ----------------------------------------------------------------------------------------------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.dispatch(self.get)

    def do_POST(self):
        self.dispatch(self.post)

    def dispatch(self, handler) -> None:
        path = self.path.split("?", 1)[0]
        try:
            handler(path)
        except HttpError as error:
            self.json(error.status, {"error": str(error)})
        except (database.Error, RuntimeError) as error:
            print(f"[admin] lỗi kho dữ liệu: {type(error).__name__}", flush=True)
            self.json(503, {"error": "không truy cập được Postgres"})
        except Exception as error:  # không lộ chi tiết lỗi ra ngoài
            print(f"[admin] lỗi: {type(error).__name__}: {error}", flush=True)
            self.json(500, {"error": "lỗi máy chủ"})

    def get(self, path: str) -> None:
        if path == "/healthz":
            return self.json(200, {"ready": True})
        if path == "/dev/reload" and self.admin.dev_reload:
            # chỉ khi phát triển: mã lần khởi động + mtime file tĩnh (không có dữ liệu nào khác)
            files = {f.name: f.stat().st_mtime_ns for f in STATIC.iterdir() if f.is_file()}
            return self.json(200, {"boot": BOOT_ID, "files": files})
        if not path.startswith("/api/"):
            return self.static(path)
        user = self.need()
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        if path == "/api/traces":
            return self.json(200, self.admin.traces(user, query))
        if path == "/api/activity":
            return self.json(200, self.admin.activity(user, query))
        if path == "/api/monitoring":
            return self.json(200, self.admin.monitoring(query))
        if path == "/api/logs":
            return self.json(200, self.admin.logs(user, query))
        if path == "/api/logs/sources":
            return self.json(200, self.admin.log_sources())
        if path == "/api/services/health":
            return self.json(200, self.admin.service_health(query))
        if path == "/api/monitoring/compare":
            return self.json(200, self.admin.compare(query))
        if path == "/api/rules":
            self.need("admin")  # keyword có thể là dữ liệu nội bộ nhạy cảm
            return self.json(200, self.admin.rules())
        if path == "/api/traces/export":
            self.need("admin")
            data, truncated = self.admin.export_traces(query)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            return self.send(200, data, "application/x-ndjson; charset=utf-8", {
                "content-disposition": f'attachment; filename="traces-{stamp}.jsonl"',
                "x-traces-truncated": "1" if truncated else "0"})
        if match := re.fullmatch(r"/api/traces/([^/]+)", path):
            self.need("admin")
            if not TRACE_ID.fullmatch(match.group(1)):
                raise HttpError(404, "không có trace này")
            return self.json(200, self.admin.trace(match.group(1)))
        routes = {"/api/me": lambda: {"username": user["username"], "role": user["role"]},
                  "/api/endpoints": self.admin.endpoints,
                  "/api/seen": lambda: self.admin.seen(user["role"] == "admin"),
                  "/api/versions": self.admin.versions}
        if path not in routes:
            raise HttpError(404, f"Không có API {path} (Admin UI có thể đang chạy bản cũ: khởi động lại)")
        self.json(200, routes[path]())

    def post(self, path: str) -> None:
        data = self.body()
        if path == "/api/login":
            return self.login(data)
        if path == "/api/logout":
            return self.json(200, {"ok": True}, self.cookie("", 0))
        user = self.need("admin")
        if path == "/api/endpoints":
            return self.json(200, self.admin.save_endpoints(user, data))
        if path == "/api/rules":
            return self.json(200, self.admin.save_rule(user, data))
        if path == "/api/versions":
            return self.json(200, self.admin.create_version(user, data))
        if path == "/api/seen/clear":
            return self.json(200, self.admin.clear_seen())
        if match := re.fullmatch(r"/api/services/([a-z]{1,20})/restart", path):
            return self.json(202, self.admin.restart_service(user, match.group(1)))
        if match := re.fullmatch(r"/api/versions/(\d{1,9})/activate", path):
            return self.json(200, self.admin.activate(user, int(match.group(1)), data))
        raise HttpError(404, f"Không có API {path} (Admin UI có thể đang chạy bản cũ: khởi động lại)")

    def login(self, data: dict) -> None:
        username = data.get("username") if isinstance(data.get("username"), str) else ""
        keys = (f"user:{username}", f"ip:{self.client_address[0]}")
        if self.admin.throttle.blocked(*keys):
            raise HttpError(429, "Sai quá nhiều lần, thử lại sau vài phút")
        user = self.admin.accounts.login(username, data.get("password"))
        if user is None:
            self.admin.throttle.fail(*keys)
            raise HttpError(401, "Sai tên đăng nhập hoặc mật khẩu")
        self.admin.throttle.clear(keys[0])
        token = self.admin.accounts.issue(user)
        self.json(200, {"username": user["username"], "role": user["role"]},
                  self.cookie(token, 12 * 3600))

    def static(self, path: str) -> None:
        name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
        if not re.fullmatch(r"[a-z0-9_-]+\.(html|js|css|svg|woff2)", name):
            raise HttpError(404, "không có file này")
        file = STATIC / name
        if not file.is_file():
            raise HttpError(404, "không có file này")
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type.endswith("javascript"):
            content_type += "; charset=utf-8"
        data = file.read_bytes()
        extra = None
        if name == "index.html":
            nonce = os.urandom(24).hex()
            data = data.replace(b"__CSP_NONCE__", nonce.encode("ascii"))
            extra = {"content-security-policy": HEADERS["content-security-policy"] +
                     f"; style-src 'self' 'nonce-{nonce}'"}
        self.send(200, data, content_type, extra)


def make_server(admin: Admin, host: str = HOST, port: int = PORT) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"admin": admin})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main() -> None:
    try:
        accounts = Accounts().open()
        policy = PolicyStore(database.DB)
        policy.ensure_schema()
    except (RuntimeError, database.Error) as error:
        sys.exit(f"[admin] không kết nối được Postgres: {error}")
    server = make_server(Admin(accounts, policy, dev_reload=os.environ.get("ADMIN_DEV_RELOAD") == "1"))
    if not accounts.users():
        print("[admin] chưa có tài khoản nào: uv run admin/users.py add <tên> --role admin", flush=True)
    print(f"[admin] sẵn sàng tại http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        accounts.close()


if __name__ == "__main__":
    main()
