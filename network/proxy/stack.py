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

Proxy là mitmproxy (interceptor.py). Docker Compose không dùng file này: container proxy chạy thẳng interceptor.py,
NER, vision và admin là container riêng.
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

from envfile import ENV_FILE, load_env_file  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent  # network/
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


class Stack:
    def __init__(self, services: list[Service], proxy: Service, timeout: float, poll: float = 0.5,
                 grace: float = STOP_GRACE):
        self.services, self.proxy = services, proxy
        self.timeout, self.poll, self.grace = timeout, poll, grace
        self.started: list[Service] = []  # theo thứ tự mở; dừng theo thứ tự ngược lại
        self._stop = threading.Event()

    def request_stop(self, *_) -> None:
        self._stop.set()

    def run(self) -> int:
        handlers = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                handlers[sig] = signal.signal(sig, self.request_stop)
        try:
            for service in self.services:
                if service.command and not self.spawn(service):
                    return 1
            if not self.wait_ready():
                return 1
            if not self.spawn(self.proxy):
                return 1
            return self.watch()
        finally:
            self.stop_all()
            for sig, handler in handlers.items():
                signal.signal(sig, handler)

    def spawn(self, service: Service) -> bool:
        log(f"mở {service.name}: {' '.join(service.command)} (thư mục {service.cwd})")
        try:
            # Session riêng: Ctrl+C trên terminal chỉ tới launcher, launcher dừng lần lượt từng process.
            service.process = subprocess.Popen(service.command, cwd=service.cwd, env={**os.environ, **service.env},
                                               stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as error:
            log(f"không mở được {service.name}: {error}")
            return False
        self.started.append(service)
        return True

    def exited(self) -> Service | None:
        return next((s for s in self.started if s.process.poll() is not None), None)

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

    def stop_all(self) -> None:
        for service in reversed(self.started):
            process = service.process
            if process.poll() is not None:
                continue
            try:
                os.killpg(process.pid, signal.SIGINT)
                process.wait(self.grace)
            except subprocess.TimeoutExpired:
                log(f"{service.name} không dừng sau {self.grace:g} giây: SIGKILL")
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            except ProcessLookupError:
                pass
        self.started.clear()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Chạy proxy cùng NER / vision mà proxy cần")
    parser.add_argument("--no-services", action="store_true", help="chỉ chạy proxy, không mở NER / vision / inspector")
    args = parser.parse_args(argv)
    load_env_file(ENV_FILE)
    proxy = Service("proxy", [sys.executable, str(ROOT / "proxy" / "interceptor.py")], ROOT)
    try:
        services = [] if args.no_services else plan(os.environ, shutil.which("uv") or "uv")
        if not args.no_services and (inspector := inspector_service(os.environ)):
            services.append(inspector)
        timeout = float(os.environ.get("PROXY_SERVICE_TIMEOUT", "900"))
    except ValueError as error:
        log(f"lỗi cấu hình: {error}")
        return 1
    return Stack(services, proxy, timeout).run()


if __name__ == "__main__":
    sys.exit(main())
