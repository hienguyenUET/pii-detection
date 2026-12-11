"""api.py: token, tên service cố định, giới hạn tần suất, restart chạy nền và ghi sự kiện; docker.py với Docker giả
(không đụng Docker thật)."""
import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from control import api, docker, health, probe

TOKEN = "t" * 43
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class FakeBackend:
    mode = "test"

    def __init__(self, managed=("proxy", "inspector", "ner", "vision"), fail=False):
        self._managed, self.fail = set(managed), fail
        self.calls, self.after = [], 0
        self.release = threading.Event()
        self.release.set()

    def managed(self, name):
        return name in self._managed

    def restart(self, name):
        self.calls.append(name)
        self.release.wait(5)
        if self.fail:
            raise RuntimeError("không restart được")

    def after_restart(self):
        self.after += 1


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.log = health.HealthLog(self.dir / "health.db")
        self.backend, self.clock = FakeBackend(), Clock()
        self.control = api.Control(self.backend, self.log, TOKEN, clock=self.clock)

    def tearDown(self):
        self.log.close()

    def join(self):
        for thread in self.control.threads:
            thread.join(5)

    def events(self):
        return [(e["service"], e["result"], e["actor"]) for e in reversed(
            health.summary(0, 4e9, self.dir / "health.db", now=4e9)["events"])]

    def test_restart_records_requested_and_result(self):
        self.assertEqual(self.control.restart("ner", "admin"), {"service": "ner", "status": "restarting"})
        self.join()
        self.assertEqual(self.backend.calls, ["ner"])
        self.assertEqual(self.backend.after, 1)
        self.assertEqual(self.events(), [("ner", "requested", "admin"), ("ner", "ok", "admin")])
        self.assertEqual(self.control.status()["services"]["ner"], {"managed": True, "restarting": False,
                                                                     "last": "ok"})

    def test_failed_restart_is_recorded(self):
        self.backend.fail = True
        self.control.restart("vision", "admin")
        self.join()
        self.assertEqual(self.events()[-1], ("vision", "failed", "admin"))

    def test_unknown_unmanaged_running_and_too_soon(self):
        with self.assertRaises(api.ControlError) as caught:
            self.control.restart("postgres", "admin")
        self.assertEqual(caught.exception.status, 404)
        self.backend._managed.discard("proxy")
        with self.assertRaises(api.ControlError) as caught:
            self.control.restart("proxy", "admin")
        self.assertEqual(caught.exception.status, 409)
        self.backend.release.clear()
        self.control.restart("ner", "admin")
        with self.assertRaises(api.ControlError) as caught:
            self.control.restart("ner", "admin")
        self.assertEqual(caught.exception.code, "restarting")
        self.backend.release.set()
        self.join()
        self.clock.now += 30
        with self.assertRaises(api.ControlError) as caught:
            self.control.restart("ner", "admin")
        self.assertEqual(caught.exception.status, 429)
        self.clock.now += 31
        self.control.restart("ner", "admin")
        self.join()
        self.assertEqual(self.backend.calls, ["ner", "ner"])

    def test_bad_actor_is_dropped(self):
        self.control.restart("ner", "<img onerror=x>")
        self.join()
        self.assertEqual(self.events()[0], ("ner", "requested", None))

    def test_http_requires_token(self):
        server = api.make_server(self.control, "127.0.0.1", 0)
        api.serve_in_thread(server)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            def call(method, path, token=None, body=None):
                request = urllib.request.Request(url + path, method=method, data=body,
                                                 headers={"authorization": f"Bearer {token}"} if token else {})
                try:
                    with OPENER.open(request, timeout=5) as response:
                        return response.status, json.loads(response.read())
                except urllib.error.HTTPError as error:
                    return error.code, json.loads(error.read())

            self.assertEqual(call("GET", "/healthz"), (200, {"ready": True, "mode": "test"}))
            self.assertEqual(call("GET", "/v1/status")[0], 401)
            self.assertEqual(call("GET", "/v1/status", "x" * 43)[0], 401)
            self.assertEqual(call("POST", "/v1/restart/ner", None, b"{}")[0], 401)
            self.assertEqual(call("POST", "/v1/restart/ner", "x" * 43, b"{}")[0], 401)
            self.assertEqual(self.backend.calls, [])
            self.assertEqual(call("GET", "/v1/status", TOKEN)[1]["services"]["vision"]["managed"], True)
            self.assertEqual(call("POST", "/v1/restart/ner", TOKEN, b'{"actor": "admin"}'),
                             (202, {"service": "ner", "status": "restarting"}))
            self.assertEqual(call("POST", "/v1/restart/db", TOKEN, b"{}")[0], 404)
            self.assertEqual(call("POST", "/v1/restart/ner", TOKEN, b"x" * 5000)[0], 413)
            self.join()
        finally:
            server.shutdown()
            server.server_close()

    def test_token_file_is_created_private_and_reused(self):
        path = self.dir / "secrets" / "control.token"
        token = api.load_or_create_token(path)
        self.assertGreaterEqual(len(token), 32)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(api.load_or_create_token(path), token)
        path.write_text("ngan\n")
        with self.assertRaises(ValueError):
            api.load_or_create_token(path)


