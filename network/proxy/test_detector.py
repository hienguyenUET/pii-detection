"""Test lớp dictionary của detector trên dữ liệu tạm (không đụng backend/data).

Chạy từ network/: uv run python -m unittest proxy.test_detector
"""
import json
import tempfile
import unittest
from pathlib import Path

from proxy.detector import Detector, to_hiragana

CATALOG = {"customers": {"key": "customer_id", "columns": {
    "full_name": "CUSTOMER_NAME", "name_latin": "CUSTOMER_NAME", "name_kana": "CUSTOMER_NAME",
    "address": "ADDRESS"}}}
CSV = ("customer_id,full_name,name_latin,name_kana,address\n"
       "JP1,山田 太郎,Yamada Taro,ヤマダ タロウ,東京都港区六本木1-1 グランドハイツ\n"
       "JP2,中田 幸子,Nakata Sachiko,ナカタ サチコ,\n"
       "JP3,前田 健,Maeda Ken,マエダ ケン,\n"
       "JP4,林 ヴィクトル,Hayashi Viktor,ハヤシ ヴィクトル,\n")


class DictionaryKanaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data = Path(cls.tmp.name)
        (data / "catalog.json").write_text(json.dumps(CATALOG), encoding="utf-8")
        (data / "customers.csv").write_text(CSV, encoding="utf-8")
        cls.det = Detector(data)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def mask(self, text):
        s = self.det.session()
        return s.mask_text(text), s

    def test_to_hiragana_leaves_kanji(self):
        self.assertEqual(to_hiragana("山田 ヤマダ ヴ ヶ ー"), "山田 やまだ ゔ ゖ ー")

    def test_every_spelling_same_placeholder(self):
        spellings = ["山田 太郎", "山田太郎", "ヤマダ タロウ", "Taro Yamada",
                     "やまだ たろう", "やまだたろう", "やまだ　たろう",  # hiragana
                     "ﾔﾏﾀﾞ ﾀﾛｳ", "ﾔﾏﾀﾞﾀﾛｳ",                          # katakana half-width
                     "山田たろう", "やまだ太郎", "ヤマダ太郎", "山田 タロウ", "やまだタロウ"]  # viết trộn
        out, s = self.mask("、".join(spellings) + "さん")
        self.assertEqual(out, "、".join(["[CUSTOMER_NAME_1]"] * len(spellings)) + "さん")
        self.assertEqual({f["record"] for f in s.findings}, {"customers:JP1"})

    def test_rules(self):
        _, s = self.mask("やまだたろう と 山田たろう")
        self.assertEqual([f["rule"] for f in s.findings],
                         ["customers.name_kana", "customers.full_name+name_kana"])

    def test_dakuten_and_small_kana(self):
        out, _ = self.mask("なかたさちこ / ﾊﾔｼ ｳﾞｨｸﾄﾙ / はやしゔぃくとる")
        self.assertEqual(out, "[CUSTOMER_NAME_1] / [CUSTOMER_NAME_2] / [CUSTOMER_NAME_2]")

    def test_address_katakana(self):
        out, _ = self.mask("住所は東京都港区六本木1-1 ぐらんどはいつです")
        self.assertEqual(out, "住所は[ADDRESS_1]です")

    def test_no_false_positive_on_partial_reading(self):
        # Lý do không đổi kanji ra hiragana: các câu này sẽ chứa まえだ / はやし / なかた.
        # Tên chỉ họ hoặc chỉ tên vẫn là giới hạn đã biết, không che.
        for text in ["この前だけど", "はやしている", "なかたがいした", "やまださん", "たろうくん", "山田さん"]:
            out, _ = self.mask(text)
            self.assertEqual(out, text)


if __name__ == "__main__":
    unittest.main()
