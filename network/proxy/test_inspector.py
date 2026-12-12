"""Inspector (inspector.py) và client của addon (inspector_client.py): API, kiểm tra định dạng, fail closed.
Không cần Postgres: lõi (pipeline) được thay bằng giả ở các test HTTP."""
import base64
import json
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from proxy import inspection, inspector, pipeline, request_id, restore_store
from proxy.endpoints import parse_endpoints
from proxy.images.client import VisionClient
from proxy.inspector_client import InspectorClient, InspectorUnavailable
from proxy.ner.client import NerClient
from proxy.servicelog import ServiceLog

ENDPOINTS = parse_endpoints({"hosts": [{"host": "api.anthropic.com"}, {"host": "*.example.com"}], "endpoints": [
    {"id": "messages", "host": "api.anthropic.com", "method": "POST", "path": "/v1/messages", "action": "mask",
     "parser": "anthropic_messages"}]})


def serve(handler) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def post(port: int, path: str, body: bytes, headers=None) -> tuple[int, dict]:
    import http.client
    con = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        con.request("POST", path, body, {"content-type": "application/json", **(headers or {})})
        response = con.getresponse()
        return response.status, json.loads(response.read() or b"null")
    finally:
        con.close()


class InspectorApiTest(unittest.TestCase):
    def setUp(self):
        snapshot = SimpleNamespace(version=7, sha256="ab" * 32, endpoints=ENDPOINTS, endpoints_revision=3)
        patcher = patch.object(pipeline, "DETECTOR", SimpleNamespace(snapshot=lambda: snapshot))
        patcher.start()
        self.addCleanup(patcher.stop)
        import tempfile
        self.log_dir = Path(tempfile.mkdtemp())
        patcher = patch.object(inspector, "LOG", ServiceLog("inspector", inspector.LOG.fields, self.log_dir,
                                                            echo=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = serve(type("H", (inspector.Handler,), {"inspector": inspector.Inspector()}))
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = InspectorClient(f"http://127.0.0.1:{self.server.server_port}", timeout=10)

    def test_health_and_hosts(self):
        self.assertTrue(self.client.declared("api.anthropic.com"))
        self.assertTrue(self.client.declared("a.example.com"))
        self.assertFalse(self.client.declared("example.com"))
        status, data = 0, None
        import urllib.request
        with urllib.request.urlopen(f"{self.client.url}/healthz") as response:
            status, data = response.status, json.loads(response.read())
        self.assertEqual((status, data["ready"], data["policy"]["version"]), (200, True, 7))

    def test_bad_requests(self):
        port = self.server.server_port
        good = {"request_id": "abc", "host": "api.anthropic.com", "method": "POST", "path": "/v1/messages",
                "body": None}
        cases = [b"not json", b"[]", json.dumps({**good, "request_id": "có dấu"}).encode(),
                 json.dumps({**good, "path": "khong-co-slash"}).encode(),
                 json.dumps({**good, "body": "###"}).encode(), json.dumps({**good, "websocket": "yes"}).encode()]
        for body in cases:
            with self.subTest(body=body[:40]):
                self.assertEqual(post(port, "/v1/inspect", body)[0], 400)
        self.assertEqual(post(port, "/v1/khac", b"{}")[0], 404)
        with patch.object(inspector, "MAX_BYTES", 10):
            raw = base64.b64encode(b"x" * 100).decode()
            self.assertEqual(post(port, "/v1/inspect", json.dumps({**good, "body": raw}).encode())[0], 413)

    def test_policy_error_gives_503_for_hosts_and_health(self):
        def broken():
            raise ValueError("hỏng")
        with patch.object(pipeline, "DETECTOR", SimpleNamespace(snapshot=broken)):
            self.assertIsNone(self.client.declared("api.anthropic.com"))
            with self.assertRaises(InspectorUnavailable):
                self.client.hosts()

    def test_unexpected_error_does_not_leak_content(self):
        with patch.object(pipeline, "inspect", side_effect=RuntimeError("Nguyễn Văn An")):
            status, data = post(self.server.server_port, "/v1/inspect", json.dumps({
                "request_id": "abc", "host": "api.anthropic.com", "method": "POST", "path": "/v1/messages",
                "body": base64.b64encode("Nguyễn Văn An".encode()).decode()}).encode())
        self.assertEqual(status, 500)
        self.assertNotIn("Nguyễn", json.dumps(data, ensure_ascii=False))
        [entry] = self.log_lines()
        self.assertEqual((entry["event"], entry["status"], entry["error"]), ("error", 500, "RuntimeError"))

    def log_lines(self) -> list[dict]:
        text = (self.log_dir / "inspector.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Nguyễn", text)
        return [json.loads(line) for line in text.splitlines()]

    def test_each_request_writes_one_log_line_and_sets_the_request_id_for_ner_and_vision(self):
        seen = []

        def fake_inspect(*args):
            seen.append(request_id.CURRENT.get())
            return inspection.Decision("block", 403, blocked_by="label", endpoint="messages", rule_action="mask",
                                       ctx={"request_id": args[-1], "policy_version": 7,
                                            "masked": {"PERSON_NAME": 2}})
        with patch.object(pipeline, "inspect", side_effect=fake_inspect):
            status, _ = post(self.server.server_port, "/v1/inspect", json.dumps({
                "request_id": "req-42", "host": "api.anthropic.com", "method": "POST", "path": "/v1/messages",
                "body": base64.b64encode("Nguyễn Văn An".encode()).decode()}).encode())
        self.assertEqual((status, seen, request_id.CURRENT.get()), (200, ["req-42"], None))
        [entry] = self.log_lines()
        self.assertEqual({k: v for k, v in entry.items() if k not in ("ts", "duration_ms")},
                         {"service": "inspector", "level": "warn", "event": "call", "request_id": "req-42",
                          "status": 403, "action": "block", "rule": "mask", "blocked_by": "label",
                          "endpoint": "messages", "host": "api.anthropic.com", "method": "POST", "masked": 2,
                          "labels": {"PERSON_NAME": 2}, "policy_version": 7})


class RequestIdHeaderTest(unittest.TestCase):
    """Client NER / vision gửi X-Request-Id của request đang xử lý (để log của service nối được với request)."""

    def test_ner_and_vision_clients_send_the_header(self):
        headers = []

        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length") or 0))
                headers.append(self.headers.get("x-request-id"))
                data = json.dumps({"model": "m", "entities": [[]], "regions": []}).encode()
                self.send_response(200)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = serve(Fake)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        NerClient(url).entities("không có request")
        token = request_id.CURRENT.set("req-7")
        try:
            NerClient(url).entities("xin chào")
            VisionClient(url).ocr(b"\x89PNG\r\n\x1a\nanh")
        finally:
            request_id.CURRENT.reset(token)
        self.assertEqual(headers, [None, "req-7", "req-7"])


class FakeInspector(BaseHTTPRequestHandler):
    """Trả FakeInspector.answer (dict, hoặc (status, bytes)) cho mọi request."""
    answer = None

    def log_message(self, *_):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length") or 0))
        answer = FakeInspector.answer() if callable(FakeInspector.answer) else FakeInspector.answer
        status, data = answer if isinstance(answer, tuple) else (200, json.dumps(answer).encode())
        self.send_response(status)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST


def forward(**changes) -> dict:
    data = {"request_id": "r1", "decision": "forward", "status": 200, "kind": "", "reason": "", "style": "anthropic",
            "endpoint": "messages", "rule_action": "mask", "record": True, "store_response": True, "keys": [],
            "ctx": {"host": "api.anthropic.com", "path": "/v1/messages"},
            "trace": {"spans": [{"name": "mask", "start_ms": 1.0, "end_ms": 3.5, "status": "ok", "attributes": {},
                                 "children": []}], "findings": []},
            "body": base64.b64encode(b'{"messages":"[CUSTOMER_NAME_1]"}').decode()}
    data.update(changes)
    return data


class InspectorClientTest(unittest.TestCase):
    def setUp(self):
        self.server = serve(FakeInspector)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = InspectorClient(f"http://127.0.0.1:{self.server.server_port}", timeout=5)

    def inspect(self, raw=b'{"messages":"x"}'):
        return self.client.inspect("r1", "api.anthropic.com", "POST", "/v1/messages", "application/json", raw, False)

    def test_valid_answer(self):
        FakeInspector.answer = forward()
        decision = self.inspect()
        self.assertEqual((decision.action, decision.body), ("forward", b'{"messages":"[CUSTOMER_NAME_1]"}'))
        span = decision.trace["spans"][0]
        self.assertAlmostEqual(span["end"] - span["start"], 0.0025, places=4)

    def test_bad_answers_are_rejected(self):
        bad = [
            (500, b'{"error":"inspectorError"}'), (200, b"not json"), (200, b"[]"),
            forward(request_id="khac"), forward(decision="maybe"), forward(body="###"),
            forward(body=None),                                  # mask có body mà không trả body đã che
            forward(decision="block", status=200),               # block mà status không phải lỗi
            forward(style="xml"), forward(ctx=[]), forward(status="200"),
            forward(trace={"spans": [{"name": "x", "start_ms": "1"}]}),
        ]
        for answer in bad:
            with self.subTest(answer=str(answer)[:60]):
                FakeInspector.answer = answer
                with self.assertRaises(InspectorUnavailable):
                    self.inspect()

    def test_pass_without_body_is_valid(self):
        FakeInspector.answer = forward(rule_action="pass", body=None)
        self.assertIsNone(self.inspect().body)
        FakeInspector.answer = forward(body=None)
        self.assertIsNone(self.inspect(raw=b"").body)  # mask nhưng request không có body

    def test_down_and_public_address(self):
        self.client.url = "http://127.0.0.1:1"
        with self.assertRaises(InspectorUnavailable):
            self.inspect()
        self.assertIsNone(self.client.declared("api.anthropic.com"))
        self.client.url = "http://8.8.8.8:8092"
        with self.assertRaises(InspectorUnavailable):
            self.client.check_internal()

    def test_hosts_are_cached(self):
        calls = []

        def answer():
            calls.append(1)
            return {"version": 1, "hosts": [{"host": "api.anthropic.com"}]}
        FakeInspector.answer = answer
        self.assertTrue(self.client.declared("api.anthropic.com"))
        self.assertFalse(self.client.declared("google.com"))
        self.assertEqual(len(calls), 1)
        FakeInspector.answer = {"hosts": "sai"}
        self.client._hosts = None
        self.assertIsNone(self.client.declared("api.anthropic.com"))


class WireTest(unittest.TestCase):
    def test_round_trip_keeps_span_durations(self):
        decision = inspection.Decision("block", status=403, kind="permission_error", reason="x", style="openai",
                                       record=True, started=100.0)
        decision.ctx = {"request_id": "r9"}
        decision.trace = {"spans": [{"name": "policy", "start": 100.001, "end": 100.004, "status": "error",
                                     "attributes": {"version": 1}}], "findings": []}
        back = inspection.from_wire(json.loads(json.dumps(inspection.to_wire(decision))), "r9", 50.0, True)
        self.assertEqual((back.action, back.status, back.style), ("block", 403, "openai"))
        self.assertAlmostEqual(back.trace["spans"][0]["start"], 50.001, places=4)


class RestoreWireTest(unittest.TestCase):
    """Bảng placeholder -> chữ gốc chỉ vào kho tạm; Decision qua HTTP chỉ mang khoá."""

    def test_table_goes_to_store_not_wire(self):
        store = restore_store.MemoryStore()
        decision = inspection.Decision("forward", rule_action="mask", body=b"{}", record=True)
        decision.ctx = {"request_id": "r1"}
        decision.trace = {"spans": [{"name": "mask", "start": 1.0, "end": 2.0, "status": "ok", "attributes": {}}]}
        decision.restore = {"[EMAIL_1]": "an@x.com"}
        inspector.Inspector(store=store).save_restore(decision)
        wire = json.dumps(inspection.to_wire(decision))
        self.assertNotIn("an@x.com", wire)
        self.assertIsNone(decision.restore)
        self.assertEqual(store.take(decision.restore_key), {"[EMAIL_1]": "an@x.com"})
        back = inspection.from_wire(json.loads(wire), "r1", 0.0, True)
        self.assertEqual(back.restore_key, decision.restore_key)
        self.assertEqual(decision.trace["spans"][0]["attributes"]["restore"], "on")

    def test_store_states(self):
        for store, state in ((None, "store_off"), (restore_store.MemoryStore(), "empty")):
            decision = inspection.Decision("forward")
            decision.trace = {"spans": [{"name": "mask", "attributes": {}}]}
            decision.restore = {} if state == "empty" else {"[EMAIL_1]": "x"}
            inspector.Inspector(store=store).save_restore(decision)
            self.assertIsNone(decision.restore_key)
            self.assertEqual(decision.trace["spans"][0]["attributes"]["restore"], state)

    def test_bad_restore_key_blocks(self):
        decision = inspection.Decision("forward", rule_action="pass")
        decision.ctx = {"request_id": "r1"}
        decision.trace = {"spans": []}
        for key, action in (("abc", "forward"), (123, "forward"), ("0" * 32, "block")):
            wire = inspection.to_wire(decision)
            wire.update(restore_key=key, decision=action, status=403 if action == "block" else 200)
            with self.subTest(key=key), self.assertRaises(ValueError):
                inspection.from_wire(wire, "r1", 0.0, False)


class IsolationTest(unittest.TestCase):
    def test_addon_does_not_load_the_core(self):
        """Process ra internet không được nạp lõi che, Postgres, detector, NER / vision client."""
        network = Path(__file__).resolve().parent.parent
        code = ("import sys; import proxy.interceptor; "
                "bad = [m for m in sys.modules if m.split('.')[-1] in ('pipeline', 'detector', 'database', "
                "'policy_store') or m.split('.')[0] in ('ner', 'images') "
                "or m.startswith(('proxy.ner', 'proxy.images', 'psycopg'))]; "
                "print(bad); sys.exit(1 if bad else 0)")
        result = subprocess.run([sys.executable, "-c", code], cwd=network, capture_output=True, text=True,
                                timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
