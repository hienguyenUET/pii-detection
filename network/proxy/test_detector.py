"""Test lớp dictionary của detector trên dữ liệu tạm (không đụng network/data).

Chạy từ network/: uv run python -m unittest proxy.test_detector
"""
import json
import tempfile
import unittest
from pathlib import Path

from proxy import detector
from proxy.detector import CsvRecords, Detector, to_hiragana
from proxy.ner.client import NerClient

CATALOG = {"customers": {"key": "customer_id", "columns": {
    "full_name": "CUSTOMER_NAME", "name_latin": "CUSTOMER_NAME", "name_kana": "CUSTOMER_NAME",
    "address": "ADDRESS"}}}
CSV = ("customer_id,full_name,name_latin,name_kana,address\n"
       "JP1,山田 太郎,Yamada Taro,ヤマダ タロウ,東京都港区六本木1-1 グランドハイツ\n"
       "JP2,中田 幸子,Nakata Sachiko,ナカタ サチコ,\n"
       "JP3,前田 健,Maeda Ken,マエダ ケン,\n"
       "JP4,林 ヴィクトル,Hayashi Viktor,ハヤシ ヴィクトル,\n")


def setUpModule():
    # Test không phụ thuộc PROXY_NER_URL của môi trường: mặc định tắt NER, test NER tự bật server giả.
    global _saved_ner
    _saved_ner, detector.NER = detector.NER, NerClient(None)


def tearDownModule():
    detector.NER = _saved_ner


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
        for text in ["この前だけど", "はやしている", "なかたがいした"]:
            out, _ = self.mask(text)
            self.assertEqual(out, text)

    def test_partial_name_with_honorific_is_candidate(self):
        # Chỉ họ / chỉ tên không có trong dictionary, nhưng đứng trước kính ngữ thì lớp ứng viên tên che (names.py).
        for text in ["やまださん", "たろうくん", "山田さん"]:
            out, s = self.mask(text)
            self.assertTrue(out.startswith("[PERSON_NAME_1]"), out)
            self.assertEqual(s.findings[0]["method"], "regex")


class CsvRecordsTest(unittest.TestCase):
    def test_missing_csv_or_sensitive_column_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = CsvRecords(root)
            with self.assertRaises(FileNotFoundError):
                list(records.rows('customers', ['id', 'name']))
            (root / 'customers.csv').write_text('id,email\nKH001,a@example.com\n')
            with self.assertRaises(ValueError):
                list(records.rows('customers', ['id', 'name']))

    def test_catalog_table_cannot_escape_data_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                list(CsvRecords(Path(directory)).rows('../customers', ['name']))


if __name__ == "__main__":
    unittest.main()


class AddressRegexTest(unittest.TestCase):
    """Rule address_vn / address_jp của rules/regex.json, không cần dữ liệu khách hàng."""

    MASKED = [  # (chữ, phần phải thành một placeholder ADDRESS)
        ("Văn phòng mới ở 25 Nguyễn Thị Minh Khai, Quận 1, TP. Hồ Chí Minh.", "25 Nguyễn Thị Minh Khai, Quận 1, TP. Hồ Chí Minh"),
        ("Giao tới số 25 đường Nguyễn Thị Minh Khai, P. Bến Nghé, Q.1", "số 25 đường Nguyễn Thị Minh Khai, P. Bến Nghé, Q.1"),
        ("Địa chỉ: Số 7, ngõ 15 phố Duy Tân, phường Dịch Vọng Hậu, quận Cầu Giấy, Hà Nội",
         "Số 7, ngõ 15 phố Duy Tân, phường Dịch Vọng Hậu, quận Cầu Giấy, Hà Nội"),
        ("Kho ở 123/4 Lê Lợi, P.Bến Thành, Q.1, TP.HCM.", "123/4 Lê Lợi, P.Bến Thành, Q.1, TP.HCM"),
        ("Nhà ở thôn 3, xã Hòa Phú, huyện Hòa Vang, Đà Nẵng", "thôn 3, xã Hòa Phú, huyện Hòa Vang, Đà Nẵng"),
        ("ship to 45 duong Tran Hung Dao, quan 5, tp HCM", "45 duong Tran Hung Dao, quan 5, tp HCM"),
        ("Liên hệ 56 Lê Lợi, Huế.", "56 Lê Lợi, Huế"),
        ("東京都港区六本木6-10-1に届けて", "東京都港区六本木6-10-1"),
        ("倉庫は京都府京都市下京区四条通烏丸東入ル長刀鉾町20番地にあります。", "京都府京都市下京区四条通烏丸東入ル長刀鉾町20番地"),
        ("住所は〒100-0005 東京都千代田区丸の内2-7-3です", "〒100-0005 東京都千代田区丸の内2-7-3"),
        ("千代田区丸の内２－７－３", "千代田区丸の内２－７－３"),
        ("神奈川県横浜市西区みなとみらい2丁目3-1", "神奈川県横浜市西区みなとみらい2丁目3-1"),
        ("東京都港区にある会社の3階", "東京都港区"),
    ]
    KEPT = [
        "Họp ở đường Lê Lợi, gần Bệnh viện Chợ Rẫy.",
        "Doanh thu quý 4 tăng 12%, mục tiêu năm 2027 là 35 tỷ.",
        "Step 2 Install Docker and restart.",
        "Mua iPhone 15 Pro Max, Plus.",
        "Sprint 3 Backend Team, Frontend Team.",
        "version 1.2.3, build 45",
        "株式市場の3-4割が下落した",
        "区別3-1の方法",
        "東京都に住んでいます",
    ]

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        (Path(cls.tmp.name) / "catalog.json").write_text("{}", encoding="utf-8")
        cls.det = Detector(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def addresses(self, text):
        s = self.det.session()
        return s.mask_text(text), [f["rule"] for f in s.findings if f["label"] == "ADDRESS"]

    def test_addresses_masked_as_one_placeholder(self):
        for text, address in self.MASKED:
            with self.subTest(text=text):
                out, rules = self.addresses(text)
                self.assertEqual(out, text.replace(address, "[ADDRESS_1]"))
                self.assertEqual(len(rules), 1)
                self.assertIn(rules[0], ("address_vn", "address_jp"))

    def test_phone_stays_its_own_placeholder(self):
        out, _ = self.addresses("東京都港区の電話03-1234-5678")
        self.assertEqual(out, "[ADDRESS_1]の電話[PHONE_1]")

    def test_no_false_positive(self):
        for text in self.KEPT:
            with self.subTest(text=text):
                self.assertEqual(self.addresses(text)[1], [])
