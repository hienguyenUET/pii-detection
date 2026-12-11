"""Kiểm tra API web qua HTTP trên database Postgres tạm (db/setup.py, xoá khi xong); không gọi nhà cung cấp thật.

Chạy proxy (network/) và web backend thành hai server riêng nói chuyện qua HTTP, đúng như khi triển khai.
"""
import base64
import copy
import hashlib
import http.client
import io
import itertools
import json
import sqlite3
import stat
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack, closing, contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from select import select
from unittest.mock import patch
from urllib.parse import quote

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'network'))
from proxy import reverse_proxy as proxy  # noqa: E402
import detector  # noqa: E402  (module proxy dùng: reverse_proxy thêm network/proxy vào sys.path)
import images  # noqa: E402
from company_records import CompanyRecords  # noqa: E402
from ner_client import NerClient  # noqa: E402
from policy_store import PolicyStore  # noqa: E402
from proxy.pg_test import temporary_database  # noqa: E402
from vision_client import VisionClient  # noqa: E402
from web import app as web  # noqa: E402
from web import company, database, history, sessions  # noqa: E402
from web.auth import hash_password  # noqa: E402

SERVICE_TOKEN = 'svc-web-test'
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00fake-image'


def b64(data):
    return base64.b64encode(data.encode() if isinstance(data, str) else data).decode()


class Upstream(BaseHTTPRequestHandler):
    def do_GET(self):
        model = self.path.removeprefix('/v1/models/')
        if model in ('gpt-5.5', 'gpt-5.4-mini'):
            valid = self.headers.get('Authorization') == 'Bearer test-org-key'
            fields = {'object': 'model'}
        elif model in ('claude-opus-5-5', 'claude-sonnet-4-6'):
            valid = (self.headers.get('X-Api-Key') == 'test-org-key'
                     and self.headers.get('Anthropic-Version') == '2023-06-01')
            fields = {'type': 'model', 'lifecycle': 'retired' if model == 'claude-opus-5-5' else 'active'}
        else:
            self.send_error(404)
            return
        if not valid:
            self.send_error(401)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({'id': model, **fields}).encode())

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if payload.get('stream'):
            return self.stream(payload)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Set-Cookie', 'should-not-reach-browser=1')
        self.end_headers()
        self.wfile.write(json.dumps({
            'path': self.path, 'payload': payload, 'cookie': self.headers.get('Cookie'),
            'key': self.headers.get('Authorization') or self.headers.get('X-Api-Key'),
            'auth_user': self.headers.get('X-Auth-User'),
            'conversation_header': self.headers.get('X-Conversation-Id'),
        }).encode())

    def stream(self, payload):
        probe = getattr(self.server, 'disconnect_probe', None)
        if not probe or not probe[0]:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Set-Cookie', 'should-not-reach-browser=1')
            self.end_headers()
            self.event({'path': self.path, 'payload': payload})
            if getattr(self.server, 'fail_stream', False):
                return self.event({'type': 'error'})
            if not probe:
                self.event({'type': 'response.output_text.delta', 'output_index': 0, 'content_index': 0,
                            'delta': 'Trả lời'} if self.path == '/v1/responses' else
                           {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'Trả lời'}})
        if probe:
            _, started, disconnected = probe
            started.set()
            if select([self.connection], [], [], 4)[0] and not self.connection.recv(1):
                disconnected.set()
            return
        self.server.finish_stream.wait(4)
        self.event({'type': 'response.completed', 'response': {'usage': {'input_tokens': 21, 'output_tokens': 4}}}
                   if self.path == '/v1/responses' else {'type': 'message_stop'})

    def event(self, data):
        self.wfile.write(f'data: {json.dumps(data)}\n\n'.encode())
        self.wfile.flush()

    def log_message(self, *_):
        pass


