#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["psycopg[binary]>=3.2"]
# ///
"""Dựng database Postgres dùng chung: một database, mỗi phần một schema, mỗi service một role.

    schema    chủ (role)     ai được đọc
    accounts  dept_backend   dept_proxy: chỉ SELECT (phòng ban, quyền admin, tài khoản của laptop)
    chat      dept_backend   chỉ backend (câu hỏi gốc chưa che)
    company   dept_backend   dept_proxy: chỉ SELECT (dữ liệu khách hàng giả cho bộ từ điển che)
    policy    dept_proxy     chỉ proxy (backend xem qua GET /internal/policy)
Mỗi service tự tạo bảng trong schema của nó lúc khởi động (CREATE TABLE IF NOT EXISTS); script này chỉ tạo
database, role, schema và quyền, rồi ghi chuỗi kết nối của từng service vào file riêng (quyền 600):
    backend/secrets/database.url   (WEB_DATABASE_URL_FILE)
    network/secrets/database.url   (PROXY_DATABASE_URL_FILE)
Chạy lại an toàn: giữ mật khẩu đang có trong các file đó (đặt lại cho role nếu lệch), chỉ sinh mật khẩu mới khi chưa
có file. Không in mật khẩu.

    uv run db/setup.py                        # Postgres local, quyền superuser của user hệ điều hành
    uv run db/setup.py --rotate               # đổi mật khẩu cả hai role, ghi lại hai file
    uv run db/setup.py admin-password         # mật khẩu superuser cho container postgres (compose tự chạy: db-secrets)

Biến môi trường: DEPT_DB_ADMIN_URL (postgresql://localhost/postgres), DEPT_DB_NAME (dept). Test dùng
temporary_database(): database và role tên ngẫu nhiên, xoá khi xong.
"""
import argparse
import os
import secrets
import sys
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ROOT = Path(__file__).resolve().parent.parent
ADMIN_URL = os.environ.get('DEPT_DB_ADMIN_URL', 'postgresql://localhost/postgres')
DB_NAME = os.environ.get('DEPT_DB_NAME', 'dept')
ROLES = {'backend': 'dept_backend', 'proxy': 'dept_proxy'}
URL_FILES = {'backend': ROOT / 'backend' / 'secrets' / 'database.url',
             'proxy': ROOT / 'network' / 'secrets' / 'database.url'}
ADMIN_PASSWORD_FILE = ROOT / 'db' / 'secrets' / 'admin_password'
# schema -> service sở hữu
SCHEMAS = {'accounts': 'backend', 'chat': 'backend', 'company': 'backend', 'policy': 'proxy'}
PROXY_READS = ('accounts', 'company')  # schema của backend mà proxy được SELECT


