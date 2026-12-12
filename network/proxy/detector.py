#!/usr/bin/env python3
"""Phát hiện và che dữ liệu nhạy cảm (Việt + Nhật) trong request gửi lên Claude / OpenAI.

Rule che (regex.json lớp 2, names.json lớp 3, dictionary.json từ khoá tự thêm cho lớp 1, cùng policy.json) là một bộ
policy có version (rules_loader.Snapshot), lấy một lần cho cả request: proxy lấy từ policy_store (Postgres), test và
chạy tay lấy thẳng từ proxy/rules/ (rules_loader.FileSource). Bộ sai -> chặn request.

Bản ghi khách hàng cho lớp 1: file <bảng>.csv trong network/data/ (CsvRecords), hoặc PROXY_DATA_DIR.

Các lớp phát hiện:
  1. Dictionary: mọi giá trị ở cột nhạy cảm (theo data/catalog.json) của bản ghi khách hàng / hợp đồng,
     cùng từ khoá trong rules/dictionary.json, kèm các biến thể:
       - tiếng Việt không dấu, không phân biệt hoa thường
       - tên Nhật viết liền / cách bằng dấu cách full-width, romaji đảo họ tên
       - katakana viết bằng hiragana / katakana half-width, tên viết trộn kanji + kana (山田たろう);
         không đổi kanji ra hiragana (xem to_hiragana)
       - số dạng full-width (０９０－…), SĐT dạng quốc tế (+84 / +81), địa chỉ bỏ 〒
       - số tiền 1.250.000.000 / 1,250,000,000
  2. Pattern (rules/regex.json): email, mã khách hàng / mã hợp đồng (KH…, HD….-…), SĐT Việt + Nhật, CCCD,
     My Number / CCCD sau từ khoá, số thẻ (Luhn), MST / 法人番号, số tài khoản sau từ khoá (STK, 口座…),
     mã bưu điện 〒. Không cần giá trị có trong data.
  3. Tên người không cần có trong data (names.py + rules/names.json): rule chung, không chấm điểm. Rule chắc chắn
     (xưng hô / kính ngữ, họ Việt có dấu) -> che; rule dự phòng -> che khi chưa bật NER (fail closed), bật NER
     thì che khi NER cũng trả span tên trùng chỗ đó, kể cả span dưới ner_min_score.
  Rule theo khoá JSON (keyrules.py, rules/keys.json): khoá khớp rule thì che NGUYÊN giá trị thành [label_n] trước khi
     các lớp dưới quét chỗ đó; các lớp dưới vẫn quét mọi chuỗi khác (docs/design/2026-12-11-json-key-rules.md).
  4. NER (service riêng network/ner, client proxy/ner/client.py): chạy trên toàn bộ phần chữ còn lại khi đặt
     PROXY_NER_URL; span có confidence của model đạt ner_min_score thì che (tên người, địa chỉ). Chỉ cho chữ của
     body: session quét chữ đọc từ ảnh (fork(ner=False)) không gọi NER, rule dự phòng ở đó luôn che.
     Có parser prompt (parsers.select_prompts) thì NER chỉ chạy trên phần người dùng gõ; tên / địa chỉ tìm được ở đó
     được che lại ở mọi chỗ khác của request với cùng placeholder (mask_fields, docs/design/2026-12-11-user-prompt-parser.md).
Ngưỡng NER nằm ở "detection" trong policy.json. Mỗi lớp chỉ thấy phần chữ chưa được lớp trước xử lý.

Mỗi lần phát hiện được ghi vào MaskSession.findings: nhãn, phương pháp (dictionary / regex / ner),
rule (bảng.cột hoặc tên regex), placeholder, trường JSON chứa nó. Không ghi giá trị gốc.

Mọi cách viết của cùng một bản ghi được thay bằng cùng một placeholder,
ví dụ 山田 太郎 / Yamada Taro / ヤマダタロウ -> [CUSTOMER_NAME_1].

Chạy thử không cần proxy:
    uv run proxy/detector.py "山田太郎さんの電話は090-4821-3307です"
"""
import csv
import json
import os
import re
import sys
import threading
import time
import unicodedata
from collections import Counter
from pathlib import Path
from typing import NamedTuple

try:
    from . import names
    from .keyrules import DETECTOR_SKIP_KEYS, SKIP_TYPES, norm_key
    from .ner.client import NerClient, NerStats, NerUnavailable, timed  # noqa: F401 (pipeline dùng NerUnavailable)
    from .rules_loader import DETECTION_DEFAULTS, RULES_DIR, SOURCES, FileSource, Snapshot, detection_config
except ImportError:  # chạy trực tiếp (uv run proxy/detector.py) hoặc import từ interceptor (sys.path = proxy/)
    import names
    from keyrules import DETECTOR_SKIP_KEYS, SKIP_TYPES, norm_key
    from ner.client import NerClient, NerStats, NerUnavailable, timed  # noqa: F401
    from rules_loader import DETECTION_DEFAULTS, RULES_DIR, SOURCES, FileSource, Snapshot, detection_config

# Dictionary đọc dữ liệu trong network/data, hoặc PROXY_DATA_DIR; không cần backend.
DATA_DIR = Path(os.environ.get("PROXY_DATA_DIR", Path(__file__).resolve().parents[1] / "data"))

CJK = re.compile(r"[぀-ヿ㐀-鿿ｦ-ﾟ]")  # hiragana, katakana, kanji
# Ranh giới "từ" chỉ xét chữ Latin (kể cả tiếng Việt) và số. Tiếng Nhật viết liền nên
# 山田太郎さん hay Yamada Taroさん vẫn khớp.
EDGE = r"0-9A-Za-zÀ-ɏḀ-ỿ"
FULLWIDTH = str.maketrans("0123456789-", "０１２３４５６７８９－")

