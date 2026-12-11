"""Chuyển một lần dữ liệu SQLite cũ của backend sang Postgres:
    data/company.db  bảng users            -> accounts.users
    history/chat.db  hội thoại, tin nhắn, tệp, phiên thu hồi -> schema chat (giữ nguyên id)

Chỉ chạy khi accounts.users còn trống (không ghi đè). Mọi thứ trong một giao dịch: lỗi thì không ghi gì.
Xong thì xoá bảng users khỏi company.db (file này được mount vào mọi laptop, không được chứa hash mật khẩu);
--keep-sqlite để giữ. history/chat.db để nguyên làm bản sao, xoá tay khi đã kiểm tra.

    uv run python -m web.migrate_sqlite [--company-db data/company.db] [--chat-db history/chat.db] [--keep-sqlite]
"""
import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from web import database

ROOT = Path(__file__).resolve().parent.parent  # backend/
TABLES = {  # bảng -> cột, theo thứ tự chép (khoá ngoại)
    'conversations': ('id', 'username', 'title', 'created_at', 'updated_at'),
    'messages': ('id', 'conversation_id', 'role', 'original_content', 'masked_content', 'model', 'effort', 'status',
                 'bookmarked', 'created_at'),
    'attachments': ('id', 'message_id', 'kind', 'media_type', 'size', 'original_name', 'masked_name',
                    'original_content', 'masked_content'),
    'revoked_sessions': ('id', 'expires_at'),
    'session_epochs': ('username', 'not_before'),
}
USER_COLUMNS = ('username', 'password_hash', 'role', 'department', 'full_name', 'device_id')


def read(path: Path, table: str, columns) -> list[tuple]:
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True)) as con:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is None:
            return []
        return con.execute(f'SELECT {", ".join(columns)} FROM {table} ORDER BY rowid').fetchall()


def clean(table: str, row: tuple) -> tuple:
    """SQLite -> Postgres: bookmarked 0/1 -> bool, tệp gốc luôn là bytes, bỏ ký tự NUL khỏi chữ."""
    values = dict(zip(TABLES[table], row))
    if table == 'messages':
        values['bookmarked'] = bool(values['bookmarked'])
    if table == 'attachments' and isinstance(values['original_content'], str):
        values['original_content'] = values['original_content'].encode()
    return tuple(value.replace('\x00', '') if isinstance(value, str) else value for value in values.values())


def migrate(company_db: Path, chat_db: Path, keep_sqlite: bool = False) -> dict:
    users = read(company_db, 'users', USER_COLUMNS)
    rows = {table: [clean(table, row) for row in read(chat_db, table, columns)] for table, columns in TABLES.items()}
    known = {user[0] for user in users}
    orphans = {row[0] for row in rows['conversations'] if row[1] not in known}  # chủ đã bị xoá: bỏ
    rows['conversations'] = [row for row in rows['conversations'] if row[0] not in orphans]
    rows['messages'] = [row for row in rows['messages'] if row[1] not in orphans]
    kept = {row[0] for row in rows['messages']}
    rows['attachments'] = [row for row in rows['attachments'] if row[1] in kept]
    with database.connect() as con:
        database.ensure_schema(con)
        con.execute('LOCK TABLE accounts.users IN SHARE ROW EXCLUSIVE MODE')
        if con.execute('SELECT 1 FROM accounts.users LIMIT 1').fetchone():
            raise RuntimeError('accounts.users đã có dữ liệu, không ghi đè')
        with con.cursor() as cur:
            cur.executemany(f'INSERT INTO accounts.users ({", ".join(USER_COLUMNS)}) '
                            f'VALUES ({", ".join(["%s"] * len(USER_COLUMNS))})', users)
            for table, columns in TABLES.items():
                cur.executemany(f'INSERT INTO chat.{table} ({", ".join(columns)}) '
                                f'VALUES ({", ".join(["%s"] * len(columns))})', rows[table])
        for table in ('messages', 'attachments'):  # id mới tiếp sau id đã chép
            con.execute(f"SELECT setval(pg_get_serial_sequence('chat.{table}', 'id'), "
                        f"(SELECT COALESCE(MAX(id), 0) + 1 FROM chat.{table}), false)")
    if users and not keep_sqlite:
        with closing(sqlite3.connect(company_db)) as con:
            con.execute('DROP TABLE users')
            con.commit()
            con.execute('VACUUM')  # không để hash mật khẩu sót lại trong trang trống của file
    return {'users': len(users), **{table: len(items) for table, items in rows.items()},
            'skipped_conversations': len(orphans)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Chuyển users + lịch sử chat từ SQLite sang Postgres (một lần)')
    parser.add_argument('--company-db', type=Path, default=ROOT / 'data' / 'company.db')
    parser.add_argument('--chat-db', type=Path, default=ROOT / 'history' / 'chat.db')
    parser.add_argument('--keep-sqlite', action='store_true', help='không xoá bảng users khỏi company.db')
    args = parser.parse_args(argv)
    try:
        counts = migrate(args.company_db, args.chat_db, args.keep_sqlite)
    except (RuntimeError, sqlite3.Error, database.Error) as error:
        print(f'lỗi: {error}', file=sys.stderr)
        return 1
    print('đã chuyển: ' + ', '.join(f'{name} {count}' for name, count in counts.items()))
    if counts['users'] and not args.keep_sqlite:
        print(f'đã xoá bảng users khỏi {args.company_db}')
    print(f'{args.chat_db} giữ nguyên làm bản sao; xoá khi đã kiểm tra.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
