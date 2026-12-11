"""Test network/db/setup.py trên Postgres tạm: schema, chủ sở hữu và quyền của bảng accounts.users.

    cd network && uv run python -m unittest db.test_setup
"""
import importlib.util
import unittest
from pathlib import Path

import psycopg

SETUP = Path(__file__).resolve().parent / "setup.py"
HASH = "pbkdf2_sha256$600000$00$00"  # chỉ cần đúng tiền tố, không phải mật khẩu thật


def load_setup():
    spec = importlib.util.spec_from_file_location("dept_db_setup_test", SETUP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SetupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.setup_module = load_setup()
        cls.database = cls.setup_module.temporary_database()
        cls.urls = cls.database.__enter__()
        cls.addClassCleanup(cls.database.__exit__, None, None, None)

    def connect(self, who: str):
        return psycopg.connect(self.urls[who], autocommit=True)

    def test_users_table_belongs_to_admin_role(self):
        with self.connect("superuser") as con:
            owner = con.execute("SELECT tableowner FROM pg_tables WHERE schemaname = 'accounts' "
                                "AND tablename = 'users'").fetchone()
            role = con.execute("SELECT current_setting('is_superuser')").fetchone()
        self.assertIsNotNone(owner, "thiếu bảng accounts.users")
        self.assertTrue(owner[0].endswith("_admin"))
        self.assertEqual(role[0], "on")

    def test_admin_role_can_manage_accounts(self):
        with self.connect("admin") as con:
            con.execute("INSERT INTO accounts.users (username, password_hash, role) VALUES (%s, %s, 'admin')",
                        ("an", HASH))
            row = con.execute("SELECT role, disabled, created_at IS NOT NULL, last_login_at FROM accounts.users "
                              "WHERE username = 'an'").fetchone()
            con.execute("DELETE FROM accounts.users WHERE username = 'an'")
        self.assertEqual(row, ("admin", False, True, None))

    def test_constraints_reject_unknown_role_and_plain_password(self):
        with self.connect("admin") as con:
            for username, password_hash, role in (("b", HASH, "user"), ("c", "matkhau", "viewer"), ("", HASH, "viewer")):
                with self.subTest(username=username, role=role), self.assertRaises(psycopg.errors.CheckViolation):
                    con.execute("INSERT INTO accounts.users (username, password_hash, role) VALUES (%s, %s, %s)",
                                (username, password_hash, role))

    def test_proxy_role_cannot_read_password_hashes(self):
        with self.connect("proxy") as con, self.assertRaises(psycopg.errors.InsufficientPrivilege):
            con.execute("SELECT password_hash FROM accounts.users")

    def test_admin_role_cannot_touch_policy(self):
        with self.connect("admin") as con, self.assertRaises(psycopg.errors.InsufficientPrivilege):
            con.execute("CREATE TABLE policy.x (id int)")

    def test_rerun_keeps_existing_accounts(self):
        with self.connect("admin") as con:
            con.execute("INSERT INTO accounts.users (username, password_hash, role) VALUES ('giu', %s, 'viewer')",
                        (HASH,))
        superuser = psycopg.conninfo.conninfo_to_dict(self.urls["superuser"])
        dbname = superuser.pop("dbname")
        admin_url = psycopg.conninfo.make_conninfo("", **superuser, dbname="postgres")
        roles = {service: psycopg.conninfo.conninfo_to_dict(self.urls[service])["user"]
                 for service in self.setup_module.ROLES}
        passwords = {service: psycopg.conninfo.conninfo_to_dict(self.urls[service])["password"]
                     for service in self.setup_module.ROLES}
        self.setup_module.provision(admin_url, dbname, roles, passwords)
        with self.connect("admin") as con:
            kept = con.execute("SELECT count(*) FROM accounts.users WHERE username = 'giu'").fetchone()[0]
            con.execute("DELETE FROM accounts.users WHERE username = 'giu'")
        self.assertEqual(kept, 1)


if __name__ == "__main__":
    unittest.main()
