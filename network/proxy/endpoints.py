"""Bảng endpoint của proxy tầng mạng: host nào được giải mã HTTPS, request nào phải che / cho qua / chặn.

Là một phần của bộ policy có version (rules/endpoints.json, phần "endpoints"); sửa qua Admin UI hoặc import file.

    {
      "hosts": [{"host": "api.anthropic.com", "unknown": "block", "note": "..."}],
      "endpoints": [{"id": "anthropic-messages", "app": "claude-code", "host": "api.anthropic.com",
                     "method": "POST", "path": "/v1/messages(/count_tokens)?", "action": "mask",
                     "parser": "anthropic_messages", "enabled": true, "note": "..."}]
    }

Thiết kế: docs/design/2026-12-11-endpoint-exceptions-traces-traffic.md.

- hosts = endpoint (cha): chỉ các host này bị giải mã ("*.example.com" = mọi tên miền con, không gồm example.com).
  Host khác đi tunnel, proxy không đọc được nội dung. action của host: pass (mặc định) / block / mask áp
  dụng cho mọi request trên host không khớp sub-endpoint nào.
- endpoints = sub-endpoint (method + path của một host), ƯU TIÊN hơn host: host block nhưng sub-endpoint pass thì
  request khớp sub-endpoint được cho qua. Giữa các sub-endpoint, dòng đầu tiên khớp (host, method, path) thắng. path
  là regex khớp TOÀN BỘ path (không có query). action: pass / block / mask (quét mọi chuỗi trong body; "parser" chỉ
  còn ở version cũ, chọn kiểu lỗi).
- Khoá "unknown" của host ở version cũ được kiểm tra rồi bỏ qua.
- parsers (docs/design/2026-12-11-configurable-parsers.md): danh sách parser prompt admin khai báo; dòng host /
  sub-endpoint gán nhiều parser qua "parsers": [id...] (chỉ có tác dụng với action mask). Bảng cũ chưa có khoá
  "parsers" được upgrade() khi đọc: thêm parser có sẵn, gán cho sub-endpoint mask theo path như trước.
- restore (docs/design/2026-12-13-restore-placeholders.md): true = trả lại giá trị gốc trong phản hồi; thiếu = tắt,
  chỉ có tác dụng với action mask.
"""
import copy
import re
from typing import NamedTuple

try:
    from .parsers import DEFAULT_PARSERS, PARSERS, parse_parsers, seed_parsers
except ImportError:
    from parsers import DEFAULT_PARSERS, PARSERS, parse_parsers, seed_parsers

