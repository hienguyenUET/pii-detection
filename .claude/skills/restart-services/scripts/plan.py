#!/usr/bin/env python3
"""Service nào của dept-system đang chạy cần restart: có file code / cấu hình đọc lúc khởi động mới hơn lúc process bắt
đầu. Chỉ dùng thư viện chuẩn, chỉ đọc (ps, lsof, mtime), không dừng hay chạy gì.

    python3 .claude/skills/restart-services/scripts/plan.py [--json]

File đọc lại theo từng request (hot reload) không tính: models.json, devices.json, firewall/rules.json, backend/data/*.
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
    "proxy": ("network", "uv run proxy", "listening on",
              ("cmd", "bin/proxy"),
              ["network/proxy/*.py", "network/.env", "network/secrets/database.url", "network/pyproject.toml",
               "network/uv.lock"]),
    "firewall": ("network", "uv run firewall", "listening on",
                 ("cmd", "bin/firewall"),
                 ["network/firewall/*.py", "network/pyproject.toml", "network/uv.lock"]),
    "backend": ("backend", "uv run backend", "listening on",
                ("cmd", "bin/backend"),
                ["backend/web/*.py", "backend/mdm/tokens/web.token", "backend/secrets/database.url",
                 "backend/pyproject.toml", "backend/uv.lock"]),
    "frontend": ("frontend", "npm run dev", "Local:",
                 ("cwd", "frontend", "vite"),
                 ["frontend/vite.config.*", "frontend/package.json", "frontend/package-lock.json"]),
}


def processes() -> list[tuple[int, float, str]]:
    out = subprocess.run(["ps", "-axo", "pid=,lstart=,command="], capture_output=True, text=True, check=True).stdout
    found = []
    for line in out.splitlines():
        parts = line.split(None, 6)  # pid, lstart (5 phần: Mon Dec  7 11:20:01 2026), command
        if len(parts) < 7:
            continue
        try:
            started = time.mktime(time.strptime(" ".join(parts[1:6]), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            continue
        found.append((int(parts[0]), started, parts[6]))
    return found


def cwd_of(pid: int) -> str | None:
    out = subprocess.run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"], capture_output=True, text=True).stdout
    return next((line[1:] for line in out.splitlines() if line.startswith("n")), None)


def find(match, procs) -> tuple[int, float] | None:
    for pid, started, command in procs:
        if "python" not in command and "node" not in command:
            continue  # bỏ process cha `uv run ...`: lấy process làm việc thật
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
                     "ready": ready})
    if "--json" in sys.argv:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return
    for item in plan:
        state = ("không chạy" if not item["running"] else
                 f"pid {item['pid']} từ {item['started']}" + (" -> RESTART" if item["restart"] else ", không cần"))
        print(f"{item['service']:<9} {state}")
        for path in item["changed"]:
            print(f"          {path}")


if __name__ == "__main__":
    main()
