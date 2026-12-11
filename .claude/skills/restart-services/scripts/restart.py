#!/usr/bin/env python3
"""Restart riêng từng process con của launcher (`uv run proxy`) qua API điều khiển của nó, như nút Restart ở
Monitoring › Service. Các process khác chạy tiếp. Chỉ dùng thư viện chuẩn.

    python3 -I .claude/skills/restart-services/scripts/restart.py inspector [proxy ner vision ...]

Chạy lần lượt ner, vision, inspector, proxy (chậm trước); mỗi service chờ launcher báo xong (launcher tự chờ service
sẵn sàng rồi mới báo ok). API nghe 127.0.0.1:CONTROL_PORT (network/.env, mặc định 8093; rỗng = tắt); token đọc từ
secrets/control/control.token, không in ra. Mỗi service restart tối đa một lần / phút: bị từ chối vì vừa restart thì
chờ rồi thử lại một lần. Mã thoát khác 0 khi có service không restart được.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

NETWORK = Path(__file__).resolve().parents[4] / "network"
ORDER = ("ner", "vision", "inspector", "proxy")
ACTOR = "restart-services"  # ghi vào health.db (events) như tên tài khoản bấm Restart
TIMEOUT = {"ner": 900, "vision": 900}  # giây; tải model lâu. Còn lại 180
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # gọi thẳng, không qua HTTP_PROXY


def env_value(key: str, default: str) -> str:
    """Chỉ đọc một khoá trong network/.env (không in file). Biến trong shell được ưu tiên như launcher."""
    if key in os.environ:
        return os.environ[key]
    path = NETWORK / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip().removeprefix("export ")
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip("'\"")
    return default


def call(base: str, token: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"authorization": f"Bearer {token}", "content-type": "application/json"})
    try:
        with OPENER.open(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}


def restart(base: str, token: str, name: str) -> bool:
    for attempt in range(2):
        status, reply = call(base, token, "POST", f"/v1/restart/{name}", {"actor": ACTOR})
        if status == 429 and attempt == 0:
            print(f"{name}: {reply.get('message', 'vừa restart')}; chờ 61 giây rồi thử lại", flush=True)
            time.sleep(61)
            continue
        break
    if status != 202:
        print(f"{name}: không restart được ({status} {reply.get('error')}: {reply.get('message', '')})", flush=True)
        return False
    print(f"{name}: đang restart", flush=True)
    deadline = time.monotonic() + TIMEOUT.get(name, 180)
    while time.monotonic() < deadline:
        time.sleep(2)
        status, reply = call(base, token, "GET", "/v1/status")
        state = reply.get("services", {}).get(name, {}) if status == 200 else {}
        if state and not state.get("restarting"):
            ok = state.get("last") == "ok"
            print(f"{name}: {'đã restart, sẵn sàng' if ok else 'restart lỗi (xem pane launcher)'}", flush=True)
            return ok
    print(f"{name}: quá {TIMEOUT.get(name, 180)} giây chưa xong (xem pane launcher)", flush=True)
    return False


def main(argv: list[str]) -> int:
    names = [name for name in ORDER if name in argv]
    unknown = [name for name in argv if name not in ORDER]
    if unknown or not names:
        print(f"dùng: restart.py {{{'|'.join(ORDER)}}} ...", file=sys.stderr)
        return 2
    port = env_value("CONTROL_PORT", "8093").strip()
    if not port:
        print("API điều khiển đang tắt (CONTROL_PORT rỗng): phải restart cả pane launcher", file=sys.stderr)
        return 1
    token_file = Path(os.environ.get("CONTROL_TOKEN_FILE") or NETWORK / "secrets" / "control" / "control.token")
    try:
        token = token_file.read_text().strip()
    except OSError:
        print(f"không đọc được token ({token_file.name}): launcher chưa chạy với API điều khiển?", file=sys.stderr)
        return 1
    base = f"http://127.0.0.1:{port}"
    try:
        status, reply = call(base, token, "GET", "/v1/status")
    except OSError:
        print(f"không gọi được API điều khiển {base}: launcher không chạy hoặc API tắt", file=sys.stderr)
        return 1
    if status != 200:
        print(f"API điều khiển trả {status} {reply.get('error')}", file=sys.stderr)
        return 1
    services = reply.get("services", {})
    failed = False
    for name in names:
        if not services.get(name, {}).get("managed"):
            print(f"{name}: launcher không quản lý (chạy ở pane riêng?): restart pane của nó", flush=True)
            failed = True
            continue
        failed |= not restart(base, token, name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
