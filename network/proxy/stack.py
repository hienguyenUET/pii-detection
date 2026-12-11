#!/usr/bin/env python3
"""Chạy proxy cùng các service nó cần bằng một lệnh:

    cd network && uv run proxy                 # NER + vision (theo .env), inspector, rồi proxy (mitmproxy)
    cd network && uv run proxy --no-services   # chỉ proxy (inspector phải đang chạy)

Admin UI là service riêng, không nằm trong nhóm này (sửa / khởi động lại UI không đụng tới proxy):
`uv run admin` (admin/dev.py, tự tải lại khi sửa code).

Với PROXY_NER_URL / PROXY_VISION_URL trong network/.env:
- trống: service đó tắt, không khởi động;
- /healthz đã báo sẵn sàng: dùng lại service đang chạy, không mở thêm, không tắt nó khi dừng;
- địa chỉ của máy này (127.0.0.1, localhost, ::1) mà chưa chạy: chạy `uv run server.py` trong network/ner hoặc
  network/vision với đúng host/port của URL;
- máy khác: chỉ chờ service đó sẵn sàng.
Inspector (proxy/inspector.py, lõi che dữ liệu, PROXY_INSPECTOR_URL, mặc định http://127.0.0.1:8092) luôn được mở
(hoặc dùng lại / chờ như NER, vision): proxy không có nó thì chặn mọi thứ.
Proxy chỉ được mở khi mọi service đã sẵn sàng (chờ tối đa PROXY_SERVICE_TIMEOUT giây, mặc định 900 vì lần đầu
phải tải model). Ctrl+C dừng proxy trước rồi tới các service do launcher mở. Một process do launcher mở bị dừng
giữa chừng thì dừng toàn bộ và trả mã lỗi, không chạy proxy thiếu service.

Launcher cũng là bên giám sát trên máy dev (docs/design/2026-12-11-service-health.md):
- mỗi CONTROL_HEALTH_STEP giây (30) lấy mẫu health của proxy (process + cổng), inspector, NER, OCR, VLM (/healthz),
  ghi logs/health/health.db cho Monitoring › Service của Admin UI;
- mở API điều khiển trên 127.0.0.1:CONTROL_PORT (8093; rỗng = tắt) để Admin UI restart TỪNG process do launcher mở
  (control/api.py, token ở secrets/control/control.token). Process đang được restart không làm dừng cả nhóm; process
  tự dừng (không phải do restart) vẫn dừng cả nhóm như trên. Service launcher chỉ dùng lại / chờ (không do nó mở) thì
  không restart được.

Proxy là mitmproxy (interceptor.py). Docker Compose không dùng file này: container proxy chạy thẳng interceptor.py,
NER, vision và admin là container riêng; ở đó control/docker.py làm việc giám sát.
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from envfile import ENV_FILE, load_env_file  # noqa: E402
from control import api as control_api, health, probe  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent  # network/
CONTROL_HOST = "127.0.0.1"  # API điều khiển chỉ nghe loopback
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# tên: (biến URL của proxy, thư mục service, tiền tố biến HOST / PORT của service)
MODELS = {
    "ner": ("PROXY_NER_URL", "ner", "NER"),
    "vision": ("PROXY_VISION_URL", "vision", "VISION"),
}
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # gọi thẳng, không qua HTTP_PROXY
STOP_GRACE = 15.0  # giây chờ một process tự dừng sau SIGINT trước khi SIGKILL


def log(message: str) -> None:
    print(f"[stack] {message}", flush=True)


def healthy(url: str, timeout: float = 2.0) -> bool:
    """GET /healthz trả JSON có "ready": true."""
    try:
        with OPENER.open(url, timeout=timeout) as response:
            payload = json.loads(response.read())
    except (OSError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("ready") is True


@dataclass
class Service:
    name: str
    command: list[str] | None  # None: không do launcher mở (máy khác), chỉ chờ sẵn sàng
    cwd: Path | None = None
    env: dict = field(default_factory=dict)
    health: str | None = None  # URL /healthz; None: không chờ (proxy)
    process: subprocess.Popen | None = None
    tcp: tuple[str, int] | None = None  # proxy: sẵn sàng khi cổng này nhận kết nối (sau restart)
    restarting: bool = False  # đang restart theo yêu cầu: process dừng không làm dừng cả nhóm


def plan(environ, uv: str = "uv") -> list[Service]:
    """Các service model cần cho proxy theo biến môi trường. Bỏ qua service tắt hoặc đã chạy sẵn."""
    services = []
    for name, (var, folder, prefix) in MODELS.items():
        url = (environ.get(var) or "").strip().rstrip("/")
        if not url:
            log(f"{name}: tắt ({var} trống)")
            continue
        target = urlsplit(url)
        if target.scheme not in ("http", "https") or not target.hostname:
            raise ValueError(f"{var} không hợp lệ: cần dạng http://host:port")
        health = url + "/healthz"
        if healthy(health):
            log(f"{name}: đang chạy sẵn tại {url}, dùng lại")
            continue
        if target.hostname not in LOOPBACK:
            log(f"{name}: {url} ở máy khác, chỉ chờ sẵn sàng")
            services.append(Service(name, None, health=health))
            continue
        if target.scheme != "http" or target.port is None:
            raise ValueError(f"{var} phải có dạng http://127.0.0.1:<cổng> để launcher tự chạy {name}")
        services.append(Service(name, [uv, "run", "server.py"], ROOT / folder,
                                {f"{prefix}_HOST": target.hostname, f"{prefix}_PORT": str(target.port)}, health))
    return services


def inspector_service(environ) -> Service | None:
    """Inspector: dùng lại nếu đang chạy; máy này -> mở proxy/inspector.py đúng host / port của URL; máy khác -> chờ."""
    url = (environ.get("PROXY_INSPECTOR_URL") or "http://127.0.0.1:8092").strip().rstrip("/")
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or not target.hostname:
        raise ValueError("PROXY_INSPECTOR_URL không hợp lệ: cần dạng http://host:port")
    health = url + "/healthz"
    if healthy(health):
        log(f"inspector: đang chạy sẵn tại {url}, dùng lại")
        return None
    if target.hostname not in LOOPBACK:
        log(f"inspector: {url} ở máy khác, chỉ chờ sẵn sàng")
        return Service("inspector", None, health=health)
    if target.scheme != "http" or target.port is None:
        raise ValueError("PROXY_INSPECTOR_URL phải có dạng http://127.0.0.1:<cổng> để launcher tự chạy inspector")
    return Service("inspector", [sys.executable, str(ROOT / "proxy" / "inspector.py")], ROOT,
                   {"INSPECTOR_HOST": target.hostname, "INSPECTOR_PORT": str(target.port)}, health)


def proxy_address(environ) -> tuple[str, int]:
    """Địa chỉ kiểm tra cổng proxy: địa chỉ đầu của PROXY_HOST (0.0.0.0 -> 127.0.0.1), PROXY_PORT."""
    host = next((h.strip() for h in (environ.get("PROXY_HOST") or "127.0.0.1").split(",") if h.strip()), "127.0.0.1")
    try:
        port = int(environ.get("PROXY_PORT") or 8080)
    except ValueError:
        port = 8080
    return ("127.0.0.1" if host == "0.0.0.0" else host), port


class Probe:
    """Một lần lấy mẫu: proxy theo process + cổng, inspector / NER / vision theo /healthz. URL trống -> disabled."""

    def __init__(self, environ, stack: "Stack"):
        self.stack = stack
        self.urls = {name: (environ.get(var) or "").strip().rstrip("/") for name, (var, _, _) in MODELS.items()}
        self.urls["inspector"] = (environ.get("PROXY_INSPECTOR_URL") or "http://127.0.0.1:8092").strip().rstrip("/")
        self.vision = probe.Vision()

    def __call__(self) -> list:
        proxy = self.stack.proxy
        alive = proxy.process is not None and proxy.process.poll() is None and not proxy.restarting
        ok, latency = probe.tcp_open(*proxy.tcp) if alive and proxy.tcp else (alive, None)
        samples = [("proxy", "up" if ok else "down", latency)]
        for name in ("inspector", "ner"):
            if not self.urls[name]:
                samples.append((name, "disabled", None))
                continue
            payload, latency = probe.get_health(self.urls[name] + "/healthz")
            samples.append((name, "up" if probe.ready(payload) else "down", latency))
        if not self.urls["vision"]:
            return samples + [("ocr", "disabled", None), ("vlm", "disabled", None)]
        payload, latency = probe.get_health(self.urls["vision"] + "/healthz")
        return samples + self.vision.statuses(payload, latency)


class Backend:
    """Cho control/api.py: chỉ restart được process do launcher mở."""
    mode = "stack"

    def __init__(self, stack: "Stack"):
        self.stack = stack

    def managed(self, name: str) -> bool:
        return self.stack.find(name) is not None

    def restart(self, name: str) -> None:
        self.stack.restart(name)

    def after_restart(self) -> None:
        if self.stack.sampler is not None:
            self.stack.sampler.trigger()


class Stack:
    def __init__(self, services: list[Service], proxy: Service, timeout: float, poll: float = 0.5,
                 grace: float = STOP_GRACE, health_log: "health.HealthLog | None" = None,
                 probe_fn=None, control_port: int | None = None, token: str | None = None):
        self.services, self.proxy = services, proxy
        self.timeout, self.poll, self.grace = timeout, poll, grace
        self.started: list[Service] = []  # theo thứ tự mở; dừng theo thứ tự ngược lại
        self._stop = threading.Event()
        self._restart_lock = threading.Lock()
        self.health_log, self.probe_fn = health_log, probe_fn
        self.control_port, self.token = control_port, token
        self.sampler: health.Sampler | None = None
        self.control: control_api.Control | None = None
        self._server = None

    def request_stop(self, *_) -> None:
        self._stop.set()

    def run(self) -> int:
        handlers = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                handlers[sig] = signal.signal(sig, self.request_stop)
        try:
            self.supervise()
            for service in self.services:
                if service.command and not self.spawn(service):
                    return 1
            if not self.wait_ready():
                return 1
            if not self.spawn(self.proxy):
                return 1
            return self.watch()
        finally:
            self.unsupervise()
            self.stop_all()
            for sig, handler in handlers.items():
                signal.signal(sig, handler)

    # --- giám sát: lấy mẫu health + API điều khiển -----------------------------------------------------------------
    def supervise(self) -> None:
        """Lỗi ở đây không làm dừng proxy: chỉ mất số liệu / nút restart."""
        if self.health_log is not None and self.probe_fn is not None:
            self.sampler = health.Sampler(self.health_log, self.probe_fn).start()
        if self.control_port is not None and self.token:
            self.control = control_api.Control(Backend(self), self.health_log, self.token)
            try:
                self._server = control_api.make_server(self.control, CONTROL_HOST, self.control_port)
            except OSError as error:
                log(f"không mở được API điều khiển {CONTROL_HOST}:{self.control_port} ({error.strerror}): "
                    "Admin UI không restart được service")
            else:
                control_api.serve_in_thread(self._server)
                log(f"API điều khiển (restart từ Admin UI) tại http://{CONTROL_HOST}:{self._server.server_address[1]}")

    def unsupervise(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self.sampler is not None:
            self.sampler.stop()
            self.sampler = None

    def find(self, name: str) -> Service | None:
        """Process do launcher mở có tên này (còn đang được quản lý)."""
        return next((s for s in self.started if s.name == name and s.command), None)

    def ready(self, service: Service) -> bool:
        if service.health:
            return healthy(service.health)
        if service.tcp:
            return probe.tcp_open(*service.tcp, timeout=2.0)[0]
        return True

    def restart(self, name: str) -> None:
        """Dừng rồi mở lại một process, chờ nó sẵn sàng. Lỗi -> RuntimeError (Admin UI thấy "failed")."""
        service = self.find(name)
        if service is None:
            raise RuntimeError("không do launcher mở")
        with self._restart_lock:
            if self._stop.is_set():
                raise RuntimeError("launcher đang dừng")
            log(f"restart {name} theo yêu cầu từ Admin UI")
            service.restarting = True
            try:
                self.stop_one(service)
                if self._stop.is_set() or not self.spawn(service):
                    raise RuntimeError("không mở lại được")
            finally:
                service.restarting = False
        deadline = time.monotonic() + self.timeout
        while not self._stop.is_set():
            if service.process.poll() is not None:
                raise RuntimeError("dừng ngay sau khi mở lại")
            if self.ready(service):
                log(f"{name} đã restart, sẵn sàng")
                return
            if time.monotonic() > deadline:
                raise RuntimeError("chưa sẵn sàng sau restart")
            self._stop.wait(self.poll)
        raise RuntimeError("launcher đang dừng")

    def spawn(self, service: Service) -> bool:
        log(f"mở {service.name}: {' '.join(service.command)} (thư mục {service.cwd})")
        try:
            # Session riêng: Ctrl+C trên terminal chỉ tới launcher, launcher dừng lần lượt từng process.
            service.process = subprocess.Popen(service.command, cwd=service.cwd, env={**os.environ, **service.env},
                                               stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as error:
            log(f"không mở được {service.name}: {error}")
            return False
        if service not in self.started:
            self.started.append(service)
        return True

    def exited(self) -> Service | None:
        return next((s for s in self.started if not s.restarting and s.process.poll() is not None), None)

    def wait_ready(self) -> bool:
        pending = [s for s in self.services if s.health]
        if pending:
            log(f"chờ {', '.join(s.name for s in pending)} sẵn sàng (tối đa {self.timeout:g} giây)")
        deadline = time.monotonic() + self.timeout
        while pending:
            if self._stop.is_set():
                log("dừng theo yêu cầu trước khi mở proxy")
                return False
            if dead := self.exited():
                log(f"{dead.name} dừng khi đang khởi động (mã {dead.process.returncode}): không mở proxy")
                return False
            for service in [s for s in pending if healthy(s.health)]:
                log(f"{service.name} sẵn sàng")
                pending.remove(service)
            if pending and time.monotonic() > deadline:
                log(f"quá {self.timeout:g} giây mà {', '.join(s.name for s in pending)} chưa sẵn sàng: "
                    "không mở proxy")
                return False
            if pending:
                self._stop.wait(self.poll)
        return True

    def watch(self) -> int:
        while not self._stop.wait(self.poll):
            if dead := self.exited():
                log(f"{dead.name} đã dừng (mã {dead.process.returncode}): dừng toàn bộ")
                return dead.process.returncode or 1
        log("dừng theo yêu cầu")
        return 0

    def stop_one(self, service: Service) -> None:
        process = service.process
        if process is None or process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGINT)
            process.wait(self.grace)
        except subprocess.TimeoutExpired:
            log(f"{service.name} không dừng sau {self.grace:g} giây: SIGKILL")
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        except ProcessLookupError:
            pass

    def stop_all(self) -> None:
        with self._restart_lock:  # chờ restart đang chạy mở xong process rồi mới dừng hết
            for service in reversed(self.started):
                self.stop_one(service)
            self.started.clear()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Chạy proxy cùng NER / vision mà proxy cần")
    parser.add_argument("--no-services", action="store_true", help="chỉ chạy proxy, không mở NER / vision / inspector")
    args = parser.parse_args(argv)
    load_env_file(ENV_FILE)
    proxy = Service("proxy", [sys.executable, str(ROOT / "proxy" / "interceptor.py")], ROOT,
                    tcp=proxy_address(os.environ))
    try:
        services = [] if args.no_services else plan(os.environ, shutil.which("uv") or "uv")
        if not args.no_services and (inspector := inspector_service(os.environ)):
            services.append(inspector)
        timeout = float(os.environ.get("PROXY_SERVICE_TIMEOUT", "900"))
        control_port = os.environ.get("CONTROL_PORT", "8093").strip()
        control_port = int(control_port) if control_port else None
    except ValueError as error:
        log(f"lỗi cấu hình: {error}")
        return 1
    token = None
    if control_port is not None:
        try:
            token = control_api.load_or_create_token()
        except (OSError, ValueError) as error:
            log(f"không đọc / tạo được token điều khiển ({error}): Admin UI không restart được service")
    runner = Stack(services, proxy, timeout, health_log=health.HealthLog(), control_port=control_port, token=token)
    runner.probe_fn = Probe(os.environ, runner)
    try:
        return runner.run()
    finally:
        runner.health_log.close()


if __name__ == "__main__":
    sys.exit(main())
