"""Giao diện web nội bộ, dùng chung bảng users và đường xử lý của proxy."""
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.cookies import CookieError, SimpleCookie
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from web.auth import ITERATIONS, ROLES, hash_password, verify_password

OPENAI_EFFORT = ['none', 'low', 'medium', 'high', 'xhigh']
MODELS = {
    'gpt-5.5': ('GPT-5.5', 'openai', OPENAI_EFFORT, 'medium'),
    'gpt-5.4-mini': ('GPT-5.4 mini', 'openai', OPENAI_EFFORT, 'none'),
    'claude-opus-5-5': ('Claude Opus 5.5', 'anthropic', ['low', 'medium', 'high', 'xhigh', 'max'], 'medium'),
    'claude-sonnet-4-6': ('Claude Sonnet 4.6', 'anthropic', ['low', 'medium', 'high', 'max'], 'high'),
}
SYSTEM = ('Bạn là trợ lý nội bộ của công ty. Trả lời theo ngôn ngữ người dùng. '
          'Giữ nguyên các placeholder như [EMAIL_1]; không đoán giá trị gốc.')
COOKIE = 'dept_session'
SESSION_TTL = 8 * 3600
MAX_BODY = 1024 * 1024
PUBLIC_FIELDS = ('username', 'full_name', 'department', 'role')
PUBLIC_SQL = ', '.join(PUBLIC_FIELDS)
USER_ROUTE = re.compile(r'/api/users/([A-Za-z0-9][A-Za-z0-9_.-]{0,63})(/password)?')
USERNAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
ASSET = re.compile(r'/assets/[\w.-]+')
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


def checked_username(data):
    username = data.get('username')
    require(isinstance(username, str) and USERNAME.fullmatch(username), 400, 'badUsername')
    return username


class WebApp:
    def __init__(self, handler, db_file, policy_file, dist, available_providers):
        self.http = handler
        self.db_file = db_file
        self.policy_file = policy_file
        self.dist = dist
        self.available_providers = available_providers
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
            except (OSError, sqlite3.Error, ValueError):
                self.respond(503, {'error': 'serviceUnavailable'})
            return True
        if self.http.command == 'GET' and (path in ('/', '/login', '/chat', '/users') or ASSET.fullmatch(path)):
            self.static(path)
            return True
        return False

    def static(self, path):
        asset = path.startswith('/assets/')
        file = self.dist / (path.lstrip('/') if asset else 'index.html')
        if not file.is_file():
            self.http.send_error(404)
            return
        body = file.read_bytes()
        self.http.send_response(200)
        self.http.send_header('Content-Type', mimetypes.guess_type(file.name)[0] or 'application/octet-stream')
        self.http.send_header('Content-Length', str(len(body)))
        self.http.send_header('Cache-Control', 'public, max-age=31536000, immutable' if asset else 'no-cache')
        self.http.send_header('Referrer-Policy', 'no-referrer')
        self.http.send_header('X-Content-Type-Options', 'nosniff')
        self.http.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                              "img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.http.end_headers()
        self.http.wfile.write(body)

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
            return self.models()
        if path == '/api/chat' and method == 'POST':
            return self.chat(row)
        raise APIError(404, 'notFound')

    def models(self):
        with ThreadPoolExecutor(max_workers=4) as executor:
            checks = {
                model: executor.submit(self.http.model_available, provider, model)
                for model, (_, provider, _, _) in MODELS.items() if provider in self.available_providers
            }
            models = [
                dict(id=model, label=label, provider=provider, efforts=efforts, defaultEffort=default,
                     available=model in checks and checks[model].result())
                for model, (label, provider, efforts, default) in MODELS.items()
            ]
        return self.respond(200, {'models': models})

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
        require(isinstance(model, str) and model in MODELS, 400, 'invalidModel')
        _, provider, efforts, default = MODELS[model]
        require(provider in self.available_providers, 503, 'providerUnavailable')
        effort = default if effort is None else effort
        require(effort in efforts, 400, 'invalidEffort')
        require(isinstance(messages, list) and messages and len(messages) % 2 == 1, 400, 'invalidRequest')
        for i, message in enumerate(messages):
            role = 'assistant' if i % 2 else 'user'
            require(isinstance(message, dict) and set(message) == {'role', 'content'} and message['role'] == role
                    and isinstance(message['content'], str) and message['content'].strip(), 400, 'invalidRequest')
        headers = {'Content-Type': 'application/json'}
        if provider == 'openai':
            path = '/openai/v1/responses'
            payload = dict(model=model, input=messages, instructions=SYSTEM, reasoning={'effort': effort}, store=False)
        else:
            path = '/v1/messages'
            payload = dict(model=model, messages=messages, system=SYSTEM, max_tokens=16000,
                           thinking={'type': 'adaptive'}, output_config={'effort': effort})
            headers['Anthropic-Version'] = '2023-06-01'
        self.http.handle_provider(path, dict(username=user['username'], user=user['full_name'],
                                             department=user['department'], source='web'),
                                  time.monotonic(), raw=json.dumps(payload).encode(), upstream_headers=headers)