ACTIONS = ("mask", "pass", "block")
UNKNOWN = ("block", "pass")  # khoá cũ của host, chỉ còn kiểm tra giá trị
METHODS = ("*", "GET", "POST", "PUT", "PATCH", "DELETE")
HOST = re.compile(r"(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
ENDPOINT_ID = re.compile(r"[A-Za-z0-9_.-]{1,60}")
HOST_KEYS = {"host", "action", "parser", "parsers", "unknown", "note", "restore"}
ENDPOINT_KEYS = {"id", "app", "host", "method", "path", "action", "parser", "parsers", "enabled", "note", "restore"}
MAX_ROW_PARSERS = 10


class Host(NamedTuple):
    host: str
    action: str = "pass"
    parser: str | None = None  # khoá cũ: chỉ chọn kiểu lỗi
    parsers: tuple = ()        # parsers.Parser gán cho host (dùng khi action mask)
    restore: bool = False      # trả lại giá trị gốc trong phản hồi (chỉ có tác dụng khi action mask)


class Endpoint(NamedTuple):
    id: str
    app: str
    host: str
    method: str
    path: re.Pattern
    action: str
    parser: str | None
    sub: bool = True  # False: hành động chung của host (endpoint cha), chỉ dùng khi không khớp sub-endpoint nào
    parsers: tuple = ()  # parsers.Parser: gộp phần prompt của mọi parser dùng được (pipeline)
    restore: bool = False  # trả lại giá trị gốc trong phản hồi (docs/design/2026-12-13-restore-placeholders.md)


ANY_PATH = re.compile(".*", re.S)


def host_matches(pattern: str, host: str) -> bool:
    host = host.lower().rstrip(".")
    if pattern.startswith("*."):
        return host.endswith(pattern[1:])
    return host == pattern


class Endpoints(NamedTuple):
    hosts: tuple[Host, ...]
    rules: tuple[Endpoint, ...]
    parsers: tuple = ()  # mọi parser khai báo (kể cả chưa gán)

    def host(self, host: str) -> Host | None:
        """Host được giải mã khớp `host`, None nếu không (đi tunnel)."""
        return next((h for h in self.hosts if host_matches(h.host, host)), None)

    def match(self, host: str, method: str, path: str) -> Endpoint | None:
        """Sub-endpoint khớp đầu tiên; không có thì hành động của host (cha) nếu khác pass; None = cho qua."""
        path = path.split("?", 1)[0]
        for rule in self.rules:
            if (host_matches(rule.host, host) and rule.method in ("*", method.upper())
                    and rule.path.fullmatch(path)):
                return rule
        parent = self.host(host)
        if parent is None or parent.action == "pass":
            return None
        return Endpoint(parent.host, "", parent.host, "*", ANY_PATH, parent.action, parent.parser, sub=False,
                        parsers=parent.parsers, restore=parent.restore)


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


def _action(where: str, action, parser) -> tuple[str, str | None]:
    if action not in ACTIONS:
        raise ValueError(f"{where}: action chỉ nhận {', '.join(ACTIONS)}")
    # parser chỉ còn ở version cũ (chọn kiểu lỗi); mask quét mọi chuỗi trong body, không cần parser.
    if parser in (None, ""):
        return action, None
    if action != "mask":
        raise ValueError(f"{where}: chỉ action mask mới có parser")
    if parser not in PARSERS:
        raise ValueError(f"{where}: parser chỉ nhận {', '.join(PARSERS)} (khoá cũ, có thể bỏ)")
    return action, parser


def _restore(where: str, item: dict) -> bool:
    """Khoá "restore": true / false, thiếu = tắt. Chỉ có tác dụng với action mask (dòng khác giữ giá trị, bỏ qua)."""
    value = item.get("restore", False)
    if not isinstance(value, bool):
        raise ValueError(f"{where}.restore: phải là true / false")
    return value and item.get("action", "pass") == "mask"


def upgrade(data):
    """Bảng cũ chưa có khoá "parsers": thêm parser có sẵn và gán cho sub-endpoint mask chưa có "parsers" theo path
    (như cách tự chọn theo path trước đây). Trả bản sao, không sửa `data`; bảng đã có "parsers" giữ nguyên."""
    if not isinstance(data, dict) or "parsers" in data:
        return data
    data = copy.deepcopy(data)
    data["parsers"] = copy.deepcopy(DEFAULT_PARSERS)
    for item in data.get("endpoints") or ():
        if isinstance(item, dict) and item.get("action") == "mask" and "parsers" not in item:
            found = seed_parsers(str(item.get("path") or ""))
            if found:
                item["parsers"] = found
    return data


def _row_parsers(where: str, value, known: dict) -> tuple:
    """Danh sách id parser của một dòng -> các Parser; id không có trong danh sách parser -> ValueError."""
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > MAX_ROW_PARSERS:
        raise ValueError(f"{where}.parsers: phải là danh sách id, tối đa {MAX_ROW_PARSERS}")
    if len(set(map(str, value))) != len(value):
        raise ValueError(f"{where}.parsers: id bị trùng")
    missing = [str(v) for v in value if not isinstance(v, str) or v not in known]
    if missing:
        raise ValueError(f"{where}.parsers: không có parser {', '.join(missing)}")
    return tuple(known[v] for v in value)


def parse_endpoints(data) -> Endpoints:
    if not isinstance(data, dict):
        raise ValueError("phải là object")
    data = upgrade(data)
    _keys("endpoints.json", data, {"hosts", "endpoints", "parsers"})
    if not isinstance(data.get("hosts"), list) or not isinstance(data.get("endpoints"), list):
        raise ValueError("thiếu danh sách 'hosts' / 'endpoints'")
    known = parse_parsers(data["parsers"])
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
        if item.get("unknown", "block") not in UNKNOWN:  # khoá cũ, không còn tác dụng
            raise ValueError(f"{where}.unknown: chỉ nhận {', '.join(UNKNOWN)}")
        action, parser = _action(where, item.get("action", "pass"), item.get("parser"))
        _text(f"{where}.note", item.get("note"))
        hosts.append(Host(name, action, parser, _row_parsers(where, item.get("parsers"), known),
                          _restore(where, item)))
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
        action, parser = _action(where, item.get("action"), item.get("parser"))
        _text(f"{where}.note", item.get("note"))
        if item.get("enabled", True):
            rules.append(Endpoint(endpoint_id, app, host, method, regex, action, parser,
                                  parsers=_row_parsers(where, item.get("parsers"), known), restore=_restore(where, item)))
        else:
            _row_parsers(where, item.get("parsers"), known)
            _restore(where, item)
    return Endpoints(tuple(hosts), tuple(rules), tuple(known.values()))
