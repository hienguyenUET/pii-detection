"""Kết nối Postgres của backend: schema accounts (bảng users), chat (lịch sử hội thoại, phiên thu hồi) và company
(dữ liệu khách hàng giả, web/company.py).

Role của backend (dept_backend, tạo bởi db/setup.py) sở hữu ba schema này và không đọc được schema policy của
proxy; proxy chỉ được SELECT accounts và company. Chuỗi kết nối: WEB_DATABASE_URL, không có thì đọc file
WEB_DATABASE_URL_FILE (mặc định backend/secrets/database.url, db/setup.py ghi, quyền 600). Không in chuỗi này.

Mỗi việc lấy một kết nối từ pool (connect()): commit khi khối with xong, rollback khi lỗi. Bảng được tạo lúc
khởi động (ensure_schema, CREATE ... IF NOT EXISTS).
"""
import os
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

ROOT = Path(__file__).resolve().parent.parent  # backend/
URL_FILE = Path(os.environ.get('WEB_DATABASE_URL_FILE', ROOT / 'secrets' / 'database.url'))
POOL_SIZE = int(os.environ.get('WEB_DB_POOL_SIZE', '10'))
TIMEOUT = 10  # giây chờ một kết nối rảnh / chờ Postgres lúc khởi động


def database_url() -> str:
    if url := os.environ.get('WEB_DATABASE_URL'):
        return url
    try:
        return URL_FILE.read_text().strip()
    except FileNotFoundError:
        raise RuntimeError(f'thiếu {URL_FILE}: chạy uv run db/setup.py (Docker: docker compose run --rm init)') from None


class Database:
    def __init__(self, url: str):
        self.pool = ConnectionPool(url, min_size=1, max_size=POOL_SIZE, timeout=TIMEOUT, open=False, name='web',
                                   kwargs={'row_factory': dict_row}, check=ConnectionPool.check_connection)

    def open(self) -> 'Database':
        self.pool.open(wait=True, timeout=TIMEOUT)
        return self

    def close(self) -> None:
        self.pool.close()

    @contextmanager
    def connect(self):
        with self.pool.connection() as con:
            yield con


_database: Database | None = None
_lock = Lock()


def get() -> Database:
    """Database dùng chung của tiến trình, mở ở lần gọi đầu."""
    global _database
    with _lock:
        if _database is None:
            _database = Database(database_url()).open()
        return _database


def use(database: Database | None) -> None:
    """Thay database dùng chung (test)."""
    global _database
    with _lock:
        _database = database


@contextmanager
def connect():
    with get().connect() as con:
        yield con


def ensure_schema(con) -> None:
    from web import auth, company, history  # tránh import vòng: history dùng module này
    con.execute(auth.USERS_SCHEMA)
    con.execute(history.SCHEMA)
    con.execute(company.SCHEMA)


Error = psycopg.Error
