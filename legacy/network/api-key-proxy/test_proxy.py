"""Proxy network độc lập: HTTP thật, Postgres tạm, provider giả; không gọi AI bên ngoài."""
import copy
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from proxy import reverse_proxy as proxy
from proxy.pg_test import temporary_database


class Upstream(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        self.requests.append((self.path, dict(self.headers.items()), body))
        streaming = body.get('stream') is True
        data = b'data: {"text":"ok"}\n\ndata: [DONE]\n\n' if streaming else b'{"ok":true}'
        self.send_response(200)
        self.send_header('content-type', 'text/event-stream' if streaming else 'application/json')
        self.send_header('content-length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class NetworkProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = ExitStack()
        cls.addClassCleanup(resources.close)
        root = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        data = root / 'data'
        data.mkdir()
        (data / 'catalog.json').write_text(json.dumps({
            'customers': {'key': 'id', 'columns': {'name': 'CUSTOMER_NAME'}}}))
        (data / 'customers.csv').write_text('id,name\nKH001,Nguyễn Văn An\n')
        urls = resources.enter_context(temporary_database())
        db = proxy.database.Database(urls['proxy']).open()
        resources.callback(db.close)
        cls.policy = proxy.PolicyStore(db)
        cls.policy.bootstrap()
        resources.enter_context(patch.object(proxy, 'POLICY', cls.policy))
        resources.enter_context(patch.object(proxy, 'DETECTOR', proxy.Detector(data, source=cls.policy)))
        detector_module = sys.modules[proxy.Detector.__module__]
        resources.enter_context(patch.object(detector_module, 'NER', detector_module.NerClient(None)))
        resources.enter_context(patch.object(proxy.images, 'VISION', proxy.images.VisionClient(None)))
        resources.enter_context(patch.object(proxy, 'AUDIT_LOG', root / 'audit.jsonl'))
        resources.enter_context(patch.object(proxy.traces, 'TRACE_DB', root / 'traces.db'))
        upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        Thread(target=upstream.serve_forever, daemon=True).start()
        resources.callback(upstream.server_close)
        resources.callback(upstream.shutdown)
        providers = copy.deepcopy(proxy.PROVIDERS)
        for conf in providers.values():
            conf.update(upstream=f'http://127.0.0.1:{upstream.server_port}', key='org-test-key', dry_run=False)
        resources.enter_context(patch.object(proxy, 'PROVIDERS', providers))
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), proxy.Handler)
        Thread(target=cls.server.serve_forever, daemon=True).start()
        resources.callback(cls.server.server_close)
        resources.callback(cls.server.shutdown)

    def setUp(self):
        Upstream.requests.clear()

    def request(self, path='/openai/v1/chat/completions', body=None, headers=None, method='POST'):
        con = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        self.addCleanup(con.close)
        con.request(method, path, json.dumps(body).encode() if body is not None else None,
                    {'content-type': 'application/json', **(headers or {})})
        response = con.getresponse()
        return response.status, response.read()

    def test_requests_without_tokens_are_masked_for_both_providers(self):
        for path in ('/v1/messages', '/openai/v1/chat/completions'):
            with self.subTest(path=path):
                status, _ = self.request(path, {'model': 'test', 'messages': [
                    {'role': 'user', 'content': 'Khách Nguyễn Văn An'}]})
                self.assertEqual(status, 200)
                self.assertEqual(Upstream.requests[-1][2]['messages'][0]['content'], 'Khách [CUSTOMER_NAME_1]')

    def test_client_credentials_are_replaced_and_identity_headers_are_ignored(self):
        status, _ = self.request(body={'messages': [{'role': 'user', 'content': 'Xin chào'}]}, headers={
            'Authorization': 'Bearer sk-client-secret', 'X-Api-Key': 'client-secret',
            'X-Auth-User': 'it1', 'X-Conversation-Id': 'fake-conversation-id', 'X-Department': 'Sale'})
        self.assertEqual(status, 200)
        headers = {k.lower(): v for k, v in Upstream.requests[-1][1].items()}
        self.assertEqual(headers['authorization'], 'Bearer org-test-key')
        for name in ('x-api-key', 'x-auth-user', 'x-conversation-id', 'x-department'):
            self.assertNotIn(name, headers)

    def test_internal_web_routes_are_not_exposed(self):
        for method in ('GET', 'POST', 'HEAD'):
            for path in ('/internal/models', '/internal/policy', '/internal/departments', '/internal/traces'):
                with self.subTest(method=method, path=path):
                    status, _ = self.request(path, method=method)
                    self.assertEqual(status, 404)
        self.assertEqual(Upstream.requests, [])

    def test_default_policy_blocks_even_with_spoofed_department(self):
        content = copy.deepcopy(self.policy.get()['content'])
        content['policy']['default']['block_labels'] = ['PHONE']
        self.policy.create(content, 'test', activate=True)
        self.addCleanup(self.policy.activate, 1, 'test')
        status, _ = self.request(body={'messages': [{'role': 'user', 'content': 'SĐT 0912345678'}]},
                                 headers={'X-Department': 'Sale'})
        self.assertEqual(status, 403)
        self.assertEqual(Upstream.requests, [])

    def test_streaming_response_has_no_web_specific_events(self):
        status, body = self.request(body={'messages': [{'role': 'user', 'content': 'Xin chào'}], 'stream': True})
        self.assertEqual(status, 200)
        self.assertEqual(body, b'data: {"text":"ok"}\n\ndata: [DONE]\n\n')


if __name__ == '__main__':
    unittest.main()
