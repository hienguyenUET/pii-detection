"""Server E2E: Handler thật, tài khoản / policy trong bộ nhớ và trace tạm; không dùng database hay log thật."""
import copy
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from admin.server import Admin, make_server
from admin.services import Services
from control import api as control_api, health
from admin.test_admin import fake_trace
from proxy import traces
from proxy.policy_store import Conflict
from proxy.policy_store import parse
from proxy.rules_loader import read_files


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
                'created_at': datetime.now(timezone.utc).isoformat(), 'content': {**read_files(),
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
        return self.save_sections({section: value}, author, note, base, activate)

    def save_sections(self, values, author, note, base, activate=False):
        if base != self.current:
            raise Conflict('đã đổi version')
        item = self.get()
        item.update(version=len(self.items) + 1, author=author, note=note)
        item['content'].update(copy.deepcopy(values))
        parse(item['content'])
        self.items.append(item)
        if activate:
            self.current = item['version']
        return item['version'], True

    def activate(self, version, author, note=''):
        self.current = version
        return self.get()


def write_logs(root: Path) -> Path:
    """Vài dòng log giống servicelog.py / audit.jsonl ghi, cho request 000000000001 và một lỗi VLM."""
    import json
    now = datetime.now(timezone.utc)
    stamp = lambda seconds: (now.replace(microsecond=0) - timedelta(seconds=seconds)).isoformat()
    files = {
        'audit.jsonl': [{'ts': stamp(5), 'request_id': '000000000001', 'action': 'forwarded', 'status': 200,
                         'method': 'POST', 'host': 'api.example.test', 'path': '/v1/messages', 'latency_ms': 840,
                         'masked': {'PHONE': 1}, 'prompt_preview': 'đã che [PHONE_1]', 'client_ip': '10.0.0.5'}],
        'inspector/inspector.jsonl': [{'ts': stamp(8), 'service': 'inspector', 'level': 'info', 'event': 'call',
                                       'request_id': '000000000001', 'action': 'forward', 'rule': 'mask',
                                       'masked': 1, 'duration_ms': 300, 'policy_version': 1}],
        'ner/ner.jsonl': [{'ts': stamp(9), 'service': 'ner', 'level': 'info', 'event': 'call',
                           'request_id': '000000000001', 'texts': 1, 'chars': 812, 'spans': 1,
                           'labels': {'PERSON_NAME': 1}, 'duration_ms': 140, 'note': '<img src=x onerror=alert(1)>'}],
        'vision/ocr.jsonl': [{'ts': stamp(10), 'service': 'ocr', 'level': 'info', 'event': 'call',
                              'request_id': '000000000001', 'width': 640, 'height': 480, 'regions': 3, 'chars': 40,
                              'duration_ms': 220}],
        'vision/vlm.jsonl': [{'ts': stamp(30), 'service': 'vlm', 'level': 'error', 'event': 'error',
                              'request_id': '000000000009', 'error': 'ValueError', 'model': '<b>x</b>'}],
    }
    for name, entries in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in entries), encoding='utf-8')
    return root


def write_health(root: Path) -> Services:
    """Monitoring › Service: health.db tạm (7 ngày, NER có 2 sự cố, VLM tắt, inspector đang down) và API điều khiển
    thật với backend giả (không đụng process / Docker). NER không do bên giám sát mở (nút Restart bị khoá)."""
    import time
    log = health.HealthLog(root / 'health.db', step=600)
    now = time.time()
    start = now - 7 * 86400
    for i in range(int(7 * 86400 / 600)):
        at = start + i * 600
        if 2 * 86400 <= at - start < 2 * 86400 + 6 * 3600:
            continue  # bên giám sát tắt 6 giờ: không có dữ liệu
        hour = (at - start) / 3600
        log.record([('proxy', 'up', 2), ('inspector', 'down' if now - at < 1800 else 'up', 3),
                    ('ner', 'down' if 30 <= hour < 31 or 100 <= hour < 100.5 else 'up', 5),
                    ('ocr', 'up', 8), ('vlm', 'disabled', None)], at=at)
    log.event('proxy', 'requested', 'admin', at=now - 3 * 86400)
    log.event('proxy', 'ok', 'admin', at=now - 3 * 86400 + 5)
    token_file = root / 'control.token'
    token = control_api.load_or_create_token(token_file)

    class Backend:
        mode = 'stack'

        def managed(self, name):
            return name != 'ner'

        def restart(self, name):
            time.sleep(1.5)

    server = control_api.make_server(control_api.Control(Backend(), log, token, min_interval=0), '127.0.0.1', 0)
    control_api.serve_in_thread(server)
    return Services(root / 'health.db', f'http://127.0.0.1:{server.server_address[1]}', token_file)


with tempfile.TemporaryDirectory() as temp:
    path = Path(temp) / 'traces.db'
    for index in range(1, 4):
        trace = fake_trace(f'{index:012x}', 'forwarded' if index != 2 else 'rejected', 'messages', 2 if index != 2 else 0)
        trace['entry'].update(ts=datetime.now(timezone.utc).isoformat(), policy_version=1 if index != 3 else 2)
        trace['spans'][0].update(status='error' if index == 2 else 'ok')
        trace['spans'] += [
            {'name': 'inspect', 'start_ms': 0.5, 'duration_ms': 1, 'depth': 1,
             'status': 'error' if index == 2 else 'ok',
             'error': 'Endpoint chưa cấu hình' if index == 2 else None,
             'attributes': {'endpoint': 'messages'}},
        ]
        if index != 2:
            trace['spans'] += [
                {'name': 'mask', 'start_ms': 1.5, 'duration_ms': 4, 'depth': 1, 'status': 'ok',
                 'attributes': {'parser': 'anthropic_messages'}},
                {'name': 'dictionary', 'start_ms': 1.5, 'duration_ms': 0, 'depth': 2, 'status': 'ok',
                 'attributes': {'hits': 2, 'note': '<img src=x onerror=alert(1)>'}},
                {'name': 'regex', 'start_ms': 1.5, 'duration_ms': 2, 'depth': 2, 'status': 'ok',
                 'attributes': {'hits': 0}},
                {'name': 'upstream', 'start_ms': 5.5, 'duration_ms': 7, 'depth': 1, 'status': 'ok',
                 'attributes': {'status': 200}},
            ]
        trace['response'] = {'body': '{"content":[{"type":"text","text":"Xin chào"}]}',
                             'content_type': 'application/json', 'status_line': 'HTTP/1.1 200 OK', 'headers': [], 'size': 60}
        traces.record(trace, path)
    admin = Admin(Accounts(), Policy(), trace_db=path, services=write_health(Path(temp)))
    admin.log_dir = write_logs(Path(temp) / 'logs')  # tab Logs: file log tạm, không đọc logs/ thật
    make_server(admin, '127.0.0.1', 8079).serve_forever()
