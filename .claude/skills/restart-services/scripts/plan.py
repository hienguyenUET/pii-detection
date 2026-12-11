#!/usr/bin/env python3
"""Service nào của dept-system đang chạy cần restart: có file code / cấu hình đọc lúc khởi động mới hơn lúc process bắt
đầu. Chỉ dùng thư viện chuẩn, chỉ đọc (ps, lsof, mtime), không dừng hay chạy gì.

    python3 .claude/skills/restart-services/scripts/plan.py [--json]

File đọc lại theo từng request (hot reload) không tính: models.json, network/data/*.
`uv run proxy` (network/proxy/stack.py) tự mở ner / vision / inspector làm process con: khi đó cột "trong proxy" là có, và cần
restart pane proxy (cả nhóm) thay vì pane riêng của ner / vision.
Policy masking nằm trong Postgres (schema policy, có version): kích hoạt version mới không cần restart; sửa
proxy/policy.json hay proxy/rules/*.json chỉ có hiệu lực sau khi import (policy_store.py). Test (test_*.py) và tài liệu cũng không.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

# name: (thư mục chạy lệnh, lệnh, chữ báo sẵn sàng, cách nhận process, các file đọc lúc khởi động)
SERVICES = {
    "ner": ("network/ner", "uv run server.py", "sẵn sàng tại",
            ("cwd", "network/ner", "server.py"),
            ["network/ner/server.py", "network/ner/pyproject.toml", "network/ner/uv.lock"]),
    "vision": ("network/vision", "uv run server.py", "sẵn sàng tại",
               ("cwd", "network/vision", "server.py"),
               ["network/vision/server.py", "network/vision/pyproject.toml", "network/vision/uv.lock"]),
    # inspector (lõi che): thường là process con của launcher; chạy riêng thì launcher dùng lại.
    "inspector": ("network", "uv run proxy/inspector.py", "[inspector] sẵn sàng tại",
                  ("cmd", "proxy/inspector.py"),
                  ["network/proxy/**/*.py", "network/.env", "network/secrets/database.url", "network/pyproject.toml",
                   "network/uv.lock"]),
    # proxy = launcher (mitmproxy + inspector là process con). Admin UI là service riêng (`uv run admin`, tự khởi động
    # lại khi sửa code) nên sửa network/admin không cần khởi động lại proxy.
    "proxy": ("network", "uv run proxy", "mitmproxy nghe tại",
              ("cmd", "bin/proxy"),
              ["network/proxy/**/*.py", "network/.env", "network/secrets/database.url", "network/pyproject.toml",
               "network/uv.lock"]),
}


SHELLS = {"sh", "bash", "zsh", "dash", "fish"}
PARENTS: dict[int, int] = {}  # pid -> ppid, điền trong processes()


def processes() -> list[tuple[int, float, str]]:
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,lstart=,command="], capture_output=True, text=True,
                         check=True).stdout
    found = []
    for line in out.splitlines():
        parts = line.split(None, 7)  # pid, ppid, lstart (5 phần: Mon Dec  7 11:20:01 2026), command
        if len(parts) < 8:
            continue
        PARENTS[int(parts[0])] = int(parts[1])
        try:
            started = time.mktime(time.strptime(" ".join(parts[2:7]), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            continue
        found.append((int(parts[0]), started, parts[7]))
    return found


def descends_from(pid: int, ancestor: int) -> bool:
    seen = set()
    while pid and pid not in seen:
        if pid == ancestor:
            return True
        seen.add(pid)
        pid = PARENTS.get(pid, 0)
    return False


def cwd_of(pid: int) -> str | None:
    out = subprocess.run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"], capture_output=True, text=True).stdout
    return next((line[1:] for line in out.splitlines() if line.startswith("n")), None)


def find(match, procs) -> tuple[int, float] | None:
    for pid, started, command in procs:
        if "python" not in command and "node" not in command:
            continue  # bỏ process cha `uv run ...`: lấy process làm việc thật
        if Path(command.split(" ", 1)[0]).name.lstrip("-") in SHELLS:
            continue  # shell có dòng lệnh chứa chữ trùng (heredoc, script) không phải service
        if match[0] == "cmd" and match[1] in command:
            return pid, started
        if match[0] == "cwd" and match[2] in command and cwd_of(pid) == str(ROOT / match[1]):
            return pid, started
    return None


def changed(patterns: list[str], since: float) -> list[str]:
    files = {p for pattern in patterns for p in ROOT.glob(pattern) if p.is_file()}
    return sorted(str(p.relative_to(ROOT)) for p in files
                  if not p.name.startswith(("test_", "pg_test", "migrate_")) and p.stat().st_mtime > since)


def main():
    procs = processes()
    plan = []
    for name, (cwd, command, ready, match, patterns) in SERVICES.items():
        running = find(match, procs)
        newer = changed(patterns, running[1]) if running else []
        plan.append({"service": name, "running": bool(running), "pid": running and running[0],
                     "started": running and time.strftime("%d/%m %H:%M:%S", time.localtime(running[1])),
                     "restart": bool(newer), "changed": newer, "cwd": str(ROOT / cwd), "command": command,
                     "ready": ready, "in_proxy": False})
    proxy = next(item for item in plan if item["service"] == "proxy")
    for item in plan:
        if item is not proxy and item["running"] and proxy["running"] and descends_from(item["pid"], proxy["pid"]):
            item["in_proxy"] = True  # con của launcher: restart = restart cả pane proxy
            if item["restart"]:
                proxy["restart"] = True
                proxy["changed"] += item["changed"]
    if "--json" in sys.argv:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return
    for item in plan:
        state = ("không chạy" if not item["running"] else
                 f"pid {item['pid']} từ {item['started']}" + (" (trong proxy)" if item["in_proxy"] else "")
                 + (" -> RESTART" if item["restart"] else ", không cần"))
        print(f"{item['service']:<9} {state}")
        for path in item["changed"]:
            print(f"          {path}")


if __name__ == "__main__":
    main()
