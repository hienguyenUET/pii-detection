#!/usr/bin/env python3
"""Chạy Admin UI riêng, tách khỏi nhóm proxy (`uv run proxy`): sửa / khởi động lại UI không làm dừng proxy.

    cd network && uv run admin               # http://127.0.0.1:8070, tự tải lại khi sửa code
    cd network && uv run admin --no-reload   # chạy như production (giống container admin)

Tự tải lại (chỉ dùng khi phát triển):
- sửa file .py trong admin/, proxy/ hoặc control/ (trừ test_*.py), hoặc network/.env: khởi động lại server Admin UI;
- build React/MUI trong admin/ui, theo dõi source bằng Vite; admin/static là kết quả build;
- trang đang mở tự tải lại khi server khởi động lại hoặc khi Vite build xong (sửa .css / .svg thì chỉ thay CSS,
  không tải lại trang). Bảng endpoint đang có thay đổi chưa lưu thì không tải lại, chỉ báo.
Trang biết có tự tải lại nhờ GET /dev/reload, chỉ có khi server chạy với ADMIN_DEV_RELOAD=1 (launcher này đặt);
container và `uv run admin/server.py` không có đường này.
Server dừng vì lỗi (vd. sửa code hỏng) thì chờ lần sửa tiếp theo rồi chạy lại, không thoát.
"""
import argparse
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # network/
SERVER = ROOT / "admin" / "server.py"
WATCH_DIRS = (ROOT / "admin", ROOT / "proxy", ROOT / "control")
ENV = ROOT / ".env"
POLL = 0.5
STOP_GRACE = 5.0


def log(message: str) -> None:
    print(f"[admin-dev] {message}", flush=True)


def snapshot(dirs=WATCH_DIRS, extra=(ENV,)) -> dict[Path, int]:
    """mtime của các file làm server đổi hành vi. Không đọc nội dung (.env có credential)."""
    files = [f for d in dirs for f in d.rglob("*.py") if not f.name.startswith("test_") and
             not {".venv", "node_modules", "tests"}.intersection(f.parts)]
    files += [f for f in extra if f.is_file()]
    stamps = {}
    for f in files:
        try:
            stamps[f] = f.stat().st_mtime_ns
        except OSError:  # file vừa bị xoá / đổi tên giữa chừng
            pass
    return stamps


def changed(before: dict[Path, int], after: dict[Path, int]) -> list[str]:
    return sorted(str(f.relative_to(ROOT)) for f in before.keys() | after.keys() if before.get(f) != after.get(f))


class Runner:
    def __init__(self, command: list[str], env: dict, poll: float = POLL, grace: float = STOP_GRACE, watch=snapshot):
        self.command, self.env, self.poll, self.grace, self.watch = command, env, poll, grace, watch
        self.process: subprocess.Popen | None = None
        self._stop = threading.Event()

    def request_stop(self, *_) -> None:
        self._stop.set()

    def start(self) -> None:
        self.process = subprocess.Popen(self.command, cwd=ROOT, env=self.env, stdin=subprocess.DEVNULL,
                                        start_new_session=True)

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGINT)
            process.wait(self.grace)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        except ProcessLookupError:
            pass

    def run(self) -> int:
        stamps = self.watch()
        self.start()
        reported = False
        try:
            while not self._stop.wait(self.poll):
                if self.process and self.process.poll() is not None and not reported:
                    log(f"server dừng (mã {self.process.returncode}): sửa code rồi lưu, sẽ tự chạy lại")
                    reported = True
                now = self.watch()
                if files := changed(stamps, now):
                    stamps = now
                    log(f"đổi {', '.join(files[:5])}{' …' if len(files) > 5 else ''}: khởi động lại")
                    self.stop()
                    self.start()
                    reported = False
            return 0
        finally:
            self.stop()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Chạy Admin UI riêng với proxy, tự tải lại khi sửa code")
    parser.add_argument("--no-reload", action="store_true", help="không theo dõi file, không tự tải lại trang")
    args = parser.parse_args(argv)
    ui = ROOT / "admin" / "ui"
    if not args.no_reload or not (ROOT / "admin" / "static" / "index.html").is_file():
        if not (ui / "node_modules").is_dir():
            parser.error("chưa cài React UI: chạy npm --prefix network/admin/ui ci từ gốc repo")
        subprocess.run(["npm", "--prefix", str(ui), "run", "build"], check=True)
    command = [sys.executable, str(SERVER)]
    if args.no_reload:
        os.chdir(ROOT)
        os.execv(sys.executable, command)
    runner = Runner(command, {**os.environ, "ADMIN_DEV_RELOAD": "1"})
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, runner.request_stop)
    frontend = Runner(["npm", "--prefix", str(ui), "run", "dev"], dict(os.environ))
    frontend.start()
    log("theo dõi React UI, admin/, proxy/ và .env; Ctrl+C để dừng")
    try:
        return runner.run()
    finally:
        frontend.stop()


if __name__ == "__main__":
    sys.exit(main())
