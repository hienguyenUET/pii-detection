#!/usr/bin/env python3
"""Egress firewall: chặn trang web theo tên miền, không giải mã HTTPS.

    cd network && uv run firewall

Docker: client thử nghiệm tham gia mạng office (internal) và đặt HTTP_PROXY/HTTPS_PROXY
thành http://firewall:3128. Firewall cho tới proxy:8080 qua luật internal để quét prompt.
Không có client demo hay xác thực thiết bị; gắn client thật vào mạng và ép đường đi là việc triển khai.

Cách xét một kết nối:
  - HTTPS (CONNECT host:443): chỉ thấy tên miền và cổng, không giải mã nội dung. Được phép thì
    nối hai đầu thành một tunnel.
  - HTTP thường (GET http://host/...): xét rồi chuyển tiếp, header Host lấy theo URL.
  - internal: đích nội bộ được phép, khớp đúng host:port (không khớp tên miền con), xét trước mọi
    luật khác và không bị chặn vì IP nội bộ / cổng ngoài allowed_ports. Chỉ để laptop tới reverse proxy.
  - Cổng phải nằm trong allowed_ports.
  - Tên miền khớp luật cả tên miền con (chatgpt.com chặn luôn www.chatgpt.com). Luật khớp dài
    nhất thắng, bằng nhau thì chặn thắng. Không khớp luật nào thì theo default (allow / deny).
  - block_ip_literals: chặn host là địa chỉ IP (kể cả dạng 2130706433, 0x7f.1), để không vượt
    luật tên miền bằng cách gọi thẳng IP.
  - block_private_networks: phân giải tên trước, đích là IP nội bộ / loopback / link-local thì
    chặn, để không dùng firewall đi vào dịch vụ nội bộ hay máy host. Firewall nối tới đúng IP
    đã kiểm tra, không phân giải lại.
  - rules.json đọc lại khi file đổi. File lỗi hoặc thiếu thì chặn tất cả (fail closed).

Mỗi quyết định ghi một dòng JSON vào logs/firewall.jsonl: thời gian, IP và tên máy gửi (reverse DNS,
trong Docker là tên container), phương thức, host, cổng, kết quả (allowed / blocked / error), luật.
Không ghi path hay query vì có thể chứa dữ liệu nhạy cảm.
Chỉ dùng thư viện chuẩn.
"""
import ipaddress
import json
import os
import re
import socket
import time
from contextlib import suppress
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from select import select
from threading import Lock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent  # network/
RULES_FILE = Path(os.environ.get("FIREWALL_RULES", ROOT / "firewall" / "rules.json"))
LOG_FILE = Path(os.environ.get("FIREWALL_LOG", ROOT / "logs" / "firewall.jsonl"))
HOST = os.environ.get("FIREWALL_HOST", "127.0.0.1")
PORT = int(os.environ.get("FIREWALL_PORT", "3128"))

CONNECT_TIMEOUT = 10  # giây, mở kết nối tới đích
IDLE_TIMEOUT = 300  # giây không có dữ liệu thì đóng kết nối
HOP_HEADERS = {"connection", "keep-alive", "proxy-connection", "proxy-authorization",
               "proxy-authenticate", "te", "trailer", "upgrade", "host"}
