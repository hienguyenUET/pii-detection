#!/usr/bin/env python3
"""Kho policy masking có version (SQLite, mặc định network/policy/policy.db, đổi bằng PROXY_POLICY_DB).

Một version là cả bộ (rules_loader.SECTIONS): policy.json (phòng ban + ngưỡng detection), regex.json, names.json,
dictionary.json. Mọi lớp phát hiện của proxy (dictionary, regex, ứng viên tên, NER, OCR / VLM trên ảnh) dùng cùng
một version cho một request, nên không bao giờ lệch nhau. Version đã ghi không sửa, không xoá được (trigger); muốn đổi
thì tạo version mới rồi kích hoạt. Chỉ ghi được bộ đã qua kiểm tra (rules_loader.build_snapshot).

Bảng:
    policy_versions  version, created_at, author, note, sha256, content (JSON cả bộ)
    policy_state     một dòng: active_version, activated_at, activated_by
    policy_events    lịch sử: create / activate, ai, lúc nào, version nào

Proxy (PolicyStore.current) nạp version đang kích hoạt lúc khởi động và giữ trong RAM; chỉ hỏi lại DB khi file DB
đổi (mtime / cỡ) hoặc đã quá CHECK_EVERY giây (phòng file system có mtime thô), và chỉ parse lại khi version kích hoạt
đổi. DB trống lúc khởi động -> import bộ file hiện có
(proxy/policy.json + proxy/rules/) thành version 1. Version kích hoạt hỏng / không đọc được -> ValueError ở mọi
request (fail closed), không dùng tạm bản cũ.

Sửa policy (chạy từ network/):
    uv run proxy/policy_store.py list
    uv run proxy/policy_store.py show [VERSION] [--section regex]
    uv run proxy/policy_store.py export [VERSION] --out DIR      # ghi 4 file JSON để sửa
    uv run proxy/policy_store.py import [--from DIR] [--policy FILE] --author TÊN [--note "..."] [--activate]
    uv run proxy/policy_store.py activate VERSION --author TÊN [--note "..."]    # cũng dùng để quay lại bản cũ
Mặc định import đọc proxy/rules/ và proxy/policy.json.
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

try:
    from . import names
    from .rules_loader import POLICY_FILE, RULES_DIR, SECTIONS, Snapshot, build_snapshot, content_hash, read_files
except ImportError:  # chạy trực tiếp (uv run proxy/policy_store.py) hoặc import từ reverse_proxy (sys.path = proxy/)
    import names
    from rules_loader import POLICY_FILE, RULES_DIR, SECTIONS, Snapshot, build_snapshot, content_hash, read_files

POLICY_DB = Path(os.environ.get("PROXY_POLICY_DB", Path(__file__).resolve().parents[1] / "policy" / "policy.db"))
CHECK_EVERY = 5.0  # giây: hỏi lại version đang kích hoạt dù file DB có vẻ không đổi

SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_versions (
    version    INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    author     TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    sha256     TEXT NOT NULL,
    content    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_state (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    active_version INTEGER NOT NULL REFERENCES policy_versions(version),
    activated_at   TEXT NOT NULL,
    activated_by   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    action  TEXT NOT NULL CHECK (action IN ('create', 'activate')),
    version INTEGER NOT NULL REFERENCES policy_versions(version),
    author  TEXT NOT NULL,
    note    TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS policy_versions_no_update BEFORE UPDATE ON policy_versions
BEGIN SELECT RAISE(ABORT, 'version policy không sửa được, hãy tạo version mới'); END;
CREATE TRIGGER IF NOT EXISTS policy_versions_no_delete BEFORE DELETE ON policy_versions
BEGIN SELECT RAISE(ABORT, 'version policy không xoá được'); END;
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse(content: dict, version: int | None = None) -> Snapshot:
    return build_snapshot(content, names.NameRules.from_config, version=version)


class PolicyStore:
    def __init__(self, path: Path = POLICY_DB, bootstrap_rules: Path = RULES_DIR, bootstrap_policy: Path = POLICY_FILE):
        self.path = Path(path)
        self.bootstrap_rules, self.bootstrap_policy = Path(bootstrap_rules), Path(bootstrap_policy)
        self._lock = Lock()
        self._stamp, self._snapshot, self._error, self._checked = None, None, None, 0.0

    # --- kết nối -----------------------------------------------------------------------------------------------
    def connect(self, write: bool = False) -> sqlite3.Connection:
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(self.path, timeout=10, isolation_level=None)
            con.executescript(SCHEMA)
        else:
            if not self.path.exists():
                raise ValueError(f"không tìm thấy kho policy {self.path}")
            con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        return con

    # --- ghi ---------------------------------------------------------------------------------------------------
    def create(self, content: dict, author: str, note: str = "", activate: bool = False) -> tuple[int, bool]:
        """Kiểm tra rồi ghi thành version mới. Trùng nội dung với version mới nhất -> không tạo, trả (version đó,
        False). activate=True: kích hoạt luôn (trong cùng transaction)."""
        if not author.strip():
            raise ValueError("thiếu tên người sửa (author)")
        parse(content)  # sai -> ValueError, không ghi gì
        sha = content_hash(content)
        con = self.connect(write=True)
        try:
            con.execute("BEGIN IMMEDIATE")
            last = con.execute("SELECT version, sha256 FROM policy_versions ORDER BY version DESC LIMIT 1").fetchone()
            created = not (last and last["sha256"] == sha)
            if created:
                at = now()
                version = con.execute(
                    "INSERT INTO policy_versions (created_at, author, note, sha256, content) VALUES (?, ?, ?, ?, ?)",
                    (at, author, note, sha, json.dumps(content, ensure_ascii=False))).lastrowid
                con.execute("INSERT INTO policy_events (at, action, version, author, note) VALUES (?, 'create', ?, ?, ?)",
                            (at, version, author, note))
            else:
                version = last["version"]
            if activate:
                self._activate(con, version, author, note)
            con.execute("COMMIT")
            return version, created
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def activate(self, version: int, author: str, note: str = "") -> None:
        if not author.strip():
            raise ValueError("thiếu tên người sửa (author)")
        con = self.connect(write=True)
        try:
            con.execute("BEGIN IMMEDIATE")
            self._activate(con, version, author, note)
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def _activate(self, con, version: int, author: str, note: str) -> None:
        row = con.execute("SELECT content FROM policy_versions WHERE version = ?", (version,)).fetchone()
        if row is None:
            raise ValueError(f"không có version {version}")
        parse(json.loads(row["content"]), version)  # kiểm tra lại: chỉ kích hoạt bộ hợp lệ
        state = con.execute("SELECT active_version FROM policy_state WHERE id = 1").fetchone()
        if state and state["active_version"] == version:
            return
        at = now()
        con.execute("INSERT INTO policy_state (id, active_version, activated_at, activated_by) VALUES (1, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET active_version = excluded.active_version, "
                    "activated_at = excluded.activated_at, activated_by = excluded.activated_by", (version, at, author))
        con.execute("INSERT INTO policy_events (at, action, version, author, note) VALUES (?, 'activate', ?, ?, ?)",
                    (at, version, author, note))

    def bootstrap(self) -> int | None:
        """DB chưa có version nào -> import bộ file hiện có thành version 1 và kích hoạt. Trả version vừa tạo."""
        if self.path.exists():
            con = self.connect()
            try:
                has = con.execute("SELECT name FROM sqlite_master WHERE name = 'policy_state'").fetchone() and \
                    con.execute("SELECT 1 FROM policy_state").fetchone()
            finally:
                con.close()
            if has:
                return None
        content = read_files(self.bootstrap_rules, self.bootstrap_policy)
        version, _ = self.create(content, "bootstrap", "nạp từ proxy/policy.json + proxy/rules/", activate=True)
        return version

    # --- đọc ---------------------------------------------------------------------------------------------------
    def _db_stamp(self):
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return None
        return st.st_mtime_ns, st.st_size

    def current(self) -> Snapshot:
        """Version đang kích hoạt, cache trong RAM. Lỗi được nhớ theo stamp của file DB và raise lại mỗi lần gọi."""
        stamp, clock = self._db_stamp(), time.monotonic()
        with self._lock:
            if stamp is None or stamp != self._stamp or clock - self._checked >= CHECK_EVERY:
                try:
                    self._load()
                    self._error = None
                except (ValueError, OSError, sqlite3.Error) as e:
                    self._snapshot, self._error = None, ValueError(f"kho policy: {e}")
                self._stamp, self._checked = stamp, clock
            if self._error:
                raise self._error
            return self._snapshot

    def _load(self) -> None:
        con = self.connect()
        try:
            state = con.execute("SELECT active_version FROM policy_state WHERE id = 1").fetchone()
            if state is None:
                raise ValueError("chưa có version nào được kích hoạt")
            version = state["active_version"]
            if self._snapshot is not None and self._snapshot.version == version:
                return  # DB đổi (thêm version, sự kiện) nhưng bản đang dùng vẫn vậy: không parse lại
            row = con.execute("SELECT content, sha256 FROM policy_versions WHERE version = ?", (version,)).fetchone()
        finally:
            con.close()
        if row is None:
            raise ValueError(f"không có version {version}")
        content = json.loads(row["content"])
        if content_hash(content) != row["sha256"]:
            raise ValueError(f"version {version}: sha256 không khớp nội dung")
        self._snapshot = parse(content, version)

    def versions(self) -> list[dict]:
        con = self.connect()
        try:
            active = con.execute("SELECT active_version FROM policy_state WHERE id = 1").fetchone()
            rows = con.execute("SELECT version, created_at, author, note, sha256 FROM policy_versions "
                               "ORDER BY version DESC").fetchall()
        finally:
            con.close()
        active = active and active["active_version"]
        return [{**dict(r), "active": r["version"] == active} for r in rows]

    def events(self, limit: int = 50) -> list[dict]:
        con = self.connect()
        try:
            return [dict(r) for r in con.execute(
                "SELECT at, action, version, author, note FROM policy_events ORDER BY id DESC LIMIT ?", (limit,))]
        finally:
            con.close()

    def get(self, version: int | None = None) -> dict | None:
        """Một version (mặc định: đang kích hoạt) kèm nội dung; None nếu không có."""
        con = self.connect()
        try:
            if version is None:
                state = con.execute("SELECT active_version FROM policy_state WHERE id = 1").fetchone()
                if state is None:
                    return None
                version = state["active_version"]
            row = con.execute("SELECT * FROM policy_versions WHERE version = ?", (version,)).fetchone()
            state = con.execute("SELECT * FROM policy_state WHERE id = 1").fetchone()
        finally:
            con.close()
        if row is None:
            return None
        item = {key: row[key] for key in ("version", "created_at", "author", "note", "sha256")}
        item["active"] = bool(state and state["active_version"] == row["version"])
        if item["active"]:
            item["activated_at"], item["activated_by"] = state["activated_at"], state["activated_by"]
        item["content"] = json.loads(row["content"])
        return item


# --- CLI -----------------------------------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Kho policy masking có version")
    parser.add_argument("--db", type=Path, default=POLICY_DB)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="các version, version đang kích hoạt có dấu *")
    show = sub.add_parser("show", help="in nội dung một version (mặc định: đang kích hoạt)")
    show.add_argument("version", nargs="?", type=int)
    show.add_argument("--section", choices=list(SECTIONS))
    export = sub.add_parser("export", help="ghi một version ra 4 file JSON")
    export.add_argument("version", nargs="?", type=int)
    export.add_argument("--out", type=Path, required=True)
    imp = sub.add_parser("import", help="kiểm tra rồi ghi bộ file thành version mới")
    imp.add_argument("--from", dest="rules_dir", type=Path, default=RULES_DIR,
                     help="thư mục có regex.json, names.json, dictionary.json (và policy.json nếu không có --policy)")
    imp.add_argument("--policy", type=Path, help="file policy.json (mặc định: trong --from nếu có, không thì "
                                                 "proxy/policy.json)")
    imp.add_argument("--author", required=True)
    imp.add_argument("--note", default="")
    imp.add_argument("--activate", action="store_true")
    act = sub.add_parser("activate", help="kích hoạt một version (cũng để quay lại bản cũ)")
    act.add_argument("version", type=int)
    act.add_argument("--author", required=True)
    act.add_argument("--note", default="")
    args = parser.parse_args(argv)
    store = PolicyStore(args.db)
    try:
        if args.cmd == "list":
            for v in store.versions():
                mark = "*" if v["active"] else " "
                print(f"{mark} v{v['version']:<4} {v['created_at']}  {v['author']:<12} {v['sha256'][:12]}  {v['note']}")
        elif args.cmd in ("show", "export"):
            item = store.get(args.version)
            if item is None:
                raise ValueError("không có version này")
            if args.cmd == "show":
                out = item["content"][args.section] if args.section else item
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                args.out.mkdir(parents=True, exist_ok=True)
                for section, name in SECTIONS.items():
                    (args.out / name).write_text(json.dumps(item["content"][section], ensure_ascii=False, indent=2)
                                                 + "\n", encoding="utf-8")
                print(f"đã ghi v{item['version']} vào {args.out}")
        elif args.cmd == "import":
            policy = args.policy or (args.rules_dir / "policy.json" if (args.rules_dir / "policy.json").exists()
                                     else POLICY_FILE)
            version, created = store.create(read_files(args.rules_dir, policy), args.author, args.note, args.activate)
            state = "đã tạo" if created else "không đổi so với"
            print(f"{state} v{version}" + (", đang kích hoạt" if args.activate else ""))
        elif args.cmd == "activate":
            store.activate(args.version, args.author, args.note)
            print(f"đang kích hoạt v{args.version}")
    except (ValueError, sqlite3.Error) as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
