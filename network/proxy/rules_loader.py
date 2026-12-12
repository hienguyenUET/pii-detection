"""Bộ policy masking: kiểm tra và parse, dùng chung cho mọi lớp phát hiện của proxy (dictionary, regex, ứng viên tên,
NER, OCR / VLM trên ảnh). Một bộ gồm bốn phần, mỗi phần là nội dung JSON của một file nguồn:

    policy      policy.json      policy phòng ban (allow / block labels, path, tệp không quét được) và ngưỡng
                                 detection (ner_min_score, ocr_min_score) dùng chung
    regex       regex.json       regex che dữ liệu (email, SĐT, mã KH / HĐ, CCCD...), chạy theo thứ tự trong file
    names       names.json       danh sách từ của lớp ứng viên tên người (names.py)
    dictionary  dictionary.json  từ khoá tự thêm cho lớp dictionary (ngoài CSV theo network/data/catalog.json)
    keys        keys.json        rule theo khoá JSON: thấy khoá là che cả giá trị (keyrules.py). Không bắt buộc: bản sửa
                                 cũ chưa có phần này = không có rule theo khoá
    endpoints   endpoints.json   host được giải mã HTTPS và endpoint phải che / cho qua / chặn (endpoints.py). Không
                                 thuộc bản sửa rule: policy_store giữ riêng (endpoint_config) và ghép vào Snapshot

build_snapshot kiểm tra cả bộ và trả một Snapshot bất biến. Proxy lấy Snapshot từ policy_store (Postgres, đánh số
version, cache trong RAM); FileSource đọc thẳng các file (proxy/policy.json + proxy/rules/, đổi thư mục rule bằng
PROXY_RULES_DIR): là nguồn để import thành version mới, và dùng trong test. Bộ sai (JSON hỏng, regex không biên dịch
được, thiếu / sai khoá) -> ValueError: không bao giờ chạy tiếp với bộ rule thiếu (fail closed).
Mỗi keyword/regex và nhóm names có applies_to = danh sách ner / ocr / vlm; thiếu = dùng chung ba đường quét.
Mỗi keyword (dictionary.json) có action: mask (mặc định khi thiếu) / block (gặp là chặn cả request) / pass (để nguyên,
các lớp sau không che phần chữ này nữa).
"""
import hashlib
import json
import os
import re
from pathlib import Path
from threading import Lock
from typing import NamedTuple

try:
    from .endpoints import Endpoints, parse_endpoints
    from .keyrules import EMPTY as NO_KEY_RULES, KeyRules, parse_key_rules
except ImportError:
    from endpoints import Endpoints, parse_endpoints
    from keyrules import EMPTY as NO_KEY_RULES, KeyRules, parse_key_rules

RULES_DIR = Path(os.environ.get("PROXY_RULES_DIR", Path(__file__).resolve().parent / "rules"))
POLICY_FILE = Path(__file__).resolve().parent / "policy.json"
SECTIONS = {"policy": "policy.json", "regex": "regex.json", "names": "names.json", "dictionary": "dictionary.json",
            "keys": "keys.json", "endpoints": "endpoints.json"}
OPTIONAL = frozenset({"keys"})  # phần thêm sau: bản sửa / version cũ không có vẫn kích hoạt được
RULE_SECTIONS = tuple(section for section in SECTIONS if section != "endpoints")  # phần của một bản sửa rule
DEPARTMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .-]{0,39}")
DEPARTMENT_KEYS = {"allow_labels", "block_labels", "allow_unscanned_files", "allowed_paths"}

# Ngưỡng mặc định; policy.json "detection" ghi đè từng khoá. ner_min_score so với confidence của model NER.
# ocr_min_score: vùng chữ OCR (images/scan.py) có điểm nhận dạng dưới mức này thì ảnh được chuyển cho VLM. 0.9 là giá trị
# tạm, CHƯA có benchmark trên ảnh Việt / Nhật của dự án (xem REPORT-NER-VLM.md).
DETECTION_DEFAULTS = {"ner_min_score": 0.5, "ocr_min_score": 0.9}
LABEL = re.compile(r"[A-Z][A-Z0-9_]{1,40}")
RULE_NAME = re.compile(r"[A-Za-z0-9_.+-]{1,60}")
SOURCES = ("ner", "ocr", "vlm")
TERM_ACTIONS = ("mask", "block", "pass")


