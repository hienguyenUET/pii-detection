#!/usr/bin/env python3
"""Kiểm tra một máy client có bị cách ly mạng đúng không:
  1. không gọi thẳng được Anthropic / OpenAI / claude.ai / chatgpt.com (tầng mạng);
  2. gọi được reverse proxy của công ty (để dùng AI): laptop (có HTTPS_PROXY) chỉ qua firewall, gọi thẳng
     proxy phải không tới; máy không có firewall (backend) gọi thẳng;
  3. qua firewall của công ty (HTTPS_PROXY) thì các trang đó bị chặn 403.

    docker compose run --rm --entrypoint python hr1 client/check_isolation.py
    uv run client/check_isolation.py http://127.0.0.1:8080 http://127.0.0.1:3128   # trên host: sẽ báo KHÔNG cách ly

Đối số: [proxy] [firewall]. Firewall mặc định lấy từ HTTPS_PROXY; không có thì bỏ qua bước 3.
Thoát với mã 0 nếu cách ly đúng, 1 nếu không. Chỉ dùng thư viện chuẩn.
"""
import os
import socket
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

DIRECT = ["api.anthropic.com", "api.openai.com", "claude.ai", "chatgpt.com"]
ALLOWED_SAMPLE = "example.com"  # chỉ để xem firewall có cho ra web không, không tính vào kết quả


def can_connect(host: str, port: int = 443, timeout: float = 3) -> bool:
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def connect_via(firewall: str, host: str, port: int = 443, timeout: float = 10) -> int | None:
    """Mã trả về của firewall cho CONNECT host:port, None nếu không gọi được firewall."""
    fw = urlsplit(firewall)
    try:
        with socket.create_connection((fw.hostname, fw.port or 80), timeout=timeout) as s:
            s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
            status = s.makefile("rb").readline().split()
            return int(status[1]) if len(status) > 1 else None
    except (OSError, ValueError):
        return None


def main() -> int:
    proxy = sys.argv[1] if len(sys.argv) > 1 else "http://proxy:8080"
    firewall = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    ok = True
    for host in DIRECT:
        reachable = can_connect(host)
        ok &= not reachable
        print(f"{'LỌT ' if reachable else 'chặn'}  gọi thẳng {host}:443")
    head = urllib.request.Request(proxy + "/", method="HEAD")
    try:
        direct.open(head, timeout=3)
        reached, err = True, None
    except urllib.error.HTTPError:
        reached, err = True, None  # proxy trả lời (dù là lỗi) nghĩa là tới được
    except OSError as e:
        reached, err = False, e
    if firewall:  # laptop: proxy chỉ tới được qua firewall
        ok &= not reached
        print(f"{'LỌT ' if reached else 'chặn'}  gọi thẳng proxy {proxy} (không qua firewall)")
        via = urllib.request.build_opener(urllib.request.ProxyHandler({"http": firewall, "https": firewall}))
        try:
            via.open(head, timeout=5)
            print(f"ok    proxy {proxy} qua firewall")
        except OSError as e:
            ok = False
            print(f"LỖI  không gọi được proxy {proxy} qua firewall: {e}")
    elif reached:
        print(f"ok    proxy {proxy}")
    else:
        ok = False
        print(f"LỖI  không gọi được proxy {proxy}: {err}")
    if not firewall:
        print("(không có HTTPS_PROXY: bỏ qua kiểm tra firewall)")
    else:
        for host in DIRECT:
            code = connect_via(firewall, host)
            ok &= code == 403
            label = {403: "chặn", None: "LỖI "}.get(code, "LỌT ")
            print(f"{label}  qua firewall {host}:443" + (f" (HTTP {code})" if code not in (403, None) else ""))
        code = connect_via(firewall, ALLOWED_SAMPLE)
        note = {200: "mở được", 403: "bị luật chặn", 502: "firewall cho qua nhưng chưa ra được internet",
                None: "không gọi được firewall"}.get(code, f"HTTP {code}")
        print(f"info  qua firewall {ALLOWED_SAMPLE}:443: {note}")
    path = "mọi request qua firewall, AI chỉ qua proxy" if firewall else "AI chỉ qua proxy"
    print(f"=> Cách ly đúng: {path}." if ok else "=> KHÔNG cách ly đúng.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
