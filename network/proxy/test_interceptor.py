"""Proxy tầng mạng end-to-end: mitmproxy thật -> inspector thật (thread, HTTP) -> upstream HTTPS giả trên localhost,
Postgres tạm.

Không gọi provider thật: host được khai báo trong bảng endpoint của test là "localhost" (upstream giả); host
127.0.0.1 không khai báo để kiểm tra đường tunnel. NER / vision tắt bằng client disabled.
"""
import asyncio
import datetime
import gzip
import http.client
import json
import shutil
import socket
import ssl
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from proxy import database, inspection, inspector, interceptor, pipeline, traces
from proxy.images import scan as images
from proxy.detector import Detector
from proxy.servicelog import ServiceLog
from proxy.inspector_client import InspectorClient
from proxy.pg_test import temporary_database
from proxy.policy_store import PolicyStore
from proxy.rules_loader import POLICY_FILE, RULES_DIR
from proxy.seen import SeenRecorder

ENDPOINTS = {
    "hosts": [{"host": "localhost", "unknown": "block"}],
    "endpoints": [
        {"id": "messages", "app": "test", "host": "localhost", "method": "POST", "path": "/v1/messages",
         "action": "mask", "parser": "anthropic_messages"},
        {"id": "chat", "app": "test", "host": "localhost", "method": "POST", "path": "/v1/chat/completions",
         "action": "mask", "parser": "openai_api"},
        {"id": "telemetry", "app": "test", "host": "localhost", "method": "POST", "path": "/telemetry",
         "action": "pass"},
        {"id": "upload", "app": "test", "host": "localhost", "method": "POST", "path": "/upload",
         "action": "block"},
    ],
}
SECRET = "Bearer user-oauth-token-123"
SSE = (b'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":7,'
       b'"output_tokens":1}}}\n\nevent: message_stop\ndata: {"type":"message_stop"}\n\n')