def rule_sources(data) -> tuple[str, ...]:
    """Thiếu applies_to = dùng chung; danh sách rỗng / sai tên là lỗi cấu hình."""
    sources = data.get("applies_to", list(SOURCES))
    if (not isinstance(sources, list) or not sources
            or any(not isinstance(s, str) or s not in SOURCES for s in sources)
            or len(set(sources)) != len(sources)):
        raise ValueError("applies_to phải là danh sách không trùng gồm ner, ocr, vlm (ít nhất một)")
    return tuple(sources)


class Pattern(NamedTuple):
    label: str
    rule: str
    regex: re.Pattern
    check: str | None      # "luhn" hoặc None
    canonical: str | None  # "lower" hoặc None (NFKC)
    sources: tuple[str, ...] = SOURCES


class Term(NamedTuple):
    label: str
    rule: str
    values: tuple[str, ...]
    sources: tuple[str, ...] = SOURCES
    action: str = "mask"   # TERM_ACTIONS


def _entries(data, key: str, name: str, disabled: bool = False) -> list[dict]:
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
        rule_sources(entry)
        if disabled or entry.get("enabled", True):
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
        patterns.append(Pattern(entry["label"], entry["rule"], regex, check, canonical, rule_sources(entry)))
    return patterns


def parse_dictionary(data) -> list[Term]:
    terms = []
    for entry in _entries(data, "terms", "dictionary.json"):
        values = entry.get("values")
        if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
            raise ValueError(f"dictionary.json rule {entry['rule']}: values phải là danh sách chuỗi")
        action = entry.get("action", "mask")
        if action not in TERM_ACTIONS:
            raise ValueError(f"dictionary.json rule {entry['rule']}: action chỉ nhận mask / block / pass")
        terms.append(Term(entry["label"], entry["rule"], tuple(v.strip() for v in values), rule_sources(entry), action))
    return terms


def parse_keys(data) -> KeyRules:
    """keys.json: {"rules": [{label, rule, keys, action, enabled, note}]} (keyrules.parse_key_rules)."""
    return parse_key_rules(_entries(data, "rules", "keys.json", disabled=True))


def detection_config(overrides: dict | None) -> dict:
    """Ngưỡng 0..1 đã kiểm tra; giá trị sai -> ValueError (proxy chặn request, không đoán)."""
    config = dict(DETECTION_DEFAULTS)
    if overrides is not None and not isinstance(overrides, dict):
        raise ValueError("policy.json detection phải là object")
    for key, value in (overrides or {}).items():
        if key.startswith("_"):
            continue
        if key not in config or isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f"policy.json detection.{key} không hợp lệ")
        config[key] = float(value)
    return config


def _department(name: str, data) -> None:
    if not isinstance(data, dict):
        raise ValueError(f"{name}: phải là object")
    unknown = {k for k in data if not k.startswith("_")} - DEPARTMENT_KEYS
    if unknown:
        raise ValueError(f"{name}: khoá lạ {', '.join(sorted(unknown))}")
    for key in ("allow_labels", "block_labels"):
        labels = data.get(key, [])
        if not isinstance(labels, list) or not all(isinstance(v, str) and LABEL.fullmatch(v) for v in labels):
            raise ValueError(f"{name}.{key}: phải là danh sách nhãn CHỮ_HOA")
    if not isinstance(data.get("allow_unscanned_files", False), bool):
        raise ValueError(f"{name}.allow_unscanned_files: phải là true / false")
    # allowed_paths: chỉ còn trong version cũ (proxy API key), không còn tác dụng; bảng endpoint thay thế.
    paths = data.get("allowed_paths", [])
    if not isinstance(paths, list) or not all(isinstance(p, str) and p.startswith("/") for p in paths):
        raise ValueError(f"{name}.allowed_paths: phải là danh sách path bắt đầu bằng /")


def parse_policy(data) -> dict:
    """policy.json: {"detection": {...}, "departments": {"HR": {...}}, "default": {...}}. Trả lại chính data."""
    if not isinstance(data, dict):
        raise ValueError("phải là object")
    unknown = {k for k in data if not k.startswith("_")} - {"detection", "departments", "default"}
    if unknown:
        raise ValueError(f"khoá lạ: {', '.join(sorted(unknown))}")
    detection_config(data.get("detection"))
    departments = data.get("departments")
    if not isinstance(departments, dict) or not departments:
        raise ValueError("thiếu departments")
    for name, department in departments.items():
        if not isinstance(name, str) or not DEPARTMENT.fullmatch(name):
            raise ValueError(f"tên phòng ban không hợp lệ: {name!r}")
        _department(f"departments.{name}", department)
    if "default" not in data:
        raise ValueError("thiếu default")
    _department("default", data["default"])
    return data


