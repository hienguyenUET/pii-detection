"""Kết nối Postgres của proxy: schema policy (kho policy masking, policy_store.py) và đọc accounts.users.

Role của proxy (dept_proxy, tạo bởi db/setup.py) sở hữu schema policy, chỉ được SELECT accounts (phòng ban, quyền
admin, tài khoản của laptop) và không có quyền gì trên schema chat (câu hỏi gốc chưa che của web). Chuỗi kết nối:
PROXY_DATABASE_URL, không có thì đọc file PROXY_DATABASE_URL_FILE (mặc định network/secrets/database.url,
db/setup.py ghi, quyền 600). Không in chuỗi này.

Mỗi việc lấy một kết nối từ pool (connect()): commit khi khối with xong, rollback khi lỗi.
"""
import os
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

URL_FILE = Path(os.environ.get('PROXY_DATABASE_URL_FILE',
                               Path(__file__).resolve().parents[1] / 'secrets' / 'database.url'))
POOL_SIZE = int(os.environ.get('PROXY_DB_POOL_SIZE', '10'))
TIMEOUT = 10  # giây chờ một kết nối rảnh / chờ Postgres lúc khởi động

Error = psycopg.Error


def database_url() -> str:
    if url := os.environ.get('PROXY_DATABASE_URL'):
        return url
    try:
        return URL_FILE.read_text().strip()
    except FileNotFoundError:
        raise RuntimeError(f'thiếu {URL_FILE}: chạy uv run db/setup.py (Docker: docker compose run --rm init)') from None


class Database:
    def __init__(self, url: str):
        self.pool = ConnectionPool(url, min_size=1, max_size=POOL_SIZE, timeout=TIMEOUT, open=False, name='proxy',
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


class Lazy:
    """Database mở ở lần dùng đầu (chuỗi kết nối đọc lúc đó, sau load_env_file)."""

    def __init__(self):
        self._database, self._lock = None, Lock()

    def get(self) -> Database:
        with self._lock:
            if self._database is None:
                self._database = Database(database_url()).open()
            return self._database

    @contextmanager
    def connect(self):
        with self.get().connect() as con:
            yield con

    def describe(self) -> str:
        with self.connect() as con:
            row = con.execute('SELECT current_database() AS name, current_user AS role').fetchone()
        return f"postgres {row['name']} ({row['role']})"


DB = Lazy()  # database dùng chung của proxy: policy_store.PolicyStore() và reverse_proxy.user_row
