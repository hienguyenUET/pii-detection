"""Launcher (stack.py) với service giả: không chạy NER / vision / proxy thật, không tải model."""
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from control import health
from proxy import stack

# Service giả: /healthz báo sẵn sàng sau FAKE_DELAY giây (FAKE_NEVER: không bao giờ); FAKE_EXIT: thoát ngay với mã
# đó. Ghi FAKE_MARKER (thời điểm) khi lần đầu báo sẵn sàng. SIGINT -> thoát 0.
FAKE_SERVICE = """
import json, os, signal, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
if os.environ.get("FAKE_EXIT"):
    sys.exit(int(os.environ["FAKE_EXIT"]))
start, delay, marker = time.time(), float(os.environ.get("FAKE_DELAY", "0")), os.environ.get("FAKE_MARKER")
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_GET(self):
        ready = not os.environ.get("FAKE_NEVER") and time.time() - start >= delay
        if ready and marker and not os.path.exists(marker):
            open(marker, "w").write(repr(time.time()))
        body = json.dumps({"ready": ready}).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
signal.signal(signal.SIGINT, lambda *a: sys.exit(0))
HTTPServer(("127.0.0.1", int(os.environ["FAKE_PORT"])), H).serve_forever()
"""
# Proxy giả: ghi FAKE_MARKER (thời điểm mở) rồi chờ SIGINT; FAKE_EXIT: thoát sau 0,2 giây với mã đó.
FAKE_PROXY = """
import os, signal, sys, time
open(os.environ["FAKE_MARKER"], "w").write(repr(time.time()))
if os.environ.get("FAKE_EXIT"):
    time.sleep(0.2)
    sys.exit(int(os.environ["FAKE_EXIT"]))
signal.signal(signal.SIGINT, lambda *a: sys.exit(0))
while True:
    time.sleep(0.05)
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Ready(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        body = json.dumps({"ready": True}).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class PlanTest(unittest.TestCase):
    def setUp(self):
        quiet = patch.object(stack, "log")
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_inspector_is_started_on_its_port(self):
        port = free_port()
        service = stack.inspector_service({"PROXY_INSPECTOR_URL": f"http://127.0.0.1:{port}"})
        self.assertEqual(service.command[-1], str(stack.ROOT / "proxy" / "inspector.py"))
        self.assertEqual(service.env, {"INSPECTOR_HOST": "127.0.0.1", "INSPECTOR_PORT": str(port)})
        self.assertIsNone(stack.inspector_service({"PROXY_INSPECTOR_URL": "http://10.0.0.5:8092"}).command)
        with self.assertRaises(ValueError):
            stack.inspector_service({"PROXY_INSPECTOR_URL": "http://127.0.0.1"})

    def test_empty_urls_start_nothing(self):
        self.assertEqual(stack.plan({}), [])

    def test_local_service_is_started_with_its_port(self):
        port = free_port()
        services = stack.plan({"PROXY_NER_URL": f"http://127.0.0.1:{port}/"}, uv="/bin/uv")
        self.assertEqual(len(services), 1)
        ner = services[0]
        self.assertEqual((ner.name, ner.command, ner.cwd), ("ner", ["/bin/uv", "run", "server.py"], stack.ROOT / "ner"))
        self.assertEqual(ner.env, {"NER_HOST": "127.0.0.1", "NER_PORT": str(port)})
        self.assertEqual(ner.health, f"http://127.0.0.1:{port}/healthz")

    def test_running_service_is_reused(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Ready)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        self.assertEqual(stack.plan({"PROXY_VISION_URL": url}), [])

    def test_remote_service_is_only_waited_for(self):
        with patch.object(stack, "healthy", return_value=False):
            services = stack.plan({"PROXY_VISION_URL": "http://vision:8091"})
        self.assertEqual([(s.name, s.command, s.health) for s in services],
                         [("vision", None, "http://vision:8091/healthz")])

    def test_local_url_without_port_is_rejected(self):
        with patch.object(stack, "healthy", return_value=False), self.assertRaises(ValueError):
            stack.plan({"PROXY_NER_URL": "http://127.0.0.1"})


class StackTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "service.py").write_text(FAKE_SERVICE)
        (self.dir / "proxy.py").write_text(FAKE_PROXY)

    def service(self, name: str, **env) -> stack.Service:
        port = free_port()
        env = {"FAKE_PORT": str(port), "FAKE_MARKER": str(self.dir / f"{name}.ready"), **env}
        return stack.Service(name, [sys.executable, str(self.dir / "service.py")], self.dir, env,
                             f"http://127.0.0.1:{port}/healthz")

    def proxy(self, **env) -> stack.Service:
        return stack.Service("proxy", [sys.executable, str(self.dir / "proxy.py")], self.dir,
                             {"FAKE_MARKER": str(self.dir / "proxy.started"), **env})

    def run_stack(self, services, proxy, timeout=10.0, stop_after_proxy=True):
        runner = stack.Stack(services, proxy, timeout, poll=0.05, grace=5)
        marker = self.dir / "proxy.started"

        def stopper():
            deadline = time.monotonic() + 15
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            time.sleep(0.2)
            runner.request_stop()

        if stop_after_proxy:
            threading.Thread(target=stopper, daemon=True).start()
        with patch.object(stack, "log"):
            code = runner.run()
        processes = [s.process for s in [*services, proxy] if s.process]
        return code, processes

    def assert_all_stopped(self, processes):
        for process in processes:
            self.assertIsNotNone(process.poll(), f"process {process.args} vẫn chạy")

    def test_proxy_starts_after_services_ready_and_stop_ends_everything(self):
        ner, vision = self.service("ner", FAKE_DELAY="0.5"), self.service("vision", FAKE_DELAY="1")
        code, processes = self.run_stack([ner, vision], self.proxy())
        self.assertEqual(code, 0)
        proxy_started = float((self.dir / "proxy.started").read_text())
        for name in ("ner", "vision"):
            self.assertLessEqual(float((self.dir / f"{name}.ready").read_text()), proxy_started)
        self.assert_all_stopped(processes)

    def test_service_crash_before_ready_keeps_proxy_closed(self):
        ner, vision = self.service("ner", FAKE_EXIT="3"), self.service("vision", FAKE_DELAY="5")
        code, processes = self.run_stack([ner, vision], self.proxy(), stop_after_proxy=False)
        self.assertEqual(code, 1)
        self.assertFalse((self.dir / "proxy.started").exists())
        self.assert_all_stopped(processes)

    def test_service_never_ready_times_out(self):
        ner = self.service("ner", FAKE_NEVER="1")
        code, processes = self.run_stack([ner], self.proxy(), timeout=1, stop_after_proxy=False)
        self.assertEqual(code, 1)
        self.assertFalse((self.dir / "proxy.started").exists())
        self.assert_all_stopped(processes)

    def test_proxy_exit_stops_services_with_error_code(self):
        ner = self.service("ner")
        code, processes = self.run_stack([ner], self.proxy(FAKE_EXIT="4"), stop_after_proxy=False)
        self.assertEqual(code, 4)
        self.assert_all_stopped(processes)

    def test_no_services_runs_proxy_only(self):
        code, processes = self.run_stack([], self.proxy())
        self.assertEqual(code, 0)
        self.assertEqual(len(processes), 1)
        self.assert_all_stopped(processes)



class SuperviseTest(unittest.TestCase):
    """Restart từng process qua API điều khiển và lấy mẫu health (stack chạy nền, service giả)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "service.py").write_text(FAKE_SERVICE)
        (self.dir / "proxy.py").write_text(FAKE_PROXY)
        quiet = patch.object(stack, "log")
        quiet.start()
        self.addCleanup(quiet.stop)

    def start(self, **kwargs):
        port = free_port()
        self.ner = stack.Service("ner", [sys.executable, str(self.dir / "service.py")], self.dir,
                                 {"FAKE_PORT": str(port)}, f"http://127.0.0.1:{port}/healthz")
        self.proxy = stack.Service("proxy", [sys.executable, str(self.dir / "proxy.py")], self.dir,
                                   {"FAKE_MARKER": str(self.dir / "proxy.started")})
        self.runner = stack.Stack([self.ner], self.proxy, 10, poll=0.05, grace=5, **kwargs)
        self.code = None

        def run():
            self.code = self.runner.run()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.wait(lambda: (self.dir / "proxy.started").exists())
        return port

    def stop(self):
        self.runner.request_stop()
        self.thread.join(20)

    def wait(self, condition, seconds=15):
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                self.fail("quá thời gian chờ")
            time.sleep(0.05)

    def test_restart_one_process_keeps_the_group_running(self):
        self.start()
        before = self.ner.process.pid
        self.runner.restart("ner")
        self.assertNotEqual(self.ner.process.pid, before)
        self.assertIsNone(self.ner.process.poll())
        self.assertIsNone(self.proxy.process.poll())
        self.assertTrue(self.thread.is_alive())
        with self.assertRaises(RuntimeError):
            self.runner.restart("vision")  # không do launcher mở
        self.ner.process.kill()  # tự dừng (không phải restart): dừng cả nhóm như cũ
        self.thread.join(20)
        self.assertEqual(self.code, -9)
        self.assertIsNotNone(self.proxy.process.poll())

    def test_control_api_restarts_and_sampler_records(self):
        token = "k" * 40
        log = health.HealthLog(self.dir / "health.db", step=0.05)
        self.addCleanup(log.close)
        control_port = free_port()
        self.start(health_log=log, probe_fn=lambda: [("proxy", "up", 1), ("ner", "up", 2)],
                   control_port=control_port, token=token)
        url = f"http://127.0.0.1:{control_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(
            url + "/v1/restart/proxy", data=b'{"actor": "admin"}', method="POST",
            headers={"authorization": f"Bearer {token}"})
        before = self.proxy.process.pid
        with opener.open(request, timeout=5) as response:
            self.assertEqual(response.status, 202)
        self.wait(lambda: self.runner.control.status()["services"]["proxy"]["last"] == "ok")
        self.assertNotEqual(self.proxy.process.pid, before)
        self.assertTrue(self.thread.is_alive())
        self.wait(lambda: health.summary(0, 4e9, self.dir / "health.db", now=time.time())["services"]["ner"]
                  ["current"] == "up")
        events = health.summary(0, 4e9, self.dir / "health.db")["events"]
        self.assertEqual([(e["service"], e["result"], e["actor"]) for e in reversed(events)],
                         [("proxy", "requested", "admin"), ("proxy", "ok", "admin")])
        self.assertFalse(self.runner.control.status()["services"]["vision"]["managed"])

    def test_probe_reports_each_service(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Ready)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        runner = stack.Stack([], stack.Service("proxy", None, tcp=("127.0.0.1", free_port())), 1)
        probe = stack.Probe({"PROXY_INSPECTOR_URL": url, "PROXY_NER_URL": "",
                             "PROXY_VISION_URL": f"http://127.0.0.1:{free_port()}"}, runner)
        samples = {name: status for name, status, _ in probe()}
        self.assertEqual(samples, {"proxy": "down", "inspector": "up", "ner": "disabled", "ocr": "down",
                                   "vlm": "down"})

    def test_proxy_address(self):
        self.assertEqual(stack.proxy_address({}), ("127.0.0.1", 8080))
        self.assertEqual(stack.proxy_address({"PROXY_HOST": "0.0.0.0", "PROXY_PORT": "9000"}), ("127.0.0.1", 9000))
        self.assertEqual(stack.proxy_address({"PROXY_HOST": "127.0.0.1,192.168.64.1"}), ("127.0.0.1", 8080))


if __name__ == "__main__":
    unittest.main()
