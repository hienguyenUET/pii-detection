#!/usr/bin/env python3
"""Phát hiện và che dữ liệu nhạy cảm (Việt + Nhật) trong request gửi lên Claude / OpenAI.

Hai lớp phát hiện:
  1. Dictionary: mọi giá trị ở cột nhạy cảm (theo data/catalog.json) trong company.db
     và các file CSV, kèm các biến thể:
       - tiếng Việt không dấu, không phân biệt hoa thường
       - tên Nhật viết liền / cách bằng dấu cách full-width, romaji đảo họ tên
       - katakana viết bằng hiragana / katakana half-width, tên viết trộn kanji + kana (山田たろう);
         không đổi kanji ra hiragana (xem to_hiragana)
       - số dạng full-width (０９０－…), SĐT dạng quốc tế (+84 / +81), địa chỉ bỏ 〒
       - số tiền 1.250.000.000 / 1,250,000,000
  2. Pattern (regex): email, SĐT Việt + Nhật, CCCD, My Number / CCCD sau từ khoá, số thẻ (Luhn),
     MST / 法人番号, số tài khoản sau từ khoá (STK, 口座…), mã bưu điện 〒.
  3. NER (mô hình nhận dạng thực thể): CHƯA triển khai, xem NerLayer. Chỗ gắn đã có sẵn để trace
     và trang Traces của web hiện được phương pháp "ner".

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
import sqlite3
import sys
import unicodedata
from collections import Counter
from pathlib import Path

# Dữ liệu là của backend; proxy chỉ đọc. Docker đặt PROXY_DATA_DIR, chạy local mặc định ../backend/data.
DATA_DIR = Path(os.environ.get("PROXY_DATA_DIR", Path(__file__).resolve().parents[2] / "backend" / "data"))

CJK = re.compile(r"[぀-ヿ㐀-鿿ｦ-ﾟ]")  # hiragana, katakana, kanji
# Ranh giới "từ" chỉ xét chữ Latin (kể cả tiếng Việt) và số. Tiếng Nhật viết liền nên
# 山田太郎さん hay Yamada Taroさん vẫn khớp.
EDGE = r"0-9A-Za-zÀ-ɏḀ-ỿ"
FULLWIDTH = str.maketrans("0123456789-", "０１２３４５６７８９－")

# (nhãn, tên rule, regex). Regex có nhóm (?P<v>...) thì chỉ che phần đó, giữ lại từ khoá phía trước.
# Tên rule hiện trong trace để biết regex nào đã bắt.
PATTERNS = [
    ("EMAIL", "email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("TAX_CODE", "tax_code_branch", re.compile(r"(?<!\d)\d{10}-\d{3}(?!\d)")),
    ("TAX_CODE", "tax_code_keyword", re.compile(r"(?i:MST|mã số thuế|ma so thue|法人番号)\s*[:：]?\s*(?P<v>\d{13}|\d{10})(?!\d)")),
    ("BANK_ACCOUNT", "bank_account_keyword", re.compile(r"(?i:STK|số tài khoản|so tai khoan|tài khoản|tai khoan|account(?: number| no\.?)?|口座番号|口座)"
                                                        r"\s*[:：]?\s*(?:普通|当座)?\s*(?P<v>\d{6,19})(?!\d)")),
    ("NATIONAL_ID", "national_id_keyword", re.compile(r"(?i:CCCD|CMND|マイナンバー|個人番号|my number)\s*[:：]?\s*"
                                                      r"(?P<v>\d{4}[ -]?\d{4}[ -]?\d{4}|\d{9})(?!\d)")),
    ("CREDIT_CARD", "credit_card_luhn", re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")),
    ("NATIONAL_ID", "cccd_vn", re.compile(r"(?<!\d)0\d{11}(?!\d)")),  # CCCD Việt Nam
    ("PHONE", "phone_jp", re.compile(r"(?<![\d+])(?:\+81[- ]?|0)(?:[789]0[-－ ]?\d{4}[-－ ]?\d{4}|\d{1,4}[-－]\d{1,4}[-－]\d{4})(?!\d)")),  # Nhật
    ("PHONE", "phone_vn", re.compile(r"(?<![\d+])(?:\+84|84|0)[35789]\d(?:[ .]?\d){7}(?!\d)")),  # Việt Nam
    ("ADDRESS", "postal_code_jp", re.compile(r"〒\s?\d{3}[-－]\d{4}")),  # mã bưu điện Nhật
]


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


class Detector:
    """Nạp từ điển giá trị nhạy cảm, tự nạp lại khi DB/CSV/catalog thay đổi."""

    def __init__(self, data_dir: Path = DATA_DIR):
        self.data_dir = data_dir
        self._stamp = None
        self._lookup: dict[str, tuple[str, str, str]] = {}  # biến thể -> (bản ghi, nhãn, bảng.cột)
        self._regex = None

    def _files(self):
        return [self.data_dir / "catalog.json", self.data_dir / "company.db",
                *sorted(self.data_dir.glob("*.csv"))]

    def _rows(self, table: str, cols: list[str]):
        db = self.data_dir / "company.db"
        if db.exists():
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
                use = [c for c in cols if c in have]
                if use:
                    for row in con.execute(f"SELECT {', '.join(use)} FROM {table}"):
                        yield dict(zip(use, row))
            finally:
                con.close()
        path = self.data_dir / f"{table}.csv"
        if path.exists():
            with path.open(encoding="utf-8", newline="") as f:
                yield from csv.DictReader(f)

    def reload_if_changed(self) -> None:
        stamp = tuple((p.name, p.stat().st_mtime_ns) for p in self._files() if p.exists())
        if stamp == self._stamp:
            return
        catalog = json.loads((self.data_dir / "catalog.json").read_text(encoding="utf-8"))
        lookup = {}
        for table, spec in catalog.items():
            if table.startswith("_"):
                continue
            key_col, cols = spec["key"], spec["columns"]
            for row in self._rows(table, [key_col, *cols]):
                rec = f"{table}:{row.get(key_col)}"
                names, seen = {}, set()  # cột tên Nhật của bản ghi, để ghép kanji + kana
                for col, label in cols.items():
                    value = str(row.get(col) or "").strip()
                    if len(value) < (2 if CJK.search(value) else 4):
                        continue
                    for v in variants(value, label):
                        lookup[v.lower()] = (rec, label, f"{table}.{col}")
                        seen.add(v.lower())
                    if label == "CUSTOMER_NAME" and CJK.search(value):
                        names[col] = value
                if len(names) > 1:
                    rule = f"{table}.{'+'.join(names)}"  # customers.full_name+name_kana
                    for v in mixed_names(list(names.values())):
                        if v.lower() not in seen:
                            lookup[v.lower()] = (rec, "CUSTOMER_NAME", rule)
        alts = sorted(lookup, key=len, reverse=True)  # dài trước để không khớp chuỗi con
        self._regex = re.compile(rf"(?<![{EDGE}])(?:" + "|".join(map(re.escape, alts)) + rf")(?![{EDGE}])",
                                 re.IGNORECASE) if alts else None
        self._lookup, self._stamp = lookup, stamp

    def session(self, allow_labels=()) -> "MaskSession":
        self.reload_if_changed()
        return MaskSession(self, set(allow_labels))


class NerLayer:
    """Lớp NER: mô hình nhận dạng thực thể (tên người, tổ chức, địa chỉ viết tự do...) cho những gì
    dictionary và regex bỏ sót (tên gọi tắt, hiragana...). CHƯA triển khai: entities() luôn trả rỗng.

    Khi gắn mô hình: trả [(start, end, nhãn, tên mô hình)] trên đoạn chữ đã qua dictionary + regex
    (placeholder [NHÃN_n] đã có thì bỏ qua). MaskSession che và ghi phương pháp "ner" cho các kết quả
    này, nên trace và trang Traces không phải sửa gì thêm."""

    enabled = False
    model = None

    def entities(self, text: str) -> list[tuple[int, int, str, str]]:
        return []


NER = NerLayer()


class MaskSession:
    """Che dữ liệu cho một request. Cùng một bản ghi -> cùng một placeholder."""

    def __init__(self, det: Detector, allow: set[str]):
        self.det, self.allow = det, allow
        self.placeholders: dict[tuple[str, str], str] = {}
        self.masked = Counter()   # nhãn -> số lần đã che
        self.allowed = Counter()  # nhãn -> số lần phát hiện nhưng policy cho phép gửi
        # (nhãn, bản ghi, phương pháp, rule) -> một dòng cho trace. Không chứa giá trị gốc.
        self._findings: dict[tuple[str, str, str, str], dict] = {}
        self._field = ""  # trường JSON đang quét, ví dụ messages[2].content[0].text

    @property
    def findings(self) -> list[dict]:
        """Các lần phát hiện theo thứ tự xuất hiện: label, method (dictionary / regex / ner), rule,
        action (masked / allowed), placeholder, record (bảng:khoá, chỉ với dictionary), count, fields."""
        return [dict(f, fields=list(f["fields"])) for f in self._findings.values()]

    def _token(self, label: str, canonical: str, original: str, method: str, rule: str) -> str:
        allowed = label in self.allow
        if allowed:
            self.allowed[label] += 1
            token = original
        else:
            self.masked[label] += 1
            key = (label, canonical)
            if key not in self.placeholders:
                n = sum(1 for (lb, _) in self.placeholders if lb == label) + 1
                self.placeholders[key] = f"[{label}_{n}]"
            token = self.placeholders[key]
        finding = self._findings.setdefault((label, canonical, method, rule), {
            "label": label, "method": method, "rule": rule, "action": "allowed" if allowed else "masked",
            "placeholder": None if allowed else token,
            # Khoá bản ghi (customers:KH001) không nhạy cảm; canonical của regex chính là giá trị nên không ghi.
            "record": canonical if method == "dictionary" else None,
            "count": 0, "fields": {}})
        finding["count"] += 1
        if self._field and len(finding["fields"]) < 20:
            finding["fields"][self._field] = None  # dict giữ thứ tự, không trùng
        return token

    # Ô soạn Markdown của web viết email thành an.nguyen\@mail.example (escape để không tự thành link),
    # pattern EMAIL không khớp nữa. Chỉ bỏ "\" trong "\@" nằm giữa hai chữ; escape khác (\" trong JSON, code)
    # giữ nguyên.
    ESCAPED_AT = re.compile(r"(?<=\w)\\@(?=\w)")

    def mask_text(self, text: str) -> str:
        plain = self.ESCAPED_AT.sub("@", text)
        masked = self._mask(plain)
        return text if masked == plain else masked

    def _mask(self, text: str) -> str:
        if self.det._regex:
            def dict_hit(m):
                rec, label, column = self.det._lookup[m.group().lower()]
                return self._token(label, rec, m.group(), "dictionary", column)
            text = self.det._regex.sub(dict_hit, text)
        for label, rule, rx in PATTERNS:
            has_v = "v" in rx.groupindex

            def pat_hit(m, label=label, rule=rule, has_v=has_v):
                raw = m.group("v") if has_v else m.group()
                if label == "CREDIT_CARD" and not luhn_ok(raw):
                    return m.group()
                canon = raw.lower() if label == "EMAIL" else unicodedata.normalize("NFKC", raw)
                tok = self._token(label, "pattern:" + re.sub(r"\W", "", canon), raw, "regex", rule)
                if not has_v:
                    return tok
                return m.group()[:m.start("v") - m.start()] + tok + m.group()[m.end("v") - m.start():]
            text = rx.sub(pat_hit, text)
        if NER.enabled:
            for start, end, label, model in sorted(NER.entities(text), reverse=True):
                raw = text[start:end]
                canon = "ner:" + unicodedata.normalize("NFKC", raw).lower()
                text = text[:start] + self._token(label, canon, raw, "ner", model) + text[end:]
        return text

    def mask_fields(self, body: dict, fields) -> dict:
        """Che các trường top-level `fields` của body, ví dụ system/messages (Anthropic,
        Chat Completions) hay instructions/input/prompt (OpenAI Responses)."""
        out = dict(body)
        for field in fields:
            if field in out:
                out[field] = self._walk(out[field], field)
        return out

    def mask_messages_body(self, body: dict) -> dict:
        """Che trong `system` và `messages` của một request Anthropic Messages API."""
        return self.mask_fields(body, ("system", "messages"))

    # Khoá không phải nội dung: id, tên tool, dữ liệu base64 / URL / file (sửa sẽ hỏng ảnh, file).
    SKIP_KEYS = {"type", "id", "tool_use_id", "name", "media_type", "data", "signature",
                 "cache_control", "role", "url", "file_id",
                 "tool_call_id", "call_id", "image_url", "file_data", "file_url", "encrypted_content"}
    # Block có chữ ký / mã hoá, sửa là bị API từ chối.
    SKIP_TYPES = {"thinking", "redacted_thinking", "reasoning"}

    def _walk(self, obj, path=""):
        if isinstance(obj, str):
            self._field = path
            return self.mask_text(obj)
        if isinstance(obj, list):
            return [self._walk(x, f"{path}[{i}]") for i, x in enumerate(obj)]
        if isinstance(obj, dict):
            if obj.get("type") in self.SKIP_TYPES:
                return obj
            return {k: v if k in self.SKIP_KEYS else self._walk(v, f"{path}.{k}" if path else k)
                    for k, v in obj.items()}
        return obj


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
