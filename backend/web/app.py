"""Web backend (BFF) cho frontend: đăng nhập, quản lý người dùng, chat qua proxy.

    cd backend && uv run backend        # http://127.0.0.1:8000, proxy mặc định http://127.0.0.1:8080

Service riêng, khởi tạo độc lập với proxy (network/) và frontend. Backend không giữ key
Anthropic / OpenAI nào: mọi lượt chat gửi sang proxy qua HTTP bằng service token
(mdm/tokens/web.token, cấp bởi mdm/enroll.py) kèm X-Auth-User = tài khoản đang đăng nhập.
Proxy tra accounts.users (Postgres, chỉ đọc) để biết phòng ban, áp policy, che dữ liệu và ghi audit log.
Danh sách model và model nào dùng được do proxy quyết định (GET /internal/models, network/proxy/models.json);
backend chỉ chuyển kết quả cho frontend và dùng nó để kiểm tra model / effort khi chat.
Trang Traces (chỉ admin) cũng lấy từ proxy (GET /internal/traces): backend không giữ trace nào.
Policy masking (có version, trong kho của proxy) cũng vậy: danh sách phòng ban lấy từ GET /internal/departments,
trang Policy của admin từ GET /internal/policy. Backend không đọc file policy nào.

Tài khoản (accounts.users) và lịch sử hội thoại (schema chat, web/history.py) nằm trong Postgres
(web/database.py, role riêng của backend; proxy chỉ được đọc accounts). Mỗi lượt chat, backend lấy lịch sử
từ đó (bản gốc) rồi gửi cả hội thoại cho proxy; proxy che và gửi kèm câu hỏi đã che ở đầu luồng SSE
(event dept.masked) để backend lưu cạnh bản gốc. Giao diện hiện bản gốc cho chính chủ hội thoại (câu
người dùng đã gõ); bản đã che chỉ nằm trong schema chat và trace của proxy.

Biến môi trường: WEB_HOST (127.0.0.1), WEB_PORT (8000), PROXY_URL (http://127.0.0.1:8080),
WEB_SERVICE_TOKEN_FILE (mdm/tokens/web.token), WEB_SECURE_COOKIE=1 (chạy sau HTTPS), WEB_TRUST_FORWARDED=1 (đứng sau
nginx của frontend: lấy IP người dùng từ X-Real-IP để giới hạn đăng nhập theo từng người),
WEB_DATABASE_URL / WEB_DATABASE_URL_FILE (secrets/database.url, do db/setup.py ghi), WEB_DB_POOL_SIZE (10),
WEB_CHAT_RETENTION_DAYS (0 = giữ hội thoại mãi),
WEB_SESSION_KEY_FILE (secrets/session.key: khoá ký phiên đăng nhập), WEB_SESSION_TTL_HOURS (24). Phiên là token ký
HMAC (web/sessions.py), backend không lưu phiên nên khởi động lại không phải đăng nhập lại.
"""
import base64
import codecs
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing, contextmanager, suppress
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from select import select
from threading import Event, Lock, Thread
from urllib.parse import parse_qs, quote, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent.parent  # backend/
if __package__ in (None, ""):  # chạy thẳng file: python web/app.py
    sys.path.insert(0, str(ROOT))
from web import database, history, sessions  # noqa: E402
from web.auth import ITERATIONS, ROLES, hash_password, verify_password  # noqa: E402

HOST = os.environ.get('WEB_HOST', '127.0.0.1')
PORT = int(os.environ.get('WEB_PORT', '8000'))
PROXY_URL = os.environ.get('PROXY_URL', 'http://127.0.0.1:8080').rstrip('/')
SERVICE_TOKEN_FILE = Path(os.environ.get('WEB_SERVICE_TOKEN_FILE', ROOT / 'mdm' / 'tokens' / 'web.token'))
TRUST_FORWARDED = os.environ.get('WEB_TRUST_FORWARDED') == '1'

SYSTEM = ('Bạn là trợ lý nội bộ của công ty. Trả lời theo ngôn ngữ người dùng. '
          'Giữ nguyên các placeholder như [EMAIL_1]; không đoán giá trị gốc.')