KATAKANA = re.compile(r"[ァ-ヶｦ-ﾝ]")
# Katakana -> hiragana: lệch đúng 0x60 code point, một ký tự đổi ra một ký tự (ァ..ヶ -> ぁ..ゖ).
TO_HIRAGANA = {c: c - 0x60 for c in range(ord("ァ"), ord("ヶ") + 1)}


def _halfwidth_table() -> dict[int, str]:
    """Katakana full-width -> half-width (ガ -> ｶﾞ). Dựng ngược từ NFKC vì stdlib không có chiều này."""
    table = {ord("　"): " "}
    for code in range(0xFF66, 0xFF9E):  # ｦ..ﾝ, kể cả ｰ và kana nhỏ ｧ..ｯ
        half = chr(code)
        table.setdefault(ord(unicodedata.normalize("NFKC", half)), half)
        for mark in "ﾞﾟ":  # ｶﾞ -> ガ, ﾊﾟ -> パ, ｳﾞ -> ヴ
            full = unicodedata.normalize("NFKC", half + mark)
            if len(full) == 1:
                table.setdefault(ord(full), half + mark)
    return table


TO_HALFWIDTH = _halfwidth_table()


def to_hiragana(s: str) -> str:
    """ヤマダ タロウ -> やまだ たろう. Chỉ đổi katakana; kanji giữ nguyên.

    Cố ý KHÔNG đổi kanji ra hiragana (cần bộ phân tích hình thái): tên có nhiều cách đọc (中田 なかた/なかだ)
    nên sẽ sót, và câu toàn hiragana mất ranh giới từ nên che nhầm (この前だけど chứa まえだ). Xem README."""
    return s.translate(TO_HIRAGANA)


def mixed_names(values: list[str]) -> set[str]:
    """Tên Nhật viết trộn kanji / katakana / hiragana: 山田たろう, やまだ太郎, ヤマダ太郎...

    `values` là các cách viết của cùng một tên trong một bản ghi (full_name 山田 太郎, name_kana ヤマダ タロウ),
    họ và tên cách nhau bằng dấu cách theo cùng thứ tự. Ghép chéo từng phần giữa các dạng."""
    split = [v.split() for v in values if CJK.search(v)]
    split = [parts for parts in split if len(parts) == 2]
    if len(split) < 2:
        return set()
    family, given = set(), set()
    for f, g in split:
        family |= {f, to_hiragana(f)}
        given |= {g, to_hiragana(g)}
    return {f + sep + g for f in family for g in given for sep in ("", " ", "　")}


def unaccent(s: str) -> str:
    """Bỏ dấu tiếng Việt. Không dùng cho chữ Nhật (NFD sẽ biến ダ thành タ)."""
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return unicodedata.normalize("NFC", "".join(c for c in s if unicodedata.category(c) != "Mn"))


def luhn_ok(number: str) -> bool:
    digits = [int(c) for c in number if c.isdigit()]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def variants(value: str, label: str) -> set[str]:
    out = {value}
    if CJK.search(value):
        if " " in value:  # 山田 太郎 -> 山田太郎, 山田　太郎
            out |= {value.replace(" ", ""), value.replace(" ", "　")}
        if value.startswith("〒"):  # địa chỉ không kèm mã bưu điện
            out.add(re.sub(r"^〒\s?\d{3}-\d{4}\s*", "", value))
        if KATAKANA.search(value):
            out |= {v.translate(TO_HALFWIDTH) for v in out}  # ﾔﾏﾀﾞ ﾀﾛｳ
            out |= {to_hiragana(v) for v in out}  # やまだ たろう
    else:
        out.add(unaccent(value))
        if label == "CUSTOMER_NAME" and value.count(" ") == 1:  # Yamada Taro <-> Taro Yamada
            out.add(" ".join(reversed(value.split(" "))))
    if label == "CONTRACT_VALUE" and value.isdigit():
        n = int(value)
        out |= {f"{n:,}", f"{n:,}".replace(",", ".")}
    if label == "PHONE" and value.startswith("0"):
        digits = re.sub(r"\D", "", value)
        out |= {digits, "+84" + digits[1:], "84" + digits[1:], "+81" + digits[1:],
                "+81-" + value[1:], "+81 " + value[1:]}
    out |= {v.translate(FULLWIDTH) for v in list(out) if any(c.isdigit() for c in v)}
    return {v for v in out if len(v) >= 2}


ACTION_RANK = {"pass": 0, "mask": 1, "block": 2}


class Dictionary(NamedTuple):
    """Từ điển đã dựng cho một bộ data + một version policy: biến thể -> (bản ghi, nhãn, bảng.cột, action), và regex
    gộp. action của keyword dictionary.json (mask / block / pass); bản ghi CSV luôn mask."""
    lookup: dict
    regex: "re.Pattern | None"


class CsvRecords:
    """Bản ghi CSV cho dictionary; stamp() đổi khi file đổi để dựng lại từ điển."""

    def __init__(self, data_dir: Path = DATA_DIR):
        self.data_dir = data_dir

    def stamp(self):
        return tuple((p.name, p.stat().st_mtime_ns) for p in sorted(self.data_dir.glob("*.csv")))

    def rows(self, table: str, cols: list[str]):
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", table):
            raise ValueError(f"catalog.json: tên bảng không hợp lệ: {table!r}")
        path = self.data_dir / f"{table}.csv"
        with path.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            missing = set(cols) - set(reader.fieldnames or ())
            if missing:
                raise ValueError(f"{path.name}: thiếu cột {', '.join(sorted(missing))}")
            yield from reader


