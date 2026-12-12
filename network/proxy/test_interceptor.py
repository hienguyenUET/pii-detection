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

from proxy import database, inspection, inspector, interceptor, pipeline, restore_store, traces
from proxy.images import scan as images
from proxy.detector import Detector
from proxy.servicelog import ServiceLog
from proxy.inspector_client import InspectorClient
from proxy.pg_test import temporary_database
from proxy.policy_store import PolicyStore
from proxy.rules_loader import POLICY_FILE, RULES_DIR
from proxy.seen import SeenRecorder

ENDPOINTS = {
    "hosts": [{"host": "localhost", "unknown": "block"}],  # "unknown" cũ: không còn tác dụng, mặc định cho qua
    "endpoints": [
        {"id": "messages", "app": "test", "host": "localhost", "method": "POST", "path": "/v1/messages",
         "action": "mask", "parser": "anthropic_messages"},
        {"id": "chat", "app": "test", "host": "localhost", "method": "POST", "path": "/v1/chat/completions",
         "action": "mask", "parser": "openai_api"},
        {"id": "telemetry", "app": "test", "host": "localhost", "method": "POST", "path": "/telemetry",
         "action": "pass"},
        {"id": "upload", "app": "test", "host": "localhost", "method": "POST", "path": "/upload",
         "action": "block"},
        {"id": "ws-mask", "app": "test", "host": "localhost", "method": "GET", "path": "/ws",
         "action": "mask", "parser": "anthropic_messages"},
        {"id": "ws-pass", "app": "test", "host": "localhost", "method": "GET", "path": "/ws-pass",
         "action": "pass"},
        {"id": "web", "app": "test", "host": "localhost", "method": "POST", "path": "/web/send",
         "action": "mask"},  # không parser: quét mọi chuỗi
        {"id": "responses", "app": "test", "host": "localhost", "method": "POST", "path": "/v1/responses",
         "action": "mask"},  # bảng cũ chưa có "parsers": upgrade() gán openai_responses theo path
        {"id": "restore", "app": "test", "host": "localhost", "method": "POST", "path": "/v1/restore(-gzip)?",
         "action": "mask", "restore": True},  # upstream giả trả lại đúng chữ đã nhận (đã che)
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
        if self.headers.get("upgrade", "").lower() == "websocket":  # handshake: 101 rồi đóng (không có khung)
            self.send_response(101)
            self.send_header("upgrade", "websocket")
            self.send_header("connection", "Upgrade")
            self.end_headers()
            self.close_connection = True
            return
        if self.path.startswith("/v1/restore"):
            return self.echo(raw)
        sse = b'"stream": true' in raw or b'"stream":true' in raw
        data = SSE if sse else json.dumps({"ok": True, "usage": {"input_tokens": 3, "output_tokens": 2}}).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream" if sse else "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def echo(self, raw: bytes):
        """Trả lại nguyên chữ của messages[0].content (bản đã che proxy gửi lên): SSE cắt 3 ký tự một delta."""
        body = json.loads(raw)
        text = body["messages"][0]["content"]
        if body.get("stream"):
            events = [{"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text[i:i + 3]}}
                      for i in range(0, len(text), 3)] + [{"type": "content_block_stop", "index": 0}]
            data = b"".join(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n".encode()
                            for e in events)
            content_type = "text/event-stream"
        else:
            data = json.dumps({"content": [{"type": "text", "text": text}]}, ensure_ascii=False).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("content-type", content_type)
        if self.path.endswith("-gzip"):  # provider không chịu bỏ nén
            data = gzip.compress(data)
            self.send_header("content-encoding", "gzip")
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
        cls.hosts = traces.HostRecorder(root / "traces.db", every=3600)
        cls.store = restore_store.MemoryStore()
        service = inspector.make_server(inspector.Inspector(cls.recorder, cls.store), "127.0.0.1", 0)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        resources.callback(service.server_close)
        resources.callback(service.shutdown)
        cls.client = InspectorClient(f"http://127.0.0.1:{service.server_port}", timeout=30, hosts_ttl=0)
        cls.port = free_port()
        cls.reverse_port, cls.reverse_undeclared_port = free_port(), free_port()
        cls.confdir = root / "mitmproxy"
        loop = asyncio.new_event_loop()
        started = threading.Event()
        holder = {}

        async def run():
            from mitmproxy import options
            from mitmproxy.tools.dump import DumpMaster
            master = DumpMaster(options.Options(listen_host="127.0.0.1", listen_port=cls.port,
                                                confdir=str(cls.confdir)), with_termlog=False, with_dumper=False)
            cls.addon = interceptor.Interceptor(cls.client, max_body=64 * 1024, recorder=cls.hosts, store=cls.store)
            master.addons.add(cls.addon)
            # upstream giả tự ký; thêm hai listener reverse (base URL): tới localhost (khai báo) và 127.0.0.1 (không)
            master.options.update(ssl_insecure=True, http3=False, mode=[
                f"regular@127.0.0.1:{cls.port}",
                f"reverse:https://localhost:{cls.upstream_port}@127.0.0.1:{cls.reverse_port}",
                f"reverse:https://127.0.0.1:{cls.upstream_port}@127.0.0.1:{cls.reverse_undeclared_port}"])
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
                    for port in (cls.port, cls.reverse_port, cls.reverse_undeclared_port):
                        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                    break
                except OSError:
                    pass
            time.sleep(0.1)
        else:
            raise RuntimeError("mitmproxy không khởi động")

    def setUp(self):
        Upstream.requests.clear()
        self.store.fail = False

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


    # --- trả lại giá trị gốc (docs/design/2026-12-13-restore-placeholders.md) --------------------------------------
    TEXT = "Khách Nguyễn Văn An (Nguyen Van An), email rs.only@example.com, gửi rs.only@example.com"

    def restore_call(self, path="/v1/restore", stream=False, extra=None, text=TEXT):
        status, raw, _ = self.call("POST", path, {"model": "x", "stream": stream, **(extra or {}),
                                                  "messages": [{"role": "user", "content": text}]})
        self.assertEqual(status, 200, raw)
        method, _, headers, sent = Upstream.requests[-1]
        return raw, headers, json.loads(sent)["messages"][0]["content"]

    def assert_no_original(self):
        """Giá trị gốc không nằm trong trace, audit, log inspector, kho tạm. File dùng chung với test khác (có test
        gửi tên nguyên văn hợp lệ), nên tên chỉ kiểm tra trên trace của request này, email riêng thì kiểm tra cả file."""
        time.sleep(0.2)
        files = [self.root / "traces.db", self.root / "audit.jsonl", *(self.root / "inspector").glob("*")]
        for path in files:
            if path.is_file():
                self.assertNotIn(b"rs.only@example.com", path.read_bytes(), path)
        row = json.dumps(dict(self.traces()[-1]), ensure_ascii=False)
        for secret in ("Nguyễn Văn An", "Nguyen Van An"):
            self.assertNotIn(secret, row)
        self.assertEqual(self.store.data, {})  # proxy đã lấy (GETDEL) bảng

    def restore_span(self):
        row = self.traces()[-1]
        detail = json.loads(row["detail"])
        return detail, {s["name"]: s for s in detail["spans"]}

    def test_restore_json_returns_exact_original(self):
        raw, headers, sent = self.restore_call()
        self.assertEqual(headers["accept-encoding"], "identity")
        # mỗi cách viết một placeholder, cùng chữ thì cùng placeholder
        self.assertEqual(sent, "Khách [CUSTOMER_NAME_1] ([CUSTOMER_NAME_2]), email [EMAIL_1], gửi [EMAIL_1]")
        self.assertEqual(json.loads(raw)["content"][0]["text"], self.TEXT)
        row, spans = self.restore_span()
        self.assertEqual(spans["mask"]["attributes"]["restore"], "on")
        attributes = spans["restore"]["attributes"]
        self.assertEqual((attributes["format"], attributes["restored"]), ("json", {"CUSTOMER_NAME": 2, "EMAIL": 2}))
        self.assertIn("[EMAIL_1]", row["response"]["body"])  # trace giữ bản đã che
        self.assert_no_original()

    def test_restore_sse_split_placeholders(self):
        raw, _, sent = self.restore_call(stream=True)
        self.assertIn("[CUSTOMER_NAME_2]", sent)
        text = "".join(json.loads(line[6:])["delta"]["text"] for line in raw.decode().splitlines()
                       if line.startswith("data: ") and '"text_delta"' in line)
        self.assertEqual(text, self.TEXT)
        _, spans = self.restore_span()
        self.assertEqual(spans["restore"]["attributes"]["format"], "sse")
        self.assert_no_original()

    def test_restore_reserves_existing_placeholder_numbers(self):
        text = "Lượt trước có [EMAIL_1], giờ là rs.only@example.com"
        raw, _, sent = self.restore_call(text=text)
        self.assertEqual(sent, "Lượt trước có [EMAIL_1], giờ là [EMAIL_2]")
        self.assertEqual(json.loads(raw)["content"][0]["text"], text)  # [EMAIL_1] cũ không có trong bảng: giữ nguyên
        self.assertEqual(self.restore_span()[1]["restore"]["attributes"]["unknown"], 1)

    def test_restore_skipped_for_compressed_response(self):
        raw, _, _ = self.restore_call("/v1/restore-gzip")
        self.assertIn("[EMAIL_1]", json.loads(gzip.decompress(raw))["content"][0]["text"])
        self.assertEqual(self.restore_span()[1]["restore"]["attributes"]["skipped"], "encoding")
        self.assert_no_original()

    def test_restore_store_error_still_forwards_masked(self):
        self.store.fail = True
        raw, _, sent = self.restore_call()
        self.assertNotIn("rs.only@example.com", sent)
        self.assertIn("[EMAIL_1]", json.loads(raw)["content"][0]["text"])
        _, spans = self.restore_span()
        self.assertEqual(spans["mask"]["attributes"]["restore"], "store_error")
        self.assertNotIn("restore", spans)

    def test_restore_skipped_for_server_side_conversation(self):
        raw, headers, _ = self.restore_call(extra={"previous_response_id": "resp_1"})
        self.assertIn("[EMAIL_1]", json.loads(raw)["content"][0]["text"])
        _, spans = self.restore_span()
        self.assertEqual(spans["mask"]["attributes"]["restore"], "stateful")
        self.assertNotIn("restore", spans)
        self.assertEqual(self.store.data, {})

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

    def test_key_rules_mask_values_and_block(self):
        """Rule theo khoá (keys.json mẫu, đã nạp khi bootstrap): upstream nhận giá trị đã che; rule block chặn."""
        status, _, _ = self.call("POST", "/v1/messages", {"model": "x", "messages": [
            {"role": "user", "content": "Tra cứu khách"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "crm",
                                               "input": {"cmnd": "123456789", "ghi_chu": "khách VIP"}}]}]})
        self.assertEqual(status, 200)
        sent = json.loads(Upstream.requests[-1][3])["messages"][1]["content"][0]
        self.assertEqual((sent["name"], sent["input"]), ("crm", {"cmnd": "[NATIONAL_ID_1]", "ghi_chu": "khách VIP"}))
        row = self.traces()[-1]
        self.assertIn(",key,", row["services"])
        self.assertNotIn("123456789", json.dumps(dict(row), ensure_ascii=False))
        before = self.policy.current()
        content = json.loads(json.dumps(before.content))
        for rule in content["keys"]["rules"]:
            if rule["rule"] == "key_secret":
                rule["enabled"] = True
        version, _ = self.policy.create(content, "test", activate=True)
        self.addCleanup(self.policy.activate, before.version, "test")
        sent = len(Upstream.requests)
        status, body, _ = self.call("POST", "/v1/messages", {"model": "x", "messages": [
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_2", "name": "login",
                                               "input": {"user": "an", "password": "hunter2"}}]}]})
        self.assertEqual((status, len(Upstream.requests)), (403, sent))
        self.assertIn("key_secret", body.decode())
        row = self.traces()[-1]
        self.assertEqual((row["blocked_by"], row["policy_version"]), ("key", version))
        self.assertNotIn("hunter2", json.dumps(dict(row), ensure_ascii=False))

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

    def test_mask_without_parser_scans_every_text_field_but_keeps_technical_keys(self):
        body = {"model": "Nguyễn Văn An", "conversation_id": "Nguyễn Văn An", "prompt_text": "Khách Nguyễn Văn An",
                "nested": {"note": ["gọi Nguyễn Văn An"], "item_id": "Nguyễn Văn An"},
                "messages": [{"type": "thinking", "thinking": "Nguyễn Văn An", "signature": "sig"}]}
        status, _, _ = self.call("POST", "/web/send", body)
        self.assertEqual(status, 200)
        sent = json.loads(Upstream.requests[-1][3])
        self.assertNotIn("Nguyễn Văn An", sent["prompt_text"])
        self.assertNotIn("Nguyễn Văn An", sent["nested"]["note"][0])
        # Cấu hình request, khoá *_id và block thinking có chữ ký giữ nguyên.
        self.assertEqual((sent["model"], sent["conversation_id"], sent["nested"]["item_id"]), ("Nguyễn Văn An",) * 3)
        self.assertEqual(sent["messages"], body["messages"])
        self.assertEqual(self.traces()[-1]["endpoint"], "web")

    def test_responses_ner_runs_only_on_user_prompt(self):
        from proxy.test_names import FakeNer
        detector_module = __import__("proxy.detector", fromlist=["NER"])
        fake = FakeNer()
        self.addCleanup(fake.close)
        fake.spans = {"Tanaka Ichiro": ("PERSON_NAME", 0.9), "Sato": ("PERSON_NAME", 0.9)}
        body = {"model": "x", "instructions": "Liên hệ Sato", "input": [
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Báo giá cho Tanaka Ichiro"}]},
            {"type": "function_call_output", "call_id": "c1", "output": "owner: Tanaka Ichiro, Sato"}]}
        with patch.object(detector_module, "NER", detector_module.NerClient(fake.url, timeout=5)):
            status, _, _ = self.call("POST", "/v1/responses", body)
        self.assertEqual(status, 200)
        self.assertEqual(fake.texts, ["Báo giá cho Tanaka Ichiro"])
        sent = json.loads(Upstream.requests[-1][3])
        self.assertEqual(sent["input"][0]["content"][0]["text"], "Báo giá cho [PERSON_NAME_1]")
        self.assertEqual(sent["input"][1]["output"], "owner: [PERSON_NAME_1], Sato")
        self.assertEqual(sent["instructions"], "Liên hệ Sato")
        row = self.traces()[-1]
        self.assertNotIn("Tanaka", json.dumps(dict(row), ensure_ascii=False))
        mask = next(span for span in json.loads(row["detail"])["spans"] if span["name"] == "mask")
        self.assertEqual((mask["attributes"]["parser"], mask["attributes"]["prompt_parts"]), ("openai_responses", 1))

    def test_claude_messages_ner_runs_only_on_user_prompt(self):
        # Parser anthropic_messages (gán theo path khi chuyển bảng cũ): bỏ system, tool_result, <system-reminder>.
        from proxy.test_names import FakeNer
        detector_module = __import__("proxy.detector", fromlist=["NER"])
        fake = FakeNer()
        self.addCleanup(fake.close)
        fake.spans = {"Tanaka Ichiro": ("PERSON_NAME", 0.9), "Sato": ("PERSON_NAME", 0.9)}
        body = {"model": "claude", "max_tokens": 10, "system": "Liên hệ Sato", "messages": [
            {"role": "user", "content": [{"type": "text", "text": "<system-reminder>Sato</system-reminder>"},
                                         {"type": "text", "text": "Báo giá cho Tanaka Ichiro"}]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                          "content": "owner: Tanaka Ichiro, Sato"}]}]}
        with patch.object(detector_module, "NER", detector_module.NerClient(fake.url, timeout=5)):
            status, _, _ = self.call("POST", "/v1/messages", body)
        self.assertEqual(status, 200)
        self.assertEqual(fake.texts, ["Báo giá cho Tanaka Ichiro"])
        sent = json.loads(Upstream.requests[-1][3])
        self.assertEqual(sent["messages"][0]["content"][1]["text"], "Báo giá cho [PERSON_NAME_1]")
        self.assertEqual(sent["messages"][2]["content"][0]["content"], "owner: [PERSON_NAME_1], Sato")
        self.assertEqual((sent["system"], sent["messages"][0]["content"][0]["text"]),
                         ("Liên hệ Sato", "<system-reminder>Sato</system-reminder>"))
        mask = next(span for span in json.loads(self.traces()[-1]["detail"])["spans"] if span["name"] == "mask")
        self.assertEqual((mask["attributes"]["parser"], mask["attributes"]["prompt_parts"]), ("anthropic_messages", 1))

    def test_unknown_endpoint_passes_verbatim_without_storing_body(self):
        # Endpoint config chỉ chứa endpoint đặc biệt: không khớp dòng nào thì cho qua nguyên văn, không quét.
        status, _, _ = self.call("POST", "/v1/unknown", {"messages": "Nguyễn Văn An"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(Upstream.requests[-1][3]), {"messages": "Nguyễn Văn An"})
        trace = self.traces()[-1]
        self.assertEqual((trace["path"], trace["endpoint"], trace["blocked_by"]), ("localhost/v1/unknown", None, ""))
        self.assertNotIn("Nguyễn Văn An", json.dumps(dict(trace), ensure_ascii=False))  # không lưu body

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

    def test_websocket_on_mask_endpoint_is_blocked(self):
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
        self.assertEqual((unknown["action"], unknown["blocked"], unknown["endpoint_id"]), ("unknown", 0, None))
        self.assertEqual(seen[("POST", "/v1/messages")]["endpoint_id"], "messages")
        self.assertEqual(seen[("POST", "/v1/messages")]["body_keys"], ["messages", "model"])
        self.assertNotIn("Nguyễn Văn An", json.dumps(self.policy.seen(), ensure_ascii=False, default=str))


    # --- ghi đủ trace (docs/design/2026-12-12-traces-monitoring-redesign.md mục 3) -----------------------------
    def traces_for(self, path):
        time.sleep(0.2)  # trace và metrics được ghi ở luồng khác, cùng transaction
        with sqlite3.connect(self.root / "traces.db") as con:
            con.row_factory = sqlite3.Row
            return con.execute("SELECT * FROM traces WHERE path = ? ORDER BY seq", (path,)).fetchall()

    def metric_requests(self):
        with sqlite3.connect(self.root / "traces.db") as con:
            return con.execute("SELECT COALESCE(SUM(requests), 0) FROM metrics").fetchone()[0]

    def test_empty_get_is_traced_once_on_default_host_and_on_matched_rule(self):
        before = self.metric_requests()
        status, _, _ = self.call("GET", "/empty-default")
        self.assertEqual(status, 200)
        rows = self.traces_for("localhost/empty-default")
        self.assertEqual(len(rows), 1)
        detail = json.loads(rows[0]["detail"])
        self.assertEqual((rows[0]["action"], rows[0]["endpoint"], rows[0]["blocked_by"]), ("forwarded", None, ""))
        self.assertEqual(detail["request"]["body_note"], "Request không có body.")
        self.assertIsNone(detail["request"]["body"])
        ws_before = len(self.traces_for("localhost/ws"))
        status, _, _ = self.call("GET", "/ws")  # rule mask khớp, không có body: vẫn là một trace
        self.assertEqual(status, 200)
        rows = self.traces_for("localhost/ws")[ws_before:]
        self.assertEqual((len(rows), rows[0]["endpoint"], rows[0]["action"]), (1, "ws-mask", "forwarded"))
        self.assertEqual(self.metric_requests() - before, 2)  # mỗi request một lần trong metrics

    def test_websocket_handshake_on_pass_is_traced_and_mask_is_still_blocked(self):
        before = self.metric_requests()
        handshake = {"upgrade": "websocket", "connection": "Upgrade", "sec-websocket-key": "dGhlIHNhbXBsZSBub25jZQ==",
                     "sec-websocket-version": "13", "authorization": SECRET}
        con = self.connect()
        con.request("GET", "/ws-pass", headers=handshake)
        response = con.getresponse()
        self.assertEqual(response.status, 101)  # handshake đi tới upstream
        con.close()
        rows = self.traces_for("localhost/ws-pass")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["action"], rows[0]["blocked_by"], rows[0]["endpoint"]), ("forwarded", "", "ws-pass"))
        self.assertEqual(json.loads(rows[0]["detail"])["request"]["body_note"], "Handshake WebSocket, không lưu nội dung.")
        ws_before = len(self.traces_for("localhost/ws"))
        status, _, _ = self.call("GET", "/ws", headers={k: v for k, v in handshake.items() if k != "authorization"})
        self.assertEqual(status, 403)
        ws = self.traces_for("localhost/ws")
        self.assertEqual((len(ws) - ws_before, ws[-1]["blocked_by"]), (1, "endpoint"))
        self.assertEqual(self.metric_requests() - before, 2)

    def test_pass_stores_no_body_in_either_direction(self):
        before, traces_before = self.metric_requests(), len(self.traces_for("localhost/telemetry"))
        status, body, _ = self.call("POST", "/telemetry", {"event": "Nguyễn Văn An"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True, "usage": {"input_tokens": 3, "output_tokens": 2}})
        rows = self.traces_for("localhost/telemetry")[traces_before:]  # test khác cũng gọi /telemetry
        self.assertEqual(len(rows), 1)
        detail = json.loads(rows[0]["detail"])
        self.assertIsNone(detail["request"]["body"])
        self.assertEqual(detail["response"]["body"], "")
        self.assertNotIn("Nguyễn Văn An", rows[0]["detail"])
        self.assertEqual(self.metric_requests() - before, 1)

    def test_sensitive_headers_are_masked_in_trace_only(self):
        before = self.metric_requests()
        status, _, _ = self.call("POST", "/v1/messages", {"model": "x", "messages": [
            {"role": "user", "content": "Xin chào"}]},
            headers={"x-custom-token": "tok-123", "x-session-id": "sess-456", "x-trace-label": "nhan"})
        self.assertEqual(status, 200)
        sent = Upstream.requests[-1][2]
        self.assertEqual((sent["x-custom-token"], sent["x-session-id"], sent["authorization"]),
                         ("tok-123", "sess-456", SECRET))  # upstream nhận đúng giá trị gốc
        row = self.traces()[-1]
        headers = {name.lower(): value for name, value in json.loads(row["detail"])["request"]["headers"]}
        self.assertEqual((headers["x-custom-token"], headers["x-session-id"], headers["authorization"]),
                         ("***", "***", "Bearer ***"))
        self.assertEqual(headers["x-trace-label"], "nhan")
        self.assertNotIn("tok-123", row["detail"])
        self.assertNotIn("sess-456", row["detail"])
        self.assertNotIn("user-oauth-token-123", row["detail"])
        self.assertEqual(self.metric_requests() - before, 1)

    def host_rows(self):
        time.sleep(0.3)  # ghi sau khi kết nối / request xong
        self.hosts.flush()
        return traces.hosts(self.root / "traces.db")

    def test_undecrypted_traffic_is_recorded_without_body_or_query(self):
        self.host_rows()
        traces.clear_hosts(self.root / "traces.db")
        context = ssl.create_default_context(cafile=str(self.upstream_cert))
        con = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10, context=context)
        self.addCleanup(con.close)
        con.set_tunnel("127.0.0.1", self.upstream_port, headers={"User-Agent": "Mozilla/5.0"})
        con.request("POST", "/bi-mat?token=abc", '{"x":"Nguyễn Văn An"}'.encode(), {"content-type": "application/json"})
        self.assertEqual(con.getresponse().status, 200)
        plain = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(plain.close)
        plain.request("GET", f"http://127.0.0.1:{free_port()}/users/12345/profile?token=bimat",
                      headers={"User-Agent": "curl/8.7"})
        plain.getresponse().read()  # upstream không có: 502, nhưng proxy đã thấy request
        self.call("POST", "/v1/messages", {"model": "x", "messages": []})  # host giải mã: không vào hosts_seen
        rows = {row["kind"]: row for row in self.host_rows()}
        self.assertEqual(set(rows), {"tunnel", "http"})
        tunnel = rows["tunnel"]
        self.assertEqual((tunnel["host"], tunnel["port"], tunnel["method"], tunnel["path"], tunnel["client_addr"],
                          tunnel["client_app"], tunnel["count"]),
                         ("127.0.0.1", self.upstream_port, "", "", "127.0.0.1", "browser", 1))
        plain_row = rows["http"]
        self.assertEqual((plain_row["method"], plain_row["path"], plain_row["client_app"], plain_row["client_addr"]),
                         ("GET", "/users/{id}/profile", "curl", "127.0.0.1"))
        dump = json.dumps(self.host_rows(), ensure_ascii=False)
        for secret in ("bimat", "abc", "bi-mat", "Nguyễn"):
            self.assertNotIn(secret, dump)

    def test_refused_connect_is_recorded(self):
        self.host_rows()
        traces.clear_hosts(self.root / "traces.db")
        with patch.object(self.client, "url", f"http://127.0.0.1:{free_port()}"):
            con = self.connect()
            with self.assertRaises(OSError):
                con.request("GET", "/")
        rows = self.host_rows()
        self.assertEqual([(r["kind"], r["host"], r["port"]) for r in rows], [("refused", "localhost",
                                                                              self.upstream_port)])


    # --- reverse proxy theo base URL (docs/design/2026-12-12-trace-filters-capture.md mục 4.1) ----------------------
    def reverse_call(self, port, method, path, body=None, headers=None):
        con = http.client.HTTPConnection("127.0.0.1", port, timeout=10)  # client nói HTTP thường, không cần CA
        self.addCleanup(con.close)
        con.request(method, path, json.dumps(body).encode() if body is not None else None,
                    {"content-type": "application/json", "authorization": SECRET, **(headers or {})})
        response = con.getresponse()
        return response.status, response.read()

    def test_reverse_base_url_masks_and_records_capture(self):
        status, body = self.reverse_call(self.reverse_port, "POST", "/v1/messages", {"model": "x", "messages": [
            {"role": "user", "content": "Khách Nguyễn Văn An"}]})
        self.assertEqual(status, 200, body)
        _, path, headers, raw = Upstream.requests[-1]
        self.assertEqual(path, "/v1/messages")
        self.assertNotIn("Nguyễn Văn An", raw.decode())
        self.assertEqual(headers["authorization"], SECRET)
        self.assertEqual(headers["host"], f"localhost:{self.upstream_port}")  # Host ghi lại thành upstream
        row = self.traces()[-1]
        self.assertEqual((row["action"], row["capture"], row["endpoint"]), ("forwarded", "reverse", "messages"))
        self.assertTrue(row["path"].startswith("localhost/"))
        forward = self.call("POST", "/telemetry", {"x": 1})[0]
        self.assertEqual(forward, 200)
        self.assertEqual(self.traces()[-1]["capture"], "forward")

    def test_reverse_to_undeclared_upstream_is_blocked(self):
        status, _ = self.reverse_call(self.reverse_undeclared_port, "POST", "/v1/messages", {"messages": []})
        self.assertEqual(status, 403)
        self.assertEqual(Upstream.requests, [])
        row = self.traces()[-1]
        self.assertEqual((row["blocked_by"], row["capture"]), ("endpoint", "reverse"))
        self.assertEqual([r for r in self.host_rows() if r["host"] == "127.0.0.1" and r["kind"] == "http"], [])

    def test_reverse_blocks_when_inspector_is_down(self):
        with patch.object(self.client, "url", f"http://127.0.0.1:{free_port()}"):
            status, _ = self.reverse_call(self.reverse_port, "POST", "/v1/messages", {"messages": []})
        self.assertEqual(status, 503)  # không biết upstream có khai báo không: chặn, không tunnel
        self.assertEqual(Upstream.requests, [])

    def test_http_requests_are_recorded_one_by_one_when_detail_is_on(self):
        recorder = traces.HostRecorder(self.root / "traces.db", every=3600, detail=True)
        target = free_port()  # cùng host:cổng cho cả hai request, để Đã gặp gộp được
        with patch.object(self.addon, "recorder", recorder):
            for _ in range(2):
                plain = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                self.addCleanup(plain.close)
                plain.request("GET", f"http://127.0.0.1:{target}/items/42?token=bimat",
                              headers={"User-Agent": "curl/8.7"})
                plain.getresponse().read()
            time.sleep(0.3)
            recorder.flush()
        with sqlite3.connect(self.root / "traces.db") as con:
            rows = con.execute("SELECT method, path, client_app FROM http_seen ORDER BY id DESC LIMIT 2").fetchall()
        self.assertEqual(rows, [("GET", "/items/{id}", "curl")] * 2)
        seen = [r for r in traces.hosts(self.root / "traces.db") if r["path"] == "/items/{id}"]
        self.assertEqual([(r["kind"], r["count"]) for r in seen], [("http", 2)])  # Đã gặp gộp lại
        self.assertNotIn("bimat", json.dumps(seen))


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

    def test_reverse_listeners_are_loopback_only_and_kept_when_addresses_change(self):
        reverse = interceptor.parse_reverse("api.anthropic.com:8081, API.OpenAI.com.:8082", proxy_port=8080)
        self.assertEqual(reverse, [("api.anthropic.com", 8081), ("api.openai.com", 8082)])
        self.assertEqual(interceptor.listen_modes(["127.0.0.1", "192.168.64.1"], 8080, reverse),
                         ["regular@127.0.0.1:8080", "regular@192.168.64.1:8080",
                          "reverse:https://api.anthropic.com@127.0.0.1:8081",
                          "reverse:https://api.openai.com@127.0.0.1:8082"])
        self.assertEqual(interceptor.parse_reverse(""), [])
        for bad in ("api.anthropic.com", "api.anthropic.com:0", "a.com:8081,b.com:8081", "a.com:8080",
                    "https://a.com:8081", "a b.com:8081"):
            with self.assertRaises(ValueError, msg=bad):
                interceptor.parse_reverse(bad, proxy_port=8080)


if __name__ == "__main__":
    unittest.main()