COOKIE = 'dept_session'
MAX_BODY = 1024 * 1024
# Tệp đính kèm của một câu hỏi. Body chat chứa tệp ở dạng base64 nên lớn hơn tổng dung lượng tệp khoảng 1/3.
MAX_FILES = 5
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILES_BYTES = 20 * 1024 * 1024
MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024  # tệp chữ được gửi như chữ trong câu hỏi, tính vào giới hạn token
MAX_CHAT_BODY = 32 * 1024 * 1024
IMAGE_TYPES = ((b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'),
               (b'GIF87a', 'image/gif'), (b'GIF89a', 'image/gif'))
FILE_LABEL = 'Tệp đính kèm: '
PUBLIC_FIELDS = ('username', 'full_name', 'department', 'role')
PUBLIC_SQL = ', '.join(PUBLIC_FIELDS)
USER_ROUTE = re.compile(r'/api/users/([A-Za-z0-9][A-Za-z0-9_.-]{0,63})(/password)?')
CONVERSATION_ID = re.compile(r'[A-Za-z0-9_-]{16,64}')
CONVERSATION_ROUTE = re.compile(r'/api/conversations/([A-Za-z0-9_-]{16,64})')
BOOKMARK_ROUTE = re.compile(r'/api/messages/([0-9]{1,18})/bookmark')
ATTACHMENT_ROUTE = re.compile(r'/api/attachments/([0-9]{1,18})')
POLICY_VERSION = re.compile(r'[1-9][0-9]{0,8}')
TRACE_ROUTE = re.compile(r'/api/traces(?:/([0-9a-f]{12}|sessions|export))?')
TRACE_FILTERS = ('q', 'deep', 'action', 'method', 'label', 'department', 'source', 'provider', 'path', 'model',
                 'conversation', 'outcome', 'range', 'from', 'to', 'cursor', 'limit')
USERNAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
DUMMY_HASH = f'pbkdf2_sha256${ITERATIONS}${"0" * 32}${"0" * 64}'

# shortcut: giới hạn đăng nhập nằm trong một tiến trình, dùng kho dùng chung khi chạy nhiều tiến trình.
# Phiên đăng nhập là token ký (web/sessions.py), không nằm trong tiến trình: khởi động lại vẫn còn.
_attempts = {}
KEYRING = sessions.Keyring(sessions.KEY_FILE)
_lock = Lock()


class APIError(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


def require(condition, status, code):
    if not condition:
        raise APIError(status, code)


def public_user(row):
    return {field: row[field] for field in PUBLIC_FIELDS}


def lookup(db, username):
    return db.execute('SELECT * FROM accounts.users WHERE username = %s', (username,)).fetchone()


def checked_password(data):
    password = data.get('password')
    require(isinstance(password, str) and 8 <= len(password) <= 128 and password.strip(), 400, 'badPassword')
    return password


def proxy_request(method, path, body=None, username=None, headers=None):
    request = urllib.request.Request(PROXY_URL + path, data=body, method=method, headers=dict(headers or {}))
    request.add_header('Authorization', 'Bearer ' + SERVICE_TOKEN_FILE.read_text(encoding='utf-8').strip())
    if username:
        request.add_header('X-Auth-User', username)
    return request


def call_proxy(method, path, body=None, username=None, headers=None, timeout=600):
    """(status, body) từ proxy. Lỗi HTTP của proxy được trả về nguyên văn; không kết nối được -> OSError."""
    request = proxy_request(method, path, body, username, headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read()


def has_nul(value) -> bool:
    """Chuỗi có ký tự NUL ở bất kỳ đâu (khoá hoặc giá trị): cột TEXT của Postgres không lưu được."""
    if isinstance(value, str):
        return '\x00' in value
    if isinstance(value, dict):
        return any(has_nul(key) or has_nul(item) for key, item in value.items())
    if isinstance(value, list):
        return any(has_nul(item) for item in value)
    return False


def file_kind(data: bytes) -> dict:
    """Loại tệp theo nội dung, không tin tên hay media type trình duyệt gửi: ảnh (PNG, JPEG, GIF, WebP)
    và PDF gửi nguyên lên provider; còn lại phải là chữ UTF-8 để proxy che được."""
    for magic, media_type in IMAGE_TYPES:
        if data.startswith(magic):
            return {'kind': 'image', 'media_type': media_type}
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return {'kind': 'image', 'media_type': 'image/webp'}
    if data.startswith(b'%PDF-'):
        return {'kind': 'pdf', 'media_type': 'application/pdf'}
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError as error:
        raise APIError(415, 'unsupportedFile') from error
    require('\x00' not in text, 415, 'unsupportedFile')
    require(text.strip(), 400, 'emptyFile')
    require(len(data) <= MAX_TEXT_FILE_BYTES, 413, 'fileTooLarge')
    return {'kind': 'text', 'media_type': 'text/plain'}


def checked_attachments(items) -> list[dict]:
    """[{name, data (base64)}] của trình duyệt -> [{name, kind, media_type, data (bytes)}]."""
    require(isinstance(items, list), 400, 'invalidRequest')
    require(len(items) <= MAX_FILES, 400, 'tooManyFiles')
    files, total = [], 0
    for item in items:
        require(isinstance(item, dict), 400, 'invalidRequest')
        name, encoded = item.get('name'), item.get('data')
        require(isinstance(name, str) and name.strip() and len(name) <= 255 and isinstance(encoded, str),
                400, 'invalidRequest')
        try:
            data = base64.b64decode(encoded, validate=True)
        except ValueError as error:
            raise APIError(400, 'invalidRequest') from error
        require(data, 400, 'emptyFile')
        total += len(data)
        require(len(data) <= MAX_FILE_BYTES and total <= MAX_FILES_BYTES, 413, 'fileTooLarge')
        files.append({'name': ' '.join(name.split()), **file_kind(data), 'data': data})
    return files


def user_message(provider: str, question: str, attachments=()) -> dict:
    """Tin nhắn user gửi provider. Mỗi tệp có một khối chữ "Tệp đính kèm: <tên>" (proxy che cả tên) rồi tới nội
    dung: tệp chữ là khối chữ, proxy che như câu hỏi; ảnh / PDF là khối base64, proxy không quét. Câu hỏi ở cuối.
    Các khối chữ theo đúng thứ tự này quay về trong event dept.masked (xem masked_parts)."""
    if not attachments:
        return {'role': 'user', 'content': question}
    text = 'input_text' if provider == 'openai' else 'text'
    blocks = []
    for item in attachments:
        blocks.append({'type': text, 'text': FILE_LABEL + item['name']})
        data = item['data']
        if item['kind'] == 'text':
            blocks.append({'type': text, 'text': data.decode('utf-8-sig')})
            continue
        encoded = base64.b64encode(data).decode()
        if provider == 'openai':
            url = f"data:{item['media_type']};base64,{encoded}"
            blocks.append({'type': 'input_image', 'image_url': url} if item['kind'] == 'image' else
                          {'type': 'input_file', 'filename': item['name'], 'file_data': url})
        else:
            blocks.append({'type': 'image' if item['kind'] == 'image' else 'document',
                           'source': {'type': 'base64', 'media_type': item['media_type'], 'data': encoded}})
    if question.strip():
        blocks.append({'type': text, 'text': question})
    return {'role': 'user', 'content': blocks}


def masked_parts(texts: list, question: str, attachments) -> tuple[str, list] | None:
    """Ghép các khối chữ đã che (thứ tự của user_message) về (câu hỏi, [(tên, nội dung chữ hoặc None)])."""
    if not attachments:
        return (texts[0], []) if len(texts) == 1 else None
    expected = sum(2 if item['kind'] == 'text' else 1 for item in attachments) + bool(question.strip())
    if len(texts) != expected:
        return None
    parts, files = iter(texts), []
    for item in attachments:
        name = next(parts)
        files.append((name.removeprefix(FILE_LABEL), next(parts) if item['kind'] == 'text' else None))
    return next(parts, ''), files


def sse(event: dict) -> bytes:
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


def read_masked_texts(response) -> list | None:
    """Event đầu tiên proxy gửi cho luồng chat của web (dept.masked): các khối chữ của câu hỏi cuối, đã che."""
    data = []
    while (line := response.readline(4 * MAX_CHAT_BODY)) and line.strip():
        if line.startswith(b'data:'):
            data.append(line[5:].strip())
    try:
        event = json.loads(b'\n'.join(data))
    except ValueError:
        return None
    texts = event.get('texts') if isinstance(event, dict) and event.get('type') == 'dept.masked' else None
    return texts if isinstance(texts, list) and all(isinstance(text, str) for text in texts) else None


def content_delta(event: dict) -> tuple[str, object]:
    """(chữ của câu trả lời, khối chứa nó) từ một event SSE của Responses hoặc Messages; bỏ phần suy nghĩ."""
    kind = event.get('type')
    if kind in ('response.output_text.delta', 'response.refusal.delta'):
        return event.get('delta'), (event.get('output_index', 0), event.get('content_index', 0))
    if kind == 'content_block_start' and (event.get('content_block') or {}).get('type') == 'text':
        return event['content_block'].get('text'), event.get('index')
    if kind == 'content_block_delta' and (event.get('delta') or {}).get('type') == 'text_delta':
        return event['delta'].get('text'), event.get('index')
    return '', None


class AnswerReader:
    """Gom câu trả lời từ luồng SSE đang chuyển cho trình duyệt (giống frontend/src/chatStream.js)."""

    def __init__(self):
        self.decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self.buffer = ''
        self.parts = []
        self.block = None
        self.status = 'error'  # thành 'complete' khi thấy event kết thúc

    @property
    def text(self) -> str:
        return ''.join(self.parts)

    def feed(self, chunk: bytes) -> None:
        frames = re.split(r'\r?\n\r?\n', self.buffer + self.decoder.decode(chunk))
        self.buffer = frames.pop()
        for frame in frames:
            data = '\n'.join(line[5:].removeprefix(' ') for line in frame.splitlines() if line.startswith('data:'))
            try:
                event = json.loads(data) if data else None
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get('type') in ('response.completed', 'message_stop'):
                self.status = 'complete'
            elif event.get('type') in ('error', 'response.failed', 'response.incomplete'):
                self.status = 'error'
            text, block = content_delta(event)
            if isinstance(text, str) and text:
                if self.parts and block != self.block:
                    self.parts.append('\n\n')
                self.block = block
                self.parts.append(text)


def peer_closed(connection):
    try:
        return bool(select([connection], [], [], 0)[0]) and not connection.recv(1, socket.MSG_PEEK)
    except OSError:
        return True


@contextmanager
def stop_proxy_on_disconnect(browser, proxy_socket):
    done = Event()

    def watch():
        while not done.wait(0.1):
            if peer_closed(browser):
                # Đánh thức cả luồng đang chờ header hoặc chunk từ proxy.
                with suppress(OSError):
                    proxy_socket.shutdown(socket.SHUT_RDWR)
                return

    watcher = Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()


def web_models(username):
    """Danh sách model kèm cờ available cho tài khoản này, do proxy quyết định."""
    status, body = call_proxy('GET', '/internal/models', username=username, timeout=15)
    if status != 200:
        raise OSError(f'proxy /internal/models -> {status}')
    models = json.loads(body)['models']
    if not isinstance(models, list):
        raise ValueError('proxy /internal/models: models phải là list')
    return models


def checked_username(data):
    username = data.get('username')
    require(isinstance(username, str) and USERNAME.fullmatch(username), 400, 'badUsername')
    return username


class WebApp:
    def __init__(self, handler):
        self.http = handler
        self.url = urlsplit(handler.path)
        self._departments = None

    @property
    def departments(self):
        """Phòng ban của policy masking đang kích hoạt (proxy). Proxy không trả lời -> OSError -> 503."""
        if self._departments is None:
            status, body = call_proxy('GET', '/internal/departments', timeout=15)
            if status != 200:
                raise OSError(f'proxy /internal/departments -> {status}')
            departments = json.loads(body)['departments']
            if not isinstance(departments, list) or not all(isinstance(d, str) for d in departments):
                raise ValueError('proxy /internal/departments: departments phải là list chuỗi')
            self._departments = departments
        return self._departments

    def respond(self, status, body, headers=None):
        self.http.reply_json(status, body, headers)

    def serve(self):
        path = self.url.path
        if path.startswith('/api/'):
            try:
                self.api(path, self.http.command)
            except APIError as error:
                self.respond(error.status, {'error': error.code})
            except ConnectionError:
                if not peer_closed(self.http.connection):
                    self.respond(503, {'error': 'serviceUnavailable'})
            except (OSError, HTTPException, database.Error, history.ConversationGone, ValueError):
                self.respond(503, {'error': 'serviceUnavailable'})
            return True
        return False  # giao diện do frontend phục vụ

    def read_json(self, limit=MAX_BODY):
        require(self.http.headers.get_content_type() == 'application/json', 415, 'invalidRequest')
        try:
            length = int(self.http.headers.get('Content-Length', '0'))
            require(0 < length <= limit, 413, 'tooLarge')
            data = json.loads(self.http.rfile.read(length))
            # Từ chối chuỗi Unicode lỗi trước khi chuyển sang Postgres hoặc upstream.
            json.dumps(data, ensure_ascii=False).encode()
        except (ValueError, RecursionError) as error:
            raise APIError(400, 'invalidRequest') from error
        require(isinstance(data, dict) and not has_nul(data), 400, 'invalidRequest')
        return data

    def session_cookie(self):
        try:
            cookie = SimpleCookie(self.http.headers.get('Cookie', ''))
        except CookieError:
            return ''
        return cookie[COOKIE].value if COOKIE in cookie else ''

    def set_cookie(self, token, seconds):
        secure = '; Secure' if os.environ.get('WEB_SECURE_COOKIE') == '1' else ''
        return {'Set-Cookie': f'{COOKIE}={token}; Path=/api; Max-Age={seconds}; HttpOnly; SameSite=Strict{secure}'}

    def login(self, db):
        data = self.read_json()
        username, password = data.get('username'), data.get('password')
        require(isinstance(username, str) and isinstance(password, str)
                and len(username) <= 64 and len(password) <= 128, 401, 'invalidCredentials')
        now = time.monotonic()
        address = self.http.client_address[0]
        if TRUST_FORWARDED:  # sau nginx của frontend: mọi request đều từ IP của nginx
            address = self.http.headers.get('X-Real-IP', address)
        with _lock:
            expired = [ip for ip, (until, _) in _attempts.items() if until <= now]
            for ip in expired:
                _attempts.pop(ip)
            until, count = _attempts.get(address, (now + 60, 0))
            require(count < 20, 429, 'tryLater')
            _attempts[address] = (until, count + 1)
        row = lookup(db, username.strip())
        valid = verify_password(password, row['password_hash'] if row else DUMMY_HASH)
        require(valid and row is not None, 401, 'invalidCredentials')
        current = lookup(db, row['username'])
        require(current is not None and current['password_hash'] == row['password_hash'], 401, 'invalidCredentials')
        keys = self.session_keys()
        # Mật khẩu đổi ngay sau bước trên thì token vẫn được cấp nhưng không dùng được: signed_in so lại dấu mật khẩu.
        token, session = sessions.issue(keys, row['username'], row['password_hash'])
        self.end_session(keys)  # đăng nhập lại trên trình duyệt này: phiên cũ (nếu có) hết hiệu lực
        self.respond(200, {'user': public_user(current)}, self.set_cookie(token, sessions.TTL))

    def session_keys(self):
        try:
            return KEYRING.keys()
        except (OSError, sessions.SessionKeyError) as error:
            print(f'[web] không đọc được khoá ký phiên: {error}', flush=True)
            raise APIError(503, 'serviceUnavailable') from error

    def end_session(self, keys):
        session = sessions.verify(keys, self.session_cookie())
        if session is not None:
            with database.connect() as db:
                history.revoke_session(db, session.id, session.expires_at)

    def signed_in(self, db):
        session = sessions.verify(self.session_keys(), self.session_cookie())
        require(session is not None, 401, 'signInRequired')
        row = lookup(db, session.username)
        require(row is not None and session.matches(row['password_hash'])
                and not history.session_revoked(db, session.id, session.username, session.issued_at),
                401, 'signInRequired')
        return row

    def api(self, path, method):
        if method != 'GET':
            # Trình duyệt không thể gửi header này từ origin khác nếu không có CORS preflight.
            require(self.http.headers.get('X-Dept-Web') == '1', 403, 'forbidden')
        if path == '/api/logout' and method == 'POST':
            self.end_session(self.session_keys())
            return self.respond(200, {}, self.set_cookie('', 0))
        with database.connect() as db:
            if path == '/api/login' and method == 'POST':
                return self.login(db)
            if path.startswith('/api/users') and method != 'GET':
                if method in ('POST', 'PUT'):
                    self.departments  # hỏi proxy trước, không giữ khoá ghi DB trong lúc chờ HTTP
                # Kiểm tra quyền và giữ admin cuối cùng trong cùng giao dịch: chặn ghi users song song, đọc vẫn được.
                db.execute('LOCK TABLE accounts.users IN SHARE ROW EXCLUSIVE MODE')
            row = self.signed_in(db)
            if path == '/api/session' and method == 'GET':
                return self.respond(200, {'user': public_user(row)})
            if path.startswith('/api/users'):
                require(row['role'] == 'admin', 403, 'forbidden')
                return self.users(db, path, method)
            if TRACE_ROUTE.fullmatch(path) or path == '/api/policy':
                require(row['role'] == 'admin', 403, 'forbidden')
        if TRACE_ROUTE.fullmatch(path) and method == 'GET':
            return self.traces(row['username'], path)
        if path == '/api/policy' and method == 'GET':
            return self.policy(row['username'])
        if path == '/api/models' and method == 'GET':
            return self.respond(200, {'models': web_models(row['username'])})
        if path == '/api/chat' and method == 'POST':
            return self.chat(row)
        if path.startswith(('/api/conversations', '/api/messages/', '/api/attachments/')):
            return self.conversations(row['username'], path, method)
        raise APIError(404, 'notFound')

    def traces(self, username, path):
        """Trace của proxy cho admin. Proxy kiểm tra lại quyền admin; body trong trace chỉ là bản đã che,
        header không còn token. Kết quả (kể cả lỗi) của proxy được chuyển nguyên văn."""
        target = '/internal/traces' + (f'/{name}' if (name := TRACE_ROUTE.fullmatch(path)[1]) else '')
        if name in (None, 'sessions', 'export'):  # danh sách / phiên / export: chuyển bộ lọc cho phép
            query = parse_qs(self.url.query)
            params = {key: query[key][-1][:200] for key in TRACE_FILTERS if key in query}
            target += '?' + urlencode(params) if params else ''
        status, body = call_proxy('GET', target, username=username, timeout=30)
        self.http.reply_raw(status, body)

    def policy(self, username):
        """Policy masking (một version, mặc định đang kích hoạt) cho admin; proxy kiểm tra lại quyền admin."""
        version = parse_qs(self.url.query).get('version', [None])[-1]
        require(version is None or POLICY_VERSION.fullmatch(version), 400, 'invalidRequest')
        status, body = call_proxy('GET', '/internal/policy' + (f'?version={version}' if version else ''),
                                  username=username, timeout=15)
        self.http.reply_raw(status, body)

    def conversations(self, username, path, method):
        """Lịch sử của chính tài khoản đang đăng nhập: bản gốc câu hỏi và tệp; không trả bản đã che."""
        with database.connect() as db:
            if path == '/api/conversations' and method == 'GET':
                return self.respond(200, {'conversations': history.conversations(db, username)})
            if route := CONVERSATION_ROUTE.fullmatch(path):
                conversation = history.owned(db, username, route[1])
                require(conversation is not None, 404, 'notFound')
                if method == 'GET':
                    return self.respond(200, {'conversation': conversation,
                                              'messages': history.messages(db, route[1])})
                if method == 'DELETE':
                    history.delete(db, username, route[1])
                    return self.respond(200, {})
            if (route := ATTACHMENT_ROUTE.fullmatch(path)) and method == 'GET':
                # Tệp gốc người dùng đã tải lên (tệp chữ gửi provider là bản đã che, ảnh / PDF là chính tệp này).
                row = history.attachment(db, username, int(route[1]))
                require(row is not None, 404, 'notFound')
                if row['kind'] == 'text':
                    return self.http.reply_file('text/plain; charset=utf-8', bytes(row['original_content']),
                                                row['original_name'])
                return self.http.reply_file(row['media_type'], bytes(row['original_content']), row['original_name'],
                                            inline=row['kind'] == 'image')
            if (route := BOOKMARK_ROUTE.fullmatch(path)) and method == 'PUT':
                bookmarked = self.read_json().get('bookmarked')
                require(isinstance(bookmarked, bool), 400, 'invalidRequest')
                require(history.set_bookmark(db, username, int(route[1]), bookmarked), 404, 'notFound')
                return self.respond(200, {})
        raise APIError(404, 'notFound')

    def profile(self, data):
        name, department, role = (data.get(key) for key in ('full_name', 'department', 'role'))
        require(isinstance(name, str) and 0 < len(name.strip()) <= 100, 400, 'badName')
        require(department in self.departments and role in ROLES, 400, 'invalidRequest')
        return name.strip(), department, role

    def users(self, db, path, method):
        if path == '/api/users':
            if method == 'GET':
                department = parse_qs(self.url.query).get('department', [''])[0]
                query = f'SELECT {PUBLIC_SQL} FROM accounts.users'
                rows = db.execute(query + ' WHERE department = %s ORDER BY username', (department,)) if department else (
                    db.execute(query + ' ORDER BY username'))
                return self.respond(200, {'users': [public_user(row) for row in rows], 'departments': self.departments})
            if method == 'POST':
                data = self.read_json()
                username = checked_username(data)
                require(lookup(db, username) is None, 409, 'duplicateUser')
                name, department, role = self.profile(data)
                db.execute('INSERT INTO accounts.users (username, password_hash, full_name, department, role) '
                           'VALUES (%s, %s, %s, %s, %s)',
                           (username, hash_password(checked_password(data)), name, department, role))
                db.commit()
                return self.respond(201, {'user': public_user(lookup(db, username))})
        route = USER_ROUTE.fullmatch(path)
        require(route is not None, 404, 'notFound')
        username, reset = route.groups()
        target = lookup(db, username)
        require(target is not None, 404, 'notFound')
        invalidate = True
        if reset and method == 'PUT':
            db.execute('UPDATE accounts.users SET password_hash = %s WHERE username = %s',
                       (hash_password(checked_password(self.read_json())), username))
        elif not reset and method in ('PUT', 'DELETE'):
            data = self.read_json() if method == 'PUT' else None
            profile = self.profile(data) if data is not None else None
            if target['role'] == 'admin' and (profile is None or profile[2] != 'admin'):
                others = db.execute("SELECT 1 FROM accounts.users WHERE role = 'admin' AND username != %s", (username,))
                require(others.fetchone() is not None, 409, 'lastAdmin')
            if profile is None:
                db.execute('DELETE FROM accounts.users WHERE username = %s', (username,))
            else:
                new_username = checked_username(data) if 'username' in data else username
                invalidate = new_username != username
                if invalidate:
                    require(lookup(db, new_username) is None, 409, 'duplicateUser')
                db.execute('UPDATE accounts.users SET username = %s, full_name = %s, department = %s, role = %s '
                           'WHERE username = %s',
                           (new_username, *profile, username))
        else:
            raise APIError(405, 'invalidRequest')
        # Lịch sử chat đi theo tài khoản qua khoá ngoại (đổi tên / xoá cascade) trong cùng giao dịch.
        if invalidate:  # đổi tên / xoá / đặt lại mật khẩu: mọi phiên đang mở của tài khoản hết hiệu lực
            history.revoke_user_sessions(db, username, sessions.TTL * 1000)
        db.commit()
        return self.respond(200, {})

    def chat(self, user):
        """Một lượt chat: câu hỏi mới, tệp đính kèm, (tuỳ chọn) id hội thoại; lịch sử lấy từ schema chat,
        trả lời bằng SSE."""
        data = self.read_json(MAX_CHAT_BODY)
        model, effort, content, conversation_id = (data.get(key) for key in ('model', 'effort', 'content',
                                                                             'conversation_id'))
        require(isinstance(model, str), 400, 'invalidModel')
        config = next((item for item in web_models(user['username']) if item.get('id') == model), None)
        require(config is not None, 400, 'invalidModel')
        require(config.get('available') is True, 503, 'providerUnavailable')
        provider = config['provider']
        effort = config['defaultEffort'] if effort is None else effort
        require(effort in config['efforts'], 400, 'invalidEffort')
        attachments = checked_attachments(data.get('attachments', []))
        require(isinstance(content, str) and (content.strip() or attachments), 400, 'invalidRequest')
        require(conversation_id is None or (isinstance(conversation_id, str)
                                            and CONVERSATION_ID.fullmatch(conversation_id)), 400, 'invalidRequest')
        messages = []
        if conversation_id is not None:
            with database.connect() as db:
                require(history.owned(db, user['username'], conversation_id) is not None, 404, 'notFound')
                messages = [user_message(provider, item['content'], item['attachments']) if item['role'] == 'user'
                            else item for item in history.model_history(db, conversation_id)]
        messages.append(user_message(provider, content, attachments))
        headers = {'Content-Type': 'application/json', 'Accept': 'text/event-stream'}
        if provider == 'openai':
            path = '/openai/v1/responses'
            payload = dict(model=model, input=messages, instructions=SYSTEM, store=False, stream=True,
                           reasoning={'effort': effort, 'summary': 'auto'})
        else:
            path = '/v1/messages'
            payload = dict(model=model, messages=messages, system=SYSTEM, max_tokens=16000, stream=True,
                           thinking={'type': 'adaptive', 'display': 'summarized'}, output_config={'effort': effort})
            headers['Anthropic-Version'] = '2023-06-01'
        turn = history.Turn(user['username'], conversation_id, content, model, effort, attachments)
        headers['X-Conversation-Id'] = turn.conversation_id  # trace của proxy gom phiên theo hội thoại
        # Proxy áp policy theo phòng ban của tài khoản, che dữ liệu, ghi audit rồi mới gửi lên provider.
        request = proxy_request('POST', path, json.dumps(payload).encode(), user['username'], headers)
        self.http.stream_chat(request, turn)


class Handler(BaseHTTPRequestHandler):
    server_version = 'dept-web'
    sys_version = ''

    def log_message(self, fmt, *args):
        print(f'[web] {self.address_string()} {fmt % args}', flush=True)

    def reply_json(self, status, obj, headers=None):
        self.reply_raw(status, json.dumps(obj, ensure_ascii=False).encode(), headers)

    def reply_raw(self, status, data, headers=None):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def reply_file(self, content_type, data, name, inline=False):
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Content-Disposition', f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name)}")
        self.send_header('Content-Security-Policy', "default-src 'none'; sandbox")  # tệp do người dùng tải lên
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    def stream_chat(self, request, turn):
        if peer_closed(self.connection):
            return
        target = urlsplit(request.full_url)
        connection = HTTPSConnection if target.scheme == 'https' else HTTPConnection
        try:
            with closing(connection(target.hostname, target.port, timeout=600)) as transport:
                transport.connect()
                if peer_closed(self.connection):
                    return
                with stop_proxy_on_disconnect(self.connection, transport.sock):
                    transport.request(request.method, request.selector, request.data, dict(request.header_items()))
                    with transport.getresponse() as response:
                        content_type = response.getheader('Content-Type', '').partition(';')[0]
                        if response.status != 200 or content_type != 'text/event-stream':
                            return self.reply_raw(response.status, response.read())
                        texts = read_masked_texts(response)
                        masked = texts and masked_parts(texts, turn.question, turn.attachments)
                        if not masked:  # không biết bản đã che thì không lưu, cũng không trả lời
                            return self.reply_json(502, {'error': 'serviceUnavailable'})
                        self.reply_stream(response, turn, turn.start(*masked))
        except (OSError, HTTPException):
            if not peer_closed(self.connection):
                raise

    def reply_stream(self, response, turn, first_event):
        # Sau header SSE, khi kết nối lỗi thì đóng luồng để frontend nhận biết phản hồi bị gián đoạn.
        answer = AnswerReader()
        status = 'error'
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Accel-Buffering', 'no')
            self.end_headers()
            self.wfile.write(sse(first_event))
            while chunk := response.read1(65536):
                answer.feed(chunk)
                self.wfile.write(chunk)
            status = answer.status
        except (OSError, HTTPException):
            pass
        finally:
            if status != 'complete' and peer_closed(self.connection):
                status = 'stopped'  # người dùng bấm dừng hoặc đóng trang
            turn.finish(answer.text, status)

    def route(self):
        if urlsplit(self.path).path == '/healthz':
            return self.reply_json(200, {'ok': True})
        if not WebApp(self).serve():
            self.reply_json(404, {'error': 'notFound'})

    do_GET = do_POST = do_PUT = do_DELETE = route


def main():
    if not SERVICE_TOKEN_FILE.is_file():
        sys.exit(f'Thiếu service token {SERVICE_TOKEN_FILE}: chạy mdm/enroll.py (hoặc docker compose run --rm init).')
    try:
        with database.connect() as db:
            database.ensure_schema(db)  # accounts.users + schema chat, tạo nếu chưa có
            target = db.execute('SELECT current_database() AS name, current_user AS role').fetchone()
    except (RuntimeError, database.Error) as error:
        sys.exit(f'Không kết nối được Postgres: {error}')
    try:
        KEYRING.keys()  # tạo khoá ký khi chưa có, file hỏng thì dừng ngay
    except (OSError, sessions.SessionKeyError) as error:
        sys.exit(f'Khoá ký phiên đăng nhập: {error}')
    Thread(target=purge_history, daemon=True).start()
    print(f'[web] listening on http://{HOST}:{PORT}  proxy: {PROXY_URL}  '
          f'postgres: {target["name"]} ({target["role"]}), giữ hội thoại '
          f'{f"{history.RETENTION_DAYS} ngày" if history.RETENTION_DAYS > 0 else "mãi"}', flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


def purge_history():
    while history.RETENTION_DAYS > 0:
        try:
            with database.connect() as db:
                removed = history.purge(db)
            if removed:
                print(f'[web] đã xoá {removed} hội thoại quá {history.RETENTION_DAYS} ngày', flush=True)
        except database.Error as error:
            print(f'[web] không xoá được hội thoại cũ: {error}', flush=True)
        time.sleep(3600)


if __name__ == '__main__':
    main()
