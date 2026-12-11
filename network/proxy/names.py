"""Ứng viên tên người cho detector: rule chung (regex + ngữ cảnh), không cần tên có trong data. Không chấm điểm.

Danh sách từ (họ, xưng hô, kính ngữ, từ loại trừ...) nằm trong proxy/rules/names.json, nạp thành NameRules
(một phần của bộ policy có version, rules_loader.py kiểm tra, policy_store.py lưu). Code ở đây chỉ có cách ghép chúng lại.

Mỗi ứng viên khớp đúng một rule, rule thuộc một trong hai loại:
  chắc chắn (sure=True)   -> luôn che (method regex), có NER hay không
  dự phòng  (sure=False)  -> bật NER thì bỏ qua, để NER quyết; chưa bật NER thì che (fail closed)
Cụm không khớp rule nào thì không phải ứng viên, chỉ NER toàn văn còn bắt được.

Rule chữ Latin (tiếng Việt, romaji, tên phương Tây; 1–4 từ viết hoa liền nhau):
  name_honorific (chắc chắn): xưng hô đứng trước (anh Hiển, Mr. Smith) hoặc từ đứng sau (Hiển ơi, Tanaka-san)
  name_vn        (chắc chắn): >= 2 từ, bắt đầu bằng họ Việt có dấu, có dấu tiếng Việt (Nguyễn Chí Hiển)
  name_latin     (dự phòng):  >= 2 từ, có dấu tiếng Việt hoặc bắt đầu bằng họ Việt không dấu (Nguyen Van Binh)
  Đứng sau từ chỉ địa danh / số nhà (đường Lê Lợi, 56 Trần Hưng Đạo) thì không phải ứng viên.
  Chữ viết thường ("gửi cho hiển") không phải ứng viên: giới hạn đã biết.
Rule chữ Nhật (kanji / katakana / hiragana đứng ngay trước kính ngữ hoặc chức danh):
  name_jp_honorific (chắc chắn): >= 2 kanji hoặc katakana + kính ngữ (山田さん, ヤマダ様)
  name_jp_title     (dự phòng):  + chức danh (田中部長; 営業部長 cũng khớp nên không chắc)
  name_jp_short     (dự phòng):  1 kanji hoặc hiragana + kính ngữ (林さん, はなこさん)
  Tên Nhật không có kính ngữ (太郎に送って) chỉ NER bắt được.

Không ghi giá trị gốc ra đâu cả: chỉ trả vị trí và tên rule.
"""
import re
import unicodedata
from typing import NamedTuple

try:
    from .rules_loader import SOURCES, rule_sources
except ImportError:
    from rules_loader import SOURCES, rule_sources


class Candidate(NamedTuple):
    start: int
    end: int
    rule: str
    sure: bool  # True: luôn che; False: rule dự phòng, chỉ che khi chưa bật NER


def _letters(test) -> str:
    chars = (chr(c) for r in ((0x41, 0x250), (0x1E00, 0x1F00)) for c in range(*r))
    return "".join(re.escape(c) for c in chars if c.isalpha() and test(c))


UPPER, LOWER = _letters(str.isupper), _letters(str.islower)
WORD = f"[{UPPER}][{LOWER}]+"  # Hiển, Nguyen; không nhận API (toàn hoa) hay UserService (hoa giữa từ)
WORD_RE = re.compile(WORD)
LATIN_RUN = re.compile(rf"(?<![{UPPER}{LOWER}0-9_]){WORD}(?:[ \t]+{WORD}){{0,3}}(?![{UPPER}{LOWER}0-9_])")

KANJI = "㐀-䶿一-鿿々〆"
KATA = "ァ-ヺーｦ-ﾟ"
HIRA = "ぁ-ゖ"
CJK = re.compile(f"[{KANJI}{KATA}{HIRA}]")
WORD_CHAR = re.compile(f"[^\\W{KANJI}{KATA}{HIRA}]")  # chữ / số không phải chữ Nhật

SENTENCE_END = ".!?:;\n\"'“”(（[「『*#>|-–•"
EDGE_JUNK = " \t\r\n.,;:!?、。，・\"'“”()（）[]「」『』"
WORD_BEFORE = re.compile(r"([^\W\d_]+)(\.?)[ \t]+$")
# Xưng hô viết tắt được phép có dấu chấm ("Mr. Smith"); "Cảm ơn anh. Có thể..." thì "anh" thuộc câu trước.
ABBREVIATED_HONORIFICS = frozenset({"mr", "mrs", "ms", "dr"})
NUMBER_BEFORE = re.compile(r"\d[\w/-]*[ \t,]*$")

WORD_LISTS = ("vn_family", "vn_family_plain", "honorifics", "honorific_pairs", "after_words", "place_words",
              "latin_stop", "generic_stop", "jp_honorifics", "jp_two_kanji_honorifics", "jp_titles", "jp_stop",
              "jp_particles")