class FakeDocker:
    def __init__(self, containers):
        self.containers, self.restarted = containers, []

    def container(self, service):
        return self.containers.get(service)

    def restart(self, container_id):
        self.restarted.append(container_id)


def running(health_status=None, output=""):
    state = {"Running": True}
    if health_status:
        state["Health"] = {"Status": health_status, "Log": [{"Output": output}]}
    return {"Id": "c-" + (health_status or "none"), "State": state}


class DockerTest(unittest.TestCase):
    def test_container_status(self):
        self.assertEqual(docker.container_status(None), "down")
        self.assertEqual(docker.container_status({"State": {"Running": False}}), "down")
        self.assertEqual(docker.container_status({"State": {"Running": True, "Restarting": True}}), "down")
        self.assertEqual(docker.container_status(running()), "up")
        self.assertEqual(docker.container_status(running("healthy")), "up")
        self.assertEqual(docker.container_status(running("starting")), "down")
        self.assertEqual(docker.container_status(running("unhealthy")), "down")

    def test_probe_reads_vlm_from_healthcheck_output(self):
        fake = FakeDocker({"proxy": running("healthy"), "inspector": running("unhealthy"), "ner": None,
                           "vision": running("healthy", 'loading\n{"ready": true, "vlm": false}\n')})
        backend = docker.DockerBackend(fake)
        self.assertEqual(backend.probe(), [("proxy", "up", None), ("inspector", "down", None), ("ner", "down", None),
                                           ("ocr", "up", None), ("vlm", "disabled", None)])
        fake.containers["vision"] = running("unhealthy", "")  # không có output: nhớ VLM đang tắt
        self.assertEqual(backend.probe()[-1], ("vlm", "disabled", None))

    def test_restart_waits_until_healthy(self):
        fake = FakeDocker({"ner": running("healthy")})
        backend = docker.DockerBackend(fake, restart_timeout=1, poll=0.01)
        backend.restart("ner")
        self.assertEqual(fake.restarted, ["c-healthy"])
        self.assertTrue(backend.managed("ner"))
        self.assertFalse(backend.managed("vision"))
        fake.containers["vision"] = running("starting")
        with self.assertRaises(docker.DockerError):
            backend.restart("vision")

    def test_docker_paths_are_fixed(self):
        calls = []

        class Recording(docker.Docker):
            def _call(self, method, path, timeout=None):
                calls.append((method, path))
                return [{"Id": "abc"}] if path.startswith("/containers/json") else {"Id": "abc"}

        client = Recording(project="pii-network")
        client.container("ner")
        client.restart("abc")
        self.assertEqual([m for m, _ in calls], ["GET", "GET", "POST"])
        self.assertIn("com.docker.compose.service%3Dner", calls[0][1].replace("%22", ""))
        self.assertEqual(calls[1][1], "/containers/abc/json")
        self.assertTrue(calls[2][1].startswith("/containers/abc/restart?t="))


class VisionProbeTest(unittest.TestCase):
    def test_vision_statuses(self):
        vision = probe.Vision()
        self.assertEqual(vision.statuses({"ready": True, "ocr": "x", "vlm": "Qwen"}, 5),
                         [("ocr", "up", 5), ("vlm", "up", 5)])
        self.assertEqual(vision.statuses({"ready": False, "vlm": None}), [("ocr", "down", None),
                                                                         ("vlm", "disabled", None)])
        self.assertEqual(vision.statuses(None), [("ocr", "down", None), ("vlm", "disabled", None)])
        self.assertEqual(probe.Vision().statuses(None), [("ocr", "down", None), ("vlm", "down", None)])


if __name__ == "__main__":
    unittest.main()