def write_secret(path: Path, text: str, mode: int = 0o600) -> None:
    """Ghi file bí mật: thư mục 700, file 600, thay nguyên file (không để lộ bản ghi dở)."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{secrets.token_hex(4)}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, 'w') as file:
        file.write(text + '\n')
    os.replace(tmp, path)


def service_url(admin: dict, dbname: str, user: str, password: str, host: str | None, port: str | None) -> str:
    host = host or admin.get('host') or 'localhost'
    port = port or admin.get('port') or '5432'
    return make_conninfo('', host=host, port=port, dbname=dbname, user=user, password=password)


def existing_password(path: Path, user: str) -> str | None:
    try:
        info = conninfo_to_dict(path.read_text().strip())
    except (OSError, psycopg.ProgrammingError):
        return None
    return info.get('password') if info.get('user') == user else None


def provision(admin_url: str, dbname: str, roles: dict, passwords: dict) -> None:
    """Tạo (hoặc sửa cho đúng) database, role, schema, quyền. roles / passwords: {'backend': ..., 'proxy': ...}."""
    with psycopg.connect(admin_url, autocommit=True) as admin:
        if admin.execute('SELECT 1 FROM pg_database WHERE datname = %s', (dbname,)).fetchone() is None:
            admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(dbname)))
        for service, role in roles.items():
            exists = admin.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (role,)).fetchone()
            admin.execute(sql.SQL('{} ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}').format(
                sql.SQL('ALTER' if exists else 'CREATE'), sql.Identifier(role), sql.Literal(passwords[service])))
        db = sql.Identifier(dbname)
        admin.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(db))
        for role in roles.values():
            admin.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(db, sql.Identifier(role)))
    target = make_conninfo(admin_url, dbname=dbname)
    with psycopg.connect(target, autocommit=True) as con:
        con.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
        for schema, service in SCHEMAS.items():
            owner, name = sql.Identifier(roles[service]), sql.Identifier(schema)
            con.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}').format(name, owner))
            con.execute(sql.SQL('ALTER SCHEMA {} OWNER TO {}').format(name, owner))
            con.execute(sql.SQL('REVOKE ALL ON SCHEMA {} FROM PUBLIC').format(name))
        backend, proxy = sql.Identifier(roles['backend']), sql.Identifier(roles['proxy'])
        # proxy chỉ đọc accounts và company: bảng có sẵn và bảng backend tạo sau này.
        for schema in map(sql.Identifier, PROXY_READS):
            con.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(schema, proxy))
            con.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}').format(schema, proxy))
            con.execute(sql.SQL('ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} GRANT SELECT ON TABLES TO {}')
                        .format(backend, schema, proxy))


def setup(admin_url: str = ADMIN_URL, dbname: str = DB_NAME, roles: dict = ROLES, url_files: dict = URL_FILES,
          host: str | None = None, port: str | None = None, rotate: bool = False) -> dict:
    """Dựng database rồi ghi chuỗi kết nối của từng service. Trả {'backend': url, 'proxy': url}."""
    passwords = {service: (None if rotate else existing_password(url_files[service], role))
                 or secrets.token_urlsafe(24) for service, role in roles.items()}
    provision(admin_url, dbname, roles, passwords)
    admin = conninfo_to_dict(admin_url)
    urls = {service: service_url(admin, dbname, role, passwords[service], host, port) for service, role in roles.items()}
    for service, url in urls.items():
        if url_files.get(service):
            write_secret(url_files[service], url)
    return urls


@contextmanager
def temporary_database(admin_url: str | None = None):
    """Database + hai role tên ngẫu nhiên cho test, xoá khi xong. Trả {'backend', 'proxy', 'admin'} (chuỗi kết nối)."""
    admin_url = admin_url or os.environ.get('DEPT_TEST_ADMIN_URL', ADMIN_URL)
    suffix = secrets.token_hex(4)
    dbname = f'dept_test_{suffix}'
    roles = {service: f'dept_test_{suffix}_{service}' for service in ROLES}
    try:
        urls = setup(admin_url, dbname, roles, {}, rotate=True)
    except psycopg.OperationalError as error:
        raise RuntimeError(f'Test cần Postgres local (DEPT_TEST_ADMIN_URL={admin_url}): {error}') from error
    try:
        yield {**urls, 'admin': make_conninfo(admin_url, dbname=dbname)}
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(dbname)))
            for role in roles.values():
                admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Dựng database Postgres cho backend và proxy')
    parser.add_argument('command', nargs='?', default='setup', choices=['setup', 'admin-password'])
    parser.add_argument('--admin-url', default=ADMIN_URL, help='kết nối quyền superuser (mặc định: DEPT_DB_ADMIN_URL)')
    parser.add_argument('--admin-password-file', type=Path, help='mật khẩu superuser (Docker: /run/secrets/pg_admin)')
    parser.add_argument('--dbname', default=DB_NAME)
    parser.add_argument('--host', help='host các service dùng để kết nối (Docker: postgres)')
    parser.add_argument('--port')
    parser.add_argument('--backend-url-file', type=Path, default=URL_FILES['backend'])
    parser.add_argument('--proxy-url-file', type=Path, default=URL_FILES['proxy'])
    parser.add_argument('--rotate', action='store_true', help='sinh mật khẩu mới cho cả hai role')
    args = parser.parse_args(argv)
    if args.command == 'admin-password':
        if ADMIN_PASSWORD_FILE.exists():
            print(f'{ADMIN_PASSWORD_FILE} đã có, giữ nguyên.')
        else:
            # 644: image postgres đọc file bằng user postgres (uid khác host); thư mục db/secrets/ vẫn là 700 nên
            # user khác trên host không vào được, container chỉ thấy đúng file được mount.
            write_secret(ADMIN_PASSWORD_FILE, secrets.token_urlsafe(24), 0o644)
            print(f'đã tạo {ADMIN_PASSWORD_FILE}')
        return 0
    admin_url = args.admin_url
    if args.admin_password_file:
        admin_url = make_conninfo(admin_url, password=args.admin_password_file.read_text().strip())
    files = {'backend': args.backend_url_file, 'proxy': args.proxy_url_file}
    try:
        setup(admin_url, args.dbname, ROLES, files, args.host, args.port, args.rotate)
    except psycopg.Error as error:
        print(f'lỗi: {error}', file=sys.stderr)
        return 1
    print(f'database {args.dbname}: schema accounts + chat + company ({ROLES["backend"]}), '
          f'policy ({ROLES["proxy"]}); proxy chỉ đọc accounts + company.')
    for service, path in files.items():
        print(f'  {service:<8} {path} (quyền 600)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
