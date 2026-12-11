"""Server E2E: Handler thật, tài khoản / policy trong bộ nhớ và trace tạm; không dùng database hay log thật."""
import copy
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from admin.server import Admin, make_server
from admin.test_admin import fake_trace
from proxy import traces
from proxy.policy_store import Conflict


class Accounts:
    def login(self, username, password):
        return self.verify(username) if password == 'test-password' else None

    def issue(self, user):
        return user['username']

    def verify(self, token):
        return {'username': token, 'role': token} if token in ('admin', 'viewer') else None


class Policy:
    def __init__(self):
        self.current = 1
        self.items = [self.item(1), self.item(2)]
        self.history = []

    def item(self, version):
        return {'version': version, 'sha256': str(version) * 64, 'author': 'test', 'note': f'Policy {version}',
                'created_at': datetime.now(timezone.utc).isoformat(), 'content': {'policy': {'default': {}},
                'endpoints': {'hosts': [{'host': 'api.example.test', 'unknown': 'block'}], 'endpoints': [
                    {'id': 'messages', 'host': 'api.example.test', 'app': 'demo', 'method': 'POST',
                     'path': '/v1/messages', 'action': 'mask', 'parser': 'anthropic_messages'}]}}}

    def get(self, version=None):
        value = next((v for v in self.items if v['version'] == (version or self.current)), None)
        return copy.deepcopy(value) if value else None

    def versions(self):
        return [{**v, 'active': v['version'] == self.current} for v in reversed(self.items)]

    def events(self, limit=100):
        return self.history[:limit]

    def seen(self, *args, **kwargs):
        return []

    def save_section(self, section, value, author, note, base, activate=False):
        if base != self.current:
            raise Conflict('đã đổi version')
        item = self.get()
        item.update(version=len(self.items) + 1, author=author, note=note)
        item['content'][section] = value
        self.items.append(item)
        if activate:
            self.current = item['version']
        return item['version'], True

    def activate(self, version, author, note=''):
        self.current = version
        return self.get()


with tempfile.TemporaryDirectory() as temp:
    path = Path(temp) / 'traces.db'
    for index in range(1, 4):
        trace = fake_trace(f'{index:012x}', 'forwarded' if index != 2 else 'rejected', 'messages', 2 if index != 2 else 0)
        trace['entry'].update(ts=datetime.now(timezone.utc).isoformat(), policy_version=1 if index != 3 else 2)
        trace['response'] = {'body': '{"content":[{"type":"text","text":"Xin chào"}]}',
                             'content_type': 'application/json', 'status_line': 'HTTP/1.1 200 OK', 'headers': [], 'size': 60}
        traces.record(trace, path)
    make_server(Admin(Accounts(), Policy(), trace_db=path), '127.0.0.1', 8079).serve_forever()