NEVER = "(?!)"  # danh sách rỗng: không khớp gì


def norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def _word_before(text: str, end: int) -> tuple[str | None, int, bool]:
    """Từ đứng ngay trước vị trí `end` (cách bằng dấu cách, cho phép dấu chấm: "Mr. Smith"), vị trí của nó
    và có dấu chấm sau từ đó không."""
    m = WORD_BEFORE.search(text, max(0, end - 40), end)
    return (norm(m.group(1)), m.start(), bool(m.group(2))) if m else (None, end, False)


def _alternation(words) -> str:
    return "|".join(map(re.escape, sorted(words, key=len, reverse=True))) or NEVER


class NameRules:
    """names.json đã kiểm tra và biên dịch. Dựng bằng from_config()."""

    def __init__(self, lists: dict[str, frozenset], sources=SOURCES):
        self.lists = lists
        self.sources = sources
        # Kính ngữ một kanji (様, 氏, 君, 殿) theo sau là kanji khác thì là từ khác (様子, 氏名, 君主, 殿堂).
        strong = "|".join(re.escape(word) + (f"(?![{KANJI}])" if re.fullmatch(f"[{KANJI}]", word) else "")
                          for word in sorted(lists["jp_honorifics"], key=len, reverse=True)) or NEVER
        title = _alternation(lists["jp_titles"])
        after = _alternation(lists["after_words"])
        self.jp_name = re.compile(
            rf"(?:(?<![{KANJI}])(?P<kanji>[{KANJI}]{{1,6}}(?:[ 　][{KANJI}]{{1,4}})?)"
            rf"|(?<![{KATA}])(?P<kata>[{KATA}]{{2,10}}(?:[ 　・][{KATA}]{{2,10}})?)"
            rf"|(?<![{HIRA}])(?P<hira>[{HIRA}]{{2,4}}))"
            rf"(?=(?P<strong>{strong})|(?P<title>{title}))")
        self.after_name = re.compile(rf"(?:-|[ \t]+)?(?:{after})(?![\w])|(?:{strong})", re.IGNORECASE)
        # Cắt span tên của NER: xưng hô ở đầu ("anh Hiển"), kính ngữ / chức danh + trợ từ ở cuối ("田中さんと").
        self.leading = re.compile(rf"(?:(?:{_alternation(lists['honorifics'] | lists['honorific_pairs'])})"
                                  r"\.?[ \t]+)+", re.IGNORECASE)
        particles = "".join(map(re.escape, sorted(lists["jp_particles"]))) or r"\x00"
        # Từ Latin đứng sau tên phải cách bằng "-" / khoảng trắng: "Tanaka-san", "Hiển ơi", nhưng "Hassan" giữ nguyên.
        self.trailing = re.compile(rf"(?:(?:[ \t-]+(?:{after})|{strong}|{title})[{particles}]?"
                                   rf"|(?<=[{KANJI}{KATA}])[{particles}])$", re.IGNORECASE)

    @classmethod
    def from_config(cls, data) -> "NameRules":
        if not isinstance(data, dict):
            raise ValueError("phải là object")
        sources = rule_sources(data)
        unknown = {k for k in data if not k.startswith("_")} - set(WORD_LISTS) - {"applies_to"}
        if unknown:
            raise ValueError(f"khoá lạ: {', '.join(sorted(unknown))}")
        lists = {}
        for key in WORD_LISTS:
            words = data[key].get("words") if isinstance(data.get(key), dict) else None
            if not isinstance(words, list) or not all(isinstance(w, str) and w.strip() for w in words):
                raise ValueError(f"{key}.words phải là danh sách chuỗi")
            lists[key] = frozenset(norm(w.strip()) for w in words)
        return cls(lists, sources)

    def _latin(self, text: str):
        lists = self.lists
        family = lists["vn_family"] | lists["vn_family_plain"]
        for m in LATIN_RUN.finditer(text):
            words = [(x.start() + m.start(), x.end() + m.start()) for x in WORD_RE.finditer(m.group())]
            w1, at, dotted = _word_before(text, words[0][0])
            w2 = _word_before(text, at)[0] if w1 else None
            honorific = (not dotted or w1 in ABBREVIATED_HONORIFICS) and (
                w1 in lists["honorifics"] or f"{w2} {w1}" in lists["honorific_pairs"])
            # Xưng hô viết hoa nằm trong cụm ("Khách Trần Thị Mai", "Anh Hiển"): tách ra, coi như ngữ cảnh.
            while len(words) > 1 and norm(text[slice(*words[0])]) in lists["honorifics"]:
                words, honorific = words[1:], True
            prefix = text[max(0, words[0][0] - 40):words[0][0]].rstrip(" \t")
            at_start = not prefix or prefix[-1] in SENTENCE_END
            # Đầu câu: chữ hoa của từ đầu tiên không nói lên gì ("Mở Trang chủ"), trừ khi đó là họ.
            first = norm(text[slice(*words[0])])
            if at_start and not honorific and len(words) > 1 and first not in family:
                words, at_start, w1 = words[1:], False, first
            start, end = words[0][0], words[-1][1]
            tokens = [norm(text[s:e]) for s, e in words]
            phrase = " ".join(tokens)
            following = re.match(r"[ \t]+([^\W\d_]+)", text[end:end + 40])
            if phrase in lists["latin_stop"] or (following and f"{phrase} {norm(following.group(1))}"
                                                 in lists["latin_stop"]):
                continue
            if w1 in lists["place_words"] or NUMBER_BEFORE.search(text, max(0, start - 40), start):
                continue  # tên đường / địa danh: đường Lê Lợi, 56 Trần Hưng Đạo
            accented = "đ" in phrase or any(map(unicodedata.combining, unicodedata.normalize("NFD", phrase)))
            if honorific or self.after_name.match(text, end):  # "anh Hiển", "Hiển ơi", "Tanaka-san"
                yield Candidate(start, end, "name_honorific", True)
            elif len(tokens) > 1 and tokens[0] in lists["vn_family"] and accented:
                yield Candidate(start, end, "name_vn", True)
            elif len(tokens) > 1 and (accented or tokens[0] in lists["vn_family_plain"]):
                yield Candidate(start, end, "name_latin", False)
            # Còn lại (một từ không có xưng hô, cụm viết hoa không dấu như "Docker Compose"): để NER quyết.

    def _japanese(self, text: str):
        lists = self.lists
        for m in self.jp_name.finditer(text):
            kind = "kanji" if m.group("kanji") else "kata" if m.group("kata") else "hira"
            core = m.group(kind)
            pieces = core.replace("　", " ").split()
            if norm("".join(pieces)) in lists["jp_stop"]:
                continue
            if kind == "hira":
                rule, sure = "name_jp_short", False
            elif m.group("title"):
                rule, sure = "name_jp_title", False
            elif kind == "kanji" and len(core) == 1:
                if m.group("strong")[0] in lists["jp_two_kanji_honorifics"]:  # 仕様, 同様, 王様
                    continue
                rule, sure = "name_jp_short", False
            else:
                rule, sure = "name_jp_honorific", True
            yield Candidate(m.start(kind), m.end(kind), rule, sure)

    def candidates(self, text: str) -> list[Candidate]:
        """Ứng viên tên trong `text` (đã qua dictionary + regex), theo thứ tự vị trí."""
        found = list(self._latin(text))
        if CJK.search(text):
            found += self._japanese(text)
        return sorted(found)

    def trim_person(self, text: str, start: int, end: int) -> tuple[int, int] | None:
        """Span tên của NER sau khi bỏ xưng hô / kính ngữ / trợ từ ở hai đầu ("anh Hiển" -> "Hiển",
        "田中さんと" -> "田中"), để cùng một người ra cùng placeholder với ứng viên của regex.
        None nếu chỉ còn danh từ chung."""
        span = text[start:end]
        lead = self.leading.match(span)
        if lead and lead.end() < len(span):
            start += lead.end()
        tail = self.trailing.search(text, start, end)
        if tail and tail.start() > start:
            end = tail.start()
        while start < end and text[start] in EDGE_JUNK:
            start += 1
        while end > start and text[end - 1] in EDGE_JUNK:
            end -= 1
        core, lists = norm(text[start:end]), self.lists
        if not core or core in lists["generic_stop"] or core in lists["latin_stop"] \
                or re.sub(r"[ 　]", "", core) in lists["jp_stop"]:
            return None
        return start, end


def snap(text: str, start: int, end: int) -> tuple[int, int] | None:
    """Span NER cắt ngang một từ Latin (model tách từ sai, "1-1. M|ở"): nếu span đã vượt qua ranh giới trước
    mảnh từ đó thì lùi về ranh giới, còn cả span nằm trong một từ thì nới ra hết từ (che dư còn hơn sót).
    Bỏ dấu câu / khoảng trắng ở hai đầu. None nếu không còn gì."""
    def inside(i):
        return 0 <= i < len(text) and WORD_CHAR.match(text[i])
    if inside(end - 1) and inside(end):
        cut = end
        while cut > start and inside(cut - 1):
            cut -= 1
        if cut > start:
            end = cut
        else:
            while inside(end):
                end += 1
    if inside(start - 1) and inside(start):
        cut = start
        while cut < end and inside(cut):
            cut += 1
        if cut < end:
            start = cut
        else:
            while inside(start - 1):
                start -= 1
    while start < end and text[start] in EDGE_JUNK:
        start += 1
    while end > start and text[end - 1] in EDGE_JUNK:
        end -= 1
    return (start, end) if start < end else None