def self_signed(directory: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "upstream giả")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                        x509.IPAddress(__import__("ipaddress").ip_address(
                                                            "127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = directory / "upstream.pem", directory / "upstream.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_file, key_file


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    requests = []

    def log_message(self, *_):
        pass

    def handle_any(self):
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.headers.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        self.requests.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, raw))
        sse = b'"stream": true' in raw or b'"stream":true' in raw
        data = SSE if sse else json.dumps({"ok": True, "usage": {"input_tokens": 3, "output_tokens": 2}}).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream" if sse else "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = handle_any


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class InterceptorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        root = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        cls.root = root
        data = root / "data"
        data.mkdir()
        (data / "catalog.json").write_text(json.dumps({
            "customers": {"key": "id", "columns": {"name": "CUSTOMER_NAME"}}}))
        (data / "customers.csv").write_text("id,name\nKH001,Nguyễn Văn An\n")
        rules = root / "rules"
        shutil.copytree(RULES_DIR, rules)
        (rules / "endpoints.json").write_text(json.dumps(ENDPOINTS), encoding="utf-8")
        urls = resources.enter_context(temporary_database())
        db = database.Database(urls["proxy"]).open()
        resources.callback(db.close)
        cls.policy = PolicyStore(db, bootstrap_rules=rules, bootstrap_policy=POLICY_FILE)
        cls.policy.bootstrap()
        detector = Detector(data, source=cls.policy)
        resources.enter_context(patch.object(pipeline, "POLICY", cls.policy))
        resources.enter_context(patch.object(pipeline, "DETECTOR", detector))
        detector_module = __import__("proxy.detector", fromlist=["NER"])
        resources.enter_context(patch.object(detector_module, "NER", detector_module.NerClient(None)))
        resources.enter_context(patch.object(images, "VISION", images.VisionClient(None)))
        resources.enter_context(patch.object(inspection, "AUDIT_LOG", root / "audit.jsonl"))
        resources.enter_context(patch.object(inspector, "LOG", ServiceLog("inspector", inspector.LOG.fields,
                                                                          root / "inspector", echo=False)))
        resources.enter_context(patch.object(traces, "TRACE_DB", root / "traces.db"))

        cert, key = self_signed(root)
        cls.upstream_cert = cert
        upstream_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        upstream_ctx.load_cert_chain(cert, key)
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        upstream.socket = upstream_ctx.wrap_socket(upstream.socket, server_side=True)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        resources.callback(upstream.server_close)
        resources.callback(upstream.shutdown)
        cls.upstream_port = upstream.server_port

        cls.recorder = SeenRecorder(cls.policy, every=3600)
        service = inspector.make_server(inspector.Inspector(cls.recorder), "127.0.0.1", 0)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        resources.callback(service.server_close)
        resources.callback(service.shutdown)
        cls.client = InspectorClient(f"http://127.0.0.1:{service.server_port}", timeout=30, hosts_ttl=0)
        cls.port = free_port()
        cls.confdir = root / "mitmproxy"
        loop = asyncio.new_event_loop()
        started = threading.Event()
        holder = {}

        async def run():
            from mitmproxy import options
            from mitmproxy.tools.dump import DumpMaster
            master = DumpMaster(options.Options(listen_host="127.0.0.1", listen_port=cls.port,
                                                confdir=str(cls.confdir)), with_termlog=False, with_dumper=False)
            master.addons.add(interceptor.Interceptor(cls.client, max_body=64 * 1024))
            master.options.update(ssl_insecure=True, http3=False)  # upstream giả tự ký
            holder["master"] = master
            started.set()
            await master.run()

        thread = threading.Thread(target=lambda: loop.run_until_complete(run()), daemon=True)
        thread.start()
        started.wait(10)

        def stop():
            loop.call_soon_threadsafe(holder["master"].shutdown)
            thread.join(10)
        resources.callback(stop)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if (cls.confdir / "mitmproxy-ca-cert.pem").exists():
                try:
                    socket.create_connection(("127.0.0.1", cls.port), timeout=0.5).close()
                    break
                except OSError:
                    pass
            time.sleep(0.1)
        else:
            raise RuntimeError("mitmproxy không khởi động")

    def setUp(self):
        Upstream.requests.clear()

    # --- client ---------------------------------------------------------------------------------------------------
    def connect(self, host="localhost", port=None):
        context = ssl.create_default_context(cafile=str(self.confdir / "mitmproxy-ca-cert.pem"))
        context.load_verify_locations(cafile=str(self.upstream_cert))
        con = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10, context=context)
        con.set_tunnel(host, port or self.upstream_port)
        self.addCleanup(con.close)
        return con

    def call(self, method, path, body=None, headers=None, host="localhost", raw=None):
        con = self.connect(host)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        con.request(method, path, data, {"content-type": "application/json", "authorization": SECRET,
                                         **(headers or {})})
        response = con.getresponse()
        return response.status, response.read(), con

    def traces(self):
        time.sleep(0.2)  # trace được ghi ở luồng khác sau khi phản hồi xong
        with sqlite3.connect(self.root / "traces.db") as con:
            con.row_factory = sqlite3.Row
            return con.execute("SELECT * FROM traces ORDER BY seq").fetchall()

    def test_addon_methods_are_only_the_intended_hooks(self):
        # mitmproxy gọi mọi method trùng tên sự kiện (vd. "done" lúc tắt): không được vô tình trùng.
        from mitmproxy import hooks
        mine = {m for m in dir(interceptor.Interceptor) if not m.startswith("_")}
        self.assertEqual(mine & set(hooks.all_hooks), {"http_connect", "tls_clienthello", "requestheaders", "request",
                                                       "responseheaders", "response", "error"})

    # --- test -----------------------------------------------------------------------------------------------------
    def test_mask_endpoint_masks_body_and_keeps_user_credentials(self):
        status, body, _ = self.call("POST", "/v1/messages?beta=true", {"model": "x", "messages": [
            {"role": "user", "content": "Khách Nguyễn Văn An, email an@example.com"}]})
        self.assertEqual(status, 200, body)
        method, path, headers, raw = Upstream.requests[-1]
        sent = json.loads(raw)
        self.assertEqual(path, "/v1/messages?beta=true")
        self.assertNotIn("Nguyễn Văn An", raw.decode())
        self.assertNotIn("an@example.com", raw.decode())
        self.assertIn("[CUSTOMER_NAME_1]", sent["messages"][0]["content"])
        self.assertEqual(headers["authorization"], SECRET)  # credential của người dùng đi nguyên văn
        self.assertEqual(int(headers["content-length"]), len(raw))
        row = self.traces()[-1]
        detail = json.dumps(dict(row), ensure_ascii=False)
        self.assertNotIn("user-oauth-token-123", detail)
        self.assertNotIn("an@example.com", detail)
        self.assertEqual(row["action"], "forwarded")
        self.assertEqual(row["input_tokens"], 3)
        self.assertEqual((row["blocked_by"], row["client_addr"]), ("", "127.0.0.1"))
        self.assertIsNotNone(row["policy_version"])
        self.assertIn(",dictionary,", row["services"])

    def test_keyword_actions(self):
        before = self.policy.current()
        content = json.loads(json.dumps(before.content))
        content["dictionary"]["terms"] = [
            {"label": "SECRET", "rule": "secret", "values": ["Mật danh Sao Mai"], "action": "block"},
            {"label": "PRODUCT", "rule": "product", "values": ["Mr. Smith Cafe"], "action": "pass"}]
        version, _ = self.policy.create(content, "test", activate=True)
        self.addCleanup(self.policy.activate, before.version, "test")
        status, _, _ = self.call("POST", "/v1/messages", {"model": "x", "messages": [
            {"role": "user", "content": "Ghé Mr. Smith Cafe nhé"}]})
        self.assertEqual(status, 200)
        self.assertIn("Mr. Smith Cafe", json.loads(Upstream.requests[-1][3])["messages"][0]["content"])
        sent = len(Upstream.requests)
        status, body, _ = self.call("POST", "/v1/messages", {"model": "x", "messages": [
            {"role": "user", "content": "Mật danh Sao Mai, ghé Mr. Smith Cafe"}]})
        self.assertEqual(status, 403)
        self.assertEqual(len(Upstream.requests), sent)  # không gửi gì
        self.assertIn("rule secret", body.decode())
        self.assertNotIn("Sao Mai", body.decode())
        row = self.traces()[-1]
        detail = json.dumps(dict(row), ensure_ascii=False)
        self.assertEqual((row["blocked_by"], row["policy_version"]), ("keyword", version))
        self.assertNotIn("Sao Mai", detail)
        self.assertNotIn("Smith Cafe", detail)  # body của request bị chặn che cả keyword pass

    def last_blocked_by(self):
        return self.traces()[-1]["blocked_by"]

    def test_sender_and_metrics_are_recorded(self):
        status, _, _ = self.call("POST", "/v1/messages", {"model": "x", "messages": [
            {"role": "user", "content": "email an@example.com"}]}, headers={"user-agent": "claude-cli/2.0.1 (external)"})
        self.assertEqual(status, 200)
        row = self.traces()[-1]
        self.assertEqual((row["client_app"], row["client_addr"]), ("claude-code", "127.0.0.1"))
        with sqlite3.connect(self.root / "traces.db") as con:
            metric = con.execute("SELECT requests, data FROM metrics WHERE client_app = 'claude-code' "
                                 "AND result = 'filtered'").fetchone()
        self.assertGreaterEqual(metric[0], 1)
        self.assertNotIn("an@example.com", metric[1])
        self.assertNotIn("127.0.0.1", metric[1])  # IP chỉ nằm trong bảng traces

    def test_ner_error_is_recorded_as_blocked_by_ner(self):
        detector_module = __import__("proxy.detector", fromlist=["NER"])
        with patch.object(detector_module, "NER", detector_module.NerClient(f"http://127.0.0.1:{free_port()}",
                                                                            timeout=1)):
            status, _, _ = self.call("POST", "/v1/messages", {"messages": [
                {"role": "user", "content": "Gặp Tanaka ngày mai"}]})
        self.assertEqual(status, 500)
        self.assertEqual(self.last_blocked_by(), "ner_error")

    def test_gzip_body_is_decoded_masked_and_reencoded(self):
        payload = gzip.compress(json.dumps({"model": "x", "messages": [
            {"role": "user", "content": "Nguyễn Văn An"}]}).encode())
        status, _, _ = self.call("POST", "/v1/chat/completions", raw=payload, headers={"content-encoding": "gzip"})
        self.assertEqual(status, 200)
        _, _, headers, raw = Upstream.requests[-1]
        self.assertEqual(headers["content-encoding"], "gzip")
        self.assertIn("[CUSTOMER_NAME_1]", json.loads(raw)["messages"][0]["content"])

    def test_unknown_endpoint_with_body_is_blocked(self):
        status, body, _ = self.call("POST", "/v1/unknown", {"messages": "Nguyễn Văn An"})
        self.assertEqual(status, 403)
        self.assertIn("chưa được cấu hình", json.loads(body)["error"]["message"])
        self.assertEqual(Upstream.requests, [])
        self.assertEqual(self.last_blocked_by(), "endpoint")

    def test_block_and_pass_actions(self):
        status, _, _ = self.call("POST", "/upload", {"file": "x"})
        self.assertEqual(status, 403)
        self.assertEqual(Upstream.requests, [])
        self.assertEqual(self.last_blocked_by(), "endpoint")
        status, _, _ = self.call("POST", "/telemetry", {"event": "Nguyễn Văn An"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(Upstream.requests[-1][3]), {"event": "Nguyễn Văn An"})  # pass: nguyên văn
        row = self.traces()[-1]
        self.assertNotIn("Nguyễn Văn An", json.dumps(dict(row), ensure_ascii=False))  # nhưng không lưu body

    def test_request_without_body_passes(self):
        status, _, _ = self.call("GET", "/v1/models")
        self.assertEqual(status, 200)
        self.assertEqual(Upstream.requests[-1][:2], ("GET", "/v1/models"))

    def test_mask_endpoint_rejects_non_json(self):
        status, _, _ = self.call("POST", "/v1/messages", raw=b"not json")
        self.assertEqual(status, 400)
        self.assertEqual(Upstream.requests, [])
        self.assertEqual(self.last_blocked_by(), "format")

    def test_oversized_body_is_blocked(self):
        status, _, _ = self.call("POST", "/v1/messages", {"messages": "x" * 70000})
        self.assertEqual(status, 413)
        self.assertEqual(Upstream.requests, [])
        self.assertEqual(self.last_blocked_by(), "format")

    def test_websocket_upgrade_needs_pass_endpoint(self):
        status, _, _ = self.call("GET", "/ws", headers={"upgrade": "websocket", "connection": "Upgrade",
                                                       "sec-websocket-key": "dGhlIHNhbXBsZSBub25jZQ==",
                                                       "sec-websocket-version": "13"})
        self.assertEqual(status, 403)
        self.assertEqual(Upstream.requests, [])
        self.assertEqual(self.last_blocked_by(), "endpoint")

    def test_host_header_mismatch_is_blocked(self):
        status, _, _ = self.call("POST", "/v1/messages", {"messages": []}, headers={"host": "other.example"})
        self.assertEqual(status, 421)
        self.assertEqual(Upstream.requests, [])
        self.assertEqual(self.last_blocked_by(), "format")

    def test_streaming_response_passes_through_with_usage(self):
        status, body, _ = self.call("POST", "/v1/messages", {"stream": True, "messages": [
            {"role": "user", "content": "Xin chào"}]})
        self.assertEqual((status, body), (200, SSE))
        self.assertEqual(self.traces()[-1]["input_tokens"], 7)

    def test_undeclared_host_is_tunneled_without_decryption(self):
        con = self.connect(host="127.0.0.1")
        con.request("POST", "/anything", '{"x":"Nguyễn Văn An"}'.encode(), {"content-type": "application/json"})
        self.assertEqual(con.getresponse().status, 200)
        peer = con.sock.getpeercert(binary_form=True)
        own = ssl.PEM_cert_to_DER_cert(self.upstream_cert.read_text())
        self.assertEqual(peer, own)  # client thấy đúng chứng chỉ của upstream: proxy không giải mã
        self.assertIn("Nguyễn Văn An", Upstream.requests[-1][3].decode())

    def test_policy_error_rejects_connect(self):
        with patch.object(pipeline.DETECTOR, "snapshot", side_effect=ValueError("hỏng")):
            con = self.connect(host="127.0.0.1")
            with self.assertRaises(OSError):
                con.request("GET", "/")
        self.assertEqual(Upstream.requests, [])

    def test_inspector_down_rejects_connect_and_requests(self):
        with patch.object(self.client, "url", f"http://127.0.0.1:{free_port()}"):
            con = self.connect()
            with self.assertRaises(OSError):  # CONNECT bị từ chối: không giải mã, không tunnel
                con.request("POST", "/v1/messages", b"{}")
        self.assertEqual(Upstream.requests, [])

    def test_bad_inspector_answer_blocks_request(self):
        # inspector trả "forward" cho endpoint mask mà không có body đã che -> chặn 503, không gửi bản gốc
        real = self.client._call

        def broken(method, path, payload=None, timeout=None):
            data = real(method, path, payload, timeout)
            if path == "/v1/inspect":
                data["body"] = None
            return data
        with patch.object(self.client, "_call", side_effect=broken):
            status, body, _ = self.call("POST", "/v1/messages", {"messages": [
                {"role": "user", "content": "Nguyễn Văn An"}]})
        self.assertEqual(status, 503, body)
        self.assertEqual(Upstream.requests, [])
        self.assertEqual(self.last_blocked_by(), "inspector_error")

    def test_seen_endpoints_are_recorded_without_values(self):
        time.sleep(0.2)
        self.recorder.flush()
        self.policy.forget_seen()
        self.call("POST", "/v1/unknown/12345", {"secret_field": "Nguyễn Văn An"})
        self.call("POST", "/v1/messages", {"model": "x", "messages": []})
        time.sleep(0.3)  # kết quả được ghi sau khi phản hồi đã tới client
        self.recorder.flush()
        seen = {(row["method"], row["path"]): row for row in self.policy.seen()}
        unknown = seen[("POST", "/v1/unknown/{id}")]
        self.assertEqual((unknown["action"], unknown["blocked"], unknown["endpoint_id"]), ("unknown", 1, None))
        self.assertEqual(seen[("POST", "/v1/messages")]["endpoint_id"], "messages")
        self.assertEqual(seen[("POST", "/v1/messages")]["body_keys"], ["messages", "model"])
        self.assertNotIn("Nguyễn Văn An", json.dumps(self.policy.seen(), ensure_ascii=False, default=str))


class ListenAddressTest(unittest.TestCase):
    """PROXY_HOST nhiều địa chỉ: địa chỉ của VM (bridge100) xuất hiện / mất khi VM bật / tắt."""

    def test_address_present(self):
        self.assertTrue(interceptor.address_present("127.0.0.1"))
        self.assertFalse(interceptor.address_present("192.0.2.1"))  # TEST-NET-1: không có trên máy nào

    def test_follow_addresses_adds_and_removes_vm_address(self):
        states = iter([False, True, True, False])  # VM: tắt, bật, bật, tắt
        updates = []

        class Options:
            def update(self, **changes):
                updates.append(changes["mode"])

        master = type("Master", (), {"options": Options()})()

        def present(host):
            return True if host == "127.0.0.1" else next(states)

        async def run():
            task = asyncio.create_task(interceptor.follow_addresses(
                master, ["127.0.0.1", "192.168.64.1"], ["127.0.0.1"], 8080, every=0.01))
            while len(updates) < 2:
                await asyncio.sleep(0.01)
            task.cancel()
        with patch.object(interceptor, "address_present", side_effect=present):
            asyncio.run(asyncio.wait_for(run(), 5))
        self.assertEqual(updates, [["regular@127.0.0.1:8080", "regular@192.168.64.1:8080"],
                                   ["regular@127.0.0.1:8080"]])


if __name__ == "__main__":
    unittest.main()
