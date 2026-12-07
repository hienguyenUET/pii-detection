"""Lịch sử hội thoại của web UI: user (bảng users trong company.db) -> conversations -> messages.

Nằm ở file riêng (mặc định backend/history/chat.db, biến WEB_CHAT_DB), không phải data/company.db:
  - proxy dựng lại từ điển nhận diện mỗi khi company.db đổi mtime; ghi tin nhắn vào đó sẽ làm việc này
    xảy ra gần như mỗi request;
  - data/ được mount (chỉ đọc) vào mọi laptop, còn lịch sử thì chỉ chủ hội thoại được xem.
Vì khác file nên SQLite không ràng buộc được conversations.username với users: đổi tên / xoá tài khoản
thì web/app.py tự cập nhật ở đây.

Mỗi tin nhắn có hai bản:
  - original_content: câu người dùng gõ (chưa che) hoặc câu trả lời provider gửi về. Giao diện hội thoại hiện
    bản này cho chính chủ hội thoại: người dùng thấy lại đúng câu mình đã gõ.
  - masked_content: câu đúng như proxy gửi lên provider (đã che theo policy phòng ban), giữ để đối chiếu,
    API của web UI không trả. Câu trả lời không được bỏ che nên hai bản của assistant giống nhau.
Khi gửi lại lịch sử cho model, backend dùng original_content để proxy che lại cả hội thoại trong một lần:
placeholder được đánh số theo thứ tự xuất hiện, nên các câu cũ giữ đúng số như bản đã che đã lưu.

Tệp đính kèm (bảng attachments) cũng giữ hai bản: tên và nội dung gốc (giao diện hiện / tải bản này), tên đã
che và (với tệp chữ) nội dung đã che. Ảnh và PDF được gửi nguyên lên provider vì proxy không quét được, nên không có bản che nội dung.

WEB_CHAT_RETENTION_DAYS: số ngày giữ hội thoại kể từ lần cập nhật cuối; 0 (mặc định) = giữ mãi.

Phiên đăng nhập là token ký (web/sessions.py), backend không lưu phiên; ở đây chỉ có phần thu hồi sớm:
revoked_sessions (id phiên đã đăng xuất, giữ đến khi token hết hạn) và session_epochs (token của username phát
hành trước not_before không còn dùng được: tài khoản bị đổi tên / xoá).
"""
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # backend/
CHAT_DB = Path(os.environ.get('WEB_CHAT_DB', ROOT / 'history' / 'chat.db'))
RETENTION_DAYS = int(os.environ.get('WEB_CHAT_RETENTION_DAYS', '0'))
TITLE_LENGTH = 120

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY,           -- ngẫu nhiên, không đoán được
    username    TEXT NOT NULL,              -- chủ hội thoại = users.username
    title       TEXT NOT NULL,              -- lấy từ câu hỏi đầu (bản gốc)
    created_at  INTEGER NOT NULL,           -- epoch ms
    updated_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS conversations_by_user ON conversations (username, updated_at DESC);
CREATE INDEX IF NOT EXISTS conversations_by_age ON conversations (updated_at);

CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY,   -- tăng dần = thứ tự trong hội thoại
    conversation_id  TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    role             TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    original_content TEXT NOT NULL,
    masked_content   TEXT NOT NULL,
    model            TEXT,                  -- assistant: model và effort đã trả lời
    effort           TEXT,
    status           TEXT NOT NULL DEFAULT 'complete' CHECK (status IN ('complete', 'stopped', 'error')),
    bookmarked       INTEGER NOT NULL DEFAULT 0 CHECK (bookmarked IN (0, 1)),
    created_at       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON messages (conversation_id, id);