class Detector:
    """Nạp từ điển giá trị nhạy cảm, dựng lại khi bản ghi / catalog đổi hoặc bộ policy (dictionary.json) đổi version.

    `source` cho bộ policy hiện hành (current() -> Snapshot): policy_store.PolicyStore trong proxy; mặc định đọc thẳng
    các file rule trong rules_dir (không có policy.json). `records` cho bản ghi (stamp(), rows()): proxy dùng
    nguồn riêng nếu được truyền vào, mặc định CsvRecords(data_dir). catalog.json luôn đọc từ data_dir."""

    def __init__(self, data_dir: Path = DATA_DIR, rules_dir: Path = RULES_DIR, source=None, records=None):
        self.data_dir = data_dir
        self.source = source or FileSource(names.NameRules.from_config, rules_dir)
        self.records = records or CsvRecords(data_dir)
        self._stamp = None
        self._dictionaries = {}
        self._lock = threading.Lock()

    def snapshot(self) -> Snapshot:
        """Bộ policy hiện hành (đã kiểm tra). Lỗi -> ValueError: proxy chặn request."""
        return self.source.current()

    def dictionary(self, snapshot: Snapshot | None = None, source: str = "ner") -> Dictionary:
        return self.dictionaries(snapshot)[source]

    def dictionaries(self, snapshot: Snapshot | None = None) -> dict[str, Dictionary]:
        """Từ điển cho bộ policy `snapshot` (mặc định: hiện hành). Dựng lại khi data hoặc version đổi; request đang chạy
        giữ cả ba từ điển cũ nên đổi từ chữ sang OCR/VLM không đọc lại CSV giữa chừng."""
        snapshot = snapshot or self.snapshot()
        catalog = self.data_dir / "catalog.json"
        stamp = (catalog.stat().st_mtime_ns if catalog.exists() else None, self.records.stamp(), snapshot.sha256)
        with self._lock:
            if stamp != self._stamp:
                dictionaries = {source: self._build([t for t in snapshot.terms if source in t.sources])
                                for source in SOURCES}
                self._dictionaries, self._stamp = dictionaries, stamp
            return self._dictionaries

    def reload_if_changed(self) -> None:
        self.dictionary()

    def _build(self, terms) -> Dictionary:
        catalog = json.loads((self.data_dir / "catalog.json").read_text(encoding="utf-8"))
        lookup = {}

        def put(key, entry):
            # Cùng một biến thể ở nhiều nơi: block thắng mask, mask thắng pass (pass không làm lọt giá trị phải che).
            old = lookup.get(key)
            if old is None or ACTION_RANK[entry[3]] >= ACTION_RANK[old[3]]:
                lookup[key] = entry

        for term in terms:  # dictionary.json. Bản ghi là số thứ tự, không phải giá trị (trace không chứa giá trị).
            for i, value in enumerate(term.values):
                for v in variants(value, term.label):
                    put(v.lower(), (f"dictionary.json:{term.rule}#{i}", term.label, f"dictionary.json:{term.rule}",
                                    term.action))
        for table, spec in catalog.items():
            if table.startswith("_"):
                continue
            key_col, cols = spec["key"], spec["columns"]
            for row in self.records.rows(table, [key_col, *cols]):
                rec = f"{table}:{row.get(key_col)}"
                jp_names, seen = {}, set()  # cột tên Nhật của bản ghi, để ghép kanji + kana
                for col, label in cols.items():
                    value = str(row.get(col) or "").strip()
                    if len(value) < (2 if CJK.search(value) else 4):
                        continue
                    for v in variants(value, label):
                        put(v.lower(), (rec, label, f"{table}.{col}", "mask"))
                        seen.add(v.lower())
                    if label == "CUSTOMER_NAME" and CJK.search(value):
                        jp_names[col] = value
                if len(jp_names) > 1:
                    rule = f"{table}.{'+'.join(jp_names)}"  # customers.full_name+name_kana
                    for v in mixed_names(list(jp_names.values())):
                        if v.lower() not in seen:
                            put(v.lower(), (rec, "CUSTOMER_NAME", rule, "mask"))
        alts = sorted(lookup, key=len, reverse=True)  # dài trước để không khớp chuỗi con
        regex = re.compile(rf"(?<![{EDGE}])(?:" + "|".join(map(re.escape, alts)) + rf")(?![{EDGE}])",
                           re.IGNORECASE) if alts else None
        return Dictionary(lookup, regex)

    def session(self, allow_labels=(), detection: dict | None = None,
                snapshot: Snapshot | None = None, strict: bool = False) -> "MaskSession":
        """Session che cho một request. Proxy truyền snapshot đã lấy ở đầu request để policy phòng ban, ngưỡng và
        mọi lớp phát hiện (chữ lẫn ảnh) dùng cùng một version. strict: che cả keyword action pass (body lưu trong
        trace của request bị chặn)."""
        snapshot = snapshot or self.snapshot()
        sess = MaskSession(self, set(allow_labels), detection_config(detection), snapshot, self.dictionaries(snapshot))
        sess.strict = strict
        return sess


# Service NER (network/ner). Không đặt PROXY_NER_URL thì tắt.
NER = NerClient.from_env()

# Mỗi kết quả đã xử lý (placeholder hoặc chữ được policy cho gửi) được thay tạm bằng một ký tự Private Use
# (plane 15) trong lúc quét, để lớp sau không quét lại bên trong placeholder hay giá trị đã cho phép.
SENTINEL_BASE, SENTINEL_MAX = 0xF0000, 0xFFFFD
SENTINEL = re.compile("[\U000F0000-\U000FFFFD]")


