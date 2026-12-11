#!/usr/bin/env python3
"""Service control trong Docker Compose (docs/design/2026-12-11-service-health.md):

    docker compose up -d control     # cần /var/run/docker.sock

Giữ Docker socket (quyền tương đương root trên máy) nên làm ít nhất có thể:
- lấy mẫu health mỗi CONTROL_HEALTH_STEP giây từ trạng thái container + kết quả healthcheck mà Docker đã chạy (không
  gọi vào mạng của NER / vision), ghi logs/health/health.db;
- restart đúng 4 service proxy / inspector / ner / vision của project compose CONTROL_PROJECT (tìm theo nhãn
  com.docker.compose.project / com.docker.compose.service), theo yêu cầu có token của Admin UI (control/api.py).
Không có API Docker nào khác được gọi: chỉ GET /containers/json, GET /containers/{id}/json, POST
/containers/{id}/restart.

Biến môi trường: CONTROL_HOST (127.0.0.1; compose đặt 0.0.0.0 trên mạng internal `control`), CONTROL_PORT (8093),
CONTROL_PROJECT (pii-network), CONTROL_DOCKER_SOCKET (/var/run/docker.sock), CONTROL_TOKEN_FILE,
CONTROL_HEALTH_DB, CONTROL_HEALTH_STEP, CONTROL_RESTART_TIMEOUT (600 giây chờ service lên lại).
"""
import http.client
import json
import os
import socket
import sys
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from control import api, health, probe  # noqa: E402

HOST = os.environ.get("CONTROL_HOST", "127.0.0.1")
PORT = int(os.environ.get("CONTROL_PORT", "8093"))
PROJECT = os.environ.get("CONTROL_PROJECT", "pii-network")
SOCKET = os.environ.get("CONTROL_DOCKER_SOCKET", "/var/run/docker.sock")
RESTART_TIMEOUT = float(os.environ.get("CONTROL_RESTART_TIMEOUT", "600"))
STOP_SECONDS = 15  # Docker gửi SIGTERM, quá thời gian này thì SIGKILL


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.path)
        self.sock = sock


class DockerError(Exception):
    pass


class Docker:
    """Gọi Docker Engine API qua unix socket, chỉ 3 đường cố định."""

    def __init__(self, socket_path: str = SOCKET, project: str = PROJECT, timeout: float = 10.0):
        self.socket_path, self.project, self.timeout = socket_path, project, timeout

    def _call(self, method: str, path: str, timeout: float | None = None):
        connection = UnixConnection(self.socket_path, timeout or self.timeout)
        try:
            connection.request(method, path, headers={"host": "docker"})
            response = connection.getresponse()
            data = response.read(4 * 1024 * 1024)
        except OSError as error:
            raise DockerError(f"không gọi được Docker: {type(error).__name__}") from None
        finally:
            connection.close()
        if response.status >= 400:
            raise DockerError(f"Docker trả {response.status}")
        return json.loads(data) if data else None

    def container(self, service: str) -> dict | None:
        """Thông tin container của service (container đầu tiên), None nếu chưa tạo."""
        filters = json.dumps({"label": [f"com.docker.compose.project={self.project}",
                                        f"com.docker.compose.service={service}"]})
        found = self._call("GET", f"/containers/json?all=1&filters={quote(filters)}")
        if not found:
            return None
        return self._call("GET", f"/containers/{quote(found[0]['Id'])}/json")

    def restart(self, container_id: str) -> None:
        self._call("POST", f"/containers/{quote(container_id)}/restart?t={STOP_SECONDS}", timeout=STOP_SECONDS + 30)


def container_status(info: dict | None) -> str:
    """up: đang chạy và healthcheck healthy (hoặc không có healthcheck); còn lại down (kể cả đang khởi động)."""
    if not info:
        return "down"
    state = info.get("State") or {}
    if not state.get("Running") or state.get("Restarting") or state.get("Paused"):
        return "down"
    check = state.get("Health")
    if not check:
        return "up"
    return "up" if check.get("Status") == "healthy" else "down"


def last_health_output(info: dict | None):
    """JSON vision in ra ở lần healthcheck gần nhất ({"ready", "vlm"}), hoặc None."""
    try:
        logs = info["State"]["Health"]["Log"]
        lines = [line for line in (logs[-1].get("Output") or "").splitlines() if line.startswith("{")]
        payload = json.loads(lines[-1][:1000]) if lines else None
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


class DockerBackend:
    mode = "docker"

    def __init__(self, docker: Docker, restart_timeout: float = RESTART_TIMEOUT, poll: float = 3.0):
        self.docker, self.restart_timeout, self.poll = docker, restart_timeout, poll
        self.vision = probe.Vision()
        self.sampler: health.Sampler | None = None

    def managed(self, name: str) -> bool:
        try:
            return self.docker.container(name) is not None
        except DockerError:
            return False

    def restart(self, name: str) -> None:
        info = self.docker.container(name)
        if info is None:
            raise DockerError("không có container")
        self.docker.restart(info["Id"])
        deadline = time.monotonic() + self.restart_timeout
        while time.monotonic() < deadline:
            time.sleep(self.poll)
            if container_status(self.docker.container(name)) == "up":
                return
        raise DockerError("service chưa lên lại")

    def after_restart(self) -> None:
        if self.sampler is not None:
            self.sampler.trigger()

    def probe(self) -> list:
        samples = []
        for service in ("proxy", "inspector", "ner"):
            samples.append((service, container_status(self.docker.container(service)), None))
        info = self.docker.container("vision")
        status = container_status(info)
        output = last_health_output(info) or {}
        samples += self.vision.statuses({"ready": status == "up", **({"vlm": output["vlm"]} if "vlm" in output
                                                                       else {})})
        return samples


def main() -> None:
    try:
        token = api.load_or_create_token()
    except (OSError, ValueError) as error:
        sys.exit(f"[control] không đọc / tạo được token: {error}")
    backend = DockerBackend(Docker())
    log = health.HealthLog()
    backend.sampler = health.Sampler(log, backend.probe).start()
    server = api.make_server(api.Control(backend, log, token), HOST, PORT)
    print(f"[control] project {PROJECT}; sẵn sàng tại http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        backend.sampler.stop()
        log.close()


if __name__ == "__main__":
    main()
