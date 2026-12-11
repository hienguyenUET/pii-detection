"""Test các file rule (proxy/rules/*.json): thêm / tắt rule, nạp lại khi file đổi, file sai thì chặn.

Mỗi test chép bộ rule thật sang thư mục tạm rồi sửa, không đụng vào proxy/rules/.
Chạy từ network/: uv run python -m unittest proxy.test_rules
"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from proxy import detector
from proxy.detector import Detector
from proxy.ner.client import NerClient
from proxy.rules_loader import RULES_DIR

CATALOG = {"customers": {"key": "customer_id", "columns": {"full_name": "CUSTOMER_NAME"}}}
CSV = "customer_id,full_name\nKH001,Nguyễn Văn An\n"


class RuleFilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved_ner, detector.NER = detector.NER, NerClient(None)

    @classmethod
    def tearDownClass(cls):
        detector.NER = cls.saved_ner

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.rules = root / "data", root / "rules"
        self.data.mkdir()
        (self.data / "catalog.json").write_text(json.dumps(CATALOG), encoding="utf-8")
        (self.data / "customers.csv").write_text(CSV, encoding="utf-8")
        shutil.copytree(RULES_DIR, self.rules)
        self.det = Detector(self.data, self.rules)

    def tearDown(self):
        self.tmp.cleanup()

    def mask(self, text):
        s = self.det.session()
        return s.mask_text(text), s

    def edit(self, name, change):
        """Sửa một file rule (change nhận dict, sửa tại chỗ) và đổi mtime để chắc chắn được nạp lại."""
        path = self.rules / name
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))

    def test_add_regex_rule(self):
        text = "Mã nhân viên NV-0042 nghỉ phép"
        self.assertEqual(self.mask(text)[0], text)
        self.edit("regex.json", lambda d: d["patterns"].insert(0, {
            "label": "EMPLOYEE_ID", "rule": "employee_id", "pattern": r"\bNV-\d{4}\b"}))
        out, s = self.mask(text)
        self.assertEqual(out, "Mã nhân viên [EMPLOYEE_ID_1] nghỉ phép")
        self.assertEqual(s.findings[0]["rule"], "employee_id")

    def test_disable_regex_rule(self):
        self.assertEqual(self.mask("KH007")[0], "[CUSTOMER_ID_1]")

        def disable(d):
            next(p for p in d["patterns"] if p["rule"] == "customer_id")["enabled"] = False
        self.edit("regex.json", disable)
        self.assertEqual(self.mask("KH007")[0], "KH007")

    def test_keyword_group_and_luhn_options(self):
        self.edit("regex.json", lambda d: d["patterns"].insert(0, {
            "label": "EMPLOYEE_ID", "rule": "employee_kw", "pattern": r"(?i:mã nv)\s*(?P<v>\d{4})", "ignore_case": True}))
        self.assertEqual(self.mask("Mã NV 0042")[0], "Mã NV [EMPLOYEE_ID_1]")
        self.assertEqual(self.mask("thẻ 4111 1111 1111 1112")[0], "thẻ 4111 1111 1111 1112")  # sai Luhn

    def test_custom_dictionary_terms(self):
        text = "Dự án Phượng Hoàng (Project Phoenix, フェニックス計画) sắp ra mắt"
        def enable(d):
            d["terms"][0]["enabled"] = True
        self.edit("dictionary.json", enable)
        out, s = self.mask(text + ". du an phuong hoang")
        self.assertEqual(out, "[PROJECT_NAME_1] ([PROJECT_NAME_2], [PROJECT_NAME_3]) sắp ra mắt. [PROJECT_NAME_1]")
        self.assertEqual({f["rule"] for f in s.findings}, {"dictionary.json:project_codes"})
        self.assertNotIn("Phoenix", json.dumps(s.findings, ensure_ascii=False))  # trace không chứa giá trị

    def test_keyword_actions(self):
        self.edit("dictionary.json", lambda d: d.update(terms=[
            {"label": "SECRET", "rule": "secret", "values": ["Mật danh Sao Mai"], "action": "block"},
            {"label": "PRODUCT", "rule": "product", "values": ["Mr. Smith Cafe", "Nguyễn Văn An"], "action": "pass"},
            {"label": "PROJECT_NAME", "rule": "project", "values": ["Project Dawn"]}]))
        out, s = self.mask("Mật danh Sao Mai, Project Dawn")
        self.assertEqual(out, "[SECRET_1], [PROJECT_NAME_1]")  # block vẫn che (trace), pipeline chặn request
        self.assertEqual(s.blocked_rules, {"dictionary.json:secret"})
        # pass: giữ nguyên, rule tên (Mr. + tên) không che bên trong keyword
        out, s = self.mask("Ghé Mr. Smith Cafe nhé")
        self.assertEqual(out, "Ghé Mr. Smith Cafe nhé")
        self.assertEqual((dict(s.allowed), dict(s.masked), s.blocked_rules), ({"PRODUCT": 1}, {}, set()))
        self.assertEqual(s.findings[0]["action"], "allowed")
        # pass không thắng dữ liệu CSV trùng giá trị; strict (body trace của request bị chặn) che cả keyword pass
        self.assertEqual(self.mask("Nguyễn Văn An")[0], "[CUSTOMER_NAME_1]")
        self.assertEqual(self.det.session(strict=True).mask_text("Mr. Smith Cafe"), "[PRODUCT_1]")

    def test_name_lists(self):
        self.assertEqual(self.mask("Hỏi Mr. Smith nhé")[0], "Hỏi Mr. [PERSON_NAME_1] nhé")
        self.edit("names.json", lambda d: d["latin_stop"]["words"].append("Smith"))
        self.assertEqual(self.mask("Hỏi Mr. Smith nhé")[0], "Hỏi Mr. Smith nhé")
        self.edit("names.json", lambda d: d["honorifics"]["words"].remove("anh"))
        self.assertEqual(self.mask("Hôm qua anh Hiển gọi")[0], "Hôm qua anh Hiển gọi")  # một từ, không xưng hô

    def test_broken_files_fail_closed_until_fixed(self):
        broken = [
            ("regex.json", lambda d: d["patterns"].append({"label": "X_ID", "rule": "bad", "pattern": "(unclosed"})),
            ("regex.json", lambda d: d["patterns"].append({"label": "lower", "rule": "bad", "pattern": "x"})),
            ("regex.json", lambda d: d["patterns"].append({"label": "X_ID", "rule": "email", "pattern": "x"})),
            ("regex.json", lambda d: d["patterns"].append({"label": "X_ID", "rule": "empty", "pattern": "x*"})),
            ("regex.json", lambda d: d["patterns"].append({"label": "X_ID", "rule": "luhn", "pattern": "x", "check": "crc"})),
            ("names.json", lambda d: d["jp_titles"].pop("words")),
            ("names.json", lambda d: d.update(weights={})),  # trọng số đã bỏ: khoá lạ
            ("names.json", lambda d: d.update(typo_list={"words": []})),
            ("dictionary.json", lambda d: d["terms"].append({"label": "X_ID", "rule": "x", "values": "abc"})),
            ("dictionary.json", lambda d: d["terms"].append({"label": "X_ID", "rule": "x", "values": ["abc"],
                                                             "action": "drop"})),
        ]
        for name, change in broken:
            with self.subTest(name=name):
                original = (self.rules / name).read_text(encoding="utf-8")
                self.edit(name, change)
                with self.assertRaises(ValueError):
                    self.mask("KH007")
                with self.assertRaises(ValueError):  # vẫn chặn ở request sau, không âm thầm bỏ qua
                    self.mask("KH007")
                (self.rules / name).write_text(original, encoding="utf-8")
                self.edit(name, lambda d: None)
                self.assertEqual(self.mask("KH007")[0], "[CUSTOMER_ID_1]")

    def test_missing_file_fails_closed(self):
        (self.rules / "regex.json").unlink()
        with self.assertRaises(ValueError):
            self.mask("KH007")

    def test_rules_shared_or_scoped_and_snapshot_stays_pinned(self):
        self.edit("dictionary.json", lambda d: d["terms"].extend([
            {"label": "SECRET", "rule": source, "values": [f"secret-{source}"], "applies_to": [source]}
            for source in ("ner", "ocr", "vlm")]))
        self.edit("regex.json", lambda d: d["patterns"].extend([
            {"label": "INTERNAL_ID", "rule": f"id_{source}", "pattern": f"ID-{source}", "applies_to": [source]}
            for source in ("ner", "ocr", "vlm")]))
        self.edit("names.json", lambda d: d.update(applies_to=["ocr"]))
        sess = self.det.session()
        for source in ("ner", "ocr", "vlm"):
            probe = sess.fork(ner=False)
            probe.set_source(source)
            out = probe.mask_text("secret-ner secret-ocr secret-vlm ID-ner ID-ocr ID-vlm an@x.test Mr. Smith")
            for other in ("ner", "ocr", "vlm"):
                self.assertEqual(f"secret-{other}" in out, source != other)
                self.assertEqual(f"ID-{other}" in out, source != other)
            self.assertNotIn("an@x.test", out)  # rule cũ không có applies_to vẫn dùng chung
            self.assertEqual("Smith" in out, source != "ocr")
        self.edit("dictionary.json", lambda d: d.update(terms=[]))
        sess.set_source("vlm")
        self.assertRegex(sess.mask_text("secret-vlm"), r"^\[SECRET_\d+\]$")
        fresh = self.det.session()
        fresh.set_source("vlm")
        self.assertEqual(fresh.mask_text("secret-vlm"), "secret-vlm")

    def test_source_switch_keeps_csv_data_of_the_request(self):
        sess = self.det.session()
        (self.data / "customers.csv").write_text("customer_id,full_name\nKH002,Nguyễn Văn Bảo\n", encoding="utf-8")
        self.det.reload_if_changed()
        sess.set_source("ocr")
        self.assertEqual(sess.mask_text("Nguyễn Văn An"), "[CUSTOMER_NAME_1]")
        fresh = self.det.session()
        fresh.set_source("vlm")
        self.assertEqual(fresh.mask_text("Nguyễn Văn Bảo"), "[CUSTOMER_NAME_1]")
        self.assertEqual(sess.mask_text("Nguyễn Văn An"), "[CUSTOMER_NAME_1]")

    def test_invalid_scope_fails_closed_even_on_disabled_rules(self):
        for sources in ([], ["ocr", "ocr"], ["text"], "ocr", [None], [["ocr"]]):
            for name in ("dictionary.json", "regex.json", "names.json"):
                with self.subTest(sources=sources, name=name):
                    original = (self.rules / name).read_text(encoding="utf-8")
                    def change(d):
                        entry = d["terms"][0] if name == "dictionary.json" else d["patterns"][0] if name == "regex.json" else d
                        entry["applies_to"] = sources
                    self.edit(name, change)
                    with self.assertRaisesRegex(ValueError, "applies_to"):
                        self.det.session()
                    (self.rules / name).write_text(original, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
