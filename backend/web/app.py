"""Web backend (BFF) cho frontend: đăng nhập, quản lý người dùng, chat qua proxy.

    cd backend && uv run backend        # http://127.0.0.1:8000, proxy mặc định http://127.0.0.1:8080

Service riêng, khởi tạo độc lập với proxy (network/) và frontend. Backend không giữ key
Anthropic / OpenAI nào: mọi lượt chat gửi sang proxy qua HTTP bằng service token
(mdm/tokens/web.token, cấp bởi mdm/enroll.py) kèm X-Auth-User = tài khoản đang đăng nhập.
Proxy tra bảng users để biết phòng ban, áp policy, che dữ liệu và ghi audit log.
Danh sách model và model nào dùng được do proxy quyết định (GET /internal/models, network/proxy/models.json);
backend chỉ chuyển kết quả cho frontend và dùng nó để kiểm tra model / effort khi chat.

Biến môi trường: WEB_HOST (127.0.0.1), WEB_PORT (8000), PROXY_URL (http://127.0.0.1:8080),
WEB_SERVICE_TOKEN_FILE (mdm/tokens/web.token), POLICY_FILE (../network/proxy/policy.json, để lấy
danh sách phòng ban), WEB_SECURE_COOKIE=1 (chạy sau HTTPS), WEB_TRUST_FORWARDED=1 (đứng sau
nginx của frontend: lấy IP người dùng từ X-Real-IP để giới hạn đăng nhập theo từng người).
"""
import json
import os
import re
import secrets
import socket
import sqlite3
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
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent  # backend/
if __package__ in (None, ""):  # chạy thẳng file: python web/app.py
    sys.path.insert(0, str(ROOT))
from web.auth import ITERATIONS, ROLES, hash_password, verify_password  # noqa: E402

HOST = os.environ.get('WEB_HOST', '127.0.0.1')
PORT = int(os.environ.get('WEB_PORT', '8000'))
PROXY_URL = os.environ.get('PROXY_URL', 'http://127.0.0.1:8080').rstrip('/')
SERVICE_TOKEN_FILE = Path(os.environ.get('WEB_SERVICE_TOKEN_FILE', ROOT / 'mdm' / 'tokens' / 'web.token'))
POLICY_FILE = Path(os.environ.get('POLICY_FILE', ROOT.parent / 'network' / 'proxy' / 'policy.json'))
DB_FILE = ROOT / 'data' / 'company.db'
TRUST_FORWARDED = os.environ.get('WEB_TRUST_FORWARDED') == '1'

SYSTEM = ('Bạn là trợ lý nội bộ của công ty. Trả lời theo ngôn ngữ người dùng. '
          'Giữ nguyên các placeholder như [EMAIL_1]; không đoán giá trị gốc.')
COOKIE = 'dept_session'
SESSION_TTL = 8 * 3600
MAX_BODY = 1024 * 1024
PUBLIC_FIELDS = ('username', 'full_name', 'department', 'role')
PUBLIC_SQL = ', '.join(PUBLIC_FIELDS)
USER_ROUTE = re.compile(r'/api/users/([A-Za-z0-9][A-Za-z0-9_.-]{0,63})(/password)?')
USERNAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
DUMMY_HASH = f'pbkdf2_sha256${ITERATIONS}${"0" * 32}${"0" * 64}'