class MaskSession:
    """Che dữ liệu cho một request. Cùng một bản ghi -> cùng một placeholder."""

    def __init__(self, det: Detector, allow: set[str], detection: dict | None = None,
                 snapshot: Snapshot | None = None, dictionaries: dict[str, Dictionary] | None = None,
                 source: str = "ner"):
        self.det, self.allow = det, allow
        # Bộ policy của cả request lấy một lần: đổi version giữa chừng không làm các trường (chữ, ảnh) lệch nhau.
        self.snapshot = snapshot or det.snapshot()
        self.source = source
        self.dictionaries = dictionaries or det.dictionaries(self.snapshot)
        self.dictionary = self.dictionaries[source]
        self.patterns = [p for p in self.snapshot.patterns if source in p.sources]
        self.name_rules = self.snapshot.names
        self.detection = detection or dict(DETECTION_DEFAULTS)
        self.placeholders: dict[tuple[str, str], str] = {}
        # Trả lại giá trị gốc (docs/design/2026-12-13-restore-placeholders.md): placeholder -> chữ gốc. Chỉ trong bộ
        # nhớ của request; inspector đưa vào kho tạm, không vào trace / log.
        self.originals: dict[str, str] = {}
        # exact: mỗi cách viết một placeholder ("Yamada Taro" và "山田太郎" khác nhau) để trả lại đúng chữ đã gõ.
        self.exact = False
        # Số đã có trong request (placeholder sẵn có, vd. trong block thinking của lượt trước): nhãn -> {số}, bỏ qua
        # khi cấp số mới để phản hồi nhắc placeholder cũ không bị đổi nhầm.
        self.reserved: dict[str, set[int]] = {}
        self.masked = Counter()   # nhãn -> số lần đã che
        self.allowed = Counter()  # nhãn -> số lần phát hiện nhưng policy cho phép gửi
        # Keyword có action block đã gặp (dictionary.json:<rule>): pipeline / images/scan.py chặn cả request.
        self.blocked_rules: set[str] = set()
        # Rule theo khoá: số giá trị đã thay, rule action block đã gặp, nhãn các lớp khác thấy bên trong giá trị đã thay
        # (pipeline xét block_labels trên cả các nhãn này: rule theo khoá không làm mất việc chặn).
        self.key_rules = self.snapshot.key_rules
        self.key_hits = 0
        self.blocked_keys: set[str] = set()
        self.inner_labels: set[str] = set()
        self.strict = False  # True: keyword action pass cũng bị che
        # Ứng viên tên: masked (rule chắc chắn), masked_without_ner (rule dự phòng, chưa bật NER),
        # masked_with_ner (rule dự phòng, NER cũng thấy tên ở đó, điểm bao nhiêu cũng được),
        # rejected_by_ner (rule dự phòng, NER không thấy tên: không che).
        self.name_stats = Counter()
        # False: không gọi NER (chữ đọc từ ảnh), như khi chưa bật NER. NER (biến của module) đọc lúc quét để test
        # thay được client.
        self.use_ner = True
        # False: đang quét phần ngoài prompt (mask_fields có prompts), không gọi NER.
        self._ner_here = True
        # Giá trị tên / NER đã che trong phần prompt: chữ gốc -> nhãn. Chỉ trong bộ nhớ của request; dùng để che lại
        # đúng các giá trị đó ở phần ngoài prompt và chữ đọc từ ảnh (phân biệt hoa thường, xem _learn).
        self._learned: dict[str, str] = {}
        self._learned_regex = None
        self._learning = False
        self._prompts: frozenset[str] = frozenset()
        self._full_names: set[str] = set()  # tên người nhiều từ đã gặp trong request (chữ thường)
        self.ner_stats = NerStats()
        # (nhãn, bản ghi, phương pháp, rule) -> một dòng cho trace. Không chứa giá trị gốc.
        self._findings: dict[tuple[str, str, str, str], dict] = {}
        self._field = ""  # trường JSON đang quét, ví dụ messages[2].content[0].text
        # Thời gian và số giá trị tìm được của từng lớp, cộng qua mọi đoạn chữ, theo thứ tự chạy trong _mask
        # (dictionary, regex, ner, names); trace dựng các bước con của span "mask" từ đây.
        self.texts = 0
        self._stages: dict[str, list] = {}  # lớp -> [giây, số giá trị]
        self._lap_at, self._lap_hits, self._hits = 0.0, 0, 0

    @property
    def stages(self) -> list[tuple[str, float, int]]:
        """[(lớp, giây, số giá trị che / cho phép)] theo thứ tự chạy, cộng qua mọi đoạn chữ của request."""
        return [(name, seconds, hits) for name, (seconds, hits) in self._stages.items()]

    def _lap(self, stage: str | None):
        """Kết thúc lớp đang chạy trên đoạn chữ hiện tại; stage None = bỏ phần thời gian này."""
        now = time.monotonic()
        if stage:
            entry = self._stages.setdefault(stage, [0.0, 0])
            entry[0] += now - self._lap_at
            entry[1] += self._hits - self._lap_hits
        self._lap_at, self._lap_hits = now, self._hits

    @property
    def findings(self) -> list[dict]:
        """Các lần phát hiện theo thứ tự xuất hiện: label, method (dictionary / regex / ner), rule,
        action (masked / allowed), placeholder, record (bảng:khoá, chỉ với dictionary), count, fields."""
        return [dict(f, fields=list(f["fields"])) for f in self._findings.values()]

    def _token(self, label: str, canonical: str, original: str, method: str, rule: str,
               score: float | None = None, allow: bool = False) -> str:
        """Placeholder của một giá trị, hoặc chính giá trị khi được cho gửi (nhãn trong allow_labels, hay keyword
        action pass: allow=True)."""
        self._hits += 1
        allowed = allow or label in self.allow
        if allowed:
            self.allowed[label] += 1
            token = original
        else:
            self.masked[label] += 1
            key = (label, original if self.exact else canonical)
            if key not in self.placeholders:
                used = self.reserved.get(label, set()) | {
                    int(token[len(label) + 2:-1]) for (lb, _), token in self.placeholders.items() if lb == label}
                n = 1
                while n in used:
                    n += 1
                self.placeholders[key] = f"[{label}_{n}]"
                self.originals[self.placeholders[key]] = original
            token = self.placeholders[key]
        finding = self._findings.setdefault((label, canonical, method, rule), {
            "label": label, "method": method, "rule": rule, "action": "allowed" if allowed else "masked",
            "placeholder": None if allowed else token,
            # Khoá bản ghi (customers:KH001) không nhạy cảm; canonical của regex chính là giá trị nên không ghi.
            "record": canonical if method == "dictionary" else None,
            "count": 0, "fields": {}})
        finding["count"] += 1
        if score is not None:  # NER: confidence cao nhất của model, để chỉnh ner_min_score trên trang Traces
            finding["score"] = max(score, finding.get("score") or 0.0)
        if self._field and len(finding["fields"]) < 20:
            finding["fields"][self._field] = None  # dict giữ thứ tự, không trùng
        return token

    # Ô soạn Markdown của web viết email thành an.nguyen\@mail.example (escape để không tự thành link),
    # pattern EMAIL không khớp nữa. Chỉ bỏ "\" trong "\@" nằm giữa hai chữ; escape khác (\" trong JSON, code)
    # giữ nguyên.
    ESCAPED_AT = re.compile(r"(?<=\w)\\@(?=\w)")

    def fork(self, ner: bool = True) -> "MaskSession":
        """Session phụ cho chữ đọc từ ảnh (images/scan.py, gọi với ner=False): dùng chung version, policy, placeholder và
        tên đầy đủ đã gặp (cùng giá trị -> cùng placeholder với phần chữ), nhưng bộ đếm, findings và thời gian từng lớp
        riêng. images/scan.py đếm lại theo số lần xuất hiện trên ảnh (OCR và VLM cùng đọc thấy một chỗ chỉ tính một)
        rồi cộng vào session chính bằng merge(); thời gian trên ảnh vào span "images" của trace, không vào span "mask"."""
        other = self.sibling()
        other.placeholders, other._full_names = self.placeholders, self._full_names
        other.originals, other.exact, other.reserved = self.originals, self.exact, self.reserved
        other.use_ner = self.use_ner and ner
        return other

    def sibling(self) -> "MaskSession":
        """Session mới cùng policy, ngưỡng, từ điển và cờ NER nhưng không chung placeholder (images/scan.py kiểm tra lại
        ảnh đã che)."""
        other = MaskSession(self.det, self.allow, self.detection, self.snapshot, self.dictionaries, self.source)
        other.use_ner, other.strict = self.use_ner, self.strict
        other._learned, other._learned_regex = self._learned, self._learned_regex
        return other

    @property
    def ner_on(self) -> bool:
        return self.source == "ner" and self.use_ner and self._ner_here and NER.enabled

    def set_source(self, source: str) -> None:
        """Đổi bộ rule cho chữ NER / OCR / VLM, giữ nguyên placeholder và findings của request."""
        if source not in SOURCES:
            raise ValueError("nguồn rule không hợp lệ")
        if source != self.source:
            self.dictionary = self.dictionaries[source]
            self.patterns = [p for p in self.snapshot.patterns if source in p.sources]
            self.source = source

    def finding_counts(self) -> dict[tuple, int]:
        """{khoá finding: số lần} để biết một lần quét thêm được những gì."""
        return {key: finding["count"] for key, finding in self._findings.items()}

    def finding_of(self, key: tuple) -> dict:
        return self._findings[key]

    def merge(self, other: "MaskSession", counts: dict[tuple, int]) -> None:
        """Cộng findings của session phụ vào session này, mỗi finding `counts[khoá]` lần (0 = chỉ thêm field)."""
        for key, n in counts.items():
            if n == 0 and key not in self._findings:
                continue
            source = other._findings[key]
            finding = self._findings.setdefault(key, {**source, "count": 0, "fields": {}})
            finding["count"] += n
            for field in source["fields"]:
                if len(finding["fields"]) < 20:
                    finding["fields"][field] = None
            if source.get("score") is not None:
                finding["score"] = max(source["score"], finding.get("score") or 0.0)
            if n:
                (self.allowed if source["action"] == "allowed" else self.masked)[source["label"]] += n

    def scan_text(self, text: str, field: str) -> str:
        """Quét chữ không nằm trong body (chữ đọc từ ảnh, images/scan.py); `field` là chỗ ghi trong findings."""
        self._field = field
        return self.mask_text(text)

    def mask_text(self, text: str) -> str:
        plain = self.ESCAPED_AT.sub("@", text)
        masked = self._mask(plain)
        return text if masked == plain else masked

    def _mask(self, text: str) -> str:
        tokens: list[str] = []
        self.texts += 1
        self._lap(None)

        def protect(token: str) -> str:
            if SENTINEL_BASE + len(tokens) > SENTINEL_MAX:
                raise ValueError("quá nhiều giá trị cần che trong một đoạn chữ")
            tokens.append(token)
            return chr(SENTINEL_BASE + len(tokens) - 1)

        # Ký tự Private Use có sẵn trong chữ gốc: giữ nguyên, coi như đã xử lý.
        text = SENTINEL.sub(lambda m: protect(m.group()), text)
        if self.dictionary.regex:
            def dict_hit(m):
                rec, label, column, action = self.dictionary.lookup[m.group().lower()]
                if action == "block":  # vẫn che: trace của request bị chặn chỉ có bản đã che
                    self.blocked_rules.add(column)
                # pass: giữ nguyên chữ nhưng vẫn bọc ký tự đánh dấu để regex / tên / NER không che bên trong
                return protect(self._token(label, rec, m.group(), "dictionary", column, allow=action == "pass" and not self.strict))
            text = self.dictionary.regex.sub(dict_hit, text)
        self._lap("dictionary")
        for pattern in self.patterns:  # rules/regex.json, theo thứ tự trong file
            has_v = "v" in pattern.regex.groupindex

            def pat_hit(m, pattern=pattern, has_v=has_v):
                raw = m.group("v") if has_v else m.group()
                if pattern.check == "luhn" and not luhn_ok(raw):
                    return m.group()
                canon = raw.lower() if pattern.canonical == "lower" else unicodedata.normalize("NFKC", raw)
                tok = protect(self._token(pattern.label, "pattern:" + re.sub(r"\W", "", canon), raw, "regex",
                                          pattern.rule))
                if not has_v:
                    return tok
                return m.group()[:m.start("v") - m.start()] + tok + m.group()[m.end("v") - m.start():]
            text = pattern.regex.sub(pat_hit, text)
        self._lap("regex")
        text = self._names_and_ner(text, tokens, protect)
        self._lap("names")
        return SENTINEL.sub(lambda m: tokens[ord(m.group()) - SENTINEL_BASE], text)

    def _ner_spans(self, text: str, tokens: list[str]) -> list[tuple[int, int, str, float, str]]:
        """Span NER (start, end, nhãn, điểm, model) trên `text`, bỏ span chạm vào phần đã xử lý.
        Trả cả span dưới ner_min_score: _names_and_ner dùng chúng để xác nhận ứng viên tên dự phòng.

        NER nhận chữ đã thay ký tự đánh dấu bằng placeholder / giá trị được cho phép (đúng như sẽ gửi đi),
        nên vị trí phải đổi ngược về `text`."""
        if not self.ner_on or not any(c.isalpha() for c in SENTINEL.sub("", text)):
            return []
        parts, origin = [], []  # origin[i]: vị trí trong text của ký tự i trong chữ gửi NER, -1 = đã xử lý
        for i, ch in enumerate(text):
            if SENTINEL_BASE <= ord(ch) <= SENTINEL_MAX:
                token = tokens[ord(ch) - SENTINEL_BASE]
                parts.append(token)
                origin.extend([-1] * len(token))
            else:
                parts.append(ch)
                origin.append(i)
        model, found = timed(NER, "".join(parts), self.ner_stats)
        spans = []
        for start, end, label, score in found:
            where = origin[start:end]
            if -1 in where:
                continue
            snapped = names.snap(text, where[0], where[-1] + 1)
            if not snapped:
                continue
            start, end = snapped
            if label == "PERSON_NAME":
                # Chữ Latin viết thường toàn bộ (self, khách hàng...) gần như luôn là nhận nhầm, nhất là trong code.
                # Tên viết thường ("gửi cho hiển") là giới hạn đã biết, NER cũng không bắt được.
                if not names.CJK.search(text, start, end) and not any(c.isupper() for c in text[start:end]):
                    continue
                trimmed = self.name_rules.trim_person(text, start, end)
                if not trimmed:
                    continue
                start, end = trimmed
            spans.append((start, end, label, score, model))
        return spans

    def _names_and_ner(self, text: str, tokens: list[str], protect) -> str:
        """Ứng viên tên (rule, names.py) và span NER, gộp lại rồi che."""
        ner = self._ner_spans(text, tokens)
        self._lap("ner" if self.ner_on else None)
        people = [(s, e) for s, e, label, _, _ in ner if label == "PERSON_NAME"]
        # (start, end, nhãn, phương pháp, rule, confidence của NER hoặc None). Span NER đứng trước để khi trùng
        # khít với ứng viên, phát hiện được ghi theo NER (gộp span bên dưới giữ hit đầu tiên khi dài bằng nhau).
        hits = [(s, e, label, "ner", model, score) for s, e, label, score, model in ner
                if score >= self.detection["ner_min_score"]]
        for c in self.name_rules.candidates(text) if self.source in self.name_rules.sources else ():
            if c.sure:
                hits.append((c.start, c.end, "PERSON_NAME", "regex", c.rule, None))
                self.name_stats["masked"] += 1
            elif not self.ner_on:  # rule dự phòng, không có NER để quyết (tắt, hoặc chữ của ảnh): che (fail closed)
                hits.append((c.start, c.end, "PERSON_NAME", "regex", c.rule, None))
                self.name_stats["masked_without_ner"] += 1
            elif any(s < c.end and c.start < e for s, e in people):
                # Rule dự phòng và NER cùng thấy tên ở đây: che cả ứng viên, kể cả khi confidence của NER dưới
                # ner_min_score (ngưỡng đó dành cho span NER tự tìm, không có rule nào gợi ý).
                hits.append((c.start, c.end, "PERSON_NAME", "regex", c.rule, None))
                self.name_stats["masked_with_ner"] += 1
            else:  # NER không thấy tên nào ở đây: không che
                self.name_stats["rejected_by_ner"] += 1
        if self._learned_regex is not None and not self.ner_on:
            # Ngoài prompt / chữ của ảnh: che lại giá trị đã che trong prompt (cùng khoá -> cùng placeholder).
            for m in self._learned_regex.finditer(text):
                label = self._learned.get(re.sub(r"\s+", " ", m.group()))
                if label:
                    hits.append((m.start(), m.end(), label, "ner", "prompt", None))
        if not hits:
            return text
        # Span chồng nhau gộp thành một (che phần hợp), nhãn / phương pháp theo span dài nhất.
        hits.sort(key=lambda h: (h[0], -h[1]))
        groups = []
        for hit in hits:
            if groups and hit[0] < groups[-1][1]:
                start, end, best = groups[-1]
                groups[-1] = (start, max(end, hit[1]), max(best, hit, key=lambda h: h[1] - h[0]))
            else:
                groups.append((hit[0], hit[1], hit))
        keys = [self._norm(text[start:end]) for start, end, _ in groups]
        if self._learning:
            for start, end, hit in groups:
                self._learn(text[start:end], hit[2])
        self._full_names.update(k for k, (_, _, hit) in zip(keys, groups) if hit[2] == "PERSON_NAME" and " " in k)
        out, pos = [], 0  # trái sang phải, để placeholder được đánh số theo thứ tự xuất hiện
        for key, (start, end, (_, _, label, method, rule, score)) in zip(keys, groups):
            raw = text[start:end]
            if label == "PERSON_NAME" and " " not in key:
                # Tên rút gọn ("Hiển") của đúng một tên đầy đủ trong request ("Nguyễn Chí Hiển"): cùng placeholder.
                full = [name for name in self._full_names if name.rsplit(" ", 1)[-1] == key]
                key = full[0] if len(full) == 1 else key
            canon = ("name:" if label == "PERSON_NAME" else "ner:") + key
            out += [text[pos:start], protect(self._token(label, canon, raw, method, rule, score))]
            pos = end
        return "".join(out) + text[pos:]

    @staticmethod
    def _norm(value: str) -> str:
        return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value).lower())

    RESERVED = re.compile(r"\[([A-Z][A-Z0-9_]*)_(\d{1,6})\]")

    def reserve(self, obj) -> None:
        """Ghi lại số của mọi chuỗi dạng placeholder đã có trong body (kể cả block có chữ ký không quét), để số mới
        không trùng (docs/design/2026-12-13-restore-placeholders.md mục 3.2)."""
        if isinstance(obj, str):
            if "[" in obj:
                for m in self.RESERVED.finditer(obj):
                    self.reserved.setdefault(m.group(1), set()).add(int(m.group(2)))
        elif isinstance(obj, list):
            for item in obj:
                self.reserve(item)
        elif isinstance(obj, dict):
            for value in obj.values():
                self.reserve(value)

    def mask_fields(self, body: dict, fields, prompts=None) -> dict:
        """Che các trường top-level `fields` của body (parsers.text_fields: mọi khoá trừ cấu hình request).

        prompts: đường dẫn phần người dùng gõ (parsers.select_prompts); None = NER trên mọi chuỗi. Có prompts thì quét
        phần prompt trước (có NER) và ghi nhớ giá trị tên / NER đã che, rồi quét phần còn lại không gọi NER: rule tên
        dự phòng luôn che, giá trị đã ghi nhớ được che lại với cùng placeholder."""
        out = dict(body)
        fields = [field for field in fields if field in out and not self.skip_key(field)]
        if prompts is None:
            for field in fields:
                out[field] = self._child(field, out[field], field, None, False, ())
            return out
        self._prompts = prompts
        self._learning = True
        try:
            for field in fields:
                out[field] = self._child(field, out[field], field, "prompt", False, ())
        finally:
            self._learning = False
        self._build_learned()
        self._ner_here = False
        try:
            for field in fields:
                out[field] = self._child(field, out[field], field, "rest", False, ())
        finally:
            self._ner_here = True
        return out

    def _learn(self, raw: str, label: str) -> None:
        """Ghi nhớ một giá trị đã che trong prompt. Bỏ tên Latin một từ ngắn ("An", "Lan"): so khớp ở code / log ngoài
        prompt sẽ che nhầm quá nhiều; tên đầy đủ chứa nó vẫn được ghi nhớ."""
        raw = re.sub(r"\s+", " ", raw.strip())
        if not raw or SENTINEL.search(raw):
            return
        if " " not in raw and not names.CJK.search(raw) and len(raw) < 4:
            return
        self._learned.setdefault(raw, label)

    def _build_learned(self) -> None:
        values = sorted(self._learned, key=len, reverse=True)  # dài trước để không khớp chuỗi con
        self._learned_regex = re.compile(
            rf"(?<![{EDGE}])(?:" + "|".join(r"\s+".join(map(re.escape, v.split(" "))) for v in values)
            + rf")(?![{EDGE}])") if values else None

    def mask_messages_body(self, body: dict) -> dict:
        """Che trong `system` và `messages` của một request Anthropic Messages API."""
        return self.mask_fields(body, ("system", "messages"))

    # Khoá không phải nội dung (id, tên tool, base64 / URL / file) và block có chữ ký: danh sách nằm ở keyrules.py.
    SKIP_KEYS = DETECTOR_SKIP_KEYS
    SKIP_TYPES = SKIP_TYPES

    @classmethod
    def skip_key(cls, key: str) -> bool:
        """Khoá kỹ thuật: SKIP_KEYS và mọi khoá *_id / *Id (uuid, id hội thoại của web AI...)."""
        return key in cls.SKIP_KEYS or key.endswith(("_id", "Id"))

    def _walk(self, obj, path="", scope=None, inside=False, keys=()):
        """scope None: che mọi chuỗi; "prompt": chỉ chuỗi trong phần prompt; "rest": chỉ chuỗi ngoài prompt.
        keys: các khoá (đã chuẩn hoá, không có chỉ số mảng) từ gốc body tới đây, cho rule theo khoá."""
        inside = inside or (scope is not None and path in self._prompts)
        if isinstance(obj, str):
            if scope is not None and inside != (scope == "prompt"):
                return obj
            self._field = path
            return self.mask_text(obj)
        if isinstance(obj, list):
            return [self._walk(x, f"{path}[{i}]", scope, inside, keys) for i, x in enumerate(obj)]
        if isinstance(obj, dict):
            if obj.get("type") in self.SKIP_TYPES:
                return obj
            return {k: self._child(k, v, f"{path}.{k}" if path else k, scope, inside, keys) for k, v in obj.items()}
        return obj

    def _child(self, key: str, value, path: str, scope, inside: bool, keys: tuple):
        """Một khoá của object: khớp rule theo khoá thì che cả giá trị (xét trước khoá kỹ thuật, để chuỗi khoá như
        customer.name che được khoá name); khoá kỹ thuật thì giữ nguyên; còn lại quét bình thường."""
        if self.key_rules:
            keys = keys + (norm_key(key),)
            rule = self.key_rules.match(keys)
            if rule is not None:
                return self._key_value(value, path, scope, inside, rule)
        if self.skip_key(key):
            return value
        return self._walk(value, path, scope, inside, keys)

    def _key_value(self, obj, path: str, scope, inside: bool, rule):
        """Giá trị của khoá khớp rule: thay mọi chuỗi / số / bool bên trong bằng placeholder của nhãn, giữ cấu trúc mảng /
        object và tên khoá con; null / chuỗi rỗng giữ nguyên. Không đi vào block có chữ ký và khoá kỹ thuật."""
        inside = inside or (scope is not None and path in self._prompts)
        if isinstance(obj, list):
            return [self._key_value(x, f"{path}[{i}]", scope, inside, rule) for i, x in enumerate(obj)]
        if isinstance(obj, dict):
            if obj.get("type") in self.SKIP_TYPES:
                return obj
            return {k: v if self.skip_key(k) else self._key_value(v, f"{path}.{k}", scope, inside, rule)
                    for k, v in obj.items()}
        if obj is None or (isinstance(obj, str) and not obj.strip()):
            return obj
        if not isinstance(obj, (str, int, float, bool)) or (scope is not None and inside != (scope == "prompt")):
            return obj
        value = obj if isinstance(obj, str) else json.dumps(obj)
        self._field = path
        # Giá trị gốc vẫn qua các lớp khác ở một session phụ (không NER, kết quả bỏ đi): keyword action block và nhãn
        # trong block_labels bên trong giá trị vẫn chặn request như khi chưa có rule theo khoá.
        probe = self.sibling()
        probe.use_ner, probe._field = False, path
        probe.mask_text(value)
        self.blocked_rules |= probe.blocked_rules
        self.inner_labels |= set(probe.masked) | set(probe.allowed)
        if rule.action == "block":
            self.blocked_keys.add(rule.rule)
        self.key_hits += 1
        return self._token(rule.label, self._key_canonical(rule.label, value), value, "key", rule.rule)

    def _key_canonical(self, label: str, value: str) -> str:
        """Khoá placeholder giống lớp đã có cho nhãn đó, để cùng giá trị ra cùng placeholder: tên người như rule tên,
        địa chỉ như NER, nhãn có regex như regex (NFKC hoặc lower, bỏ ký tự không phải chữ / số)."""
        if label == "PERSON_NAME":
            return "name:" + self._norm(value)
        if label == "ADDRESS":
            return "ner:" + self._norm(value)
        lower = any(p.label == label and p.canonical == "lower" for p in self.snapshot.patterns)
        canon = value.lower() if lower else unicodedata.normalize("NFKC", value)
        return "pattern:" + re.sub(r"\W", "", canon)


