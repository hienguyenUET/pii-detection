"""Test kho policy masking có version (proxy/policy_store.py) trên database Postgres tạm (proxy/pg_test.py),
không đụng database thật.

Chạy từ network/: uv run python -m unittest proxy.test_policy_store
"""
import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import psycopg

from proxy import database, detector, parsers, policy_store
from proxy.detector import Detector
from proxy.ner.client import NerClient
from proxy.pg_test import temporary_database
from proxy.policy_store import PolicyStore, main

CATALOG = {"customers": {"key": "customer_id", "columns": {"full_name": "CUSTOMER_NAME"}}}


class PolicyStoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        resources.enter_context(patch.object(detector, "NER", NerClient(None)))
        cls.urls = resources.enter_context(temporary_database())
        cls.db = database.Database(cls.urls["proxy"]).open()
        resources.callback(cls.db.close)

    def setUp(self):
        # Mỗi test một kho trống: xoá bảng (trigger chỉ chặn UPDATE / DELETE / TRUNCATE từng dòng, không chặn DROP).
        with self.db.connect() as con:
            con.execute("DROP TABLE IF EXISTS policy.policy_draft, policy.policy_tags, policy.endpoint_config, "
                        "policy.endpoint_revisions, policy.policy_events, policy.policy_state, policy.policy_versions")
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = PolicyStore(self.db)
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
        self.assertIsNone(self.store.bootstrap())  # đã có bản sửa: không import lại
        snapshot = self.store.current()
        self.assertEqual((snapshot.version, snapshot.endpoints_revision, len(snapshot.sha256)), (1, 1, 64))
        self.assertIn("HR", snapshot.policy["departments"])
        self.assertTrue(snapshot.patterns and snapshot.terms is not None)
        self.assertEqual([(e["action"], e["version"]) for e in self.store.events()],
                         [("tag", 1), ("activate", 1), ("create", 1)])
        self.assertEqual([(t["tag"], t["version"], t["active"]) for t in self.store.tags()], [(1, 1, True)])
        # Bản sửa chỉ chứa rule; bảng endpoint nằm riêng.
        self.assertNotIn("endpoints", self.store.get()["content"])
        self.assertEqual(self.store.endpoints()["content"], policy_store.read_files()["endpoints"])

    def test_old_store_keeps_its_endpoints_and_versions(self):
        # Kho cũ: bản sửa có phần endpoints (khác file) và thiếu names; chưa có bảng version / endpoint_config.
        PolicyStore(self.db).ensure_schema()
        with self.db.connect() as con:
            con.execute("DROP TABLE policy.policy_tags, policy.endpoint_config, policy.endpoint_revisions")
        old = policy_store.read_files()
        old.pop("names")
        old["endpoints"] = {"hosts": [{"host": "claude.ai"}], "endpoints": []}
        old["regex"]["patterns"][0]["enabled"] = False  # khác file: phải được giữ khi nâng cấp
        with self.db.connect() as con:
            for _ in range(2):
                version = con.execute(
                    "INSERT INTO policy.policy_versions (created_at, author, note, sha256, content) "
                    "VALUES ('x', 'cũ', 'bản cũ', %s, %s) RETURNING version",
                    (policy_store.content_hash(old), json.dumps(old, ensure_ascii=False))).fetchone()["version"]
            con.execute("INSERT INTO policy.policy_state VALUES (1, %s, 'x', 'cũ')", (version,))
        with self.assertRaises(ValueError):
            self.store.current()  # thiếu names: chặn
        # Mỗi bản sửa cũ thành version cùng số; bảng endpoint lấy từ bản đang chạy.
        self.assertEqual([(t["tag"], t["version"]) for t in self.store.tags()], [(2, 2), (1, 1)])
        table = self.store.endpoints()
        # Bảng cũ chưa có "parsers": chuyển trong bộ nhớ (thêm parser có sẵn), không ghi DB, revision không đổi.
        self.assertEqual(table["content"], {**old["endpoints"], "parsers": parsers.DEFAULT_PARSERS})
        with self.db.connect() as con:
            stored = con.execute("SELECT content, revision FROM policy.endpoint_config WHERE id = 1").fetchone()
        self.assertEqual((json.loads(stored["content"]), stored["revision"]), (old["endpoints"], table["revision"]))
        created = self.store.bootstrap()
        self.assertEqual(created, version + 1)
        current = self.store.get()
        self.assertEqual(current["author"], "bootstrap")
        self.assertFalse(current["content"]["regex"]["patterns"][0]["enabled"])
        self.assertNotIn("endpoints", current["content"])
        self.store.invalidate()
        snapshot = self.store.current()
        self.assertIsNotNone(snapshot.endpoints.host("claude.ai"))
        self.assertIsNone(snapshot.endpoints.host("api.anthropic.com"))
        self.assertIsNone(self.store.bootstrap())
        self.assertEqual(self.store.tag("admin"), 3)  # version mới tiếp số sau

    def test_save_section_replaces_one_rule_part_and_checks_base_version(self):
        self.store.bootstrap()
        terms = {"terms": [{"label": "SECRET", "rule": "secret", "values": ["Sao Mai"]}]}
        version, created = self.store.save_section("dictionary", terms, "admin", "thêm", base_version=1, activate=True)
        self.assertEqual((version, created), (2, True))
        self.assertEqual(self.store.get()["content"]["dictionary"], terms)
        self.assertEqual(self.store.get(2)["content"]["regex"], self.store.get(1)["content"]["regex"])
        with self.assertRaises(policy_store.Conflict):
            self.store.save_section("dictionary", terms, "admin", base_version=1)
        with self.assertRaises(ValueError):
            self.store.save_section("regex", {"patterns": [{"rule": "x", "label": "X_ID", "pattern": "("}]}, "admin",
                                    base_version=2)
        with self.assertRaises(ValueError):  # bảng endpoint không còn là một phần của bản sửa
            self.store.save_section("endpoints", {"hosts": [], "endpoints": []}, "admin", base_version=2)

    def test_save_sections_rechecks_base_if_activation_changes_before_create(self):
        self.store.bootstrap()
        original = self.store.create
        other = self.changed(lambda c: c["policy"]["detection"].update(ner_min_score=0.8))
        version, _ = original(other, "khác")

        def create_after_activation(*args, **kwargs):
            self.store.activate(version, "khác")
            return original(*args, **kwargs)

        with patch.object(self.store, "create", side_effect=create_after_activation):
            with self.assertRaises(policy_store.Conflict):
                self.store.save_sections({"dictionary": {"terms": []}}, "admin", base_version=1, activate=True)
        self.assertEqual(self.store.get()["version"], version)
        self.assertEqual(len(self.store.versions()), 2)

    def test_endpoints_apply_at_once_without_a_new_version(self):
        self.store.bootstrap()
        snapshot = self.store.current()
        table = {"hosts": [{"host": "claude.ai", "action": "block"}], "endpoints": []}
        self.assertEqual(self.store.save_endpoints(table, "admin", 1, "chặn claude.ai"), 2)
        self.store.invalidate()
        now = self.store.current()
        self.assertEqual((now.version, now.endpoints_revision), (snapshot.version, 2))  # không có bản sửa mới
        self.assertIsNotNone(now.endpoints.host("claude.ai"))
        self.assertEqual(len(self.store.versions()), 1)
        with self.assertRaises(policy_store.Conflict):  # sửa từ bản đã cũ
            self.store.save_endpoints({"hosts": [], "endpoints": []}, "admin", 1)
        with self.assertRaises(ValueError):
            self.store.save_endpoints({"hosts": "sai"}, "admin", 2)
        self.assertEqual(self.store.save_endpoints(table, "admin", 2), 2)  # không đổi gì: không tăng
        # Đổi từ tiến trình khác: proxy thấy trong CHECK_EVERY giây.
        other = PolicyStore(self.db)
        other.save_endpoints({"hosts": [], "endpoints": []}, "khác", 2)
        with patch.object(policy_store, "CHECK_EVERY", 0):
            self.assertIsNone(self.store.current().endpoints.host("claude.ai"))
        with self.db.connect() as con:
            history = con.execute("SELECT revision, author, note FROM policy.endpoint_revisions ORDER BY revision")
            self.assertEqual([tuple(r.values()) for r in history.fetchall()],
                             [(1, "bootstrap", "bảng endpoint tách khỏi version"), (2, "admin", "chặn claude.ai"),
                              (3, "khác", "")])
        for statement in ("UPDATE policy.endpoint_revisions SET note = 'x'", "DELETE FROM policy.endpoint_revisions"):
            with self.subTest(statement=statement), self.assertRaises(psycopg.errors.RaiseException):
                with self.db.connect() as con:
                    con.execute(statement)
        with self.db.connect() as con:  # bảng endpoint hỏng: chặn mọi request
            con.execute("UPDATE policy.endpoint_config SET content = '{\"hosts\": 1}', revision = 9")
        with patch.object(policy_store, "CHECK_EVERY", 0), self.assertRaises(ValueError):
            self.store.current()

    def test_tag_always_creates_a_version_of_the_current_rules(self):
        self.store.bootstrap()
        self.assertEqual(self.store.tag("admin", "không đổi gì"), 2)
        self.assertEqual(self.store.tag("admin"), 3)  # vẫn tạo dù trùng version trước
        terms = {"terms": [{"label": "SECRET", "rule": "secret", "values": ["Sao Mai"]}]}
        revision, _ = self.store.save_section("dictionary", terms, "admin", base_version=1, activate=True)
        self.assertEqual(self.store.tag("admin", "có keyword"), 4)
        tags = {t["tag"]: t for t in self.store.tags()}
        self.assertEqual((tags[3]["version"], tags[4]["version"], tags[4]["active"], tags[3]["active"]),
                         (1, revision, True, False))
        self.assertEqual([v["tags"] for v in self.store.versions()], [[4], [1, 2, 3]])
        # Kích hoạt version = quay rule về lúc chụp.
        self.assertEqual(self.store.activate_tag(3, "admin"), 1)
        self.store.invalidate()
        self.assertEqual(self.store.current().version, 1)
        self.assertEqual([e["note"] for e in self.store.events() if e["action"] == "activate"][0], "quay về v3")
        with self.assertRaises(ValueError):
            self.store.activate_tag(99, "admin")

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
        for statement in ("UPDATE policy.policy_versions SET note = 'x'", "DELETE FROM policy.policy_versions",
                          "TRUNCATE policy.policy_versions CASCADE"):
            with self.subTest(statement=statement), self.assertRaises(psycopg.errors.RaiseException):
                with self.db.connect() as con:
                    con.execute(statement)
        self.assertEqual(len(self.store.versions()), 1)

    def test_cache_is_reused_and_a_corrupt_active_version_fails_closed(self):
        self.store.bootstrap()
        first = self.store.current()
        self.assertIs(self.store.current(), first)  # không parse lại khi không đổi
        with patch.object(policy_store, "CHECK_EVERY", 0):
            self.assertIs(self.store.current(), first)  # hỏi lại DB, cùng version -> cùng object
        with self.db.connect() as con:  # mô phỏng sửa tay vào DB
            con.execute("ALTER TABLE policy.policy_versions DISABLE TRIGGER policy_versions_immutable")
            con.execute("UPDATE policy.policy_versions SET content = '{}' WHERE version = 1")
            con.execute("ALTER TABLE policy.policy_versions ENABLE TRIGGER policy_versions_immutable")
        fresh = PolicyStore(self.db)  # proxy khởi động lại với DB hỏng
        for _ in range(2):
            with self.assertRaises(ValueError):
                fresh.current()

    def test_activation_from_another_process_is_picked_up(self):
        self.store.bootstrap()
        self.store.create(self.changed(lambda c: c["policy"].update(detection={"ner_min_score": 0.5})), "it1")
        proxy_side = PolicyStore(self.db)
        self.assertEqual(proxy_side.current().version, 1)
        self.store.activate(2, "it1")  # ví dụ CLI
        self.assertEqual(proxy_side.current().version, 1)  # chưa tới lần hỏi lại
        with patch.object(policy_store, "CHECK_EVERY", 0):
            self.assertEqual(proxy_side.current().version, 2)

    def test_missing_store_fails_closed(self):
        with self.assertRaises(ValueError):
            self.store.current()
        broken = PolicyStore(database.Database("postgresql://127.0.0.1:1/none?connect_timeout=1"))
        with self.assertRaises(ValueError):
            broken.current()  # Postgres không kết nối được

    def test_import_sqlite_keeps_versions_and_history(self):
        old = PolicyStore(self.db)
        old.bootstrap()
        content = old.get()["content"]
        second = self.changed(lambda c: c["policy"].update(detection={"ner_min_score": 0.5}))
        path = Path(self.tmp.name) / "policy.db"
        con = sqlite3.connect(path)
        con.executescript("""
            CREATE TABLE policy_versions (version INTEGER PRIMARY KEY, created_at TEXT, author TEXT, note TEXT,
                                          sha256 TEXT, content TEXT);
            CREATE TABLE policy_state (id INTEGER PRIMARY KEY, active_version INTEGER, activated_at TEXT,
                                       activated_by TEXT);
            CREATE TABLE policy_events (id INTEGER PRIMARY KEY, at TEXT, action TEXT, version INTEGER, author TEXT,
                                        note TEXT);""")
        for version, body in ((1, content), (3, second)):
            con.execute("INSERT INTO policy_versions VALUES (?, 't', 'it1', '', ?, ?)",
                        (version, policy_store.content_hash(body), json.dumps(body)))
        con.execute("INSERT INTO policy_events VALUES (7, 't', 'create', 3, 'it1', '')")
        con.execute("INSERT INTO policy_state VALUES (1, 3, 't', 'it1')")
        con.commit()
        con.close()
        with self.assertRaises(ValueError):
            self.store.import_sqlite(path)  # kho đã có version: không ghi đè
        with self.db.connect() as con:
            con.execute("DROP TABLE policy.policy_tags, policy.endpoint_config, policy.endpoint_revisions, "
                        "policy.policy_events, policy.policy_state, policy.policy_versions")
        self.store = PolicyStore(self.db)
        self.assertEqual(self.store.import_sqlite(path), 2)
        self.assertEqual(self.store.current().version, 3)
        self.assertEqual([v["version"] for v in self.store.versions()], [3, 1])
        self.assertEqual(self.store.create(content, "it1"), (4, True))  # số mới tiếp sau số đã chuyển
        self.assertEqual(self.store.events()[0]["action"], "create")

    def test_cli_import_export_activate(self):
        out = Path(self.tmp.name) / "export"
        with patch.object(policy_store.database, "DB", self.db), patch("sys.stdout"):
            self.assertEqual(main(["import", "--author", "it1", "--activate"]), 0)
            self.assertEqual(main(["export", "--out", str(out)]), 0)
            regex = json.loads((out / "regex.json").read_text(encoding="utf-8"))
            regex["patterns"][0]["enabled"] = False
            (out / "regex.json").write_text(json.dumps(regex), encoding="utf-8")
            self.assertEqual(main(["import", "--from", str(out), "--author", "it1"]), 0)
            self.assertEqual(main(["activate", "2", "--author", "it1"]), 0)
        self.assertEqual(self.store.current().version, 2)
        (out / "names.json").write_text("{", encoding="utf-8")
        with patch.object(policy_store.database, "DB", self.db), patch("sys.stderr"):
            self.assertEqual(main(["import", "--from", str(out), "--author", "it1"]), 1)
        self.assertEqual(len(self.store.versions()), 2)


if __name__ == "__main__":
    unittest.main()
