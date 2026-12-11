#!/usr/bin/env python3
"""Service nào của dept-system đang chạy cần restart, và restart bằng cách nào. Chỉ dùng thư viện chuẩn, chỉ đọc
(ps, lsof, mtime, đọc source để tìm import), không dừng hay chạy gì.

    python3 -I .claude/skills/restart-services/scripts/plan.py [--json]

Một process cần restart khi có file nó đọc lúc khởi động mới hơn lúc nó bắt đầu. File .py được tính theo import thật:
đi từ file chạy (server.py, inspector.py, interceptor.py, stack.py) theo các câu import tới file .py trong repo.

`uv run proxy` (launcher, network/proxy/stack.py) mở ner / vision / inspector / proxy (mitmproxy, interceptor.py) làm
process con. Cách restart (cột action trong --json):
- api: process con của launcher, restart riêng nó qua API điều khiển của launcher (scripts/restart.py), các process
  khác chạy tiếp;
- launcher: code của chính launcher đổi, hoặc file mà process con nhận qua launcher đổi (network/.env: con thừa
  hưởng env của launcher; network/pyproject.toml / uv.lock: chỉ `uv run proxy` mới sync lại .venv) -> restart pane
  launcher, cả nhóm chạy lại;
- pane: service chạy ở pane riêng (launcher chỉ dùng lại) -> restart pane đó;
- none: không cần.
File đọc lại theo từng request (hot reload) không tính: models.json, network/data/*. Policy masking nằm trong Postgres
(có version): kích hoạt version mới không cần restart; sửa proxy/policy.json hay proxy/rules/*.json chỉ có hiệu lực sau
khi import (policy_store.py). Test (test_*.py) và tài liệu cũng không.
"""
import ast
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
NETWORK = ROOT / "network"

# File cấu hình của project network/ mà process con chỉ nhận lại khi launcher chạy lại (xem docstring).
LAUNCHER_ONLY = ["network/.env", "network/pyproject.toml", "network/uv.lock"]

# name: (thư mục chạy lệnh, lệnh khi chạy ở pane riêng, chữ báo sẵn sàng, cách nhận process, file chạy,
#        file khác đọc lúc khởi động)
SERVICES = {
    "ner": ("network/ner", "uv run server.py", "sẵn sàng tại",
            ("cwd", "network/ner", "server.py"), "network/ner/server.py",
            ["network/ner/pyproject.toml", "network/ner/uv.lock"]),
    "vision": ("network/vision", "uv run server.py", "sẵn sàng tại",
               ("cwd", "network/vision", "server.py"), "network/vision/server.py",
               ["network/vision/pyproject.toml", "network/vision/uv.lock"]),
    # inspector (lõi che): thường là process con của launcher; chạy riêng thì launcher dùng lại.
    "inspector": ("network", "uv run proxy/inspector.py", "[inspector] sẵn sàng tại",
                  ("cmd", "proxy/inspector.py"), "network/proxy/inspector.py",
                  ["network/secrets/database.url"] + LAUNCHER_ONLY),
    # proxy = mitmproxy (interceptor.py), luôn là process con của launcher khi chạy bằng `uv run proxy`.
    "proxy": ("network", "uv run proxy/interceptor.py", "mitmproxy nghe tại",
              ("cmd", "proxy/interceptor.py"), "network/proxy/interceptor.py", LAUNCHER_ONLY),
    # launcher: `uv run proxy`. Admin UI là service riêng (`uv run admin`, tự khởi động lại khi sửa code) nên sửa
    # network/admin không cần đụng tới nhóm này.
    "launcher": ("network", "uv run proxy", "mitmproxy nghe tại",
                 ("cmd", "bin/proxy"), "network/proxy/stack.py", LAUNCHER_ONLY),
}
CHILDREN = ("ner", "vision", "inspector", "proxy")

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


def module_file(base: Path, dotted: str) -> Path | None:
    path = base.joinpath(*dotted.split("."))
    for candidate in (path.with_suffix(".py"), path / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def local_imports(entry: Path) -> set[Path]:
    """File .py trong repo mà entry import (cả import trong hàm / nhánh except: thà thừa còn hơn thiếu). Tìm theo thư
    mục của entry và network/ (sys.path mà các service tự thêm)."""
    bases = [entry.parent, NETWORK]
    seen, todo = set(), [entry]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            names: list[tuple[Path, str]] = []
            if isinstance(node, ast.Import):
                names = [(base, alias.name) for alias in node.names for base in bases]
            elif isinstance(node, ast.ImportFrom):
                if node.level:  # from . import x / from .a import b: tính từ package của file
                    base = path.parent
                    for _ in range(node.level - 1):
                        base = base.parent
                    roots = [(base, node.module or "")]
                else:
                    roots = [(base, node.module) for base in bases]
                for base, module in roots:
                    if module:
                        names.append((base, module))
                    names += [(base, f"{module}.{alias.name}" if module else alias.name) for alias in node.names]
            for base, dotted in names:
                found = module_file(base, dotted)
                if found is not None and ROOT in found.parents:
                    todo.append(found)
    return seen


def changed(files: set[Path], since: float) -> list[str]:
    return sorted(str(p.relative_to(ROOT)) for p in files
                  if p.is_file() and not p.name.startswith(("test_", "pg_test", "migrate_"))
                  and p.stat().st_mtime > since)


def main():
    procs = processes()
    plan = {}
    for name, (cwd, command, ready, match, entry, extra) in SERVICES.items():
        running = find(match, procs)
        files = local_imports(ROOT / entry) | {ROOT / p for p in extra}
        plan[name] = {"service": name, "running": bool(running), "pid": running and running[0],
                      "started": running and time.strftime("%d/%m %H:%M:%S", time.localtime(running[1])),
                      "changed": changed(files, running[1]) if running else [], "cwd": str(ROOT / cwd),
                      "command": command, "ready": ready, "in_launcher": False, "action": "none"}
    launcher = plan["launcher"]
    if launcher["changed"]:
        launcher["action"] = "launcher"
    for name in CHILDREN:
        item = plan[name]
        if not item["running"]:
            continue
        item["in_launcher"] = launcher["running"] and descends_from(item["pid"], launcher["pid"])
        if not item["changed"]:
            continue
        if not item["in_launcher"]:
            item["action"] = "pane"
        elif launcher["action"] == "launcher" or set(item["changed"]) & set(LAUNCHER_ONLY):
            item["action"] = "launcher"  # chỉ launcher chạy lại mới nhận file này; restart cả nhóm
            launcher["action"] = "launcher"
        else:
            item["action"] = "api"
    if launcher["action"] == "launcher":  # cả nhóm chạy lại: không restart riêng process con nào nữa
        for name in CHILDREN:
            if plan[name]["in_launcher"]:
                plan[name]["action"] = "launcher"
    if "--json" in sys.argv:
        print(json.dumps(list(plan.values()), ensure_ascii=False, indent=2))
        return
    labels = {"none": ", không cần", "api": " -> RESTART riêng (API điều khiển)",
              "pane": " -> RESTART pane riêng", "launcher": " -> RESTART cả nhóm (pane launcher)"}
    for item in plan.values():
        state = ("không chạy" if not item["running"] else
                 f"pid {item['pid']} từ {item['started']}" + (" (trong launcher)" if item["in_launcher"] else "")
                 + labels[item["action"]])
        print(f"{item['service']:<9} {state}")
        for path in item["changed"]:
            print(f"          {path}")


if __name__ == "__main__":
    main()