def find_blocked_keys(key_rules, body: dict, fields) -> set[str]:
    """Rule theo khoá có action block mà khoá có giá trị khác rỗng trong body: pipeline chặn trước khi quét (trước NER /
    vision). Đi cùng đường với MaskSession._walk (cùng khoá kỹ thuật, cùng block có chữ ký)."""
    if not any(rule.action == "block" for rule in key_rules.rules):
        return set()
    found: set[str] = set()

    def filled(obj) -> bool:
        if isinstance(obj, str):
            return bool(obj.strip())
        if isinstance(obj, (int, float, bool)):
            return True
        if isinstance(obj, list):
            return any(filled(x) for x in obj)
        if isinstance(obj, dict) and obj.get("type") not in MaskSession.SKIP_TYPES:
            return any(filled(v) for k, v in obj.items() if not MaskSession.skip_key(k))
        return False

    def walk(obj, keys):
        if isinstance(obj, list):
            for item in obj:
                walk(item, keys)
        elif isinstance(obj, dict) and obj.get("type") not in MaskSession.SKIP_TYPES:
            for key, value in obj.items():
                child(key, value, keys)

    def child(key, value, keys):
        keys = keys + (norm_key(key),)
        rule = key_rules.match(keys)
        if rule is not None:
            if rule.action == "block" and filled(value):
                found.add(rule.rule)
        elif not MaskSession.skip_key(key):
            walk(value, keys)

    for field in fields:
        if field in body and not MaskSession.skip_key(field):
            child(field, body[field], ())
    return found


if __name__ == "__main__":
    samples = sys.argv[1:] or [
        "Khách Nguyen Van An (an.nguyen@mail.example, SĐT +84912345678, CCCD 001089001234) "
        "ký HĐ HD2026-001 trị giá 1.250.000.000 VND, STK 0011004567890, MST 0101234567.",
        "山田太郎さん（Taro Yamada / ヤマダ タロウ）の電話は０９０－４８２１－３３０７、"
        "住所は東京都千代田区丸の内2-7-3、マイナンバー 4820 1937 5610、口座 普通 3812045、法人番号 4010001098765。",
        "Khách mới chưa có trong DB: 中村さん 080-1111-2222, マイナンバー：123456789012, 〒150-0002, "
        "chị Mai 0938111222, thẻ 4111 1111 1111 1111.",
    ]
    for sample in samples:
        s = Detector().session()
        print("TRƯỚC:", sample)
        print("SAU  :", s.mask_text(sample))
        print("ĐÃ CHE:", dict(s.masked))
        for f in s.findings:
            print(f"  {f['placeholder'] or '(cho phép)':<18} {f['label']:<14} {f['method']:<10} {f['rule']}")
        print()
