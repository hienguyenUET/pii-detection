"""Bảng endpoint của proxy tầng mạng: host nào được giải mã HTTPS, request nào phải che / cho qua / chặn.

Là một phần của bộ policy có version (rules/endpoints.json, phần "endpoints"); sửa qua Admin UI hoặc import file.

    {
      "hosts": [{"host": "api.anthropic.com", "unknown": "block", "note": "..."}],
      "endpoints": [{"id": "anthropic-messages", "app": "claude-code", "host": "api.anthropic.com",
                     "method": "POST", "path": "/v1/messages(/count_tokens)?", "action": "mask",
                     "parser": "anthropic_messages", "enabled": true, "note": "..."}]
    }

- hosts: chỉ các host này bị giải mã ("*.example.com" = mọi tên miền con, không gồm example.com). Host khác đi tunnel,
  proxy không đọc được nội dung.
- endpoints: xét theo thứ tự, dòng đầu tiên khớp (host, method, path) thắng. path là regex khớp TOÀN BỘ path (không có
  query). action: mask (che bằng parser), pass (cho qua nguyên văn), block (chặn).
- Request trên host được giải mã mà không khớp dòng nào: không có body -> cho qua; có body -> theo "unknown" của host
  (block mặc định, hoặc pass).
"""
import re
from typing import NamedTuple

try:
    from .parsers import PARSERS
except ImportError:
    from parsers import PARSERS

ACTIONS = ("mask", "pass", "block")
UNKNOWN = ("block", "pass")
METHODS = ("*", "GET", "POST", "PUT", "PATCH", "DELETE")
HOST = re.compile(r"(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
ENDPOINT_ID = re.compile(r"[A-Za-z0-9_.-]{1,60}")
HOST_KEYS = {"host", "unknown", "note"}
ENDPOINT_KEYS = {"id", "app", "host", "method", "path", "action", "parser", "enabled", "note"}


class Host(NamedTuple):
    host: str
    unknown: str


class Endpoint(NamedTuple):
    id: str
    app: str
    host: str
    method: str
    path: re.Pattern
    action: str
    parser: str | None


def host_matches(pattern: str, host: str) -> bool:
    host = host.lower().rstrip(".")
    if pattern.startswith("*."):
        return host.endswith(pattern[1:])
    return host == pattern


class Endpoints(NamedTuple):
    hosts: tuple[Host, ...]
    rules: tuple[Endpoint, ...]

    def host(self, host: str) -> Host | None:
        """Host được giải mã khớp `host`, None nếu không (đi tunnel)."""
        return next((h for h in self.hosts if host_matches(h.host, host)), None)

    def match(self, host: str, method: str, path: str) -> Endpoint | None:
        path = path.split("?", 1)[0]
        for rule in self.rules:
            if (host_matches(rule.host, host) and rule.method in ("*", method.upper())
                    and rule.path.fullmatch(path)):
                return rule
        return None


def _keys(where: str, data: dict, allowed: set) -> None:
    unknown = {k for k in data if not k.startswith("_")} - allowed
    if unknown:
        raise ValueError(f"{where}: khoá lạ {', '.join(sorted(unknown))}")


def _text(where: str, value, required: bool = False, limit: int = 300) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise ValueError(f"{where}: phải là chuỗi{' không rỗng' if required else ''}, tối đa {limit} ký tự")
    return value.strip()


def parse_endpoints(data) -> Endpoints:
    if not isinstance(data, dict):
        raise ValueError("phải là object")
    _keys("endpoints.json", data, {"hosts", "endpoints"})
    if not isinstance(data.get("hosts"), list) or not isinstance(data.get("endpoints"), list):
        raise ValueError("thiếu danh sách 'hosts' / 'endpoints'")
    hosts, seen_hosts = [], set()
    for i, item in enumerate(data["hosts"]):
        where = f"hosts[{i}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where}: phải là object")
        _keys(where, item, HOST_KEYS)
        name = _text(f"{where}.host", item.get("host"), required=True).lower()
        if not HOST.fullmatch(name):
            raise ValueError(f"{where}: host không hợp lệ: {name!r}")
        if name in seen_hosts:
            raise ValueError(f"{where}: host {name} bị trùng")
        seen_hosts.add(name)
        unknown = item.get("unknown", "block")
        if unknown not in UNKNOWN:
            raise ValueError(f"{where}.unknown: chỉ nhận {', '.join(UNKNOWN)}")
        _text(f"{where}.note", item.get("note"))
        hosts.append(Host(name, unknown))
    rules, ids = [], set()
    for i, item in enumerate(data["endpoints"]):
        if not isinstance(item, dict):
            raise ValueError(f"endpoints[{i}]: phải là object")
        endpoint_id = item.get("id")
        if not isinstance(endpoint_id, str) or not ENDPOINT_ID.fullmatch(endpoint_id):
            raise ValueError(f"endpoints[{i}]: id thiếu hoặc có ký tự lạ (A-Z a-z 0-9 _ . -)")
        where = f"endpoint {endpoint_id}"
        if endpoint_id in ids:
            raise ValueError(f"{where}: id bị trùng")
        ids.add(endpoint_id)
        _keys(where, item, ENDPOINT_KEYS)
        if not isinstance(item.get("enabled", True), bool):
            raise ValueError(f"{where}: enabled phải là true / false")
        app = _text(f"{where}.app", item.get("app"), limit=60) or "khác"
        host = _text(f"{where}.host", item.get("host"), required=True).lower()
        if not HOST.fullmatch(host):
            raise ValueError(f"{where}: host không hợp lệ: {host!r}")
        if not any(host_matches(h.host, host.removeprefix("*.")) or h.host == host for h in hosts):
            raise ValueError(f"{where}: host {host} không nằm trong danh sách hosts được giải mã")
        method = item.get("method", "*")
        if method not in METHODS:
            raise ValueError(f"{where}: method chỉ nhận {', '.join(METHODS)}")
        path = _text(f"{where}.path", item.get("path"), required=True, limit=500)
        try:
            regex = re.compile(path)
        except re.error as error:
            raise ValueError(f"{where}: path regex sai ({error})") from None
        action, parser = item.get("action"), item.get("parser")
        if action not in ACTIONS:
            raise ValueError(f"{where}: action chỉ nhận {', '.join(ACTIONS)}")
        if action == "mask" and parser not in PARSERS:
            raise ValueError(f"{where}: action mask cần parser, một trong {', '.join(PARSERS)}")
        if action != "mask" and parser not in (None, ""):
            raise ValueError(f"{where}: chỉ action mask mới có parser")
        _text(f"{where}.note", item.get("note"))
        if item.get("enabled", True):
            rules.append(Endpoint(endpoint_id, app, host, method, regex, action, parser if action == "mask" else None))
    return Endpoints(tuple(hosts), tuple(rules))