HTTP_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
LABEL = re.compile(r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?")


class RulesError(ValueError):
    pass


class Blocked(Exception):
    """Đích bị chặn sau khi phân giải tên (IP nội bộ). args[0] là luật."""


# ---------- luật ----------

def normalize_domain(name: str) -> str:
    return name.strip().lower().removeprefix("*.").strip(".")


def valid_hostname(host: str) -> bool:
    labels = host.split(".")
    return (0 < len(host) <= 253 and all(LABEL.fullmatch(lb) for lb in labels)
            and not labels[-1].isdigit())


def is_ip_literal(host: str) -> bool:
    """Địa chỉ IP, kể cả các dạng viết tắt mà resolver vẫn nhận (127.1, 2130706433, 0x7f.0.0.1)."""
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    try:
        socket.inet_aton(host)
        return True
    except OSError:
        return False


def parse_rules(raw) -> dict:
    if not isinstance(raw, dict):
        raise RulesError("rules.json phải là một object")
    default = raw.get("default", "allow")
    if default not in ("allow", "deny"):
        raise RulesError('default phải là "allow" hoặc "deny"')
    ports = raw.get("allowed_ports", [80, 443])
    if not isinstance(ports, list) or not all(type(p) is int and 0 < p < 65536 for p in ports):
        raise RulesError("allowed_ports phải là danh sách số cổng")
    entries = []
    for action in ("block", "allow"):
        groups = raw.get(action, {})
        if not isinstance(groups, dict):
            raise RulesError(f"{action} phải là object: tên nhóm -> danh sách tên miền")
        for group, domains in groups.items():
            if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
                raise RulesError(f"{action}.{group} phải là danh sách tên miền")
            for d in domains:
                name = normalize_domain(d)
                if not valid_hostname(name) or is_ip_literal(name):
                    raise RulesError(f"tên miền không hợp lệ trong {action}.{group}: {d!r}")
                entries.append((name, action, group))
    internal = {}
    groups = raw.get("internal", {})
    if not isinstance(groups, dict):
        raise RulesError("internal phải là object: tên nhóm -> danh sách host:port")
    for group, targets in groups.items():
        if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
            raise RulesError(f"internal.{group} phải là danh sách host:port")
        for t in targets:
            try:
                if any(c in t for c in "/?#"):
                    raise ValueError(t)
                host, port = split_authority(t.strip(), None)
            except ValueError:
                raise RulesError(f"đích không hợp lệ trong internal.{group}: {t!r} (cần host:port)") from None
            internal[(host, port)] = group
    return {
        "default": default,
        "ports": frozenset(ports),
        "block_ip_literals": raw.get("block_ip_literals", True) is not False,
        "block_private_networks": raw.get("block_private_networks", True) is not False,
        "entries": entries,
        "internal": internal,
    }


_rules_lock = Lock()
_rules_cache: dict = {"key": None, "rules": None}


def load_rules() -> dict:
    """Đọc lại rules.json khi file đổi. Lỗi thì raise (người gọi chặn kết nối), không giữ luật cũ."""
    st = RULES_FILE.stat()
    key = (str(RULES_FILE), st.st_ino, st.st_mtime_ns, st.st_size)
    with _rules_lock:
        if _rules_cache["key"] != key:
            _rules_cache["key"] = None
            _rules_cache["rules"] = parse_rules(json.loads(RULES_FILE.read_text(encoding="utf-8")))
            _rules_cache["key"] = key
        return _rules_cache["rules"]


def decide(rules: dict, host: str, port: int) -> tuple[bool, str]:
    """(cho phép?, luật đã áp). Chỉ xét tên và cổng; IP nội bộ được xét sau khi phân giải."""
    group = rules["internal"].get((host, port))
    if group is not None:
        return True, f"internal:{group}:{host}:{port}"
    if port not in rules["ports"]:
        return False, f"port:{port}"
    if is_ip_literal(host):
        if rules["block_ip_literals"]:
            return False, "ip_literal"
        return rules["default"] == "allow", f"default:{rules['default']}"
    best = None
    for domain, action, group in rules["entries"]:
        if host == domain or host.endswith("." + domain):
            score = (len(domain), action == "block")
            if best is None or score > best[0]:
                best = (score, action, group, domain)
    if best:
        _, action, group, domain = best
        return action == "allow", f"{action}:{group}:{domain}"
    return rules["default"] == "allow", f"default:{rules['default']}"


def split_authority(authority: str, default_port: int | None) -> tuple[str, int]:
    """'host:port' -> (host chữ thường, không dấu chấm cuối, port). Sai định dạng -> ValueError."""
    if "@" in authority or not authority:
        raise ValueError(authority)
    parts = urlsplit("//" + authority)
    host = (parts.hostname or "").rstrip(".")
    port = parts.port if parts.port is not None else default_port
    if port is None or not (valid_hostname(host) or is_ip_literal(host)):
        raise ValueError(authority)
    return host, port


def resolve(host: str, port: int, rules: dict, internal: bool = False) -> list[tuple[str, int]]:
    """Địa chỉ để nối tới. internal: đích trong luật internal, được phép là IP nội bộ."""
    addrs = []
    for *_, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(sockaddr[0].split("%")[0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if rules["block_private_networks"] and not internal and not ip.is_global:
            raise Blocked(f"private:{ip}")
        addrs.append((sockaddr[0], sockaddr[1]))
    return addrs


# ---------- log ----------

_log_lock = Lock()
_names: dict[str, tuple[float, str | None]] = {}


def client_name(ip: str) -> str | None:
    """Tên máy gửi qua reverse DNS (Docker: tên container). Cache 60 giây vì IP được cấp lại."""
    hit = _names.get(ip)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    try:
        name = socket.gethostbyaddr(ip)[0].split(".")[0]
    except OSError:
        name = None
    _names[ip] = (time.monotonic(), name)
    return name


def log_event(entry: dict) -> None:
    entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    with _log_lock:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    who = entry.get("client_host") or entry.get("client")
    print(f"[firewall] {entry['action']:<7} {who:<28} {entry['method']:<7} "
          f"{entry['host']}:{entry['port']}  {entry['rule']}", flush=True)


# ---------- chuyển dữ liệu ----------

def relay(a: socket.socket, b: socket.socket) -> None:
    """Chép hai chiều cho tới khi cả hai đầu đóng, hoặc IDLE_TIMEOUT giây không có gì."""
    peer = {a: b, b: a}
    reading = [a, b]
    for s in reading:
        s.settimeout(None)
    while reading:
        ready, _, _ = select(reading, [], [], IDLE_TIMEOUT)
        if not ready:
            return
        for s in ready:
            try:
                data = s.recv(65536)
            except OSError:
                return
            if not data:
                reading.remove(s)
                with suppress(OSError):
                    peer[s].shutdown(socket.SHUT_WR)
                continue
            try:
                peer[s].sendall(data)
            except OSError:
                return


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    # Không đệm đầu đọc: byte nào client gửi ngay sau header CONNECT vẫn nằm trong socket
    # và được chuyển nguyên vào tunnel.
    rbufsize = 0
    server_version = "dept-firewall"

    def log_message(self, fmt, *args):  # đã có log JSON
        pass

    def event(self, host: str, port: int | None, action: str, rule: str) -> None:
        ip = self.client_address[0]
        log_event({"client": ip, "client_host": client_name(ip), "method": self.command,
                   "host": host, "port": port, "action": action, "rule": rule})

    def reply(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.close_connection = True

    def deny(self, host: str, port: int | None, rule: str, status: int = 403) -> None:
        self.event(host, port, "blocked", rule)
        target = f"{host}:{port}" if port else host
        self.reply(status, f"Firewall công ty chặn {target} (luật: {rule}).\n"
                           "Cần mở trang này thì liên hệ phòng IT.\n")

    def fail(self, host: str, port: int, rule: str, text: str) -> None:
        self.event(host, port, "error", rule)
        self.reply(502, text + "\n")

    def open_upstream(self, host: str, port: int) -> socket.socket | None:
        """Xét luật, phân giải, mở kết nối. Bị chặn / lỗi thì đã trả lời client và trả về None."""
        try:
            rules = load_rules()
            allowed, rule = decide(rules, host, port)
        except Exception as e:  # thiếu file, JSON hỏng, luật sai: chặn tất cả
            self.deny(host, port, f"rules_error: {e}")
            return None
        if not allowed:
            self.deny(host, port, rule)
            return None
        try:
            addrs = resolve(host, port, rules, internal=rule.startswith("internal:"))
        except Blocked as e:
            self.deny(host, port, e.args[0])
            return None
        except (OSError, UnicodeError):
            self.fail(host, port, "dns", f"Firewall không phân giải được {host}.")
            return None
        for addr in addrs:
            try:
                sock = socket.create_connection(addr, timeout=CONNECT_TIMEOUT)
                break
            except OSError:
                continue
        else:
            self.fail(host, port, "connect", f"Firewall không kết nối được {host}:{port}.")
            return None
        self.event(host, port, "allowed", rule)
        return sock

    def do_CONNECT(self):
        try:
            host, port = split_authority(self.path, None)
        except ValueError:
            return self.deny(self.path[:200], None, "invalid_host", status=400)
        upstream = self.open_upstream(host, port)
        if upstream is None:
            return
        with upstream:
            self.send_response(200, "Connection Established")
            self.end_headers()
            relay(self.connection, upstream)
        self.close_connection = True

    def forward_http(self):
        if self.path.startswith("/"):
            if self.path == "/healthz" and self.command in ("GET", "HEAD"):
                return self.reply(200, "ok\n")
            return self.reply(400, "Đây là firewall của công ty: đặt địa chỉ này làm "
                                   "HTTP_PROXY / HTTPS_PROXY, không gọi trực tiếp.\n")
        url = urlsplit(self.path)
        if url.scheme != "http":
            return self.reply(400, "Firewall chỉ chuyển tiếp http://; https:// đi qua CONNECT.\n")
        try:
            host, port = split_authority(url.netloc, 80)
        except ValueError:
            return self.deny(url.netloc[:200], None, "invalid_host", status=400)
        if "Transfer-Encoding" in self.headers:
            return self.reply(411, "Firewall cần Content-Length cho body.\n")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length < 0:
                raise ValueError
        except ValueError:
            return self.reply(400, "Content-Length không hợp lệ.\n")
        upstream = self.open_upstream(host, port)
        if upstream is None:
            return
        with upstream:
            drop = HOP_HEADERS | {t.strip().lower() for t in self.headers.get("Connection", "").split(",")}
            lines = [f"{self.command} {url.path or '/'}{'?' + url.query if url.query else ''} HTTP/1.1",
                     f"Host: {url.netloc}"]
            lines += [f"{k}: {v}" for k, v in self.headers.items() if k.lower() not in drop]
            lines.append("Connection: close")
            try:
                upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
                while length:
                    chunk = self.rfile.read(min(65536, length))
                    if not chunk:
                        break
                    upstream.sendall(chunk)
                    length -= len(chunk)
            except OSError:
                return
            relay(self.connection, upstream)
        self.close_connection = True


for _m in HTTP_METHODS:
    setattr(Handler, f"do_{_m}", Handler.forward_http)


def main():
    try:
        rules = load_rules()
        groups = sorted({f"{a}:{g}" for _, a, g in rules["entries"]})
        internal = sorted(f"{h}:{p}" for h, p in rules["internal"])
        print(f"[firewall] default={rules['default']} ports={sorted(rules['ports'])} "
              f"{len(rules['entries'])} tên miền trong {', '.join(groups) or '(không có nhóm)'}; "
              f"nội bộ: {', '.join(internal) or '(không có)'}", flush=True)
    except Exception as e:
        print(f"[firewall] {RULES_FILE} lỗi ({e}): đang chặn tất cả cho tới khi sửa xong", flush=True)
    print(f"[firewall] listening on http://{HOST}:{PORT}  log: {LOG_FILE}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
