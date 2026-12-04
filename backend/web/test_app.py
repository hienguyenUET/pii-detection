"""Kiểm tra API web qua HTTP trên database tạm; không gọi nhà cung cấp thật.

Chạy proxy (network/) và web backend thành hai server riêng nói chuyện qua HTTP, đúng như khi triển khai.
"""
import hashlib
import http.client
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from select import select
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'network'))
from proxy import reverse_proxy as proxy  # noqa: E402
from web import app as web  # noqa: E402
from web.auth import USERS_SCHEMA, hash_password  # noqa: E402

SERVICE_TOKEN = 'svc-web-test'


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
        }).encode())

    def stream(self, payload):
        probe = getattr(self.server, 'disconnect_probe', None)
        if not probe or not probe[0]:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Set-Cookie', 'should-not-reach-browser=1')
            self.end_headers()
            self.event({'path': self.path, 'payload': payload})
        if probe:
            _, started, disconnected = probe
            started.set()
            if select([self.connection], [], [], 4)[0] and not self.connection.recv(1):
                disconnected.set()
            return
        self.server.finish_stream.wait(4)
        self.event({'type': 'response.completed' if self.path == '/v1/responses' else 'message_stop'})

    def event(self, data):
        self.wfile.write(f'data: {json.dumps(data)}\n\n'.encode())
        self.wfile.flush()

    def log_message(self, *_):
        pass


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        cls.tmp = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        cls.db = cls.tmp / 'company.db'
        cls.inventory = cls.tmp / 'inventory.json'  # khác file devices.json của test laptop
        cls.inventory.write_text(json.dumps({'devices': [], 'services': [
            {'service_id': 'web', 'token_sha256': hashlib.sha256(SERVICE_TOKEN.encode()).hexdigest()}]}))
        token_file = cls.tmp / 'web.token'
        token_file.write_text(SERVICE_TOKEN + '\n')
        resources.enter_context(patch.multiple(proxy, DB_FILE=cls.db, AUDIT_LOG=cls.tmp / 'audit.jsonl',
                                               DEVICES_FILE=cls.inventory))
        cls.proxy_server = cls.start_server(resources, proxy.Handler)
        resources.enter_context(patch.multiple(web, DB_FILE=cls.db, SERVICE_TOKEN_FILE=token_file,
                                               PROXY_URL=f'http://127.0.0.1:{cls.proxy_server.server_port}'))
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

    @classmethod
    def start_server(cls, resources, handler):
        server = resources.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), handler))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        resources.callback(server.shutdown)
        return server

    def setUp(self):
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute('DROP TABLE IF EXISTS users')
            con.execute(USERS_SCHEMA)
            con.executemany('INSERT INTO users VALUES (?, ?, ?, ?, ?, ?)', [
                ('it1', self.password_hash, 'admin', 'IT', 'Quản trị', None),
                ('hr1', self.password_hash, 'user', 'HR', 'Nhân viên', None),
            ])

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
        payload = {'messages': [{'role': 'user', 'content': 'Email test@example.com'}]}
        status, result, response_cookie = self.request('POST', '/api/chat', {
            **payload, 'model': 'gpt-5.5', 'effort': 'xhigh',
        }, cookie)
        self.assertEqual(status, 200, result)
        self.assertEqual(result['path'], '/v1/responses')
        self.assertEqual(result['payload']['reasoning'], {'effort': 'xhigh'})
        self.assertIn('[EMAIL_', result['payload']['input'][0]['content'])
        self.assertIsNone(result['cookie'])
        self.assertEqual(result['key'], 'Bearer test-org-key')
        self.assertEqual(response_cookie, '')
        self.assertEqual(self.request('POST', '/api/chat', {
            **payload, 'model': 'claude-sonnet-4-6', 'effort': 'xhigh',
        }, cookie)[0], 400)
        status, result, _ = self.request('POST', '/api/chat', {
            **payload, 'model': 'claude-sonnet-4-6', 'effort': 'max',
        }, cookie)
        self.assertEqual(status, 200, result)
        self.assertEqual(result['path'], '/v1/messages')
        self.assertEqual(result['payload']['output_config'], {'effort': 'max'})
        self.assertEqual(result['payload']['thinking'], {'type': 'adaptive'})
        self.assertEqual(self.request('POST', '/api/chat', {
            'model': 'gpt-5.5', 'effort': 'low',
            'messages': [{'role': 'user', 'content': 'Thẻ 4111 1111 1111 1111'}],
        }, cookie)[0], 403)

    def open_chat_stream(self, conn, cookie, model):
        conn.request('POST', '/api/chat', json.dumps({
            'model': model, 'messages': [{'role': 'user', 'content': 'Email test@example.com'}],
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
                'model': 'gpt-5.5', 'messages': [{'role': 'user', 'content': 'Thẻ 4111 1111 1111 1111'}],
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
                                self.assertTrue(response.readline().startswith(b'data: '))
                    self.assertTrue(disconnected.wait(2), 'Nhà cung cấp vẫn chờ trên kết nối đã huỷ')
                finally:
                    self.upstream.disconnect_probe = None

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
                payload = {'model': model, 'messages': [{'role': 'user', 'content': 'Câu hỏi'}]}
                status, result, _ = self.request('POST', '/api/chat', payload, cookie)
                self.assertEqual(status, 200, result)
                self.assertEqual(result['payload'][field], {'effort': 'high'})
                status, result, _ = self.request('POST', '/api/chat', {**payload, 'effort': 'none'}, cookie)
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
                'model': 'claude-opus-5-5', 'messages': [{'role': 'user', 'content': 'Câu hỏi'}],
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

    def test_model_availability_follows_department_policy(self):
        cookie = self.login('hr1')
        policy = json.loads(proxy.POLICY_FILE.read_text(encoding='utf-8'))
        policy['departments']['HR']['allowed_paths'].remove('/v1/messages')
        policy_file = self.tmp / 'policy-no-anthropic.json'
        policy_file.write_text(json.dumps(policy), encoding='utf-8')
        with patch.object(proxy, 'POLICY_FILE', policy_file):
            models = self.request('GET', '/api/models', cookie=cookie)[1]['models']
            self.assertEqual([model['id'] for model in models if model['available']], ['gpt-5.5', 'gpt-5.4-mini'])
            status, result, _ = self.request('POST', '/api/chat', {
                'model': 'claude-sonnet-4-6', 'messages': [{'role': 'user', 'content': 'Câu hỏi'}],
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
        status, result = self.proxy_call('POST', '/openai/v1/responses', {**service, 'X-Auth-User': 'hr1'}, body)
        self.assertEqual(status, 200, result)
        self.assertIsNone(result['auth_user'])  # không lộ tài khoản lên provider
        self.assertEqual(result['key'], 'Bearer test-org-key')
        self.assertIn('[EMAIL_', result['payload']['input'])
        entry = json.loads((self.tmp / 'audit.jsonl').read_text(encoding='utf-8').splitlines()[-1])
        self.assertEqual((entry['source'], entry['username'], entry['department']), ('web', 'hr1', 'HR'))


if __name__ == '__main__':
    unittest.main()
