#!/usr/bin/env python3
"""Kho tạm (Redis) cho bảng placeholder -> giá trị gốc của từng request
(docs/design/2026-12-13-restore-placeholders.md).

Inspector ghi bảng (SET restore:<khoá> EX ttl) và chỉ trả proxy khoá ngẫu nhiên 128 bit. Proxy lấy bảng một lần
(GETDEL) khi phản hồi bắt đầu về, giữ trong bộ nhớ tới khi phản hồi xong. Bảng là dữ liệu chưa che nên:
- Redis chỉ chạy trong RAM (không RDB / AOF), mạng internal, chỉ inspector và proxy tới được;
- ACL tách quyền: inspector chỉ SET / DEL, proxy chỉ GETDEL / DEL, cả hai chỉ trên khoá restore:*; không ai liệt kê
  được khoá (KEYS / SCAN bị cấm), user default tắt;
- bảng hết hạn sau PROXY_RESTORE_TTL giây (mặc định 600) nếu không có phản hồi.
Kho lỗi / tắt: request vẫn được che và gửi như cũ, chỉ không trả lại giá trị gốc (không lộ gì).

Biến môi trường: INSPECTOR_RESTORE_REDIS_URL (inspector, quyền ghi) và PROXY_RESTORE_REDIS_URL (proxy, quyền đọc);
mỗi biến có bản *_FILE trỏ tới file chứa URL (compose). Rỗng = tắt. URL phải là địa chỉ nội bộ.

    uv run python proxy/restore_store.py secrets secrets/restore   # sinh users.acl, inspector.url, proxy.url
"""
import ipaddress
import json
import os
import secrets
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

PREFIX = "restore:"
TTL = int(os.environ.get("PROXY_RESTORE_TTL", "600"))
TIMEOUT = float(os.environ.get("PROXY_RESTORE_TIMEOUT", "2"))
KEY_BYTES = 16


class StoreError(Exception):
    """Kho tạm không dùng được. Không kèm dữ liệu."""


def new_key() -> str:
    return secrets.token_hex(KEY_BYTES)


def valid_key(key) -> bool:
    return isinstance(key, str) and len(key) == KEY_BYTES * 2 and all(c in "0123456789abcdef" for c in key)


def url_from_env(name: str) -> str:
    """URL từ biến `name` hoặc file ở `name`_FILE; không có = chuỗi rỗng."""
    value = os.environ.get(name, "").strip()
    path = os.environ.get(f"{name}_FILE", "").strip()
    if not value and path:
        value = Path(path).read_text(encoding="utf-8").strip()
    return value


def check_internal(url: str) -> None:
    """URL Redis phải trỏ tới địa chỉ nội bộ (như PROXY_INSPECTOR_URL), không thì không gửi bảng đi."""
    target = urlsplit(url)
    if target.scheme not in ("redis", "rediss") or not target.hostname:
        raise StoreError("URL Redis không hợp lệ")
    try:
        addresses = socket.getaddrinfo(target.hostname, target.port or 6379, proto=socket.IPPROTO_TCP)
    except OSError:
        raise StoreError("không phân giải được Redis") from None
    for *_, address in addresses:
        if ipaddress.ip_address(address[0].split("%", 1)[0]).is_global:
            raise StoreError("URL Redis không phải địa chỉ nội bộ")


class RedisStore:
    def __init__(self, url: str, timeout: float = TIMEOUT):
        import redis  # chỉ nạp khi bật

        check_internal(url)
        self._error = redis.RedisError
        self.client = redis.Redis.from_url(url, socket_timeout=timeout, socket_connect_timeout=timeout, protocol=2)

    def _do(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except self._error as error:  # không in message: có thể nhắc tới khoá
            raise StoreError(type(error).__name__) from None

    def put(self, key: str, table: dict, ttl: int = TTL) -> None:
        self._do(self.client.set, PREFIX + key, json.dumps(table, ensure_ascii=False), ex=ttl)

    def take(self, key: str):
        """Lấy và xoá bảng; không có (hết hạn, đã lấy) = None."""
        raw = self._do(self.client.getdel, PREFIX + key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise StoreError("bảng sai định dạng") from None

    def drop(self, key: str) -> None:
        self._do(self.client.delete, PREFIX + key)


class MemoryStore:
    """Kho trong bộ nhớ cho test (không có hạn)."""

    def __init__(self):
        self.data: dict[str, str] = {}
        self.fail = False

    def _check(self):
        if self.fail:
            raise StoreError("ConnectionError")

    def put(self, key: str, table: dict, ttl: int = TTL) -> None:
        self._check()
        self.data[PREFIX + key] = json.dumps(table, ensure_ascii=False)

    def take(self, key: str):
        self._check()
        raw = self.data.pop(PREFIX + key, None)
        return None if raw is None else json.loads(raw)

    def drop(self, key: str) -> None:
        self._check()
        self.data.pop(PREFIX + key, None)


def from_env(name: str):
    """Kho theo biến môi trường `name`; không đặt = None (tắt). URL sai / không nội bộ: in cảnh báo, tắt."""
    try:
        url = url_from_env(name)
        return RedisStore(url) if url else None
    except (OSError, StoreError) as error:
        print(f"[restore] không dùng kho tạm ({name}): {error}", flush=True)
        return None


# --- sinh secrets cho compose ----------------------------------------------------------------------------------------
ACL = """user default off
user inspector on >{inspector} resetkeys ~restore:* resetchannels -@all +set +del +ping +hello +client|setinfo +client|setname
user proxy on >{proxy} resetkeys ~restore:* resetchannels -@all +getdel +del +ping +hello +client|setinfo +client|setname
"""


def write_secrets(folder: Path, host: str = "restore-redis") -> None:
    """users.acl cho Redis, inspector.url / proxy.url cho hai service. Đã có thì giữ nguyên."""
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    acl = folder / "users.acl"
    if acl.exists():
        print(f"[restore] đã có {acl}, giữ nguyên", flush=True)
        return
    passwords = {name: secrets.token_hex(24) for name in ("inspector", "proxy")}
    for name, password in passwords.items():
        target = folder / f"{name}.url"
        target.write_text(f"redis://{name}:{password}@{host}:6379\n", encoding="utf-8")
        target.chmod(0o600)
    acl.write_text(ACL.format(**passwords), encoding="utf-8")
    acl.chmod(0o644)  # Redis trong container chạy user khác; thư mục secrets không mount cho service khác
    print(f"[restore] đã tạo {acl}, inspector.url, proxy.url", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "secrets":
        sys.exit("dùng: restore_store.py secrets THƯ_MỤC")
    write_secrets(Path(sys.argv[2]))
