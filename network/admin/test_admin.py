"""Admin UI: đăng nhập (accounts.users), bảng endpoint có version, endpoint đã gặp, trace. HTTP thật, Postgres tạm,
traces.db tạm."""
import json
import re
import sqlite3
import shutil
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

from admin import server
from admin.accounts import Accounts, check_password, hash_password
from admin.server import Admin, make_server
from admin.services import Services
from control import api as control_api, health
from proxy import database, traces
from proxy.pg_test import temporary_database
from proxy.policy_store import PolicyStore
from proxy.rules_loader import POLICY_FILE, RULES_DIR

PASSWORD = "mat-khau-du-dai-123"


def fake_trace(request_id: str, action: str, endpoint: str | None, masked: int) -> dict:
    """Trace giống inspection.finish ghi; body có mã HTML để kiểm tra giao diện không chạy nó."""
    body = {"model": "claude-x", "messages": [{"role": "user", "content": "<img src=x onerror=alert(1)> [CUSTOMER_NAME_1]"}]}
    findings = [{"label": "CUSTOMER_NAME", "method": "dictionary", "rule": "customers.full_name", "action": "masked",
                 "placeholder": "[CUSTOMER_NAME_1]", "count": masked, "fields": ["messages[0].content"]}] if masked else []
    return {
        "entry": {"ts": f"2026-12-10T08:0{request_id[-1]}:00+00:00", "request_id": request_id, "method": "POST",
                  "path": "api.anthropic.com/v1/messages", "provider": "anthropic", "source": "network",
                  "department": "default", "model": "claude-x", "action": action,
                  "status": 200 if action == "forwarded" else 403, "endpoint": endpoint, "policy_version": 1,
                  "client_app": "claude-code", "client_addr": "10.9.8.7",
                  **({"reason": "Endpoint chưa cấu hình", "blocked_by": "endpoint"} if action == "rejected" else {})},
        "duration_ms": 12.5,
        "spans": [{"name": "proxy", "start_ms": 0, "duration_ms": 12.5, "depth": 0, "status": "ok",
                   "attributes": {"endpoint": endpoint}}],
        "findings": findings, "blocked_labels": None, "policy": {"version": 1}, "unscanned_files": 0,
        "preview": "câu hỏi đã che [CUSTOMER_NAME_1]",
        "request": {"method": "POST", "url": "https://api.anthropic.com/v1/messages",
                    "headers": [["authorization", "Bearer ***"]], "body": json.dumps(body, ensure_ascii=False),
                    "body_truncated": False, "body_note": None},
        "response": None, "usage": {"input": 10, "output": 5, "cache_read": None, "cache_write": None},
    }


class AdminTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        root = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        rules = root / "rules"
        shutil.copytree(RULES_DIR, rules)
        urls = resources.enter_context(temporary_database())
        db = database.Database(urls["proxy"]).open()
        resources.callback(db.close)
        cls.policy = PolicyStore(db, bootstrap_rules=rules, bootstrap_policy=POLICY_FILE)
        cls.policy.bootstrap()
        cls.accounts = Accounts(urls["admin"], key=b"k" * 32).open()
        resources.callback(cls.accounts.close)
        cls.accounts.add("quan-tri", PASSWORD, "admin")
        cls.accounts.add("xem", PASSWORD, "viewer")
        cls.trace_db = root / "traces.db"
        for index, (action, endpoint, masked) in enumerate([("forwarded", "messages", 2), ("rejected", None, 0),
                                                            ("forwarded", "messages", 0)]):
            traces.record(fake_trace(f"{index:012x}", action, endpoint, masked), cls.trace_db)
        # Bên giám sát giả: health.db tạm + API điều khiển thật với backend giả (không đụng process / Docker).
        cls.health_db = root / "health.db"
        log = health.HealthLog(cls.health_db, step=30)
        resources.callback(log.close)
        now = time.time()
        for i in range(20):
            log.record([("proxy", "up", 1), ("inspector", "up", 2), ("ner", "down" if 5 <= i < 8 else "up", 3),
                        ("ocr", "up", 4), ("vlm", "disabled", None)], at=now - 600 + i * 30)
        token_file = root / "control.token"
        token = control_api.load_or_create_token(token_file)
        cls.restarted = []

        class Backend:
            mode = "stack"

            def managed(self, name):
                return name != "vision"

            def restart(self, name):
                cls.restarted.append(name)

        control = control_api.Control(Backend(), log, token)
        control_server = control_api.make_server(control, "127.0.0.1", 0)
        control_api.serve_in_thread(control_server)
        resources.callback(control_server.server_close)
        resources.callback(control_server.shutdown)
        services = Services(cls.health_db, f"http://127.0.0.1:{control_server.server_address[1]}", token_file)
        cls.admin = Admin(cls.accounts, cls.policy, trace_db=cls.trace_db, services=services)
        server = make_server(cls.admin, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        resources.callback(server.server_close)
        resources.callback(server.shutdown)
        cls.port = server.server_port

    def setUp(self):
        self.admin.throttle.failures.clear()

    def request(self, method, path, body=None, cookie=None, headers=None):
        con = HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(con.close)
        sent = {"x-dept-admin": "1", "content-type": "application/json"} if body is not None else {}
        if cookie:
            sent["cookie"] = cookie
        sent.update(headers or {})
        con.request(method, path, json.dumps(body) if body is not None else None, sent)
        response = con.getresponse()
        data = response.read()
        try:
            data = json.loads(data)
        except ValueError:
            pass
        return response.status, data, response

    def login(self, username="quan-tri", password=PASSWORD):
        status, data, response = self.request("POST", "/api/login", {"username": username, "password": password})
        self.assertEqual(status, 200, data)
        cookie = response.getheader("set-cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return cookie.split(";", 1)[0]

    def endpoints(self, cookie):
        status, data, _ = self.request("GET", "/api/endpoints", cookie=cookie)
        self.assertEqual(status, 200, data)
        return data

    # --- trạng thái service -------------------------------------------------------------------------------------
    def test_service_health_for_every_account(self):
        for user in ("quan-tri", "xem"):
            status, data, _ = self.request("GET", "/api/services/health?range=24h", cookie=self.login(user))
            self.assertEqual(status, 200, data)
            self.assertEqual(set(data["services"]), set(health.SERVICES))
            self.assertEqual(data["services"]["ner"]["down_seconds"], 90)
            self.assertEqual(data["services"]["ner"]["incident_count"], 1)
            self.assertEqual(data["services"]["vlm"]["current"], "disabled")
            self.assertEqual(data["window"]["range"], "24h")
            self.assertEqual(data["targets"]["ocr"], "vision")
            self.assertTrue(data["control"]["available"])
            self.assertFalse(data["control"]["services"]["vision"]["managed"])
        self.assertEqual(self.request("GET", "/api/services/health")[0], 401)
        cookie = self.login("xem")
        for query in ("range=1y", "from=2026-12-10T00:00:00", "from=2026-12-10T00:00:00Z&to=2026-12-09T00:00:00Z",
                      "from=2026-01-01T00:00:00Z&to=2026-12-01T00:00:00Z"):
            self.assertEqual(self.request("GET", f"/api/services/health?{query}", cookie=cookie)[0], 400, query)
        status, data, _ = self.request("GET", "/api/services/health?from=2026-12-01T00:00:00Z&to=2026-12-02T00:00:00Z",
                                       cookie=cookie)
        self.assertEqual((status, data["window"]["range"]), (200, "custom"))
        # Theo ngày như trang status: 30 ô, mỗi ô một ngày, phần sau bây giờ là ô chưa tới.
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        start = (today - timedelta(days=29)).isoformat()
        status, data, _ = self.request("GET", f"/api/services/health?{urlencode({'from': start, 'days': 30})}", cookie=cookie)
        self.assertEqual((status, data["window"]["range"], data["window"]["cells"]), (200, "days", 30))
        self.assertEqual(data["window"]["cell_seconds"], 86400)
        cells = data["services"]["ner"]["cells"]
        self.assertEqual(len(cells), 30)
        self.assertFalse(cells[-1]["future"])  # hôm nay đã bắt đầu
        self.assertEqual(data["services"]["ner"]["incident_count"], 1)
        old = (today - timedelta(days=200)).isoformat()
        future = (today + timedelta(days=2)).isoformat()
        for query in ({"from": start, "days": 0}, {"from": start, "days": 91}, {"from": start, "days": "x"},
                      {"days": 30}, {"from": old, "days": 30}, {"from": future, "days": 30}):
            self.assertEqual(self.request("GET", f"/api/services/health?{urlencode(query)}", cookie=cookie)[0], 400, query)

    def test_restart_only_admin_and_forwarded_to_control(self):
        viewer = self.login("xem")
        self.assertEqual(self.request("POST", "/api/services/ner/restart", {}, cookie=viewer)[0], 403)
        admin = self.login()
        status, data, _ = self.request("POST", "/api/services/inspector/restart", {}, cookie=admin)
        self.assertEqual((status, data), (202, {"service": "inspector", "status": "restarting"}))
        status, data, _ = self.request("POST", "/api/services/inspector/restart", {}, cookie=admin)
        self.assertIn(status, (409, 429))  # đang chạy hoặc vừa restart
        self.assertEqual(self.request("POST", "/api/services/vision/restart", {}, cookie=admin)[0], 409)
        self.assertEqual(self.request("POST", "/api/services/postgres/restart", {}, cookie=admin)[0], 404)
        self.assertEqual(self.request("POST", "/api/services/ner/restart", {}, cookie=admin,
                                      headers={"x-dept-admin": "0"})[0], 403)
        deadline = time.monotonic() + 5
        while "inspector" not in self.restarted and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIn("inspector", self.restarted)
        events = health.summary(0, 4e9, self.health_db)["events"]
        self.assertIn(("inspector", "requested", "quan-tri"), [(e["service"], e["result"], e["actor"]) for e in events])

    def test_control_unavailable_is_reported_not_fatal(self):
        services = Services(self.health_db, "http://127.0.0.1:9", Path(tempfile.mkdtemp()) / "none.token")
        data = services.health({})
        self.assertFalse(data["control"]["available"])
        self.assertEqual(data["window"]["range"], "7d")
        empty = Services(Path(tempfile.mkdtemp()) / "none.db", "http://127.0.0.1:9", Path("/nonexistent")).health({})
        self.assertTrue(empty["empty"])
        public = Services(self.health_db, "http://8.8.8.8:8093", self.admin.services.token_file)
        self.assertFalse(public.control_status()["available"])  # không gửi token ra địa chỉ ngoài

    # --- đăng nhập -----------------------------------------------------------------------------------------------
    def test_password_hash_format(self):
        stored = hash_password("abc", rounds=1000)
        self.assertTrue(stored.startswith("pbkdf2_sha256$1000$"))
        self.assertTrue(check_password("abc", stored))
        self.assertFalse(check_password("abd", stored))
        self.assertFalse(check_password("abc", "rác"))

    def test_login_required_and_wrong_password(self):
        self.assertEqual(self.request("GET", "/api/endpoints")[0], 401)
        self.assertEqual(self.request("POST", "/api/login", {"username": "quan-tri", "password": "sai"})[0], 401)
        self.assertEqual(self.request("POST", "/api/login", {"username": "không-có", "password": "sai"})[0], 401)
        self.assertEqual(self.request("GET", "/api/me", cookie="dept_admin=rác.1.2.3")[0], 401)

    def test_login_is_throttled(self):
        for _ in range(5):
            self.request("POST", "/api/login", {"username": "xem", "password": "sai"})
        status, _, _ = self.request("POST", "/api/login", {"username": "xem", "password": PASSWORD})
        self.assertEqual(status, 429)

    def test_post_needs_csrf_header(self):
        status, _, _ = self.request("POST", "/api/login", {"username": "quan-tri", "password": PASSWORD},
                                    headers={"x-dept-admin": "0"})
        self.assertEqual(status, 403)

    def test_password_change_and_disable_end_sessions(self):
        self.accounts.add("tam", PASSWORD, "admin")
        cookie = self.login("tam")
        self.assertEqual(self.request("GET", "/api/me", cookie=cookie)[0], 200)
        self.accounts.set_password("tam", PASSWORD + "x")
        self.assertEqual(self.request("GET", "/api/me", cookie=cookie)[0], 401)
        cookie = self.login("tam", PASSWORD + "x")
        self.accounts.set_disabled("tam", True)
        self.assertEqual(self.request("GET", "/api/me", cookie=cookie)[0], 401)

    # --- endpoint ------------------------------------------------------------------------------------------------
    def test_viewer_reads_but_cannot_change(self):
        cookie = self.login("xem")
        data = self.endpoints(cookie)
        self.assertNotIn("parsers", data)  # Che PII quét mọi chuỗi, không còn chọn parser
        self.assertEqual(self.request("POST", "/api/endpoints", {"endpoints": data["endpoints"],
                                                                 "revision": data["revision"]}, cookie=cookie)[0], 403)
        self.assertEqual(self.request("POST", "/api/rules", {}, cookie=cookie)[0], 403)
        self.assertEqual(self.request("POST", "/api/seen/clear", {}, cookie=cookie)[0], 403)
        self.assertEqual(self.request("POST", "/api/draft", {}, cookie=self.login())[0], 404)  # bản nháp đã bỏ

    def test_endpoint_change_applies_at_once_without_a_version(self):
        cookie = self.login()
        data = self.endpoints(cookie)
        before = self.policy.get()["version"]
        table = data["endpoints"]
        table["endpoints"].append({"id": "claude-web", "host": "claude.ai", "method": "POST",
                                   "path": "/api/organizations/[^/]+/chat_conversations/[^/]+/completion",
                                   "action": "block"})
        status, result, _ = self.request("POST", "/api/endpoints", {"endpoints": table, "revision": data["revision"]},
                                         cookie=cookie)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["revision"], data["revision"] + 1)
        self.assertEqual(self.policy.get()["version"], before)  # không có bản sửa rule mới
        self.policy.invalidate()
        rule = self.policy.current().endpoints.match(
            "claude.ai", "POST", "/api/organizations/abc/chat_conversations/def/completion")
        self.assertEqual(rule.id, "claude-web")
        after = self.endpoints(self.login("xem"))
        self.assertEqual((after["endpoints"], after["updated_by"]), (table, "quan-tri"))
        # sửa từ bảng đã cũ -> xung đột
        status, result, _ = self.request("POST", "/api/endpoints", {"endpoints": data["endpoints"],
                                         "revision": data["revision"]}, cookie=cookie)
        self.assertEqual(status, 409, result)

    def test_invalid_table_is_rejected(self):
        cookie = self.login()
        data = self.endpoints(cookie)
        bad = {"hosts": data["endpoints"]["hosts"], "endpoints": [
            {"id": "x", "host": "khong-khai-bao.com", "path": "/", "action": "pass"}]}
        status, result, _ = self.request("POST", "/api/endpoints", {"endpoints": bad, "revision": data["revision"]},
                                         cookie=cookie)
        self.assertEqual(status, 400)
        self.assertIn("không nằm trong danh sách hosts", result["error"])
        self.assertEqual(self.request("POST", "/api/endpoints", {"endpoints": data["endpoints"]}, cookie=cookie)[0],
                         400)  # thiếu revision

    def test_parsers_in_table_are_validated_and_applied(self):
        cookie = self.login()
        data = self.endpoints(cookie)
        table = data["endpoints"]
        self.assertEqual([p["id"] for p in table["parsers"]], ["openai_chat", "openai_responses", "anthropic_messages"])
        for parsers, message in ((table["parsers"] + [{"id": "web", "prompts": ["messages["]}], "thiếu ]"),
                                 ([], "không có parser")):
            bad = {**table, "parsers": parsers,
                   "hosts": [{**h, "action": "mask", "parsers": ["openai_chat"]} for h in table["hosts"]]}
            status, result, _ = self.request("POST", "/api/endpoints", {"endpoints": bad, "revision": data["revision"]},
                                             cookie=cookie)
            self.assertEqual(status, 400, result)
            self.assertIn(message, result["error"])
        good = {**table, "parsers": table["parsers"] + [{"id": "web", "requires": ["messages"],
                                                          "prompts": ["messages[].content.parts[]"]}],
                "hosts": [{**h, "action": "mask", "parsers": ["openai_chat", "web"]} for h in table["hosts"]]}
        status, result, _ = self.request("POST", "/api/endpoints", {"endpoints": good, "revision": data["revision"]},
                                         cookie=cookie)
        self.assertEqual(status, 200, result)
        self.addCleanup(self.policy.save_endpoints, table, "test", None, "trả bảng về như cũ")  # DB dùng chung giữa các test
        self.policy.invalidate()
        host = good["hosts"][0]["host"].removeprefix("*.")
        rule = self.policy.current().endpoints.match(host, "POST", "/khong-khop-sub-endpoint")
        self.assertEqual([p.id for p in rule.parsers], ["openai_chat", "web"])

    def test_rule_change_is_a_revision_applied_at_once(self):
        self.assertEqual(self.request("GET", "/api/rules")[0], 401)
        self.assertEqual(self.request("GET", "/api/rules", cookie=self.login("xem"))[0], 403)
        cookie = self.login()
        status, data, _ = self.request("GET", "/api/rules", cookie=cookie)
        self.assertEqual(status, 200, data)
        before = self.policy.get()
        endpoints = self.policy.endpoints()
        terms = data["rules"]["dictionary"]
        terms["terms"].append({"label": "INTERNAL", "rule": "admin_test", "values": ["Dự án bí mật"],
                               "applies_to": ["ocr", "vlm"]})
        regex = data["rules"]["regex"]
        regex["patterns"].append({"label": "INTERNAL_ID", "rule": "admin_test", "pattern": "(", "applies_to": ["ner"]})
        save = lambda section, value, revision: self.request("POST", "/api/rules", {
            "section": section, "value": value, "revision": revision}, cookie=cookie)
        status, result, _ = save("regex", regex, data["revision"])
        self.assertEqual(status, 400, result)
        self.assertEqual(self.policy.get()["version"], before["version"])
        status, result, _ = save("dictionary", terms, data["revision"])
        self.assertEqual(status, 200, result)
        revision = result["revision"]
        self.assertEqual(self.policy.get()["version"], revision)  # kích hoạt ngay
        self.policy.invalidate()
        self.assertEqual(self.policy.current().terms[-1].sources, ("ocr", "vlm"))
        self.assertEqual(save("regex", regex, data["revision"])[0], 409)  # từ bản đã cũ
        status, result, _ = save("detection", {**data["detection"], "ner_min_score": 0.7}, revision)
        self.assertEqual(status, 200, result)
        stored = self.policy.get(result["revision"])
        self.assertEqual(stored["author"], "quan-tri")
        self.assertEqual(stored["content"]["policy"]["detection"]["ner_min_score"], 0.7)
        self.assertEqual(stored["content"]["policy"]["default"], before["content"]["policy"]["default"])
        self.assertEqual(self.policy.endpoints(), endpoints)  # bảng endpoint không đổi
        self.assertEqual(save("endpoints", {}, result["revision"])[0], 400)
        self.policy.activate(before["version"], "test")

    def test_key_rules_section(self):
        """Rule theo khoá JSON (PII › Khoá JSON): đọc / ghi như keyword, kèm danh sách khoá kỹ thuật cho ô Thử."""
        cookie = self.login()
        status, data, _ = self.request("GET", "/api/rules", cookie=cookie)
        self.assertEqual(status, 200, data)
        self.assertIn("name", data["key_meta"]["reserved"])
        self.assertIn("thinking", data["key_meta"]["skip_types"])
        rules = data["rules"]["keys"]
        before = self.policy.get()
        save = lambda value: self.request("POST", "/api/rules", {"section": "keys", "value": value,
                                                                 "revision": data["revision"]}, cookie=cookie)
        bad = {**rules, "rules": [*rules["rules"], {"label": "XX", "rule": "admin_key", "keys": ["name"]}]}
        status, result, _ = save(bad)
        self.assertEqual(status, 400, result)
        self.assertIn("khoá kỹ thuật", result["error"])
        good = {**rules, "rules": [*rules["rules"], {"label": "EMPLOYEE", "rule": "admin_key", "keys": ["ma nhan vien"]}]}
        status, result, _ = save(good)
        self.assertEqual(status, 200, result)
        self.policy.invalidate()
        self.assertEqual(self.policy.current().key_rules.match(("manhanvien",)).label, "EMPLOYEE")
        self.policy.activate(before["version"], "test")

    def test_describe_rule_follows_sub_endpoint_priority(self):
        cookie = self.login("xem")
        table = self.endpoints(cookie)["endpoints"]
        cases = [("POST", "https://api.anthropic.com/v1/messages?beta=true", True, "mask"),
                 ("POST", "https://api.anthropic.com/v1/files", True, "default"),
                 ("GET", "https://api.anthropic.com/v1/models", False, "nobody"),
                 ("POST", "https://example.com/", True, "tunnel")]
        table = {**table, "hosts": [{**h, "action": "block"} if h["host"] == "chatgpt.com" else h
                                    for h in table["hosts"]],
                 "endpoints": [*table["endpoints"], {"id": "chatgpt-ok", "host": "chatgpt.com", "method": "GET",
                                                     "path": "/ok", "action": "pass"}]}
        cases += [("POST", "https://chatgpt.com/backend-api/conversation", True, "block"),  # theo host
                  ("GET", "https://chatgpt.com/ok", False, "pass")]  # sub-endpoint thắng host
        endpoints = server.parse_endpoints(table)
        for method, url, has_body, decision in cases:
            with self.subTest(url=url):
                host, _, path = url.removeprefix("https://").partition("/")
                result = server.describe_rule(endpoints, host, method, "/" + path, has_body)
                self.assertEqual(result["decision"], decision, result)
        self.assertEqual(self.request("POST", "/api/check", {}, cookie=self.login())[0], 404)  # ô "Thử" đã bỏ

    def test_seen_shows_current_decision(self):
        cookie = self.login()
        self.policy.forget_seen()
        self.policy.record_seen([
            {"host": "api.anthropic.com", "method": "POST", "path": "/v1/messages", "endpoint_id": None,
             "action": "unknown", "count": 2, "blocked": 2, "last_status": 403, "content_type": "application/json",
             "body_keys": ["messages", "model"], "at": "2026-12-10T00:00:00+00:00"},
            {"host": "chatgpt.com", "method": "POST", "path": "/backend-api/conversation", "endpoint_id": None,
             "action": "unknown", "count": 1, "blocked": 1, "last_status": 403, "content_type": "application/json",
             "body_keys": ["messages"], "at": "2026-12-10T00:00:01+00:00"},
        ])
        status, data, _ = self.request("GET", "/api/seen", cookie=cookie)
        self.assertEqual(status, 200)
        rows = {row["path"]: row for row in data["rows"]}
        self.assertEqual(rows["/v1/messages"]["now"]["decision"], "mask")  # bảng hiện tại đã có endpoint này
        self.assertEqual(rows["/backend-api/conversation"]["now"]["decision"], "default")  # mặc định cho qua
        self.assertEqual(rows["/backend-api/conversation"]["suggest_path"], "/backend\\-api/conversation")
        status, result, _ = self.request("POST", "/api/seen/clear", {}, cookie=cookie)
        self.assertEqual((status, result["deleted"]), (200, 2))

    def test_seen_lists_undecrypted_traffic_and_hides_addresses_from_viewer(self):
        at = "2026-12-11T00:00:00+00:00"
        row = {"kind": "tunnel", "host": "example.org", "port": 443, "method": "", "path": "",
               "client_app": "browser", "count": 2, "first_seen": at, "last_seen": at}
        traces.record_hosts([{**row, "client_addr": "192.168.64.4"}, {**row, "client_addr": "192.168.64.5"},
                             {**row, "kind": "http", "port": 80, "method": "GET", "path": "/a/{id}",
                              "client_addr": "192.168.64.4", "count": 1}], self.trace_db)
        admin = self.login()
        status, data, _ = self.request("GET", "/api/seen", cookie=admin)
        self.assertEqual(status, 200)
        self.assertEqual(sorted((h["kind"], h["client_addr"], h["count"]) for h in data["hosts"]),
                         [("http", "192.168.64.4", 1), ("tunnel", "192.168.64.4", 2), ("tunnel", "192.168.64.5", 2)])
        status, data, _ = self.request("GET", "/api/seen", cookie=self.login("xem"))
        self.assertEqual(status, 200)
        self.assertNotIn("192.168.64", json.dumps(data))
        self.assertEqual(sorted((h["kind"], h["count"]) for h in data["hosts"]), [("http", 1), ("tunnel", 4)])
        status, result, _ = self.request("POST", "/api/seen/clear", {}, cookie=admin)
        self.assertEqual((status, result["hosts_deleted"]), (200, 3))
        self.assertEqual(self.request("GET", "/api/seen", cookie=admin)[1]["hosts"], [])
        self.assertEqual(len(traces.search({}, self.trace_db)["traces"]), 3)  # xoá host không đụng trace

    def test_version_api_removed(self):
        """Version (tag) đã tạm bỏ (docs/design/2026-12-12-remove-policy-tags.md): API không còn, rule vẫn ghi bản sửa."""
        cookie = self.login()
        before = self.policy.get()["version"]
        self.assertEqual(self.request("GET", "/api/versions", cookie=cookie)[0], 404)
        self.assertEqual(self.request("POST", "/api/versions", {"note": "chốt"}, cookie=cookie)[0], 404)
        self.assertEqual(self.request("POST", "/api/versions/1/activate", {}, cookie=cookie)[0], 404)
        self.assertEqual(self.policy.get()["version"], before)

    # --- trang ---------------------------------------------------------------------------------------------------
    def test_static_and_security_headers(self):
        status, body, response = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Proxy Admin", body)
        self.assertIn("default-src 'self'", response.getheader("content-security-policy"))
        self.assertEqual(self.request("GET", "/app.js")[0], 200)
        self.assertEqual(self.request("GET", "/index.css")[0], 200)
        font_status, font, font_response = self.request("GET", "/roboto-latin-wght-normal.woff2")
        self.assertEqual((font_status, font[:4]), (200, b"wOF2"))
        self.assertEqual(font_response.getheader("content-type"), "font/woff2")
        nonce = re.search(rb'name="csp-nonce" content="([a-f0-9]+)"', body).group(1).decode()
        self.assertIn(f"'nonce-{nonce}'", response.getheader("content-security-policy"))
        self.assertNotIn("unsafe-inline", response.getheader("content-security-policy"))
        self.assertNotIn(nonce.encode(), self.request("GET", "/")[1])
        # Kiểm tra mã ứng dụng; bundle React có sink nội bộ của thư viện.
        for script in (Path(__file__).parent / "ui" / "src").iterdir():
            if script.suffix not in (".js", ".jsx"):
                continue
            text = script.read_text(encoding="utf-8")
            for sink in ("dangerouslySetInnerHTML", ".innerHTML", ".outerHTML", ".insertAdjacentHTML(", "document.write(", "eval(", "new Function("):
                self.assertNotIn(sink, text, f"{script.name} dùng {sink}")
        for path in ("/../server.py", "/%2e%2e/server.py", "/server.py", "/static/app.js"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0], 404)

    def test_dev_reload_only_when_enabled(self):
        self.assertEqual(self.request("GET", "/dev/reload")[0], 404)  # mặc định (production) không có
        self.admin.dev_reload = True
        self.addCleanup(setattr, self.admin, "dev_reload", False)
        status, data, _ = self.request("GET", "/dev/reload")
        self.assertEqual(status, 200)
        self.assertEqual(set(data), {"boot", "files"})
        self.assertIn("index.css", data["files"])

    # --- trace ---------------------------------------------------------------------------------------------------
    def test_admin_reads_traces(self):
        cookie = self.login()
        status, data, _ = self.request("GET", "/api/traces", cookie=cookie)
        self.assertEqual(status, 200, data)
        self.assertEqual([row["id"] for row in data["traces"]], ["000000000002", "000000000001", "000000000000"])
        self.assertTrue(data["full"])
        self.assertIn("câu hỏi", data["traces"][0]["preview"])
        self.assertEqual(data["analytics"]["totals"]["requests"], 3)
        self.assertEqual(data["facets"]["hosts"], ["api.anthropic.com"])
        self.assertEqual(data["facets"]["endpoints"], ["messages"])
        for query, expected in [("endpoint=messages", 2), ("host=api.anthropic.com", 3), ("host=api_anthropic.com", 0),
                                ("action=rejected", 1), ("outcome=masked", 1), ("q=onerror&deep=1", 3),
                                ("q=onerror", 0)]:
            with self.subTest(query=query):
                status, data, _ = self.request("GET", f"/api/traces?{query}", cookie=cookie)
                self.assertEqual((status, len(data["traces"])), (200, expected), data)
        status, data, _ = self.request("GET", "/api/traces?from=hom-qua", cookie=cookie)
        self.assertEqual(status, 400)

        status, data, _ = self.request("GET", "/api/traces/000000000000", cookie=cookie)
        self.assertEqual(status, 200, data)
        self.assertEqual((data["endpoint"], data["masked"], data["next_id"]), ("messages", 2, "000000000001"))
        self.assertIn("onerror", data["request"]["body"])
        self.assertEqual(self.request("GET", "/api/traces/ffffffffffff", cookie=cookie)[0], 404)
        self.assertEqual(self.request("GET", "/api/traces/../../x", cookie=cookie)[0], 404)
        self.assertEqual(data["flow"]["result"], "filtered")
        self.assertEqual(data["findings"][0]["service"], "dictionary")

    def test_trace_filters_and_sender(self):
        cookie = self.login()
        for query, expected in [("result=blocked", 1), ("result=filtered", 1), ("result=passed", 1),
                                ("blocked_by=endpoint", 1), ("service=dictionary", 1), ("version=1", 3),
                                ("app=claude-code", 3), ("client=10.9.8.7", 3), ("client=10.0.0.1", 0)]:
            with self.subTest(query=query):
                status, data, _ = self.request("GET", f"/api/traces?{query}", cookie=cookie)
                self.assertEqual((status, len(data["traces"])), (200, expected), data)
        status, data, _ = self.request("GET", "/api/traces", cookie=cookie)
        self.assertEqual((data["traces"][0]["client_addr"], data["facets"]["addrs"]), ("10.9.8.7", ["10.9.8.7"]))
        self.assertEqual(data["traces"][1]["result"], "blocked")


    def test_export_is_jsonl(self):
        cookie = self.login()
        con = HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(con.close)
        con.request("GET", "/api/traces/export?action=forwarded", headers={"cookie": cookie})
        response = con.getresponse()
        self.assertIn("attachment", response.getheader("content-disposition"))
        rows = [json.loads(line) for line in response.read().decode().splitlines()]
        self.assertEqual([row["id"] for row in rows], ["000000000002", "000000000000"])
        self.assertEqual(response.getheader("x-traces-truncated"), "0")

    def test_viewer_sees_numbers_and_list_only(self):
        cookie = self.login("xem")
        status, data, _ = self.request("GET", "/api/traces?q=onerror&deep=1", cookie=cookie)
        self.assertEqual((status, len(data["traces"]), data["full"]), (200, 0, False))  # không tìm trong nội dung
        status, data, _ = self.request("GET", "/api/traces?q=c%C3%A2u", cookie=cookie)
        self.assertEqual(len(data["traces"]), 0)  # không dò được preview
        status, data, _ = self.request("GET", "/api/traces", cookie=cookie)
        self.assertEqual(len(data["traces"]), 3)
        self.assertTrue(all("preview" not in row for row in data["traces"]))
        self.assertEqual(data["analytics"]["totals"]["masked_values"], 2)
        self.assertEqual(self.request("GET", "/api/traces/000000000000", cookie=cookie)[0], 403)
        self.assertEqual(self.request("GET", "/api/traces/export", cookie=cookie)[0], 403)
        self.assertEqual(self.request("GET", "/api/traces")[0], 401)
        # Người gửi: viewer chỉ thấy ứng dụng, không thấy / không lọc / không tìm được theo IP.
        status, data, _ = self.request("GET", "/api/traces?client=10.0.0.1", cookie=cookie)
        self.assertEqual(len(data["traces"]), 3)  # bộ lọc IP bị bỏ qua
        self.assertTrue(all("client_addr" not in row and row["client_app"] == "claude-code" for row in data["traces"]))
        self.assertEqual(data["facets"]["addrs"], [])
        self.assertNotIn("10.9.8.7", json.dumps(data))
        status, data, _ = self.request("GET", "/api/traces?q=10.9.8.7", cookie=cookie)
        self.assertEqual(len(data["traces"]), 0)

    # --- monitoring ----------------------------------------------------------------------------------------------
    def test_monitoring_for_admin_and_viewer(self):
        for user in ("quan-tri", "xem"):
            with self.subTest(user=user):
                cookie = self.login(user)
                status, data, _ = self.request("GET", "/api/monitoring?range=all", cookie=cookie)
                self.assertEqual(status, 200, data)
                overview = data["overview"]
                self.assertEqual(overview["totals"]["requests"], 3)
                self.assertEqual(overview["results"], {"passed": 1, "filtered": 1, "blocked": 1, "error": 0, "cancelled": 0})
                self.assertEqual(overview["blocked_by"], {"endpoint": 1})
                self.assertNotIn("versions", data)
                self.assertNotIn("versions", data["facets"])
                self.assertNotIn("policy", data)
                text = json.dumps(data, ensure_ascii=False)
                for secret in ("10.9.8.7", "onerror", "[CUSTOMER_NAME_1]", "câu hỏi"):
                    self.assertNotIn(secret, text)
        cookie = self.login()
        self.assertEqual(self.request("GET", "/api/monitoring?range=1y", cookie=cookie)[0], 400)
        self.assertEqual(self.request("GET", "/api/monitoring")[0], 401)

        self.assertEqual(self.request("GET", "/api/monitoring/compare?v=1", cookie=cookie)[0], 404)

    def test_trace_store_is_read_only_and_may_be_missing(self):
        with self.assertRaises(sqlite3.OperationalError):
            con = traces.reader(self.trace_db)
            try:
                con.execute("DELETE FROM traces")
            finally:
                con.close()
        self.assertEqual(len(traces.search({}, self.trace_db)["traces"]), 3)
        cookie = self.login()
        missing = Path(tempfile.mkdtemp()) / "khong-co.db"
        self.addCleanup(shutil.rmtree, missing.parent)
        original = self.admin._trace_db
        self.admin._trace_db = missing
        try:
            status, data, _ = self.request("GET", "/api/traces", cookie=cookie)
            self.assertEqual((status, data["traces"], data["empty"]), (200, [], True))
            self.assertEqual(self.request("GET", "/api/traces/000000000000", cookie=cookie)[0], 404)
            status, data, _ = self.request("GET", "/api/seen", cookie=cookie)
            self.assertEqual((status, data["hosts"]), (200, []))
            self.assertEqual(self.request("POST", "/api/seen/clear", {}, cookie=cookie)[1]["hosts_deleted"], 0)
        finally:
            self.admin._trace_db = original
        self.assertFalse(missing.exists())  # đọc không tạo file


    def test_activity_api_roles_errors_and_viewer_privacy(self):
        """GET /api/activity: 401 khi chưa đăng nhập, 400 khi tham số / cursor sai, viewer không thấy IP (kể cả trong
        cursor). Dùng traces.db tạm có cả trace lẫn traffic không giải mã."""
        cookie, viewer = self.login(), self.login("xem")
        self.assertEqual(self.request("GET", "/api/activity")[0], 401)
        self.assertEqual(self.request("GET", "/api/activity?cursor=!!!", cookie=cookie)[0], 400)
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "traces.db"
            for index, (action, endpoint, masked) in enumerate([("forwarded", "messages", 2), ("rejected", None, 0)]):
                traces.record(fake_trace(f"{index:012x}", action, endpoint, masked), db)
            traces.record_hosts([{"kind": "tunnel", "host": "outside.example", "port": 443, "method": "", "path": "",
                                  "client_addr": addr, "client_app": "browser", "count": 4,
                                  "first_seen": "2026-12-10T07:00:00+00:00",
                                  "last_seen": "2026-12-10T09:00:00+00:00"}
                                 for addr in ("192.168.64.4", "192.168.64.5")], db)
            original = self.admin._trace_db
            self.admin._trace_db = db
            self.addCleanup(setattr, self.admin, "_trace_db", original)
            status, data, _ = self.request("GET", "/api/activity?range=all&limit=1", cookie=viewer)
            self.assertEqual(status, 200, data)
            self.assertEqual(len(data["rows"]), 1)
            self.assertTrue(all("client_addr" not in row for row in data["rows"]))
            self.assertNotIn("10.9.8.7", json.dumps(data))
            self.assertIsNotNone(data["next"])
            decoded = traces.decode_cursor(data["next"])  # không có IP trong cursor của viewer
            self.assertNotIn("10.9.8", json.dumps(decoded))
            status, data, _ = self.request("GET", f"/api/activity?range=all&limit=1&cursor={data['next']}", cookie=viewer)
            self.assertEqual((status, len(data["rows"]), data["next"]), (200, 1, None))  # 2 trace; tunnel ở /api/seen
            status, admin_data, _ = self.request("GET", "/api/activity?range=all", cookie=cookie)
            self.assertEqual(status, 200)
            self.assertEqual({row["kind"] for row in admin_data["rows"]}, {"trace"})
            self.assertNotIn("outside.example", json.dumps(admin_data))
            self.assertEqual(self.request("GET", "/api/activity?from=hom-qua", cookie=cookie)[0], 400)
            self.assertEqual(self.request("GET", "/api/activity?cursor=W10", cookie=cookie)[0], 400)
            self.assertEqual(self.request("GET", "/api/activity?cursor=" + "A" * 5000, cookie=cookie)[0], 400)
            status, data, _ = self.request("GET", "/api/activity?range=all", cookie=viewer)
            self.assertTrue(all("preview" not in row for row in data["rows"]))  # viewer không có câu hỏi đã che
            self.assertTrue(all("tokens" in row for row in data["rows"]))
            self.assertTrue(all("preview" in row for row in admin_data["rows"]))  # admin có preview
            # Bộ lọc mới (docs/design/2026-12-12-trace-filters-capture.md): tìm nội dung chỉ admin, facets không IP.
            status, data, _ = self.request("GET", "/api/activity?range=all&q=onerror&content=1", cookie=cookie)
            self.assertEqual((status, len(data["rows"])), (200, 2))
            self.assertEqual(self.request("GET", "/api/activity?range=all&q=onerror&content=1", cookie=viewer)[0], 400)
            status, data, _ = self.request("GET", "/api/activity?range=all&model=claude-x&sort=duration&status=4xx",
                                           cookie=viewer)
            self.assertEqual((status, [row["status"] for row in data["rows"]]), (200, [403]))
            self.assertEqual(self.request("GET", "/api/activity/facets?range=all")[0], 401)
            status, facets, _ = self.request("GET", "/api/activity/facets?range=all", cookie=viewer)
            self.assertEqual(status, 200)
            self.assertNotIn("outside.example", json.dumps(facets["host"]))  # gợi ý chỉ từ trace
            self.assertIn(["claude-x", 2], facets["model"])
            self.assertNotIn("192.168.64", json.dumps(facets))
            self.assertNotIn("10.9.8.7", json.dumps(facets))
            self.assertEqual(self.request("GET", "/api/activity/facets?range=xx", cookie=viewer)[0], 400)

    def test_activity_missing_or_old_database(self):
        cookie = self.login()
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "khong-co.db"
            original = self.admin._trace_db
            self.admin._trace_db = missing
            self.addCleanup(setattr, self.admin, "_trace_db", original)
            status, data, _ = self.request("GET", "/api/activity", cookie=cookie)
            self.assertEqual((status, data["rows"], data["next"]), (200, [], None))
            self.assertFalse(missing.exists())  # đọc không tạo file
            old = Path(tmp) / "cu.db"
            with sqlite3.connect(old) as con:
                con.execute("CREATE TABLE traces (x INTEGER)")
                con.execute("PRAGMA user_version = 5")
            self.admin._trace_db = old
            self.assertEqual(self.request("GET", "/api/activity", cookie=cookie)[0], 503)


if __name__ == "__main__":
    unittest.main()
