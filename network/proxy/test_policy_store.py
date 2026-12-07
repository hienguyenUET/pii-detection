"""Test kho policy masking có version (proxy/policy_store.py) trên DB tạm, không đụng network/policy/policy.db.

Chạy từ network/: uv run python -m unittest proxy.test_policy_store
"""
import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from proxy import detector, policy_store
from proxy.detector import Detector
from proxy.ner_client import NerClient
from proxy.policy_store import PolicyStore, main

CATALOG = {"customers": {"key": "customer_id", "columns": {"full_name": "CUSTOMER_NAME"}}}


class PolicyStoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved_ner, detector.NER = detector.NER, NerClient(None)

    @classmethod
    def tearDownClass(cls):
        detector.NER = cls.saved_ner

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = PolicyStore(root / "policy.db")
        self.data = root / "data"
        self.data.mkdir()
        (self.data / "catalog.json").write_text(json.dumps(CATALOG), encoding="utf-8")
        (self.data / "customers.csv").write_text("customer_id,full_name\nKH001,Nguyễn Văn An\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def changed(self, change) -> dict:
        content = copy.deepcopy(self.store.get()["content"])
        change(content)
        return content

    def test_bootstrap_imports_the_files_once(self):
        self.assertEqual(self.store.bootstrap(), 1)
        self.assertIsNone(self.store.bootstrap())  # đã có version: không import lại
        snapshot = self.store.current()
        self.assertEqual((snapshot.version, len(snapshot.sha256)), (1, 64))
        self.assertIn("HR", snapshot.policy["departments"])
        self.assertTrue(snapshot.patterns and snapshot.terms is not None)
        self.assertEqual([(e["action"], e["version"]) for e in self.store.events()], [("activate", 1), ("create", 1)])

    def test_new_version_takes_effect_only_when_activated(self):
        self.store.bootstrap()
        det = Detector(self.data, source=self.store)
        text = "Mã nhân viên NV-0042 nghỉ phép"
        self.assertEqual(det.session().mask_text(text), text)
        rule = {"label": "EMPLOYEE_ID", "rule": "employee_id", "pattern": r"NV-\d{4}"}
        content = self.changed(lambda c: c["regex"]["patterns"].insert(0, rule))
        version, created = self.store.create(content, "it1", "thêm mã nhân viên")
        self.assertEqual((version, created), (2, True))
        self.assertEqual(det.session().mask_text(text), text)  # chưa kích hoạt
        self.store.activate(2, "it1")
        sess = det.session()
        self.assertEqual(sess.mask_text(text), "Mã nhân viên [EMPLOYEE_ID_1] nghỉ phép")
        self.assertEqual(sess.snapshot.version, 2)
        self.store.activate(1, "it1", "quay lại")  # quay lại bản cũ
        self.assertEqual(det.session().mask_text(text), text)
        self.assertEqual([v["version"] for v in self.store.versions() if v["active"]], [1])

    def test_dictionary_terms_follow_the_version(self):
        self.store.bootstrap()
        det = Detector(self.data, source=self.store)
        term = {"label": "PROJECT", "rule": "codename", "values": ["Hoa Sen"]}
        self.store.create(self.changed(lambda c: c["dictionary"]["terms"].append(term)), "it1", activate=True)
        self.assertEqual(det.session().mask_text("Dự án Hoa Sen của Nguyễn Văn An"),
                         "Dự án [PROJECT_1] của [CUSTOMER_NAME_1]")

    def test_same_content_does_not_create_a_version(self):
        self.store.bootstrap()
        self.assertEqual(self.store.create(self.store.get()["content"], "it1"), (1, False))
        self.assertEqual(len(self.store.versions()), 1)

    def test_invalid_content_is_never_written(self):
        self.store.bootstrap()
        bad = [
            lambda c: c["regex"]["patterns"].append({"label": "X_ID", "rule": "bad", "pattern": "("}),
            lambda c: c["policy"]["departments"]["HR"].update(allow_labels=["lowercase"]),
            lambda c: c["policy"]["departments"]["HR"].update(unknown_key=True),
            lambda c: c["policy"].update(detection={"ner_min_score": 2}),
            lambda c: c["policy"].pop("default"),
            lambda c: c.pop("names"),
        ]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.create(self.changed(change), "it1", activate=True)
        self.assertEqual(len(self.store.versions()), 1)
        with self.assertRaises(ValueError):
            self.store.create(self.store.get()["content"], " ")  # phải có người sửa
        with self.assertRaises(ValueError):
            self.store.activate(99, "it1")

    def test_versions_cannot_be_edited_or_deleted(self):
        self.store.bootstrap()
        con = sqlite3.connect(self.store.path)
        try:
            for sql in ("UPDATE policy_versions SET note = 'x'", "DELETE FROM policy_versions"):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                    con.execute(sql)
        finally:
            con.close()

    def test_cache_is_reused_and_a_corrupt_active_version_fails_closed(self):
        self.store.bootstrap()
        first = self.store.current()
        self.assertIs(self.store.current(), first)  # không parse lại khi không đổi
        with patch.object(policy_store, "CHECK_EVERY", 0):
            self.assertIs(self.store.current(), first)  # hỏi lại DB, cùng version -> cùng object
        con = sqlite3.connect(self.store.path)
        con.execute("DROP TRIGGER policy_versions_no_update")  # mô phỏng sửa tay vào DB
        con.execute("UPDATE policy_versions SET content = '{}' WHERE version = 1")
        con.commit()
        con.close()
        fresh = PolicyStore(self.store.path)  # proxy khởi động lại với DB hỏng
        for _ in range(2):
            with self.assertRaises(ValueError):
                fresh.current()

    def test_missing_store_fails_closed(self):
        with self.assertRaises(ValueError):
            self.store.current()

    def test_cli_import_export_activate(self):
        out = Path(self.tmp.name) / "export"
        with patch("sys.stdout"):
            self.assertEqual(main(["--db", str(self.store.path), "import", "--author", "it1", "--activate"]), 0)
            self.assertEqual(main(["--db", str(self.store.path), "export", "--out", str(out)]), 0)
            regex = json.loads((out / "regex.json").read_text(encoding="utf-8"))
            regex["patterns"][0]["enabled"] = False
            (out / "regex.json").write_text(json.dumps(regex), encoding="utf-8")
            self.assertEqual(main(["--db", str(self.store.path), "import", "--from", str(out), "--author", "it1"]), 0)
            self.assertEqual(main(["--db", str(self.store.path), "activate", "2", "--author", "it1"]), 0)
        self.assertEqual(self.store.current().version, 2)
        (out / "names.json").write_text("{", encoding="utf-8")
        with patch("sys.stderr"):
            self.assertEqual(main(["--db", str(self.store.path), "import", "--from", str(out), "--author", "it1"]), 1)
        self.assertEqual(len(self.store.versions()), 2)


if __name__ == "__main__":
    unittest.main()