# shortcut: phiên và giới hạn đăng nhập nằm trong một tiến trình, dùng kho dùng chung khi chạy nhiều tiến trình.
_sessions = {}
_attempts = {}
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
    return db.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()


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
    def __init__(self, handler, db_file=None, policy_file=None):
        self.http = handler
        self.db_file = db_file or DB_FILE
        self.policy_file = policy_file or POLICY_FILE
        self.url = urlsplit(handler.path)

    @property
    def departments(self):
        return list(json.loads(self.policy_file.read_text(encoding='utf-8'))['departments'])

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
            except (OSError, HTTPException, sqlite3.Error, ValueError):
                self.respond(503, {'error': 'serviceUnavailable'})
            return True
        return False  # giao diện do frontend phục vụ

    def read_json(self):
        require(self.http.headers.get_content_type() == 'application/json', 415, 'invalidRequest')
        try:
            length = int(self.http.headers.get('Content-Length', '0'))
            require(0 < length <= MAX_BODY, 413, 'tooLarge')
            data = json.loads(self.http.rfile.read(length))
            # Từ chối chuỗi Unicode lỗi trước khi chuyển sang SQLite hoặc upstream.
            json.dumps(data, ensure_ascii=False).encode()
        except (ValueError, RecursionError) as error:
            raise APIError(400, 'invalidRequest') from error
        require(isinstance(data, dict), 400, 'invalidRequest')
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
        token = secrets.token_urlsafe(32)
        with _lock:
            current = lookup(db, row['username'])
            require(current is not None and current['password_hash'] == row['password_hash'], 401, 'invalidCredentials')
            expired = [key for key, (_, _, until) in _sessions.items() if until <= now]
            for key in expired:
                _sessions.pop(key)
            _sessions.pop(self.session_cookie(), None)
            _sessions[token] = (row['username'], row['password_hash'], now + SESSION_TTL)
        self.respond(200, {'user': public_user(current)}, self.set_cookie(token, SESSION_TTL))

    def signed_in(self, db):
        token = self.session_cookie()
        with _lock:
            session = _sessions.get(token)
        require(session is not None, 401, 'signInRequired')
        username, password_hash, until = session
        row = lookup(db, username) if time.monotonic() < until else None
        if row is None or row['password_hash'] != password_hash:
            with _lock:
                _sessions.pop(token, None)
            raise APIError(401, 'signInRequired')
        return row

    def api(self, path, method):
        if method != 'GET':
            # Trình duyệt không thể gửi header này từ origin khác nếu không có CORS preflight.
            require(self.http.headers.get('X-Dept-Web') == '1', 403, 'forbidden')
        if path == '/api/logout' and method == 'POST':
            with _lock:
                _sessions.pop(self.session_cookie(), None)
            return self.respond(200, {}, self.set_cookie('', 0))
        with closing(sqlite3.connect(self.db_file.as_uri() + '?mode=rw', uri=True)) as db:
            db.row_factory = sqlite3.Row
            if path == '/api/login' and method == 'POST':
                return self.login(db)
            if path.startswith('/api/users') and method != 'GET':
                db.execute('BEGIN IMMEDIATE')  # kiểm tra quyền và giữ admin cuối cùng trong cùng giao dịch
            row = self.signed_in(db)
            if path == '/api/session' and method == 'GET':
                return self.respond(200, {'user': public_user(row)})
            if path.startswith('/api/users'):
                require(row['role'] == 'admin', 403, 'forbidden')
                return self.users(db, path, method)
        if path == '/api/models' and method == 'GET':
            return self.respond(200, {'models': web_models(row['username'])})
        if path == '/api/chat' and method == 'POST':
            return self.chat(row)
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
                query = f'SELECT {PUBLIC_SQL} FROM users'
                rows = db.execute(query + ' WHERE department = ? ORDER BY username', (department,)) if department else (
                    db.execute(query + ' ORDER BY username'))
                return self.respond(200, {'users': [public_user(row) for row in rows], 'departments': self.departments})
            if method == 'POST':
                data = self.read_json()
                username = checked_username(data)
                require(lookup(db, username) is None, 409, 'duplicateUser')
                name, department, role = self.profile(data)
                db.execute('INSERT INTO users (username, password_hash, full_name, department, role) VALUES (?, ?, ?, ?, ?)',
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
            db.execute('UPDATE users SET password_hash = ? WHERE username = ?',
                       (hash_password(checked_password(self.read_json())), username))
        elif not reset and method in ('PUT', 'DELETE'):
            data = self.read_json() if method == 'PUT' else None
            profile = self.profile(data) if data is not None else None
            if target['role'] == 'admin' and (profile is None or profile[2] != 'admin'):
                others = db.execute("SELECT 1 FROM users WHERE role = 'admin' AND username != ?", (username,))
                require(others.fetchone() is not None, 409, 'lastAdmin')
            if profile is None:
                db.execute('DELETE FROM users WHERE username = ?', (username,))
            else:
                new_username = checked_username(data) if 'username' in data else username
                invalidate = new_username != username
                if invalidate:
                    require(lookup(db, new_username) is None, 409, 'duplicateUser')
                db.execute('UPDATE users SET username = ?, full_name = ?, department = ?, role = ? WHERE username = ?',
                           (new_username, *profile, username))
        else:
            raise APIError(405, 'invalidRequest')
        db.commit()
        if invalidate:
            with _lock:
                expired = [key for key, (owner, _, _) in _sessions.items() if owner == username]
                for key in expired:
                    _sessions.pop(key)
        return self.respond(200, {})

    def chat(self, user):
        data = self.read_json()
        model, effort, messages = (data.get(key) for key in ('model', 'effort', 'messages'))
        require(isinstance(model, str), 400, 'invalidModel')
        config = next((item for item in web_models(user['username']) if item.get('id') == model), None)
        require(config is not None, 400, 'invalidModel')
        require(config.get('available') is True, 503, 'providerUnavailable')
        provider = config['provider']
        effort = config['defaultEffort'] if effort is None else effort
        require(effort in config['efforts'], 400, 'invalidEffort')
        require(isinstance(messages, list) and messages and len(messages) % 2 == 1, 400, 'invalidRequest')
        for i, message in enumerate(messages):
            role = 'assistant' if i % 2 else 'user'
            require(isinstance(message, dict) and set(message) == {'role', 'content'} and message['role'] == role
                    and isinstance(message['content'], str) and message['content'].strip(), 400, 'invalidRequest')
        streaming = self.http.headers.get('Accept') == 'text/event-stream'
        headers = {'Content-Type': 'application/json'}
        if provider == 'openai':
            path = '/openai/v1/responses'
            payload = dict(model=model, input=messages, instructions=SYSTEM, reasoning={'effort': effort}, store=False)
        else:
            path = '/v1/messages'
            payload = dict(model=model, messages=messages, system=SYSTEM, max_tokens=16000,
                           thinking={'type': 'adaptive'}, output_config={'effort': effort})
            headers['Anthropic-Version'] = '2023-06-01'
        # Proxy áp policy theo phòng ban của tài khoản, che dữ liệu, ghi audit rồi mới gửi lên provider.
        if streaming:
            payload['stream'] = True
            headers['Accept'] = 'text/event-stream'
            if provider == 'openai':
                payload['reasoning']['summary'] = 'auto'
            else:
                payload['thinking']['display'] = 'summarized'
            request = proxy_request('POST', path, json.dumps(payload).encode(), user['username'], headers)
            return self.http.stream_proxy(request)
        status, body = call_proxy('POST', path, json.dumps(payload).encode(), user['username'], headers)
        self.http.reply_raw(status, body)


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

    def stream_proxy(self, request):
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
                        self.reply_stream(response)
        except (OSError, HTTPException):
            if not peer_closed(self.connection):
                raise

    def reply_stream(self, response):
        # Sau header SSE, khi kết nối lỗi thì đóng luồng để frontend nhận biết phản hồi bị gián đoạn.
        with suppress(OSError, HTTPException):
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Accel-Buffering', 'no')
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(chunk)

    def route(self):
        if urlsplit(self.path).path == '/healthz':
            return self.reply_json(200, {'ok': True})
        if not WebApp(self).serve():
            self.reply_json(404, {'error': 'notFound'})

    do_GET = do_POST = do_PUT = do_DELETE = route


def main():
    if not SERVICE_TOKEN_FILE.is_file():
        sys.exit(f'Thiếu service token {SERVICE_TOKEN_FILE}: chạy mdm/enroll.py (hoặc docker compose run --rm init).')
    print(f'[web] listening on http://{HOST}:{PORT}  proxy: {PROXY_URL}  db: {DB_FILE}', flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
