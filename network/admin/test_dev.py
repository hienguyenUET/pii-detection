"""admin/dev.py: phát hiện file đổi, khởi động lại server, server lỗi thì chờ lần sửa sau."""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from admin import dev

SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


class FakeWatch:
    """snapshot giả: mỗi lần bump() là một file đổi mtime."""

    def __init__(self):
        self.stamp = 0

    def bump(self):
        self.stamp += 1

    def __call__(self):
        return {dev.ROOT / "admin" / "server.py": self.stamp}


class DevTest(unittest.TestCase):
    def test_ui_build_and_watch_stop_with_server(self):
        with patch.object(dev.subprocess, "run") as build, patch.object(dev.Runner, "start") as start, \
                patch.object(dev.Runner, "stop") as stop, patch.object(dev.Runner, "run", return_value=0), \
                patch.object(dev.signal, "signal"), patch.object(dev.Path, "is_dir", return_value=True):
            self.assertEqual(dev.main([]), 0)
        self.assertEqual(build.call_args.args[0][-2:], ["run", "build"])
        start.assert_called_once()
        stop.assert_called_once()

    def test_snapshot_skips_tests_and_reports_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("x = 1\n")
            (root / "test_a.py").write_text("")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "tool.py").write_text("")
            env = root / ".env"
            before = dev.snapshot((root,), (env,))
            self.assertEqual(set(before), {root / "a.py"})
            env.write_text("A=1\n")
            os.utime(root / "a.py", ns=(1, 1))
            after = dev.snapshot((root,), (env,))
            self.assertEqual(set(after), {root / "a.py", env})
            self.assertEqual(len([f for f in before.keys() | after.keys() if before.get(f) != after.get(f)]), 2)

    def run_runner(self, command):
        watch = FakeWatch()
        runner = dev.Runner(command, dict(os.environ), poll=0.05, grace=2, watch=watch)
        thread = threading.Thread(target=runner.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(runner.request_stop)
        return runner, watch

    def wait_for(self, check, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return True
            time.sleep(0.02)
        return False

    def test_restarts_server_when_code_changes(self):
        runner, watch = self.run_runner(SLEEP)
        self.assertTrue(self.wait_for(lambda: runner.process is not None))
        first = runner.process
        watch.bump()
        self.assertTrue(self.wait_for(lambda: runner.process is not None and runner.process is not first))
        self.assertIsNotNone(first.poll())  # bản cũ đã dừng
        second = runner.process
        runner.request_stop()
        self.assertTrue(self.wait_for(lambda: second.poll() is not None))

    def test_crashed_server_waits_for_next_change(self):
        runner, watch = self.run_runner([sys.executable, "-c", "raise SystemExit(3)"])
        self.assertTrue(self.wait_for(lambda: runner.process is not None and runner.process.poll() == 3))
        crashed = runner.process
        time.sleep(0.2)
        self.assertIs(runner.process, crashed)  # không tự chạy lại liên tục
        watch.bump()
        self.assertTrue(self.wait_for(lambda: runner.process is not crashed))


if __name__ == "__main__":
    unittest.main()
