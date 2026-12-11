"""Đọc network/.env (KEY=VALUE). Dùng chung cho proxy và launcher (stack.py); chỉ thư viện chuẩn."""
import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"  # network/.env, không commit


def load_env_file(path: Path = ENV_FILE) -> None:
    """Nạp KEY=VALUE từ .env (không commit file này). Biến đã đặt sẵn trong shell được ưu tiên."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)
