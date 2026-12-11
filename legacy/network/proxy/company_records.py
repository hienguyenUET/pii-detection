"""Bản ghi khách hàng / hợp đồng cho lớp dictionary của detector, đọc từ schema company trong Postgres.

Backend sở hữu schema (backend/web/company.py, data/seed.py ghi), proxy chỉ được SELECT (db/setup.py). Bảng nào,
cột nào nhạy cảm: data/catalog.json. company.revision tăng mỗi lần dữ liệu đổi (trigger): stamp() hỏi lại số này
mỗi CHECK_EVERY giây, detector dựng lại từ điển khi nó đổi, không cần restart proxy.

Fail closed: Postgres lỗi, thiếu bảng / cột hoặc không có quyền -> raise, proxy chặn request (lúc khởi động: dừng).
"""
import re
import threading
import time

CHECK_EVERY = 2.0  # giây giữa hai lần hỏi company.revision
IDENT = re.compile(r"[a-z_][a-z0-9_]*")  # tên bảng / cột lấy từ catalog.json, ghép thẳng vào câu SQL


class CompanyRecords:
    def __init__(self, db, check_every: float = CHECK_EVERY):
        self.db = db
        self.check_every = check_every
        self._revision, self._checked = None, 0.0
        self._lock = threading.Lock()

    def stamp(self) -> int:
        """Số revision của dữ liệu (cache check_every giây). Lỗi không được cache: lần sau hỏi lại."""
        with self._lock:
            now = time.monotonic()
            if self._revision is None or now - self._checked >= self.check_every:
                with self.db.connect() as con:
                    row = con.execute("SELECT value FROM company.revision").fetchone()
                if row is None:
                    raise ValueError("company.revision trống: chạy uv run data/seed.py")
                self._revision, self._checked = row["value"], now
            return self._revision

    def rows(self, table: str, cols: list[str]):
        for name in (table, *cols):
            if not IDENT.fullmatch(name):
                raise ValueError(f"catalog.json: tên bảng / cột không hợp lệ: {name!r}")
        with self.db.connect() as con:
            have = {r["column_name"] for r in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'company' "
                "AND table_name = %s", (table,))}
            if not have:
                raise ValueError(f"không đọc được bảng company.{table}: chạy uv run db/setup.py rồi uv run data/seed.py")
            missing = [c for c in cols if c not in have]
            if missing:
                raise ValueError(f"catalog.json: company.{table} không có cột {', '.join(missing)}")
            found = con.execute(f"SELECT {', '.join(cols)} FROM company.{table}").fetchall()
        yield from found