def content_hash(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                          .encode()).hexdigest()


class Snapshot(NamedTuple):
    """Một bộ policy masking đã kiểm tra, dùng nguyên cho cả một request (chữ và ảnh)."""
    version: int | None   # số bản sửa rule trong policy_store; None = đọc thẳng từ file
    sha256: str
    content: dict         # nội dung gốc từng phần (đúng như đã lưu / đọc)
    policy: dict | None   # None khi nguồn file không có policy.json (test detector)
    patterns: list[Pattern]
    names: object         # names.NameRules
    terms: list[Term]
    endpoints: Endpoints | None = None
    endpoints_revision: int | None = None  # số lần sửa bảng endpoint (policy_store.endpoint_config); None = từ file
    key_rules: KeyRules = NO_KEY_RULES       # rule theo khoá JSON (keys.json); phần không có = không có rule


def build_snapshot(content, parse_names, version: int | None = None, require_policy: bool = True,
                   endpoints_revision: int | None = None) -> Snapshot:
    """Kiểm tra cả bộ; sai ở đâu thì ValueError ghi tên file nguồn của phần đó. `parse_names` là
    names.NameRules.from_config (truyền vào để tránh import vòng)."""
    if not isinstance(content, dict):
        raise ValueError("bộ policy phải là object")
    needed = set(SECTIONS) - OPTIONAL if require_policy else set(SECTIONS) - OPTIONAL - {"policy"}
    missing, unknown = needed - set(content), set(content) - set(SECTIONS)
    if missing or unknown:
        raise ValueError(f"bộ policy thiếu {sorted(missing)} / thừa {sorted(unknown)}")
    parsed = {}
    for section, parse in (("policy", parse_policy), ("regex", parse_patterns), ("names", parse_names),
                           ("dictionary", parse_dictionary), ("keys", parse_keys), ("endpoints", parse_endpoints)):
        if section not in content:
            parsed[section] = None
            continue
        try:
            parsed[section] = parse(content[section])
        except ValueError as e:
            raise ValueError(f"{SECTIONS[section]}: {e}") from None
    return Snapshot(version, content_hash(content), content, parsed["policy"], parsed["regex"], parsed["names"],
                    parsed["dictionary"], parsed["endpoints"], endpoints_revision, parsed["keys"] or NO_KEY_RULES)


def read_files(rules_dir: Path = RULES_DIR, policy_file: Path | None = POLICY_FILE) -> dict:
    """Nội dung các file nguồn thành một bộ (để import thành version mới). Thiếu / hỏng file -> ValueError."""
    files = {section: Path(rules_dir) / name for section, name in SECTIONS.items() if section != "policy"}
    if policy_file is not None:
        files["policy"] = Path(policy_file)
    content = {}
    for section, path in files.items():
        try:
            content[section] = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if section in OPTIONAL:
                continue
            raise ValueError(f"không tìm thấy {path}") from None
        except (ValueError, OSError) as e:  # JSONDecodeError là ValueError
            raise ValueError(f"{path.name}: {e}") from None
    return content


class FileSource:
    """Bộ policy đọc thẳng từ file, đọc lại khi mtime / cỡ của file nào đổi. Lỗi được nhớ theo mtime và raise lại
    mỗi lần current() (chặn mọi request cho tới khi file được sửa). policy_file None: chỉ ba file rule."""

    def __init__(self, parse_names, rules_dir: Path = RULES_DIR, policy_file: Path | None = None):
        self.parse_names, self.rules_dir, self.policy_file = parse_names, Path(rules_dir), policy_file
        self._stamp, self._value, self._error = None, None, None
        self._lock = Lock()

    def _stamps(self):
        paths = [self.rules_dir / name for section, name in SECTIONS.items() if section != "policy"]
        if self.policy_file is not None:
            paths.append(Path(self.policy_file))
        out = []
        for path in paths:
            try:
                st = path.stat()
                out.append((str(path), st.st_mtime_ns, st.st_size))
            except FileNotFoundError:
                out.append((str(path), None, None))
        return tuple(out)

    def current(self) -> Snapshot:
        stamp = self._stamps()
        with self._lock:
            if stamp != self._stamp:
                try:
                    content = read_files(self.rules_dir, self.policy_file)
                    self._value = build_snapshot(content, self.parse_names,
                                                 require_policy=self.policy_file is not None)
                    self._error = None
                except ValueError as e:
                    self._value, self._error = None, e
                self._stamp = stamp
            if self._error:
                raise self._error
            return self._value