CREATE TABLE IF NOT EXISTS attachments (
    id               INTEGER PRIMARY KEY,   -- tăng dần = thứ tự trong câu hỏi
    message_id       INTEGER NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
    kind             TEXT NOT NULL CHECK (kind IN ('text', 'image', 'pdf')),
    media_type       TEXT NOT NULL,
    size             INTEGER NOT NULL,      -- byte của tệp gốc
    original_name    TEXT NOT NULL,
    masked_name      TEXT NOT NULL,
    original_content BLOB NOT NULL,         -- tệp gốc
    masked_content   TEXT                   -- tệp chữ: nội dung đã che; ảnh / PDF: NULL (gửi nguyên, không quét)
);
CREATE INDEX IF NOT EXISTS attachments_by_message ON attachments (message_id, id);

-- Thu hồi phiên sớm (phiên là token ký, xem web/sessions.py). Không có token hay dữ liệu đăng nhập nào ở đây.
CREATE TABLE IF NOT EXISTS revoked_sessions (
    id          TEXT PRIMARY KEY,           -- id phiên (claim i) đã đăng xuất
    expires_at  INTEGER NOT NULL            -- epoch ms = hạn của token; quá hạn thì xoá dòng
);
CREATE INDEX IF NOT EXISTS revoked_sessions_by_expiry ON revoked_sessions (expires_at);
CREATE TABLE IF NOT EXISTS session_epochs (
    username    TEXT PRIMARY KEY,
    not_before  INTEGER NOT NULL            -- epoch ms: token của username phát hành trước mốc này bị từ chối
);
DROP TABLE IF EXISTS sessions;              -- bảng phiên cũ (trước khi chuyển sang token ký)
"""


def now_ms() -> int:
    return int(time.time() * 1000)


@contextmanager
def connect(path: Path):
    """Một kết nối cho một việc; commit khi xong, rollback khi lỗi."""
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        with db:
            yield db


def ensure(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db:
        db.execute('PRAGMA journal_mode = WAL')  # đọc danh sách trong lúc luồng chat khác đang ghi
        db.executescript(SCHEMA)


def purge(path: Path, days: int = RETENTION_DAYS) -> int:
    """Xoá hội thoại không cập nhật quá `days` ngày (tin nhắn xoá theo). days <= 0: không xoá gì."""
    if days <= 0:
        return 0
    with connect(path) as db:
        return db.execute('DELETE FROM conversations WHERE updated_at < ?',
                          (now_ms() - days * 86_400_000,)).rowcount


def title_of(text: str) -> str:
    return ' '.join(text.split())[:TITLE_LENGTH]


def conversations(db, username: str) -> list[dict]:
    rows = db.execute('SELECT id, title, updated_at FROM conversations WHERE username = ? '
                      'ORDER BY updated_at DESC', (username,))
    return [dict(row) for row in rows]


def owned(db, username: str, conversation_id: str):
    return db.execute('SELECT id, title, updated_at FROM conversations WHERE id = ? AND username = ?',
                      (conversation_id, username)).fetchone()


def public_attachment(row) -> dict:
    """Tệp đính kèm cho giao diện: tên gốc, không có nội dung (tải riêng qua attachment())."""
    return {'id': row['id'], 'name': row['original_name'], 'kind': row['kind'],
            'media_type': row['media_type'], 'size': row['size']}


def attachments_of(db, conversation_id: str, columns: str) -> dict[int, list]:
    rows = db.execute(f'SELECT a.message_id, {columns} FROM attachments a JOIN messages m ON m.id = a.message_id '
                      'WHERE m.conversation_id = ? ORDER BY a.id', (conversation_id,))
    grouped = {}
    for row in rows:
        grouped.setdefault(row['message_id'], []).append(row)
    return grouped


def messages(db, conversation_id: str) -> list[dict]:
    """Tin nhắn cho giao diện: bản gốc người dùng đã gõ (bản đã che không trả ra ngoài)."""
    files = attachments_of(db, conversation_id, 'a.id, a.kind, a.media_type, a.size, a.original_name')
    rows = db.execute('SELECT id, role, original_content AS content, model, effort, status, bookmarked, created_at '
                      'FROM messages WHERE conversation_id = ? ORDER BY id', (conversation_id,))
    return [{**dict(row), 'bookmarked': bool(row['bookmarked']),
             'attachments': [public_attachment(item) for item in files.get(row['id'], [])]} for row in rows]


def model_history(db, conversation_id: str) -> list[dict]:
    """Các lượt hỏi - đáp đầy đủ (bản gốc, kèm tệp gốc) để gửi lại cho model. Bỏ câu hỏi chưa có câu trả lời,
    vì provider cần user / assistant xen kẽ."""
    files = attachments_of(db, conversation_id,
                           'a.kind, a.media_type, a.original_name AS name, a.original_content AS data')
    rows = db.execute('SELECT id, role, original_content FROM messages WHERE conversation_id = ? ORDER BY id',
                      (conversation_id,)).fetchall()
    history = []
    for question, answer in zip(rows, rows[1:]):
        if question['role'] == 'user' and answer['role'] == 'assistant' and answer['original_content'].strip():
            history += [{'role': 'user', 'content': question['original_content'],
                         'attachments': [dict(item) for item in files.get(question['id'], [])]},
                        {'role': 'assistant', 'content': answer['original_content']}]
    return history


def attachment(db, username: str, attachment_id: int):
    """Một tệp của chính tài khoản: kind, media_type, original_name, original_content."""
    return db.execute('SELECT a.kind, a.media_type, a.original_name, a.original_content '
                      'FROM attachments a JOIN messages m ON m.id = a.message_id '
                      'JOIN conversations c ON c.id = m.conversation_id WHERE a.id = ? AND c.username = ?',
                      (attachment_id, username)).fetchone()


def set_bookmark(db, username: str, message_id: int, bookmarked: bool) -> bool:
    return db.execute('UPDATE messages SET bookmarked = ? WHERE id = ? AND conversation_id IN '
                      '(SELECT id FROM conversations WHERE username = ?)',
                      (int(bookmarked), message_id, username)).rowcount == 1


def delete(db, username: str, conversation_id: str) -> bool:
    return db.execute('DELETE FROM conversations WHERE id = ? AND username = ?',
                      (conversation_id, username)).rowcount == 1


def rename_user(path: Path, old: str, new: str) -> None:
    with connect(path) as db:
        db.execute('UPDATE conversations SET username = ? WHERE username = ?', (new, old))


def delete_user(path: Path, username: str) -> None:
    with connect(path) as db:
        db.execute('DELETE FROM conversations WHERE username = ?', (username,))



def revoke_session(path: Path, session_id: str, expires_at: int) -> None:
    """Đăng xuất một phiên: id bị chặn đến khi token hết hạn. Dọn luôn các dòng đã quá hạn."""
    now = now_ms()
    with connect(path) as db:
        db.execute('DELETE FROM revoked_sessions WHERE expires_at <= ?', (now,))
        db.execute('INSERT OR IGNORE INTO revoked_sessions (id, expires_at) VALUES (?, ?)', (session_id, expires_at))


def revoke_user_sessions(path: Path, username: str, max_age_ms: int) -> None:
    """Mọi token của username phát hành từ trước đến giờ hết hiệu lực. Mốc quá max_age_ms (= hạn token) thì
    không còn token nào cũ hơn nó, dòng bị dọn."""
    now = now_ms()
    with connect(path) as db:
        db.execute('DELETE FROM session_epochs WHERE not_before <= ?', (now - max_age_ms,))
        db.execute('INSERT INTO session_epochs (username, not_before) VALUES (?, ?) '
                   'ON CONFLICT (username) DO UPDATE SET not_before = excluded.not_before', (username, now))


def session_revoked(path: Path, session_id: str, username: str, issued_at: int) -> bool:
    with connect(path) as db:
        row = db.execute('SELECT EXISTS (SELECT 1 FROM revoked_sessions WHERE id = ?), '
                         '(SELECT not_before FROM session_epochs WHERE username = ?)', (session_id, username)).fetchone()
    return bool(row[0]) or (row[1] is not None and issued_at < row[1])

class Turn:
    """Một lượt hỏi - đáp. start() khi proxy đã nhận và che câu hỏi; finish() khi luồng trả lời kết thúc."""

    def __init__(self, path: Path, username: str, conversation_id: str | None, question: str, model: str, effort: str,
                 attachments=()):
        """attachments: [{kind, media_type, name, data (bytes gốc)}] theo thứ tự gửi."""
        self.path, self.username = path, username
        self.question, self.model, self.effort = question, model, effort
        self.attachments = list(attachments)
        self.created = conversation_id is None
        # Hội thoại mới có id ngay từ đầu để gửi kèm request lên proxy (trace gom phiên theo id này);
        # chỉ ghi vào chat.db khi proxy đã nhận và che câu hỏi.
        self.conversation_id = secrets.token_urlsafe(18) if self.created else conversation_id
        self.question_id = None

    def start(self, masked_question: str, masked_files=()) -> dict:
        """masked_files: (tên đã che, nội dung đã che hoặc None) cho từng tệp, cùng thứ tự với attachments."""
        now = now_ms()
        with connect(self.path) as db:
            if self.created:
                title = title_of(self.question or ' '.join(item['name'] for item in self.attachments))
                db.execute('INSERT INTO conversations VALUES (?, ?, ?, ?, ?)',
                           (self.conversation_id, self.username, title, now, now))
            else:
                db.execute('UPDATE conversations SET updated_at = ? WHERE id = ?', (now, self.conversation_id))
                title = db.execute('SELECT title FROM conversations WHERE id = ?', (self.conversation_id,)).fetchone()
                if title is None:  # bị xoá giữa lúc kiểm tra quyền và lúc proxy trả lời
                    raise sqlite3.IntegrityError('conversation deleted')
                title = title['title']
            self.question_id = db.execute(
                "INSERT INTO messages (conversation_id, role, original_content, masked_content, created_at) "
                "VALUES (?, 'user', ?, ?, ?)", (self.conversation_id, self.question, masked_question, now)).lastrowid
            files = []
            for item, (masked_name, masked_text) in zip(self.attachments, masked_files, strict=True):
                file_id = db.execute(
                    'INSERT INTO attachments (message_id, kind, media_type, size, original_name, masked_name, '
                    'original_content, masked_content) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (self.question_id, item['kind'], item['media_type'], len(item['data']), item['name'],
                     masked_name, item['data'], masked_text)).lastrowid
                files.append({'id': file_id, 'name': item['name'], 'kind': item['kind'],
                              'media_type': item['media_type'], 'size': len(item['data'])})
        return {'type': 'dept.turn', 'conversation': {'id': self.conversation_id, 'title': title, 'updated_at': now},
                'question': {'id': self.question_id, 'content': self.question, 'created_at': now,
                             'attachments': files}}

    def finish(self, answer: str, status: str) -> None:
        """Lưu câu trả lời. Lỗi trước khi có chữ nào thì bỏ cả câu hỏi (giao diện trả câu đó về ô nhập),
        nhưng bấm dừng thì giữ câu hỏi như giao diện đang làm."""
        if self.question_id is None:
            return
        with connect(self.path) as db:
            if answer.strip() or status == 'stopped':
                db.execute('INSERT INTO messages (conversation_id, role, original_content, masked_content, model, '
                           "effort, status, created_at) VALUES (?, 'assistant', ?, ?, ?, ?, ?, ?)",
                           (self.conversation_id, answer, answer, self.model, self.effort, status, now_ms()))
                db.execute('UPDATE conversations SET updated_at = ? WHERE id = ?', (now_ms(), self.conversation_id))
                return
            db.execute('DELETE FROM messages WHERE id = ?', (self.question_id,))
            if self.created:
                db.execute('DELETE FROM conversations WHERE id = ? AND NOT EXISTS '
                           '(SELECT 1 FROM messages WHERE conversation_id = ?)',
                           (self.conversation_id, self.conversation_id))