class Vision(BaseHTTPRequestHandler):
    """Service OCR / VLM / redact giả: server.ocr / server.vlm = {bytes ảnh: payload}; ảnh không có -> 500 (lỗi scanner)."""

    def do_POST(self):
        kind = self.path.strip('/')
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        image = base64.b64decode(body['image'])
        if kind == 'resize':  # server.resize = {ảnh: ảnh đã thu nhỏ}; không có -> giữ nguyên. Không ghi vào calls.
            self.server.resizes.append(body['limits'])
            out = self.server.resize.get(image)
            payload = {'resized': out is not None, 'width': 1, 'height': 1, **({'image': b64(out)} if out else {})}
        elif kind == 'redact':  # ảnh "đã che" giả: PNG + ảnh gốc, các ô che được ghi lại
            self.server.calls.append(kind)
            self.server.redactions.append(body['boxes'])
            payload = {'image': b64(PNG + b'redacted:' + image)}
        else:
            self.server.calls.append(kind)
            payload = getattr(self.server, kind).get(image)
        data = json.dumps({'model': 'fake-' + kind, **payload} if payload else {'error': 'modelError'}).encode()
        self.send_response(200 if payload else 500)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        cls.tmp = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        # Postgres tạm: backend (accounts + chat) và proxy (policy, chỉ đọc accounts) dùng role riêng như thật.
        cls.urls = resources.enter_context(temporary_database())
        cls.database = database.Database(cls.urls['backend']).open()
        resources.callback(cls.database.close)
        resources.enter_context(patch.object(database, '_database', cls.database))
        with cls.database.connect() as con:
            database.ensure_schema(con)
        cls.proxy_db = proxy.database.Database(cls.urls['proxy']).open()
        resources.callback(cls.proxy_db.close)
        cls.inventory = cls.tmp / 'inventory.json'  # khác file devices.json của test laptop
        cls.inventory.write_text(json.dumps({'devices': [], 'services': [
            {'service_id': 'web', 'token_sha256': hashlib.sha256(SERVICE_TOKEN.encode()).hexdigest()}]}))
        token_file = cls.tmp / 'web.token'
        token_file.write_text(SERVICE_TOKEN + '\n')
        resources.enter_context(patch.multiple(proxy, DB=cls.proxy_db, AUDIT_LOG=cls.tmp / 'audit.jsonl',
                                               DEVICES_FILE=cls.inventory))
        resources.enter_context(patch.object(proxy.traces, 'TRACE_DB', cls.tmp / 'traces.db'))
        # Kho policy tạm (v1 = proxy/policy.json + proxy/rules/), không đụng network/policy/policy.db.
        cls.store = PolicyStore(cls.proxy_db)
        cls.store.bootstrap()
        # Policy thật hiện không chặn nhãn nào; test chặn theo nhãn cần một phòng có block_labels: HR chặn thẻ,
        # tài khoản, giá trị hợp đồng (như bản trước), các khoá khác giữ nguyên.
        content = cls.store.get()['content']
        content['policy']['departments']['HR']['block_labels'] = ['BANK_ACCOUNT', 'CREDIT_CARD', 'CONTRACT_VALUE']
        cls.store.create(content, 'test', 'HR chặn nhãn để test', activate=True)
        resources.enter_context(patch.object(proxy, 'POLICY', cls.store))
        resources.enter_context(patch.object(proxy.DETECTOR, 'source', cls.store))
        # Bộ từ điển che đọc schema company của database tạm (backend ghi, proxy chỉ đọc), hỏi revision mỗi request.
        resources.enter_context(patch.object(proxy.DETECTOR, 'records', CompanyRecords(cls.proxy_db, check_every=0)))
        # PROXY_NER_URL trong network/.env hoặc shell không được làm đổi kết quả test.
        resources.enter_context(patch.object(detector, 'NER', NerClient(None)))
        # Tương tự PROXY_VISION_URL: mặc định không quét ảnh, test quét ảnh tự bật service giả.
        resources.enter_context(patch.object(images, 'VISION', VisionClient(None)))
        cls.vision = cls.start_server(resources, Vision)
        cls.proxy_server = cls.start_server(resources, proxy.Handler)
        resources.enter_context(patch.multiple(web, SERVICE_TOKEN_FILE=token_file,
                                               PROXY_URL=f'http://127.0.0.1:{cls.proxy_server.server_port}'))
        cls.key_file = cls.tmp / 'secrets' / 'session.key'  # tạo ở lần đăng nhập đầu, không đụng backend/secrets/
        resources.enter_context(patch.object(web, 'KEYRING', sessions.Keyring(cls.key_file)))
        cls.server = cls.start_server(resources, web.Handler)
        upstream = cls.upstream = cls.start_server(resources, Upstream)
        upstream.finish_stream = threading.Event()
        resources.enter_context(patch.dict(proxy.PROVIDERS, {
            name: {**settings, 'dry_run': False, 'key': 'test-org-key',
                   'upstream': f'http://127.0.0.1:{upstream.server_port}'}
            for name, settings in proxy.PROVIDERS.items()
        }))
        cls.password = 'company-demo-password'
        cls.password_hash = hash_password(cls.password)

    @contextmanager
    def policy(self, change):
        """Kích hoạt một version policy sửa từ version đang dùng (change nhận policy.json, sửa tại chỗ), rồi quay lại."""
        base = self.store.get()
        content = copy.deepcopy(base['content'])
        change(content['policy'])
        self.store.create(content, 'test', activate=True)
        try:
            yield
        finally:
            self.store.activate(base['version'], 'test')

    @classmethod
    def start_server(cls, resources, handler):
        server = resources.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), handler))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        resources.callback(server.shutdown)
        return server

    def setUp(self):
        with self.database.connect() as con:  # lịch sử chat theo tài khoản (CASCADE)
            con.execute('TRUNCATE accounts.users, chat.revoked_sessions, chat.session_epochs CASCADE')
            con.cursor().executemany('INSERT INTO accounts.users (username, password_hash, role, department, '
                                     'full_name, device_id) VALUES (%s, %s, %s, %s, %s, %s)', [
                ('it1', self.password_hash, 'admin', 'IT', 'Quản trị', None),
                ('hr1', self.password_hash, 'user', 'HR', 'Nhân viên', None),
            ])
        self.upstream.fail_stream = False
        self.vision.ocr, self.vision.vlm, self.vision.calls, self.vision.redactions = {}, {}, [], []
        self.vision.resize, self.vision.resizes = {}, []
        web._attempts.clear()  # giới hạn 20 lần đăng nhập / phút / IP dùng chung cho cả bộ test

    def request(self, method, path, body=None, cookie='', *, csrf=True):
        headers = {'Cookie': cookie}
        if csrf:
            headers['X-Dept-Web'] = '1'
        if body is not None:
            body = json.dumps(body)
            headers['Content-Type'] = 'application/json'
        with closing(http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)) as conn:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read()), response.getheader('Set-Cookie', '')

    def login(self, username, password=None):
        status, data, cookie = self.request('POST', '/api/login', {
            'username': username, 'password': password or self.password,
        })
        self.assertEqual(status, 200, data)
        self.assertNotIn('password_hash', data['user'])
        self.assertIn('HttpOnly', cookie)
        return cookie.split(';')[0]

    def chat(self, cookie, body):
        """POST /api/chat rồi đọc hết luồng: (status, danh sách event) hoặc (status, JSON lỗi)."""
        self.upstream.finish_stream.set()
        with closing(http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)) as conn:
            conn.request('POST', '/api/chat', json.dumps(body), {
                'Cookie': cookie, 'X-Dept-Web': '1', 'Content-Type': 'application/json', 'Accept': 'text/event-stream'})
            with conn.getresponse() as response:
                data = response.read()
                if response.headers.get_content_type() != 'text/event-stream':
                    return response.status, json.loads(data)
                return response.status, [json.loads(line[5:]) for line in data.decode().splitlines()
                                         if line.startswith('data:')]

    def download(self, path, cookie):
        with closing(http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)) as conn:
            conn.request('GET', path, headers={'Cookie': cookie})
            response = conn.getresponse()
            return response.status, response.read(), response.headers

    @staticmethod
    def payload(events):
        return next(event['payload'] for event in events if 'payload' in event)

    def stored(self, query, *args):
        """Truy vấn schema chat (tên bảng không cần tiền tố), trả list tuple."""
        with self.database.connect() as db:
            db.execute('SET LOCAL search_path TO chat')
            return [tuple(row.values()) for row in db.execute(query, args or None)]

    def test_admin_guard_and_csrf(self):
        self.assertEqual(self.request('GET', '/api/users')[0], 401)
        cookie = self.login('hr1')
        self.assertEqual(self.request('GET', '/api/users', cookie=cookie)[0], 403)
        self.assertEqual(self.request('POST', '/api/users', {}, cookie)[0], 403)
        admin = self.login('it1')
        self.assertEqual(self.request('POST', '/api/logout', cookie=admin, csrf=False)[0], 403)
        self.assertEqual(self.request('DELETE', '/api/users/it1', cookie=admin)[0], 409)
        self.assertEqual(self.request('POST', '/api/logout', cookie=admin)[0], 200)
        self.assertEqual(self.request('GET', '/api/session', cookie=admin)[0], 401)

    def session(self, cookie, server=None):
        with closing(http.client.HTTPConnection('127.0.0.1', (server or self.server).server_port, timeout=5)) as conn:
            conn.request('GET', '/api/session', headers={'Cookie': cookie})
            response = conn.getresponse()
            data = json.loads(response.read())
            return response.status, data.get('user', {}).get('username')

    def test_signed_session_survives_restart_and_expires(self):
        status, _, header = self.request('POST', '/api/login', {'username': 'hr1', 'password': self.password})
        self.assertEqual(status, 200)
        self.assertIn(f'Max-Age={24 * 3600}', header)
        cookie = header.split(';')[0]
        token = cookie.split('=', 1)[1]
        self.assertEqual(token.split('.')[0], 'v1')
        self.assertEqual(stat.S_IMODE(self.key_file.stat().st_mode), 0o600)
        # Backend không lưu phiên: đăng nhập không ghi gì vào DB, backend khởi động lại (handler mới) vẫn nhận.
        self.assertEqual(self.stored('SELECT (SELECT count(*) FROM revoked_sessions) + '
                                     '(SELECT count(*) FROM session_epochs)'), [(0,)])
        with ExitStack() as resources:
            self.assertEqual(self.session(cookie, self.start_server(resources, web.Handler)), (200, 'hr1'))
        # Sửa payload (đổi username) hoặc chữ ký: không dùng được.
        version, payload, signature = token.split('.')
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        forged = base64.urlsafe_b64encode(json.dumps({**claims, 'u': 'it1'}).encode()).rstrip(b'=').decode()
        self.assertEqual(self.session(f'dept_session={version}.{forged}.{signature}')[0], 401)
        self.assertEqual(self.session(f'dept_session={version}.{payload}.{signature[:-2]}AA')[0], 401)
        # Quá 24 giờ kể từ lúc đăng nhập: phải đăng nhập lại.
        keys = web.KEYRING.keys()
        old, _ = sessions.issue(keys, 'hr1', self.password_hash, sessions.now_ms() - sessions.TTL * 1000 - 1)
        self.assertEqual(self.session(f'dept_session={old}')[0], 401)
        # Đăng xuất chỉ chặn phiên đó; phiên khác của cùng tài khoản vẫn dùng được.
        other = self.login('hr1')
        self.assertEqual(self.request('POST', '/api/logout', cookie=cookie)[0], 200)
        self.assertEqual(self.session(cookie)[0], 401)
        self.assertEqual(self.session(other), (200, 'hr1'))
        # Đổi khoá (rotate): phiên cũ vẫn dùng được; thay toàn bộ khoá (revoke-all): mọi phiên hết hiệu lực.
        with patch.object(sessions, 'KEY_FILE', self.key_file), redirect_stdout(io.StringIO()):
            sessions.main(['rotate'])
            self.assertEqual(len(web.KEYRING.keys()), 2)
            self.assertEqual(self.session(other), (200, 'hr1'))
            rotated = self.login('hr1')
            sessions.main(['revoke-all'])
        self.assertEqual(self.session(other)[0], 401)
        self.assertEqual(self.session(rotated)[0], 401)
        # File khoá hỏng hoặc quyền rộng: từ chối (fail closed), không bỏ qua kiểm tra.
        fresh = self.login('hr1')
        self.key_file.chmod(0o644)
        try:
            self.assertEqual(self.session(fresh)[0], 503)
        finally:
            self.key_file.chmod(0o600)
        self.assertEqual(self.session(fresh), (200, 'hr1'))
        # Đổi tên rồi đổi lại tên cũ (cùng mật khẩu): token phát hành trước đó không sống lại.
        admin = self.login('it1')
        profile = {'full_name': 'Nhân viên', 'department': 'HR', 'role': 'user'}
        self.assertEqual(self.request('PUT', '/api/users/hr1', {**profile, 'username': 'hr9'}, admin)[0], 200)
        self.assertEqual(self.request('PUT', '/api/users/hr9', {**profile, 'username': 'hr1'}, admin)[0], 200)
        self.assertEqual(self.session(fresh)[0], 401)
        self.assertEqual(self.session(self.login('hr1')), (200, 'hr1'))

    def test_user_lifecycle_and_role_changes(self):
        admin = self.login('it1')
        profile = {'username': 'sales8', 'full_name': '山田 彩', 'department': 'Sale', 'role': 'user'}
        status, _, _ = self.request('POST', '/api/users', {**profile, 'password': self.password}, admin)
        self.assertEqual(status, 201)
        self.assertEqual(self.request('GET', '/api/users?department=Sale', cookie=admin)[1]['users'], [profile])
        user = self.login('sales8')
        self.assertEqual(self.request('PUT', '/api/users/sales8', {
            **profile, 'full_name': 'Yamada Aya', 'role': 'admin',
        }, admin)[0], 200)
        self.assertEqual(self.request('GET', '/api/users', cookie=user)[0], 200)
        self.assertEqual(self.request('PUT', '/api/users/sales8/password', {
            'password': 'new-strong-password',
        }, admin)[0], 200)
        self.assertEqual(self.request('GET', '/api/session', cookie=user)[0], 401)
        new_session = self.login('sales8', 'new-strong-password')
        self.assertEqual(self.request('PUT', '/api/users/sales8', {
            **profile, 'username': 'sales9', 'full_name': 'Yamada Aya', 'role': 'admin',
        }, admin)[0], 200)
        self.assertEqual(self.request('GET', '/api/session', cookie=new_session)[0], 401)
        renamed = self.login('sales9', 'new-strong-password')
        self.assertEqual(self.request('DELETE', '/api/users/sales9', cookie=admin)[0], 200)
        self.assertEqual(self.request('GET', '/api/session', cookie=renamed)[0], 401)

    def test_model_effort_and_masking_before_forwarding(self):
        cookie = self.login('hr1')
        question = {'content': 'Email test@example.com'}
        status, events = self.chat(cookie, {**question, 'model': 'gpt-5.5', 'effort': 'xhigh'})
        self.assertEqual(status, 200, events)
        self.assertEqual(events[1]['path'], '/v1/responses')
        payload = self.payload(events)
        self.assertEqual(payload['reasoning'], {'effort': 'xhigh', 'summary': 'auto'})
        self.assertIn('[EMAIL_', payload['input'][0]['content'])
        self.assertEqual(self.chat(cookie, {**question, 'model': 'claude-sonnet-4-6', 'effort': 'xhigh'})[0], 400)
        status, events = self.chat(cookie, {**question, 'model': 'claude-sonnet-4-6', 'effort': 'max'})
        self.assertEqual(status, 200, events)
        self.assertEqual(events[1]['path'], '/v1/messages')
        self.assertEqual(self.payload(events)['output_config'], {'effort': 'max'})
        self.assertEqual(self.payload(events)['thinking'], {'type': 'adaptive', 'display': 'summarized'})
        status, result = self.chat(cookie, {'model': 'gpt-5.5', 'effort': 'low', 'content': 'Thẻ 4111 1111 1111 1111'})
        self.assertEqual(status, 403)
        self.assertIn('Phòng HR', result['error']['message'])
        # Bị chặn thì không có gì được lưu; hai lượt hợp lệ ở trên là hai hội thoại mới.
        self.assertEqual(len(self.stored('SELECT 1 FROM conversations')), 2)
        self.assertFalse(self.stored("SELECT 1 FROM messages WHERE original_content LIKE '%4111%'"))

    def open_chat_stream(self, conn, cookie, model):
        conn.request('POST', '/api/chat', json.dumps({
            'model': model, 'content': 'Email test@example.com',
        }), {'Cookie': cookie, 'X-Dept-Web': '1', 'Content-Type': 'application/json',
             'Accept': 'text/event-stream'})

    def test_chat_relays_stream_before_provider_finishes(self):
        cookie = self.login('hr1')
        for model, provider in [('gpt-5.5', 'openai'), ('claude-sonnet-4-6', 'anthropic')]:
            with self.subTest(provider=provider), closing(http.client.HTTPConnection(
                    '127.0.0.1', self.server.server_port, timeout=2)) as conn:
                self.upstream.finish_stream.clear()
                try:
                    self.open_chat_stream(conn, cookie, model)
                    with conn.getresponse() as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.headers.get_content_type(), 'text/event-stream')
                        self.assertEqual(response.getheader('X-Accel-Buffering'), 'no')
                        self.assertIsNone(response.getheader('Set-Cookie'))
                        self.assertEqual(response.readline(), b'event: dept.turn\n')
                        turn = json.loads(response.readline().removeprefix(b'data: '))
                        self.assertEqual(turn['question']['content'], 'Email test@example.com')  # bản gốc
                        self.assertEqual(response.readline(), b'\n')
                        event = json.loads(response.readline().removeprefix(b'data: '))
                        payload = event['payload']
                        self.assertIs(payload['stream'], True)
                        if provider == 'openai':
                            self.assertEqual(payload['reasoning'], {'effort': 'high', 'summary': 'auto'})
                            self.assertIn('[EMAIL_', payload['input'][0]['content'])
                        else:
                            self.assertEqual(payload['thinking'], {'type': 'adaptive', 'display': 'summarized'})
                            self.assertIn('[EMAIL_', payload['messages'][0]['content'])
                        self.upstream.finish_stream.set()
                        self.assertIn(b'completed' if provider == 'openai' else b'message_stop', response.read())
                finally:
                    self.upstream.finish_stream.set()

    def test_stream_request_still_honors_blocking_policy(self):
        cookie = self.login('hr1')
        with closing(http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=2)) as conn:
            conn.request('POST', '/api/chat', json.dumps({
                'model': 'gpt-5.5', 'content': 'Thẻ 4111 1111 1111 1111',
            }), {'Cookie': cookie, 'X-Dept-Web': '1', 'Content-Type': 'application/json',
                 'Accept': 'text/event-stream'})
            with conn.getresponse() as response:
                self.assertEqual(response.status, 403)
                self.assertIn('Phòng HR', json.loads(response.read())['error']['message'])

    def test_closing_browser_stream_cancels_idle_provider(self):
        cookie = self.login('hr1')
        for before_headers in (True, False):
            with self.subTest(before_headers=before_headers):
                started, disconnected = threading.Event(), threading.Event()
                self.upstream.disconnect_probe = (before_headers, started, disconnected)
                try:
                    with closing(http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=2)) as conn:
                        self.open_chat_stream(conn, cookie, 'gpt-5.5')
                        self.assertTrue(started.wait(2), 'Yêu cầu chưa tới nhà cung cấp')
                        if not before_headers:
                            with conn.getresponse() as response:
                                self.assertEqual(response.readline(), b'event: dept.turn\n')
                    self.assertTrue(disconnected.wait(2), 'Nhà cung cấp vẫn chờ trên kết nối đã huỷ')
                finally:
                    self.upstream.disconnect_probe = None
        # Dừng sau khi proxy đã nhận câu hỏi thì vẫn giữ câu hỏi, câu trả lời đánh dấu stopped.
        for _ in range(20):
            if self.stored("SELECT 1 FROM messages WHERE role = 'assistant'"):
                break
            threading.Event().wait(0.1)
        self.assertEqual(self.stored('SELECT role, status FROM messages ORDER BY id'),
                         [('user', 'complete'), ('assistant', 'stopped')])

    def test_web_models_default_to_high_without_an_off_effort(self):
        cookie = self.login('hr1')
        status, result, _ = self.request('GET', '/api/models', cookie=cookie)
        self.assertEqual(status, 200)
        for model in result['models']:
            with self.subTest(model=model['id']):
                self.assertEqual(model['defaultEffort'], 'high')
                self.assertIn('high', model['efforts'])
                self.assertNotIn('none', model['efforts'])

        for model, field in [('gpt-5.4-mini', 'reasoning'), ('claude-sonnet-4-6', 'output_config')]:
            with self.subTest(model=model):
                payload = {'model': model, 'content': 'Câu hỏi'}
                status, events = self.chat(cookie, payload)
                self.assertEqual(status, 200, events)
                self.assertEqual(self.payload(events)[field]['effort'], 'high')
                status, result = self.chat(cookie, {**payload, 'effort': 'none'})
                self.assertEqual((status, result), (400, {'error': 'invalidEffort'}))

    def test_model_availability_depends_on_configured_provider_key(self):
        cookie = self.login('hr1')
        with patch.dict(proxy.PROVIDERS, {'anthropic': {**proxy.PROVIDERS['anthropic'], 'key': '  ', 'dry_run': True}}):
            status, result, _ = self.request('GET', '/api/models', cookie=cookie)
            self.assertEqual(status, 200)
            self.assertEqual({model['id']: model.get('available') for model in result['models']}, {
                'gpt-5.5': True, 'gpt-5.4-mini': True, 'claude-opus-5-5': False, 'claude-sonnet-4-6': False,
            })
            self.assertNotIn('test-org-key', json.dumps(result))
            status, result, _ = self.request('POST', '/api/chat', {
                'model': 'claude-opus-5-5', 'content': 'Câu hỏi',
            }, cookie)
            self.assertEqual((status, result), (503, {'error': 'providerUnavailable'}))

    def test_model_catalog_checks_access_with_bff_credentials(self):
        cookie = self.login('hr1')
        self.assertEqual(self.request('GET', '/api/models')[0], 401)
        status, result, _ = self.request('GET', '/api/models', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual({model['id']: model['available'] for model in result['models']}, {
            'gpt-5.5': True, 'gpt-5.4-mini': True, 'claude-opus-5-5': False, 'claude-sonnet-4-6': True,
        })
        self.assertNotIn('test-org-key', json.dumps(result))
        with patch.dict(proxy.PROVIDERS, {'openai': {**proxy.PROVIDERS['openai'], 'key': 'rejected-key'}}):
            models = self.request('GET', '/api/models', cookie=cookie)[1]['models']
            self.assertEqual([model['id'] for model in models if model['available']], ['claude-sonnet-4-6'])

    def test_policy_versions_are_shown_to_admins_and_recorded_per_request(self):
        admin, user = self.login('it1'), self.login('hr1')
        self.assertEqual(self.request('GET', '/api/policy', cookie=user)[0], 403)
        self.assertEqual(self.request('GET', '/api/policy?version=abc', cookie=admin)[0], 400)
        self.assertEqual(self.request('GET', '/api/policy?version=999', cookie=admin)[0], 404)
        status, data, _ = self.request('GET', '/api/policy', cookie=admin)
        self.assertEqual(status, 200, data)
        base = data['policy']['version']
        self.assertTrue(data['policy']['active'])
        self.assertEqual(data['loaded_version'], base)
        self.assertEqual(set(data['policy']['content']), {'policy', 'regex', 'names', 'dictionary'})
        self.assertIn(base, [v['version'] for v in data['versions']])
        self.assertEqual(self.chat(user, {'model': 'gpt-5.5', 'content': 'Xin chào'})[0], 200)
        self.assertEqual(self.audit_entries()[-1]['policy_version'], base)
        # Version mới (thêm phòng Legal) có hiệu lực ngay cả với danh sách phòng ban của backend.
        with self.policy(lambda p: p['departments'].update(Legal=p['default'])):
            data = self.request('GET', '/api/policy', cookie=admin)[1]
            new = data['policy']['version']
            self.assertGreater(new, base)
            self.assertEqual(data['loaded_version'], new)
            self.assertIn('Legal', self.request('GET', '/api/users', cookie=admin)[1]['departments'])
            self.assertEqual(self.chat(user, {'model': 'gpt-5.5', 'content': 'Xin chào'})[0], 200)
            entry = self.audit_entries()[-1]
            self.assertEqual(entry['policy_version'], new)
            trace = self.request('GET', f"/api/traces/{entry['request_id']}", cookie=admin)[1]['trace']
            self.assertEqual(trace['policy']['version'], new)
            old = self.request('GET', f'/api/policy?version={base}', cookie=admin)[1]['policy']
            self.assertFalse(old['active'])
            self.assertNotIn('Legal', old['content']['policy']['departments'])
        self.assertNotIn('Legal', self.request('GET', '/api/users', cookie=admin)[1]['departments'])

    def test_dictionary_comes_from_company_schema_and_follows_changes(self):
        customer = ('KH900', 'VN', 'Quách Tĩnh Thư', '', '', 'thu.quach@mail.example', '0911222333', '', '', '', '')
        with self.database.connect() as con:
            company.replace_all(con, [customer], [])
        self.addCleanup(self.clear_company)
        cookie = self.login('it1')

        def sent(question):
            status, events = self.chat(cookie, {'model': 'gpt-5.5', 'effort': 'low', 'content': question})
            self.assertEqual(status, 200, events)
            return self.payload(events)['input'][-1]['content']

        self.assertEqual(sent('quach tinh thu gọi 0911222333'), '[CUSTOMER_NAME_1] gọi [PHONE_1]')
        finding = next(f for f in proxy.traces.get(self.audit_entries()[-1]['request_id'])['findings']
                       if f['label'] == 'CUSTOMER_NAME')
        self.assertEqual((finding['method'], finding['rule'], finding['record']),
                         ('dictionary', 'customers.full_name', 'customers:KH900'))
        # Dữ liệu đổi trong Postgres -> lần sau proxy tự dựng lại từ điển, không restart.
        with self.database.connect() as con:
            con.execute("UPDATE company.customers SET full_name = 'Mộ Dung Phục' WHERE customer_id = 'KH900'")
        self.assertEqual(sent('mo dung phuc và quach tinh thu'), '[CUSTOMER_NAME_1] và quach tinh thu')
        # Proxy chỉ được đọc schema company.
        with self.proxy_db.connect() as con, self.assertRaises(psycopg.errors.InsufficientPrivilege):
            con.execute("DELETE FROM company.customers")

    def clear_company(self):
        with self.database.connect() as con:
            company.replace_all(con, [], [])

    def test_missing_company_table_blocks_requests(self):
        with self.database.connect() as con:
            con.execute('ALTER TABLE company.customers RENAME TO customers_old')
            con.execute('UPDATE company.revision SET value = value + 1')  # dữ liệu "đổi" -> proxy dựng lại từ điển
        self.addCleanup(self.rename_back)
        cookie = self.login('it1')
        status, error = self.chat(cookie, {'model': 'gpt-5.5', 'effort': 'low', 'content': 'Xin chào'})
        self.assertEqual(status, 500, error)
        self.assertIn('company.customers', error['error']['message'])

    def rename_back(self):
        with self.database.connect() as con:
            con.execute('ALTER TABLE company.customers_old RENAME TO customers')

    def test_broken_policy_store_blocks_requests(self):
        cookie = self.login('hr1')
        with patch.object(proxy.DETECTOR, 'source', PolicyStore(proxy.database.Database('postgresql://127.0.0.1:1/none'))):
            # Web: không biết model nào dùng được -> 503, không chat.
            self.assertEqual(self.request('GET', '/api/models', cookie=cookie)[0], 503)
            # Gọi thẳng proxy: request bị chặn, có audit, không gửi gì lên provider.
            con = http.client.HTTPConnection('127.0.0.1', self.proxy_server.server_port, timeout=10)
            con.request('POST', '/openai/v1/responses', json.dumps({'model': 'gpt-5.5', 'input': 'Xin chào'}),
                        {'Authorization': f'Bearer {SERVICE_TOKEN}', 'X-Auth-User': 'hr1',
                         'Content-Type': 'application/json'})
            response = con.getresponse()
            error = json.loads(response.read())
            con.close()
            self.assertEqual(response.status, 500, error)
            self.assertIn('Policy masking lỗi', error['error']['message'])
            self.assertEqual(self.audit_entries()[-1]['action'], 'rejected')

    def test_model_availability_follows_department_policy(self):
        cookie = self.login('hr1')
        with self.policy(lambda p: p['departments']['HR']['allowed_paths'].remove('/v1/messages')):
            models = self.request('GET', '/api/models', cookie=cookie)[1]['models']
            self.assertEqual([model['id'] for model in models if model['available']], ['gpt-5.5', 'gpt-5.4-mini'])
            status, result, _ = self.request('POST', '/api/chat', {
                'model': 'claude-sonnet-4-6', 'content': 'Câu hỏi',
            }, cookie)
            self.assertEqual((status, result), (503, {'error': 'providerUnavailable'}))
        admin = self.login('it1')  # phòng IT vẫn theo policy gốc
        models = self.request('GET', '/api/models', cookie=admin)[1]['models']
        self.assertTrue(next(model for model in models if model['id'] == 'claude-sonnet-4-6')['available'])

    def test_broken_model_config_fails_closed(self):
        cookie = self.login('hr1')
        broken = self.tmp / 'models-broken.json'
        broken.write_text(json.dumps({'defaultEffort': 'none', 'models': {
            'gpt-5.5': {'label': 'GPT-5.5', 'provider': 'openai', 'efforts': ['low']}}}), encoding='utf-8')
        with patch.object(proxy, 'MODELS_FILE', broken):
            self.assertEqual(self.request('GET', '/api/models', cookie=cookie)[:2], (503, {'error': 'serviceUnavailable'}))

    def test_model_catalog_dry_run_uses_local_catalog(self):
        cookie = self.login('hr1')
        with patch.dict(proxy.PROVIDERS, {'anthropic': {**proxy.PROVIDERS['anthropic'], 'dry_run': True}}):
            models = self.request('GET', '/api/models', cookie=cookie)[1]['models']
            self.assertTrue(all(model['available'] for model in models))

    def test_history_shows_original_and_stores_masked(self):
        cookie = self.login('hr1')
        status, events = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Email test@example.com'})
        self.assertEqual(status, 200, events)
        turn = events[0]
        self.assertEqual(turn['type'], 'dept.turn')
        # Giao diện nhận lại đúng câu người dùng gõ; provider chỉ nhận bản đã che (lưu riêng trong chat.db).
        self.assertEqual(turn['question']['content'], 'Email test@example.com')
        self.assertEqual(turn['conversation']['title'], 'Email test@example.com')
        first_masked = self.payload(events)['input'][0]['content']
        self.assertNotIn('test@example.com', first_masked)
        self.assertEqual(self.stored("SELECT masked_content FROM messages WHERE role = 'user'"), [(first_masked,)])
        conversation_id = turn['conversation']['id']

        status, events = self.chat(cookie, {'model': 'gpt-5.5', 'conversation_id': conversation_id,
                                            'content': 'Gửi test@example.com và b@example.com'})
        self.assertEqual(status, 200, events)
        sent = self.payload(events)['input']
        # Lịch sử gửi lại được proxy che lại: câu cũ giữ đúng placeholder như bản đã lưu.
        self.assertEqual([m['role'] for m in sent], ['user', 'assistant', 'user'])
        self.assertEqual(sent[0]['content'], first_masked)
        self.assertEqual(sent[1]['content'], 'Trả lời')
        self.assertEqual(events[0]['question']['content'], 'Gửi test@example.com và b@example.com')
        self.assertNotIn('example.com', json.dumps(sent))

        status, result, _ = self.request('GET', '/api/conversations', cookie=cookie)
        self.assertEqual([c['id'] for c in result['conversations']], [conversation_id])
        status, result, _ = self.request('GET', f'/api/conversations/{conversation_id}', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual([(m['role'], m['status']) for m in result['messages']],
                         [('user', 'complete'), ('assistant', 'complete')] * 2)
        self.assertEqual([m['content'] for m in result['messages'] if m['role'] == 'user'],
                         ['Email test@example.com', 'Gửi test@example.com và b@example.com'])
        self.assertNotIn('[EMAIL_', json.dumps(result))
        self.assertNotIn('masked_content', json.dumps(result))
        self.assertEqual(self.stored("SELECT original_content FROM messages WHERE role = 'user' ORDER BY id"),
                         [('Email test@example.com',), ('Gửi test@example.com và b@example.com',)])
        self.assertEqual(result['messages'][1]['model'], 'gpt-5.5')

    def test_attachments_are_masked_for_provider_and_shown_original(self):
        cookie = self.login('hr1')
        csv = 'Tên,Email\nAn,an@example.com\n'
        status, events = self.chat(cookie, {'model': 'claude-sonnet-4-6', 'content': 'Tóm tắt', 'attachments': [
            {'name': 'khach test@example.com.csv', 'data': b64(csv)}, {'name': 'scan.png', 'data': b64(PNG)}]})
        self.assertEqual(status, 200, events)
        question = events[0]['question']
        self.assertEqual(question['content'], 'Tóm tắt')
        text_file, image = question['attachments']
        self.assertEqual(text_file['name'], 'khach test@example.com.csv')  # giao diện thấy tên gốc
        self.assertEqual((text_file['kind'], image['name'], image['kind'], image['media_type'], image['size']),
                         ('text', 'scan.png', 'image', 'image/png', len(PNG)))
        # Anthropic: tên tệp + nội dung tệp chữ là khối chữ (đã che), ảnh gửi nguyên, câu hỏi ở cuối.
        sent = self.payload(events)['messages'][-1]['content']
        self.assertEqual([block['type'] for block in sent], ['text', 'text', 'text', 'image', 'text'])
        self.assertTrue(sent[0]['text'].startswith('Tệp đính kèm: '))
        self.assertEqual(sent[3]['source'], {'type': 'base64', 'media_type': 'image/png', 'data': b64(PNG)})
        self.assertNotIn('example.com', json.dumps(sent))
        self.assertEqual(self.stored('SELECT original_name, original_content FROM attachments ORDER BY id'),
                         [('khach test@example.com.csv', csv.encode()), ('scan.png', PNG)])

        status, body, headers = self.download(f"/api/attachments/{text_file['id']}", cookie)
        self.assertEqual((status, headers.get_content_type()), (200, 'text/plain'))
        self.assertEqual(body.decode(), csv)  # tải về tệp gốc; provider nhận bản đã che
        self.assertNotIn('example.com', sent[1]['text'])
        self.assertIn('khach', headers['Content-Disposition'])
        self.assertTrue(headers['Content-Disposition'].startswith('attachment;'))
        status, body, headers = self.download(f"/api/attachments/{image['id']}", cookie)
        self.assertEqual((status, body, headers['Content-Type']), (200, PNG, 'image/png'))
        self.assertTrue(headers['Content-Disposition'].startswith('inline;'))
        self.assertIn('sandbox', headers['Content-Security-Policy'])
        self.assertEqual(self.download(f"/api/attachments/{image['id']}", self.login('it1'))[0], 404)

        # Lượt sau (đổi sang OpenAI): tệp của câu cũ được gửi lại theo định dạng Responses, che giống lần trước.
        status, events = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Tiếp',
                                            'conversation_id': events[0]['conversation']['id']})
        self.assertEqual(status, 200, events)
        first = self.payload(events)['input'][0]['content']
        self.assertEqual([block['type'] for block in first],
                         ['input_text', 'input_text', 'input_text', 'input_image', 'input_text'])
        self.assertEqual([block.get('text') for block in first[:3]], [block['text'] for block in sent[:3]])
        self.assertEqual(first[3]['image_url'], 'data:image/png;base64,' + b64(PNG))
        status, result, _ = self.request('GET', f"/api/conversations/{events[0]['conversation']['id']}", cookie=cookie)
        self.assertEqual(result['messages'][0]['attachments'], question['attachments'])
        self.assertEqual(result['messages'][2]['attachments'], [])
        self.assertNotIn('[EMAIL_', json.dumps(result))  # lịch sử hiện tên gốc, không phải bản đã che

    def test_attachment_checks(self):
        cookie = self.login('hr1')
        chat = lambda files, content='': self.chat(cookie, {'model': 'gpt-5.5', 'content': content, 'attachments': files})
        self.assertEqual(chat([{'name': 'a.zip', 'data': b64(b'PK\x03\x04\xff\xfe')}], 'x'),
                         (415, {'error': 'unsupportedFile'}))
        self.assertEqual(chat([{'name': 'a.txt', 'data': b64(' \n')}], 'x'), (400, {'error': 'emptyFile'}))
        self.assertEqual(chat([{'name': 'a.txt', 'data': 'không phải base64'}], 'x'), (400, {'error': 'invalidRequest'}))
        self.assertEqual(chat([{'name': f'{i}.txt', 'data': b64('a')} for i in range(web.MAX_FILES + 1)], 'x'),
                         (400, {'error': 'tooManyFiles'}))
        self.assertEqual(chat([{'name': 'big.txt', 'data': b64('a' * (web.MAX_TEXT_FILE_BYTES + 1))}], 'x'),
                         (413, {'error': 'fileTooLarge'}))
        self.assertEqual(chat([]), (400, {'error': 'invalidRequest'}))
        self.assertEqual(self.stored('SELECT count(*) FROM messages'), [(0,)])
        # Chỉ có tệp, không có câu hỏi: tiêu đề lấy từ tên tệp, PDF đi dạng input_file.
        status, events = chat([{'name': 'hop dong.pdf', 'data': b64(b'%PDF-1.7\n')}])
        self.assertEqual(status, 200, events)
        self.assertEqual(events[0]['conversation']['title'], 'hop dong.pdf')
        sent = self.payload(events)['input'][-1]['content']
        self.assertEqual([block['type'] for block in sent], ['input_text', 'input_file'])
        self.assertEqual(sent[1]['file_data'], 'data:application/pdf;base64,' + b64(b'%PDF-1.7\n'))

    def test_policy_can_block_files_the_proxy_cannot_scan(self):
        cookie = self.login('hr1')
        with self.policy(lambda p: p['departments']['HR'].update(allow_unscanned_files=False)):
            status, error = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Xem ảnh',
                                               'attachments': [{'name': 'a.png', 'data': b64(PNG)}]})
            self.assertEqual(status, 403)
            self.assertIn('không quét được', error['error']['message'])
            # Tệp chữ thì proxy che được, vẫn gửi.
            self.assertEqual(self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Xem',
                                                'attachments': [{'name': 'a.txt', 'data': b64('abc')}]})[0], 200)
        entries = [json.loads(line) for line in (self.tmp / 'audit.jsonl').read_text().splitlines()]
        self.assertEqual([entry.get('unscanned_files') for entry in entries[-2:]], [1, 0])

    def scanning(self):
        return patch.object(images, 'VISION', VisionClient(f'http://127.0.0.1:{self.vision.server_port}', timeout=5))

    def audit_entries(self):
        return [json.loads(line) for line in (self.tmp / 'audit.jsonl').read_text().splitlines()]

    def test_images_are_scanned_masked_on_the_image_and_rescanned_in_history(self):
        clean, leaked = PNG + b'chart', PNG + b'contact'
        self.vision.ocr[clean] = {'regions': [{'text': '売上グラフ', 'score': 0.99, 'box': [0, 0, 90, 20]}]}
        # OCR làm rơi dấu ("chị" -> "ch"), có chữ Latin nên VLM đọc lại.
        self.vision.ocr[leaked] = {'regions': [{'text': 'Lich hen', 'score': 0.98, 'box': [0, 0, 90, 20]},
                                               {'text': 'Goi ch Lan 0912 345 678', 'score': 0.97, 'box': [0, 30, 300, 60]}]}
        self.vision.vlm[leaked] = {'text': 'Lịch hẹn\nGọi chị Lan 0912 345 678', 'legible': True, 'sensitive': False}
        cookie = self.login('hr1')
        with self.scanning():
            status, events = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Nhận xét biểu đồ',
                                                'attachments': [{'name': 'chart.png', 'data': b64(clean)}]})
            self.assertEqual(status, 200, events)
            self.assertEqual(self.payload(events)['input'][-1]['content'][1]['image_url'],
                             'data:image/png;base64,' + b64(clean))
            entry = self.audit_entries()[-1]
            self.assertEqual((entry['unscanned_files'], entry['images']['clean'], entry['images']['calls']),
                             (0, 1, {'resize': 1, 'ocr': 1, 'cached': 0}))
            # gpt-5.5, khối ảnh không ghi detail -> "auto" (= original): giới hạn của model trong models.json.
            self.assertEqual(self.vision.resizes, [{'max_edge': 6000, 'max_patches': 10000, 'patch': 32}])

            # Lượt sau gửi lại ảnh cũ trong lịch sử: vẫn được quét (từ cache, không gọi lại service).
            conversation = events[0]['conversation']['id']
            status, events = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Tiếp', 'conversation_id': conversation})
            self.assertEqual(status, 200, events)
            self.assertEqual(self.audit_entries()[-1]['images']['calls'], {'resize': 1, 'ocr': 1, 'cached': 2})
            self.assertEqual(self.vision.calls, ['ocr'])

            # Ảnh có tên và số điện thoại: che ngay trên ảnh rồi gửi; placeholder trùng với phần chữ.
            status, events = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Gọi 0912 345 678 chưa?',
                                                'conversation_id': conversation,
                                                'attachments': [{'name': 'contact.png', 'data': b64(leaked)}]})
        self.assertEqual(status, 200, events)
        self.assertEqual(self.vision.calls, ['ocr', 'ocr', 'vlm', 'redact'])
        self.assertEqual(self.vision.redactions, [[{'box': [0, 30, 300, 60], 'text': '[PHONE_1] [PERSON_NAME_1]'}]])
        sent = self.payload(events)['input'][-1]['content']
        self.assertEqual(sent[1]['image_url'], 'data:image/png;base64,' + b64(PNG + b'redacted:' + leaked))
        self.assertEqual(sent[2]['text'], 'Gọi [PHONE_1] chưa?')
        self.assertEqual(self.stored("SELECT count(*) FROM messages WHERE role = 'user'"), [(3,)])
        entry = self.audit_entries()[-1]
        self.assertEqual((entry['action'], entry['unscanned_files'], entry['images']['masked'],
                          entry['images']['regions_masked']), ('forwarded', 0, 1, 1))
        self.assertEqual(entry['masked']['PERSON_NAME'], 1)
        with closing(sqlite3.connect(self.tmp / 'traces.db')) as db:
            detail = db.execute('SELECT detail FROM traces WHERE id = ?', (entry['request_id'],)).fetchone()[0]
        trace = json.loads(detail)
        image_findings = sorted((f['label'], field) for f in trace['findings'] for field in f['fields'] if '#' in field)
        self.assertEqual(image_findings, [('PERSON_NAME', 'input[4].content[1]#vlm'), ('PHONE', 'input[4].content[1]#ocr'),
                                          ('PHONE', 'input[4].content[1]#vlm')])
        images_span = next(span for span in trace['spans'] if span['name'] == 'images')
        self.assertEqual(images_span['attributes']['images'], 2)
        # Bước con của span "images": các bước nằm trong span, xếp nối nhau (không có recheck: vùng OCR không có từ).
        at = trace['spans'].index(images_span) + 1
        children = list(itertools.takewhile(lambda span: span['depth'] == 2, trace['spans'][at:]))
        self.assertEqual([c['name'] for c in children],
                         ['resize', 'ocr', 'dictionary', 'regex', 'names', 'vlm', 'redact'])
        self.assertTrue(all(c['attributes']['aggregated'] for c in children))
        # OCR: 2 ảnh (ảnh sạch lấy từ cache vẫn tính); detector: 1 + 2 vùng OCR và 2 dòng VLM.
        self.assertEqual((children[1]['attributes']['calls'], children[-1]['attributes']['calls']), (2, 1))
        self.assertEqual(children[2]['attributes']['texts'], 5)
        self.assertLessEqual(children[-1]['start_ms'] + children[-1]['duration_ms'],
                             images_span['start_ms'] + images_span['duration_ms'] + 1)
        # Chữ đọc từ ảnh không có trong audit hay trace.
        for text in ((self.tmp / 'audit.jsonl').read_text(), detail):
            self.assertNotIn('0912', text)
            self.assertNotIn('chị Lan', text)

    def test_large_image_is_shrunk_to_the_model_size_and_the_scanned_image_is_sent(self):
        big, small = PNG + b'photo-12mp', b'\xff\xd8\xff' + b'photo-3mp'
        self.vision.resize[big] = small  # service thu nhỏ (JPEG); chỉ ảnh nhỏ có kết quả OCR
        self.vision.ocr[small] = {'regions': [{'text': '売上グラフ', 'score': 0.99, 'box': [0, 0, 90, 20]}]}
        cookie = self.login('hr1')
        with self.scanning():
            status, events = self.chat(cookie, {'model': 'claude-sonnet-4-6', 'content': 'Nhận xét ảnh',
                                                'attachments': [{'name': 'photo.png', 'data': b64(big)}]})
        self.assertEqual(status, 200, events)
        self.assertEqual(self.vision.resizes, [{'max_edge': 1568, 'max_patches': 1568, 'patch': 28}])
        self.assertEqual(self.vision.calls, ['ocr'])
        # Ảnh gửi lên provider là đúng ảnh đã quét (đã thu nhỏ, JPEG), không phải ảnh gốc.
        sent = self.payload(events)['messages'][-1]['content']
        image = next(block for block in sent if block.get('type') == 'image')
        self.assertEqual(image['source'], {'type': 'base64', 'media_type': 'image/jpeg', 'data': b64(small)})
        entry = self.audit_entries()[-1]
        self.assertEqual((entry['images']['clean'], entry['images']['resized']), (1, 1))

    def test_history_image_with_data_blocks_the_request(self):
        leaked = PNG + b'old-card'
        self.vision.ocr[leaked] = {'regions': []}  # OCR không thấy chữ -> VLM
        self.vision.vlm[leaked] = {'text': 'Thẻ 4111 1111 1111 1111', 'legible': True, 'sensitive': True}
        body = {'model': 'gpt-5.5', 'input': [
            {'role': 'user', 'content': [{'type': 'input_image', 'image_url': 'data:image/png;base64,' + b64(leaked)}]},
            {'role': 'assistant', 'content': 'Đã xem.'},
            {'role': 'user', 'content': 'Tóm tắt lại'}]}
        with self.scanning():
            status, data = web.call_proxy('POST', '/openai/v1/responses', json.dumps(body).encode(), 'it1',
                                          {'Content-Type': 'application/json'})
        self.assertEqual(status, 403, data)
        self.assertIn('CREDIT_CARD', json.loads(data)['error']['message'])
        self.assertEqual(self.vision.calls, ['ocr', 'vlm'])

    def test_inconclusive_images_follow_policy_and_scanner_errors_are_not_clean(self):
        unknown, blurry = PNG + b'scanner-error', PNG + b'blurry'
        self.vision.ocr[blurry] = {'regions': [{'text': 'S? t? kh?n', 'score': 0.31}]}
        self.vision.vlm[blurry] = {'text': '', 'legible': False, 'sensitive': False}
        strict = lambda p: p['departments']['HR'].update(allow_unscanned_files=False)  # noqa: E731
        cookie = self.login('hr1')
        send = lambda image: self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Xem',
                                                'attachments': [{'name': 'a.png', 'data': b64(image)}]})
        with self.scanning():
            with self.policy(strict):
                for image, reasons in ((unknown, {'ocr_error': 1}), (blurry, {'low_score': 1, 'vlm_unreadable': 1})):
                    status, error = send(image)
                    self.assertEqual(status, 403, error)
                    self.assertIn('không quét được', error['error']['message'])
                    self.assertEqual(self.audit_entries()[-1]['images']['reasons'], reasons)
            status, events = send(blurry)  # policy thật của HR: allow_unscanned_files = true
            self.assertEqual(status, 200, events)
            self.assertEqual(self.audit_entries()[-1]['unscanned_files'], 1)
        with patch.object(images, 'VISION', VisionClient('http://127.0.0.1:9', timeout=1)), \
                self.policy(strict):
            self.assertEqual(send(PNG + b'service-down')[0], 403)  # service không chạy: không coi là ảnh sạch

    def test_history_is_private_and_follows_the_account(self):
        owner, other = self.login('hr1'), self.login('it1')
        events = self.chat(owner, {'model': 'gpt-5.5', 'content': 'Câu hỏi riêng'})[1]
        conversation_id, question_id = events[0]['conversation']['id'], events[0]['question']['id']
        for method, path, body in [('GET', f'/api/conversations/{conversation_id}', None),
                                   ('DELETE', f'/api/conversations/{conversation_id}', None),
                                   ('PUT', f'/api/messages/{question_id}/bookmark', {'bookmarked': True})]:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.request(method, path, body, other)[0], 404)
        self.assertEqual(self.chat(other, {'model': 'gpt-5.5', 'conversation_id': conversation_id,
                                           'content': 'Đọc trộm'})[0], 404)
        self.assertEqual(self.request('GET', '/api/conversations', cookie=other)[1], {'conversations': []})

        self.assertEqual(self.request('PUT', f'/api/messages/{question_id}/bookmark', {'bookmarked': True}, owner)[0], 200)
        messages = self.request('GET', f'/api/conversations/{conversation_id}', cookie=owner)[1]['messages']
        self.assertIs(messages[0]['bookmarked'], True)

        self.assertEqual(self.request('PUT', '/api/users/hr1', {
            'username': 'hr9', 'full_name': 'Nhân viên', 'department': 'HR', 'role': 'user'}, other)[0], 200)
        self.assertEqual(self.stored('SELECT username FROM conversations'), [('hr9',)])
        self.assertEqual(self.request('DELETE', '/api/users/hr9', cookie=other)[0], 200)
        self.assertEqual(self.stored('SELECT COUNT(*) FROM messages'), [(0,)])

    def test_failed_answer_is_not_kept_and_delete_removes_messages(self):
        cookie = self.login('hr1')
        self.upstream.fail_stream = True
        status, events = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Câu hỏi lỗi'})
        self.assertEqual((status, events[0]['type']), (200, 'dept.turn'))
        self.assertEqual(self.stored('SELECT COUNT(*) FROM conversations'), [(0,)])
        self.upstream.fail_stream = False
        conversation_id = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Câu hỏi'})[1][0]['conversation']['id']
        self.assertEqual(self.request('DELETE', f'/api/conversations/{conversation_id}', cookie=cookie)[0], 200)
        self.assertEqual(self.stored('SELECT COUNT(*) FROM messages'), [(0,)])
        self.assertEqual(self.request('GET', f'/api/conversations/{conversation_id}', cookie=cookie)[0], 404)

    def test_dry_run_stream_also_saves_masked_question(self):
        cookie = self.login('hr1')
        for provider, model in [('openai', 'gpt-5.5'), ('anthropic', 'claude-sonnet-4-6')]:
            with self.subTest(provider=provider), patch.dict(proxy.PROVIDERS, {
                    provider: {**proxy.PROVIDERS[provider], 'dry_run': True}}):
                status, events = self.chat(cookie, {'model': model, 'content': 'Email test@example.com'})
                self.assertEqual(status, 200, events)
                self.assertEqual(events[0]['question']['content'], 'Email test@example.com')
        self.assertTrue(all('[EMAIL_' in text for text, in
                            self.stored("SELECT masked_content FROM messages WHERE role = 'user'")))
        answers = self.stored("SELECT masked_content FROM messages WHERE role = 'assistant'")
        self.assertEqual(len(answers), 2)
        self.assertTrue(all(text.startswith('[DRY-RUN]') for text, in answers))

    def test_postgres_roles_nul_and_outage(self):
        # Proxy chỉ đọc accounts, không đọc / ghi được lịch sử chat (câu hỏi gốc chưa che).
        with psycopg.connect(self.urls['proxy']) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM accounts.users').fetchone(), (2,))
        for statement in ('SELECT * FROM chat.messages', "UPDATE accounts.users SET role = 'admin'"):
            with self.subTest(statement=statement), psycopg.connect(self.urls['proxy']) as con, \
                    self.assertRaises(psycopg.errors.InsufficientPrivilege):
                con.execute(statement)
        # Postgres không lưu được ký tự NUL trong TEXT: từ chối ngay ở đầu vào, không thành lỗi 500.
        cookie = self.login('hr1')
        self.assertEqual(self.chat(cookie, {'model': 'gpt-5.5', 'content': 'a\x00b'})[0], 400)
        self.assertEqual(self.request('POST', '/api/login', {'username': 'hr1\x00', 'password': 'x'})[0], 400)
        # Proxy không đọc được tài khoản -> 503 (fail closed), không coi là "không có tài khoản".
        with patch.object(proxy, 'DB', proxy.database.Database('postgresql://127.0.0.1:1/none')):
            con = http.client.HTTPConnection('127.0.0.1', self.proxy_server.server_port, timeout=10)
            con.request('POST', '/openai/v1/responses', json.dumps({'model': 'gpt-5.5', 'input': 'Xin chào'}),
                        {'Authorization': f'Bearer {SERVICE_TOKEN}', 'X-Auth-User': 'hr1',
                         'Content-Type': 'application/json'})
            self.assertEqual(con.getresponse().status, 503)
            con.close()

    def test_retention_removes_only_old_conversations(self):
        cookie = self.login('hr1')
        self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Mới'})
        self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Cũ'})
        with self.database.connect() as db:
            db.execute("UPDATE chat.conversations SET updated_at = 0 WHERE title = 'Cũ'")
            self.assertEqual(history.purge(db, 0), 0)
            self.assertEqual(history.purge(db, 30), 1)
        self.assertEqual(self.stored('SELECT title FROM conversations'), [('Mới',)])

    def test_legacy_mdm_request_still_requires_device_token(self):
        inventory = self.tmp / 'devices.json'
        token = 'mdm-fixture'
        inventory.write_text(json.dumps({'devices': [{
            'device_id': 'LT-FIXTURE', 'department': 'HR', 'user': 'hr1', 'status': 'active', 'managed': True,
            'token_sha256': hashlib.sha256(token.encode()).hexdigest(),
        }]}))
        path = '/openai/v1/chat/completions'
        body = json.dumps({'model': 'gpt-5.5', 'messages': [{'role': 'user', 'content': 'Email test@example.com'}]})
        with patch.object(proxy, 'DEVICES_FILE', inventory):
            with closing(http.client.HTTPConnection('127.0.0.1', self.proxy_server.server_port, timeout=5)) as conn:
                conn.request('POST', path, body, {'Content-Type': 'application/json'})
                self.assertEqual(conn.getresponse().status, 401)
            with closing(http.client.HTTPConnection('127.0.0.1', self.proxy_server.server_port, timeout=5)) as conn:
                conn.request('POST', path, body, {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                result = json.loads(response.read())
        self.assertEqual(result['path'], '/v1/chat/completions')
        self.assertEqual(result['key'], 'Bearer test-org-key')
        self.assertIn('[EMAIL_', result['payload']['messages'][0]['content'])

    def proxy_call(self, method, path, headers, body=None):
        with closing(http.client.HTTPConnection('127.0.0.1', self.proxy_server.server_port, timeout=5)) as conn:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())

    def test_proxy_service_token_rules(self):
        service = {'Authorization': f'Bearer {SERVICE_TOKEN}', 'Content-Type': 'application/json'}
        body = json.dumps({'model': 'gpt-5.5', 'input': 'Email test@example.com'})
        # /internal chỉ dành cho service token, và phải kèm tài khoản có thật.
        self.assertEqual(self.proxy_call('GET', '/internal/models', {})[0], 401)
        self.assertEqual(self.proxy_call('GET', '/internal/models', {'Authorization': 'Bearer mdm-unknown'})[0], 401)
        self.assertEqual(self.proxy_call('GET', '/internal/models', service)[0], 401)
        self.assertEqual(self.proxy_call('GET', '/internal/models', {**service, 'X-Auth-User': 'ghost'})[0], 403)
        self.assertEqual(self.proxy_call('GET', '/internal/providers', service)[0], 404)
        status, data = self.proxy_call('GET', '/internal/models', {**service, 'X-Auth-User': 'hr1'})
        self.assertEqual(status, 200)
        self.assertEqual(len(data['models']), 4)
        self.assertNotIn('test-org-key', json.dumps(data))
        # Gọi provider bằng service token phải kèm tài khoản có thật.
        self.assertEqual(self.proxy_call('POST', '/openai/v1/responses', service, body)[0], 401)
        self.assertEqual(self.proxy_call('POST', '/openai/v1/responses', {**service, 'X-Auth-User': 'ghost'}, body)[0], 403)
        status, result = self.proxy_call('POST', '/openai/v1/responses', {**service, 'X-Auth-User': 'hr1',
                                                                          'X-Conversation-Id': 'c' * 24}, body)
        self.assertEqual(status, 200, result)
        self.assertIsNone(result['auth_user'])  # không lộ tài khoản lên provider
        self.assertIsNone(result['conversation_header'])
        self.assertEqual(result['key'], 'Bearer test-org-key')
        self.assertIn('[EMAIL_', result['payload']['input'])
        entry = json.loads((self.tmp / 'audit.jsonl').read_text(encoding='utf-8').splitlines()[-1])
        self.assertEqual((entry['source'], entry['username'], entry['department']), ('web', 'hr1', 'HR'))

    def test_traces_show_masking_method_and_are_admin_only(self):
        cookie = self.login('hr1')
        status, events = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Email trace.case@example.com'})
        self.assertEqual(status, 200)
        conversation_id = events[0]['conversation']['id']
        status, _ = self.chat(cookie, {'model': 'gpt-5.5', 'conversation_id': conversation_id,
                                       'content': 'Ghi chú vết, thẻ 4111 1111 1111 1111'})
        self.assertEqual(status, 403)
        status, other = self.chat(cookie, {'model': 'gpt-5.5', 'content': 'Hội thoại khác'})  # ngay sau, hội thoại mới
        self.assertEqual(status, 200)
        self.assertEqual(self.request('GET', '/api/traces', cookie=cookie)[0], 403)
        service = {'Authorization': f'Bearer {SERVICE_TOKEN}'}
        self.assertEqual(self.proxy_call('GET', '/internal/traces', {**service, 'X-Auth-User': 'hr1'})[0], 403)

        admin = self.login('it1')
        status, data, _ = self.request('GET', '/api/traces?q=trace.case', cookie=admin)
        self.assertEqual(status, 200, data)
        self.assertEqual(data['traces'], [])  # giá trị gốc không có trong trace nên không tìm được
        data = self.request('GET', '/api/traces?method=regex&limit=200', cookie=admin)[1]
        sent = next(item for item in data['traces'] if item['preview'] == 'Email [EMAIL_1]')
        self.assertEqual((sent['action'], sent['masked'], sent['methods'], sent['labels']),
                         ('forwarded', 1, ['regex'], ['EMAIL']))
        blocked = self.request('GET', '/api/traces?outcome=blocked', cookie=admin)[1]['traces'][0]
        self.assertEqual((blocked['action'], blocked['status'], blocked['blocked']), ('rejected', 403, ['CREDIT_CARD']))
        self.assertEqual(self.request('GET', '/api/traces?method=ner', cookie=admin)[1]['traces'], [])
        self.assertIn('ner', data['facets']['methods'])
        self.assertEqual((sent['input_tokens'], sent['output_tokens']), (21, 4))  # usage trong response.completed
        self.assertEqual((blocked['input_tokens'], blocked['output_tokens']), (None, None))
        # Biểu đồ tính trên đúng tập đang lọc.
        stats = self.request('GET', f"/api/traces?q={blocked['id']}&outcome=blocked&range=24h", cookie=admin)[1]['analytics']
        self.assertEqual(stats['totals']['requests'], 1)
        self.assertEqual(stats['totals']['blocked_requests'], 1)
        # Request bị chặn mang cả lượt trước của hội thoại (email) làm lịch sử.
        self.assertEqual(stats['detections']['by_label'], [
            {'label': 'EMAIL', 'dictionary': 0, 'regex': 1, 'ner': 0, 'total': 1},
            {'label': 'CREDIT_CARD', 'dictionary': 0, 'regex': 1, 'ner': 0, 'total': 1}])
        self.assertEqual(sum(bucket['blocked'] for bucket in stats['timeline']['buckets']), 1)
        self.assertIn({'rule': 'credit_card_luhn', 'label': 'CREDIT_CARD', 'method': 'regex', 'count': 1, 'requests': 1},
                      stats['detections']['by_rule'])
        self.assertEqual(stats['detections']['by_department'][0]['key'], 'HR')
        stats = self.request('GET', '/api/traces?method=regex', cookie=admin)[1]['analytics']
        self.assertGreaterEqual(stats['totals']['input_tokens'], 21)
        self.assertEqual(stats['totals']['output_tokens'],
                         sum(bucket['output_tokens'] for bucket in stats['timeline']['buckets']))
        self.assertEqual(stats['tokens_by']['model'][0]['key'], 'gpt-5.5')
        self.assertEqual(stats['tokens_by']['department'][0]['key'], 'HR')
        # Lọc theo path / model; tìm toàn văn (deep=1) cả trong body đã lưu.
        data = self.request('GET', '/api/traces?path=/openai/v1/responses&model=gpt-5.5&limit=200', cookie=admin)[1]
        self.assertTrue(data['traces'])
        self.assertEqual({(t['path'], t['model']) for t in data['traces']}, {('/openai/v1/responses', 'gpt-5.5')})
        self.assertNotIn('paths', data['facets'])
        # Phòng ban: luôn đủ các phòng của policy đang kích hoạt, kể cả phòng chưa có request.
        departments = list(self.store.get()['content']['policy']['departments'])
        self.assertEqual(data['facets']['departments'], departments)
        self.assertEqual(self.request('GET', '/api/traces/sessions', cookie=admin)[1]['facets']['departments'], departments)
        # Khoảng thời gian tự chọn: from / to (ISO 8601 có múi giờ, được bỏ một đầu); sai định dạng hoặc ngược → 400.
        newest = data['traces'][0]['ts']
        window = self.request('GET', f"/api/traces?from={quote(newest)}&to={quote(newest)}&limit=200", cookie=admin)[1]
        self.assertTrue(window['traces'])
        self.assertEqual({t['ts'] for t in window['traces']}, {newest})
        self.assertEqual(self.request('GET', '/api/traces?to=2000-01-01T00:00:00Z', cookie=admin)[1]['traces'], [])
        self.assertTrue(self.request('GET', '/api/traces?from=2000-01-01T00:00:00Z&range=1h', cookie=admin)[1]['traces'])
        for bad in ('from=hôm-qua', 'from=2026-12-06T10:00:00', 'from=2026-12-06T10:00:00Z&to=2026-12-05T10:00:00Z'):
            self.assertEqual(self.request('GET', f'/api/traces?{quote(bad, safe="=&")}', cookie=admin)[0], 400, bad)
        self.assertIn('gpt-5.5', data['facets']['models'])
        self.assertEqual(self.request('GET', f"/api/traces?q=dept.masked&path=/openai/v1/responses", cookie=admin)[1]['traces'], [])
        deep = self.request('GET', '/api/traces?q=dept.masked&deep=1&limit=200', cookie=admin)[1]['traces']
        self.assertIn(sent['id'], [t['id'] for t in deep])
        # Phiên web = một hội thoại: hai request của hội thoại đầu, theo thứ tự thời gian; hội thoại mở ngay sau
        # (cùng người, cách vài giây) là phiên khác.
        self.assertEqual((sent['conversation_id'], blocked['conversation_id']), (conversation_id, conversation_id))
        status, data, _ = self.request('GET', '/api/traces/sessions?source=web', cookie=admin)
        self.assertEqual(status, 200, data)
        session = next(s for s in data['sessions'] if blocked['id'] in [t['id'] for t in s['traces']])
        ids = [t['id'] for t in session['traces']]
        self.assertEqual(ids, [sent['id'], blocked['id']])
        self.assertEqual((session['conversation_id'], session['username'], session['department'], session['requests']),
                         (conversation_id, 'hr1', 'HR', 2))
        newer = next(s for s in data['sessions'] if s['conversation_id'] == other[0]['conversation']['id'])
        self.assertEqual((newer['requests'], newer['username']), (1, 'hr1'))
        found = self.request('GET', f'/api/traces?conversation={conversation_id}', cookie=admin)[1]['traces']
        self.assertEqual({t['id'] for t in found}, {sent['id'], blocked['id']})
        self.assertGreaterEqual(session['blocked'], 1)
        self.assertEqual(session['requests_with_usage'], sum(t['input_tokens'] is not None for t in session['traces']))
        # Export: trace đầy đủ theo bộ lọc.
        status, data, _ = self.request('GET', f"/api/traces/export?q={blocked['id']}", cookie=admin)
        self.assertEqual((status, len(data['traces']), data['truncated']), (200, 1, False))
        self.assertEqual([f['label'] for f in data['traces'][0]['findings']], ['EMAIL', 'CREDIT_CARD'])
        self.assertEqual(self.request('GET', '/api/traces/sessions', cookie=cookie)[0], 403)

        status, data, _ = self.request('GET', f"/api/traces/{sent['id']}", cookie=admin)
        self.assertEqual(status, 200, data)
        trace = data['trace']
        dump = json.dumps(trace)
        for secret in ('trace.case@example.com', SERVICE_TOKEN, 'test-org-key'):
            self.assertNotIn(secret, dump)
        finding = trace['findings'][0]
        self.assertEqual({k: finding[k] for k in ('label', 'method', 'rule', 'action', 'placeholder', 'record', 'count')},
                         {'label': 'EMAIL', 'method': 'regex', 'rule': 'email', 'action': 'masked',
                          'placeholder': '[EMAIL_1]', 'record': None, 'count': 1})
        self.assertEqual(finding['fields'], ['input[0].content'])
        self.assertIn(['Authorization', 'Bearer ***'], trace['request']['headers'])
        self.assertIn(['X-auth-user', 'hr1'], trace['request']['headers'])  # urllib viết hoa như vậy
        self.assertIn(['authorization', 'Bearer ***'], trace['request']['upstream_headers'])
        self.assertTrue(trace['request']['upstream_url'].endswith('/v1/responses'))
        self.assertIn('[EMAIL_1]', trace['request']['body'])
        self.assertIn('200', trace['response']['status_line'])
        self.assertIn('event: dept.masked', trace['response']['body'])
        self.assertIn('response.output_text.delta', trace['response']['body'])
        self.assertEqual([(span['name'], span['depth']) for span in trace['spans']],
                         [('proxy', 0), ('authenticate', 1), ('policy', 1), ('mask', 1), ('prepare', 2),
                          ('dictionary', 2), ('regex', 2), ('names', 2), ('upstream', 1), ('response', 1)])
        self.assertEqual(trace['spans'][3]['attributes']['methods'], {'regex': 1})
        # Bước con của mask: nối tiếp nhau, nằm trong span mask, lớp regex tìm được email.
        mask, steps = trace['spans'][3], trace['spans'][4:8]
        for before, after in zip(steps, steps[1:]):
            self.assertAlmostEqual(before['start_ms'] + before['duration_ms'], after['start_ms'], delta=0.2)
        self.assertGreaterEqual(steps[0]['start_ms'], mask['start_ms'])
        self.assertLessEqual(steps[-1]['start_ms'] + steps[-1]['duration_ms'], mask['start_ms'] + mask['duration_ms'] + 0.2)
        # 2 đoạn chữ: instructions của web + câu hỏi.
        self.assertEqual(steps[2]['attributes'], {'aggregated': True, 'texts': 2, 'hits': 1})

        trace = self.request('GET', f"/api/traces/{blocked['id']}", cookie=admin)[1]['trace']
        self.assertNotIn('4111', json.dumps(trace))
        self.assertEqual(trace['request']['body_note'], 'unsent')
        self.assertIn('[CREDIT_CARD_1]', trace['request']['body'])
        # Request trước / sau của cùng người gửi tới cùng path, để so sánh (diff).
        self.assertEqual(trace['previous_id'], sent['id'])
        self.assertEqual(self.request('GET', f"/api/traces/{sent['id']}", cookie=admin)[1]['trace']['next_id'], blocked['id'])
        self.assertEqual({f['label']: f['blocked'] for f in trace['findings']}, {'EMAIL': False, 'CREDIT_CARD': True})
        self.assertEqual(trace['spans'][3]['status'], 'error')
        self.assertEqual(self.request('GET', '/api/traces/000000000000', cookie=admin)[0], 404)
        self.assertEqual(self.request('GET', '/api/traces/not-an-id', cookie=admin)[0], 404)

    def test_trace_usage_from_streams_and_old_trace_db(self):
        traces = proxy.traces
        anthropic = ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in [
            {'type': 'message_start', 'message': {'usage': {'input_tokens': 10, 'cache_read_input_tokens': 90,
                                                            'output_tokens': 1}}},
            {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'x' * 50}},
            {'type': 'message_delta', 'usage': {'output_tokens': 37}},
        ])
        usage = lambda *args: tuple(traces.usage_of(*args).values())  # (vào, ra, đọc cache, ghi cache)
        self.assertEqual(usage('text/event-stream', anthropic), (100, 37, 90, None))
        # Body bị cắt ở giữa luồng: usage cuối luồng đọc từ phần đuôi.
        self.assertEqual(usage('text/event-stream', anthropic[:200], anthropic[-120:]), (100, 37, 90, None))
        self.assertEqual(usage('application/json', json.dumps(
            {'usage': {'prompt_tokens': 7, 'completion_tokens': 2}})), (7, 2, None, None))
        self.assertEqual(usage('application/json', json.dumps({'usage': {
            'input_tokens': 50, 'input_tokens_details': {'cached_tokens': 30}, 'output_tokens': 5}})), (50, 5, 30, None))
        self.assertEqual(usage('application/json', json.dumps({'usage': {
            'input_tokens': 3, 'cache_creation_input_tokens': 40, 'output_tokens': 1}})), (43, 1, None, 40))
        self.assertEqual(usage('application/json', '{"type": "error"}'), (None, None, None, None))
        # traces.db của bản trước (chưa có cột token / cache): mở là tự thêm cột và điền từ detail.
        old = self.tmp / 'old-traces.db'
        added = ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens', 'detections',
                 'conversation_id')
        with closing(sqlite3.connect(old)) as con, con:
            con.execute('\n'.join(line for line in traces.SCHEMA.splitlines()
                                  if not line.strip().startswith(added)))
            con.execute("INSERT INTO traces (id, ts, action, detail) VALUES ('abc', '2026-12-05T00:00:00+00:00', "
                        "'forwarded', ?)", (json.dumps({
                            'response': {'content_type': 'application/json', 'body': json.dumps(
                                {'usage': {'input_tokens': 5, 'output_tokens': 6, 'cache_read_input_tokens': 4}})},
                            'findings': [{'method': 'regex', 'label': 'EMAIL', 'rule': 'email', 'count': 2}]}),))
        found = traces.get('abc', old)
        self.assertEqual((found['input_tokens'], found['output_tokens'], found['cache_read_tokens']), (9, 6, 4))
        self.assertIsNone(found['conversation_id'])
        self.assertEqual((found['previous_id'], found['next_id']), (None, None))
        stats = traces.search({}, old)['analytics']
        self.assertEqual(stats['detections']['by_method'], {'dictionary': 0, 'regex': 2, 'ner': 0})
        self.assertEqual(stats['detections']['by_rule'][0]['rule'], 'email')
        self.assertEqual(stats['totals']['cache_read_tokens'], 4)
        # Request rải theo thời gian rơi đúng khoảng của nó, kể cả khi có nhiều lần phát hiện.
        with closing(sqlite3.connect(old)) as con, con:
            for i, hour in enumerate((1, 3, 3, 6)):
                con.execute("INSERT INTO traces (id, ts, action, masked, detections, input_tokens, detail) "
                            "VALUES (?, ?, 'forwarded', 5, ?, 10, '{}')",
                            (f'h{i}', f'2026-12-05T0{hour}:10:00+00:00', json.dumps({'regex:EMAIL': 5})))
        buckets = traces.search({}, old)['analytics']['timeline']['buckets']
        self.assertEqual([b['detected'] for b in buckets if b['detected']], [1, 2, 1])
        self.assertEqual(sum(b['input_tokens'] for b in buckets), 9 + 40)


if __name__ == '__main__':
    unittest.main()
