"""Nạp các file rule của detector trong proxy/rules/ (đổi thư mục bằng PROXY_RULES_DIR):

    regex.json       regex che dữ liệu (email, SĐT, mã KH / HĐ, CCCD...), chạy theo thứ tự trong file
    names.json       danh sách từ và trọng số của lớp ứng viên tên người (names.py)
    dictionary.json  từ khoá tự thêm cho lớp dictionary (ngoài DB / CSV theo backend/data/catalog.json)

Mỗi file được đọc lại khi mtime đổi, nên sửa là có hiệu lực ở request kế tiếp. File sai (JSON hỏng, regex
không biên dịch được, thiếu / sai khoá) thì raise ValueError mỗi lần dùng: proxy chặn request (fail closed)
cho tới khi file được sửa, không bao giờ chạy tiếp với bộ rule thiếu.
"""
import json
import os
import re
from pathlib import Path
from threading import Lock
from typing import NamedTuple

RULES_DIR = Path(os.environ.get("PROXY_RULES_DIR", Path(__file__).resolve().parent / "rules"))
LABEL = re.compile(r"[A-Z][A-Z0-9_]{1,40}")
RULE_NAME = re.compile(r"[A-Za-z0-9_.+-]{1,60}")


class Pattern(NamedTuple):
    label: str
    rule: str
    regex: re.Pattern
    check: str | None      # "luhn" hoặc None
    canonical: str | None  # "lower" hoặc None (NFKC)


class Term(NamedTuple):
    label: str
    rule: str
    values: tuple[str, ...]


def _entries(data, key: str, name: str) -> list[dict]:
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        raise ValueError(f"{name}: thiếu danh sách '{key}'")
    entries, rules = [], set()
    for i, entry in enumerate(data[key]):
        where = f"{name} {key}[{i}]"
        if not isinstance(entry, dict):
            raise ValueError(f"{where}: phải là object")
        if not isinstance(entry.get("enabled", True), bool):
            raise ValueError(f"{where}: enabled phải là true / false")
        label, rule = entry.get("label"), entry.get("rule")
        if not isinstance(label, str) or not LABEL.fullmatch(label):
            raise ValueError(f"{where}: label phải là CHỮ_HOA (A-Z, 0-9, _)")
        if not isinstance(rule, str) or not RULE_NAME.fullmatch(rule):
            raise ValueError(f"{where}: rule thiếu hoặc có ký tự lạ")
        if rule in rules:
            raise ValueError(f"{where}: rule '{rule}' bị trùng")
        rules.add(rule)
        if entry.get("enabled", True):
            entries.append(entry)
    return entries


def parse_patterns(data) -> list[Pattern]:
    patterns = []
    for entry in _entries(data, "patterns", "regex.json"):
        where = f"regex.json rule {entry['rule']}"
        check, canonical = entry.get("check"), entry.get("canonical")
        if check not in (None, "luhn"):
            raise ValueError(f"{where}: check chỉ nhận \"luhn\"")
        if canonical not in (None, "lower"):
            raise ValueError(f"{where}: canonical chỉ nhận \"lower\"")
        if not isinstance(entry.get("ignore_case", False), bool):
            raise ValueError(f"{where}: ignore_case phải là true / false")
        if not isinstance(entry.get("pattern"), str) or not entry["pattern"]:
            raise ValueError(f"{where}: thiếu pattern")
        try:
            regex = re.compile(entry["pattern"], re.IGNORECASE if entry.get("ignore_case") else 0)
        except re.error as e:
            raise ValueError(f"{where}: regex sai ({e})") from None
        if regex.search(""):
            raise ValueError(f"{where}: regex khớp cả chuỗi rỗng")
        if regex.groupindex.keys() - {"v"}:
            raise ValueError(f"{where}: chỉ dùng được nhóm có tên (?P<v>...)")
        patterns.append(Pattern(entry["label"], entry["rule"], regex, check, canonical))
    return patterns


def parse_dictionary(data) -> list[Term]:
    terms = []
    for entry in _entries(data, "terms", "dictionary.json"):
        values = entry.get("values")
        if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
            raise ValueError(f"dictionary.json rule {entry['rule']}: values phải là danh sách chuỗi")
        terms.append(Term(entry["label"], entry["rule"], tuple(v.strip() for v in values)))
    return terms


class RuleFile:
    """Một file JSON, parse lại khi mtime đổi. Lỗi cũng được nhớ theo mtime và raise lại mỗi lần get()."""

    def __init__(self, path: Path, parse):
        self.path, self.parse = path, parse
        self._stamp, self._value, self._error = None, None, None
        self._lock = Lock()

    def stamp(self):
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return None
        return st.st_mtime_ns, st.st_size

    def get(self):
        stamp = self.stamp()
        with self._lock:
            if stamp != self._stamp or self._stamp is None:
                try:
                    if stamp is None:
                        raise ValueError(f"không tìm thấy {self.path}")
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                    self._value, self._error = self.parse(data), None
                except (ValueError, OSError) as e:  # JSONDecodeError là ValueError
                    self._value, self._error = None, ValueError(f"{self.path.name}: {e}")
                self._stamp = stamp
            if self._error:
                raise self._error
            return self._value


class RuleSet:
    """Ba file rule của một thư mục. `parse_names` là names.NameRules.from_config (truyền vào để tránh import vòng)."""

    def __init__(self, parse_names, directory: Path = RULES_DIR):
        self.directory = Path(directory)
        self.regex = RuleFile(self.directory / "regex.json", parse_patterns)
        self.names = RuleFile(self.directory / "names.json", parse_names)
        self.dictionary = RuleFile(self.directory / "dictionary.json", parse_dictionary)
