"""Pool Postgres cho kho policy của network (schema policy, role dept_proxy).

Chuỗi kết nối từ PROXY_DATABASE_URL hoặc PROXY_DATABASE_URL_FILE (network/secrets/database.url).
Khởi tạo bằng uv run network/db/setup.py ở gốc repo; không đọc tài khoản hay lịch sử chat.
Mỗi connect() commit khi xong, rollback khi lỗi. Không in credential.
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
        raise RuntimeError(f'thiếu {URL_FILE}: chạy uv run network/db/setup.py (Docker: docker compose run --rm init)') from None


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


DB = Lazy()  # dùng chung cho PolicyStore
