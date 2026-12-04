#!/usr/bin/env python3
"""Kiểm tra một máy client có bị cách ly mạng đúng không: không gọi thẳng được
Anthropic / OpenAI / claude.ai / chatgpt.com, chỉ gọi được proxy của công ty.

    docker compose run --rm --entrypoint python hr1 client/check_isolation.py
    uv run client/check_isolation.py http://127.0.0.1:8080     # chạy trên host: sẽ báo KHÔNG cách ly

Thoát với mã 0 nếu cách ly đúng, 1 nếu không. Chỉ dùng thư viện chuẩn.
"""
import socket
import sys
import urllib.request

DIRECT = ["api.anthropic.com", "api.openai.com", "claude.ai", "chatgpt.com"]


def can_connect(host: str, port: int = 443, timeout: float = 3) -> bool:
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def main() -> int:
    proxy = sys.argv[1] if len(sys.argv) > 1 else "http://proxy:8080"
    ok = True
    for host in DIRECT:
        reachable = can_connect(host)
        ok &= not reachable
        print(f"{'LỌT ' if reachable else 'chặn'}  gọi thẳng {host}:443")
    try:
        urllib.request.urlopen(urllib.request.Request(proxy + "/", method="HEAD"), timeout=3)
        print(f"ok    proxy {proxy}")
    except OSError as e:
        ok = False
        print(f"LỖI  không gọi được proxy {proxy}: {e}")
    print("=> Cách ly đúng: chỉ ra ngoài được qua proxy." if ok else "=> KHÔNG cách ly đúng.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
