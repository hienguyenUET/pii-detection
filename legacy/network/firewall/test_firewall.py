"""Test firewall: chạy firewall thật trên loopback, đích là một HTTP server và một TCP echo server cục bộ.

    cd network && uv run python -m unittest firewall.test_firewall

Không cần internet: tên miền bị chặn bị từ chối trước khi phân giải.
"""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forward_proxy as fw  # noqa: E402

BASE_RULES = {
    "default": "allow",
    "allowed_ports": [80, 443],
    "block_ip_literals": True,
    "block_private_networks": True,
    "block": {"ai": ["chatgpt.com", "openai.com"], "mang_xa_hoi": ["facebook.com"]},
    "allow": {"trang_trang_thai": ["status.openai.com"]},
    "internal": {"reverse_proxy": ["proxy:8080"]},
}


class Upstream(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"host": self.headers["Host"], "path": self.path,
                           "proxy_auth": self.headers.get("Proxy-Authorization")}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        """Giống reverse proxy: đọc body rồi trả SSE theo từng đoạn, đóng kết nối để kết thúc stream."""
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for part in (b"data: " + body + b"\n\n", b"data: [DONE]\n\n"):
            self.wfile.write(part)
            self.wfile.flush()
        self.close_connection = True

    def log_message(self, *args):
        pass


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def echo_server() -> socket.socket:
    srv = socket.create_server(("127.0.0.1", 0))

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:  # đã đóng khi hết test
                return
            with conn:
                while data := conn.recv(4096):
                    conn.sendall(data)

    threading.Thread(target=loop, daemon=True).start()
    return srv


class DecideTest(unittest.TestCase):
    def setUp(self):
        self.rules = fw.parse_rules(BASE_RULES)

    def check(self, host, port=443):
        return fw.decide(self.rules, host, port)

    def test_domain_and_subdomains_blocked(self):
        self.assertEqual(self.check("chatgpt.com"), (False, "block:ai:chatgpt.com"))
        self.assertEqual(self.check("www.chatgpt.com"), (False, "block:ai:chatgpt.com"))
        self.assertEqual(self.check("api.openai.com"), (False, "block:ai:openai.com"))

    def test_similar_names_not_blocked(self):
        self.assertEqual(self.check("notchatgpt.com"), (True, "default:allow"))
        self.assertEqual(self.check("chatgpt.com.vn"), (True, "default:allow"))

    def test_longest_match_wins(self):
        self.assertEqual(self.check("status.openai.com"), (True, "allow:trang_trang_thai:status.openai.com"))

    def test_block_wins_tie(self):
        rules = fw.parse_rules({**BASE_RULES, "allow": {"x": ["facebook.com"]}})
        self.assertFalse(fw.decide(rules, "facebook.com", 443)[0])

    def test_default_deny(self):
        rules = fw.parse_rules({**BASE_RULES, "default": "deny"})
        self.assertEqual(fw.decide(rules, "example.com", 443), (False, "default:deny"))
        self.assertTrue(fw.decide(rules, "status.openai.com", 443)[0])

    def test_port_and_ip_literals(self):
        self.assertEqual(self.check("example.com", 8443), (False, "port:8443"))
        for ip in ("104.18.32.47", "2130706433", "0x7f.1", "2606:4700::6810:1"):
            self.assertEqual(self.check(ip), (False, "ip_literal"), ip)

    def test_internal_exact_host_and_port(self):
        self.assertEqual(self.check("proxy", 8080), (True, "internal:reverse_proxy:proxy:8080"))
        self.assertEqual(self.check("proxy", 443), (True, "default:allow"))  # cổng khác: luật thường
        self.assertEqual(self.check("proxy", 8081), (False, "port:8081"))
        self.assertEqual(self.check("a.proxy", 8080), (False, "port:8080"))  # không khớp tên miền con

    def test_authority_normalized(self):
        self.assertEqual(fw.split_authority("ChatGPT.com.:443", None), ("chatgpt.com", 443))
        self.assertEqual(fw.split_authority("example.com", 80), ("example.com", 80))
        for bad in ("example.com", "user@chatgpt.com:443", "exa mple.com:443", ":443"):
            with self.assertRaises(ValueError, msg=bad):
                fw.split_authority(bad, None)

    def test_bad_rules_rejected(self):
        for raw in ({"default": "maybe"}, {"block": ["chatgpt.com"]}, {"block": {"x": ["1.2.3.4"]}},
                    {"allowed_ports": ["443"]}, [], {"internal": ["proxy:8080"]},
                    {"internal": {"x": ["proxy"]}}, {"internal": {"x": ["proxy:8080/v1"]}}):
            with self.assertRaises(fw.RulesError, msg=raw):
                fw.parse_rules(raw)


class FirewallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.rules_file = Path(cls.tmp.name) / "rules.json"
        fw.RULES_FILE = cls.rules_file
        fw.LOG_FILE = Path(cls.tmp.name) / "firewall.jsonl"
        cls.upstream = serve(ThreadingHTTPServer(("127.0.0.1", 0), Upstream))
        cls.echo = echo_server()
        cls.firewall = serve(ThreadingHTTPServer(("127.0.0.1", 0), fw.Handler))
        cls.fw_port = cls.firewall.server_address[1]
        cls.http_port = cls.upstream.server_address[1]
        cls.echo_port = cls.echo.getsockname()[1]

    @classmethod
    def tearDownClass(cls):
        cls.firewall.shutdown()
        cls.upstream.shutdown()
        cls.echo.close()
        cls.tmp.cleanup()

    def setUp(self):
        # Đích thử nằm trên loopback, nên tắt chặn IP nội bộ (trừ test riêng) và mở cổng của chúng.
        self.write_rules(block_private_networks=False)

    def write_rules(self, **override):
        rules = {**BASE_RULES, "allowed_ports": [80, 443, self.http_port, self.echo_port], **override}
        self.rules_file.write_text(json.dumps(rules), encoding="utf-8")
        st = self.rules_file.stat()
        os.utime(self.rules_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # luôn đổi mtime

    def get(self, url, headers=None):
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{self.fw_port}"}))
        try:
            with opener.open(urllib.request.Request(url, headers=headers or {}), timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def connect(self, target: str) -> tuple[str, socket.socket]:
        s = socket.create_connection(("127.0.0.1", self.fw_port), timeout=5)
        s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = s.recv(1)
            if not chunk:
                break
            head += chunk
        return head.split(b"\r\n", 1)[0].decode(), s

    def last_log(self) -> dict:
        return json.loads(fw.LOG_FILE.read_text(encoding="utf-8").splitlines()[-1])

    def test_http_allowed_and_forwarded(self):
        status, body = self.get(f"http://localhost:{self.http_port}/a?b=1",
                                headers={"Proxy-Authorization": "Basic eDp5"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data, {"host": f"localhost:{self.http_port}", "path": "/a?b=1", "proxy_auth": None})
        entry = self.last_log()
        self.assertEqual((entry["action"], entry["host"], entry["rule"]), ("allowed", "localhost", "default:allow"))
        self.assertNotIn("b=1", fw.LOG_FILE.read_text(encoding="utf-8"))  # không ghi path / query

    def test_http_blocked(self):
        status, body = self.get("http://www.chatgpt.com/")
        self.assertEqual(status, 403)
        self.assertIn("block:ai:chatgpt.com", body)
        self.assertEqual(self.last_log()["action"], "blocked")

    def test_connect_blocked(self):
        status, s = self.connect("chatgpt.com:443")
        s.close()
        self.assertIn(" 403 ", status)

    def test_connect_tunnel(self):
        status, s = self.connect(f"localhost:{self.echo_port}")
        with s:
            self.assertIn(" 200 ", status)
            s.sendall(b"\x16\x03\x01 xin chao")
            self.assertEqual(s.recv(100), b"\x16\x03\x01 xin chao")

    def test_port_not_allowed(self):
        status, s = self.connect("example.com:22")
        s.close()
        self.assertIn(" 403 ", status)
        self.assertEqual(self.last_log()["rule"], "port:22")

    def test_private_network_blocked(self):
        self.write_rules(block_private_networks=True)
        status, body = self.get(f"http://localhost:{self.http_port}/")
        self.assertEqual(status, 403)
        self.assertRegex(self.last_log()["rule"], r"^private:(127\.0\.0\.1|::1)$")

    def test_internal_target_reachable_despite_private_ip(self):
        """Laptop gọi reverse proxy qua firewall: POST + body tới, SSE stream về nguyên vẹn."""
        target = f"localhost:{self.http_port}"
        self.write_rules(block_private_networks=True, allowed_ports=[80, 443],
                         internal={"reverse_proxy": [target]})
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{self.fw_port}"}))
        body = json.dumps({"messages": [{"role": "user", "content": "xin chào"}]}).encode()
        req = urllib.request.Request(f"http://{target}/v1/messages", data=body,
                                     headers={"Content-Type": "application/json", "x-api-key": "mdm-x"})
        with opener.open(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.read(), b"data: " + body + b"\n\ndata: [DONE]\n\n")
        entry = self.last_log()
        self.assertEqual((entry["action"], entry["method"], entry["rule"]),
                         ("allowed", "POST", f"internal:reverse_proxy:{target}"))
        self.assertNotIn("/v1/messages", fw.LOG_FILE.read_text(encoding="utf-8"))
        # Cổng khác trên cùng host vẫn theo luật thường: bị chặn vì IP nội bộ.
        status, _ = self.get(f"http://localhost:{self.echo_port}/")
        self.assertEqual(status, 403)

    def test_ip_literal_blocked(self):
        status, _ = self.get(f"http://127.0.0.1:{self.http_port}/")
        self.assertEqual(status, 403)
        self.assertEqual(self.last_log()["rule"], "ip_literal")

    def test_rules_hot_reload(self):
        self.write_rules(block={"chan_localhost": ["localhost"]}, block_private_networks=False)
        status, _ = self.get(f"http://localhost:{self.http_port}/")
        self.assertEqual(status, 403)

    def test_broken_rules_block_everything(self):
        self.rules_file.write_text("{ hỏng", encoding="utf-8")
        st = self.rules_file.stat()
        os.utime(self.rules_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        status, body = self.get(f"http://localhost:{self.http_port}/")
        self.assertEqual(status, 403)
        self.assertIn("rules_error", body)

    def test_direct_request_is_not_proxied(self):
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct.open(f"http://127.0.0.1:{self.fw_port}/healthz", timeout=5) as r:
            self.assertEqual(r.read(), b"ok\n")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            direct.open(f"http://127.0.0.1:{self.fw_port}/khac", timeout=5)
        self.assertEqual(cm.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
