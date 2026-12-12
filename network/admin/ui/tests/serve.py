"""Server E2E: Handler thật, tài khoản / policy trong bộ nhớ và trace tạm; không dùng database hay log thật."""
import copy
import json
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
from proxy.endpoints import upgrade
from proxy.rules_loader import read_files


class Accounts:
    def login(self, username, password):
        return self.verify(username) if password == 'test-password' else None

    def issue(self, user):
        return user['username']

    def verify(self, token):
        return {'username': token, 'role': token} if token in ('admin', 'viewer') else None


class Policy:
    """Kho policy trong bộ nhớ: bản sửa rule (items), version (tags) và bảng endpoint riêng (như policy_store)."""

    def __init__(self):
        self.current = 1
        self.items = [self.item(1), self.item(2)]
        self.tags_ = [self.tag_row(1, 1, 'Policy 1'), self.tag_row(2, 2, 'Policy 2')]
        # Một lần kích hoạt r2 trước đây 2 giờ: Monitoring vẽ vạch "Kích hoạt r2" trên hai biểu đồ thời gian.
        self.history = [{'at': (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec='seconds'),
                         'action': 'activate', 'version': 2, 'tag': None, 'author': 'admin', 'note': ''}]
        self.table = {'hosts': [{'host': 'api.example.test', 'unknown': 'block'}], 'endpoints': [
            {'id': 'messages', 'host': 'api.example.test', 'app': 'demo', 'method': 'POST',
             'path': '/v1/messages', 'action': 'mask', 'parser': 'anthropic_messages'}]}
        self.table_revision, self.table_by, self.table_at = 1, 'bootstrap', datetime.now(timezone.utc).isoformat()

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def item(self, version):
        content = read_files()
        content.pop('endpoints')
        return {'version': version, 'sha256': str(version) * 64, 'author': 'test', 'note': f'Policy {version}',
                'created_at': self.now(), 'content': content}

    def tag_row(self, tag, version, note, author='test'):
        return {'tag': tag, 'version': version, 'created_at': self.now(), 'author': author, 'note': note,
                'sha256': str(version) * 64}

    def get(self, version=None):
        value = next((v for v in self.items if v['version'] == (version or self.current)), None)
        return copy.deepcopy(value) if value else None

    def versions(self):
        return [{**v, 'active': v['version'] == self.current,
                 'tags': [t['tag'] for t in self.tags_ if t['version'] == v['version']]} for v in reversed(self.items)]

    def tags(self):
        return [{**t, 'active': t['version'] == self.current} for t in reversed(self.tags_)]

    def events(self, limit=100):
        return self.history[:limit]

    def seen(self, *args, **kwargs):
        return []

    def endpoints(self):
        # Như policy_store: bảng cũ chưa có "parsers" được chuyển khi đọc (thêm parser có sẵn, gán theo path).
        return {'content': upgrade(copy.deepcopy(self.table)), 'revision': self.table_revision, 'updated_at': self.table_at,
                'updated_by': self.table_by}

    def save_endpoints(self, content, author, revision=None, note=''):
        if revision is not None and revision != self.table_revision:
            raise Conflict('bảng endpoint đã đổi')
        parse({**self.get()['content'], 'endpoints': content})
        if content != self.table:
            self.table, self.table_by, self.table_at = copy.deepcopy(content), author, self.now()
            self.table_revision += 1
        return self.table_revision

    def save_sections(self, values, author, note, base, activate=False):
        if base != self.current:
            raise Conflict('đã đổi bản sửa')
        item = self.get()
        item.update(version=len(self.items) + 1, author=author, note=note, sha256=f'{len(self.items) + 1:064d}',
                    created_at=self.now())
        item['content'].update(copy.deepcopy(values))
        parse({**item['content'], 'endpoints': self.table})
        self.items.append(item)
        self.history.insert(0, {'at': item['created_at'], 'action': 'create', 'version': item['version'], 'tag': None,
                                'author': author, 'note': note})
        if activate:
            self.current = item['version']
        return item['version'], True

    def tag(self, author, note=''):
        row = self.tag_row(len(self.tags_) + 1, self.current, note, author)
        self.tags_.append(row)
        self.history.insert(0, {'at': row['created_at'], 'action': 'tag', 'version': self.current, 'tag': row['tag'],
                                'author': author, 'note': note})
        return row['tag']

    def activate_tag(self, tag, author, note=''):
        row = next((t for t in self.tags_ if t['tag'] == tag), None)
        if row is None:
            raise ValueError(f'không có version {tag}')
        self.activate(row['version'], author, note)
        return row['version']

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


def make_trace(now: datetime, index: int, action: str = 'forwarded', masked: int = 0, minutes: float = 0,
               policy: int = 1, passed_through: bool = False, body_note=None, body=None) -> dict:
    """Trace theo đúng dạng inspection.finish ghi (fake_trace), kèm span và response như proxy thật."""
    trace = fake_trace(f'{index:012x}', action, None if action == 'rejected' else 'messages', masked)
    trace['entry'].update(ts=(now - timedelta(minutes=minutes)).isoformat(timespec='seconds'), policy_version=policy)
    trace['spans'][0]['status'] = 'error' if action == 'rejected' else 'ok'
    trace['spans'] += [{'name': 'inspect', 'start_ms': 0.5, 'duration_ms': 1, 'depth': 1,
                        'status': 'error' if action == 'rejected' else 'ok',
                        'error': 'Endpoint chưa cấu hình' if action == 'rejected' else None,
                        'attributes': {'endpoint': 'messages'}}]
    if passed_through:  # endpoint pass: không lưu body, không quét, không có phản hồi được ghi
        trace['spans'] = [span for span in trace['spans'] if span['name'] != 'mask']
        trace['request'].update(body=None, body_note=body_note)
        trace['response'] = None
        trace['findings'] = []
    else:
        if action != 'rejected':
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
                                 'content_type': 'application/json', 'status_line': 'HTTP/1.1 200 OK',
                                 'headers': [['content-type', 'application/json']], 'size': 60}
        if body is not None:  # body chứa <script>: chỉ được hiện là chữ
            trace['request'].update(body=json.dumps(body, ensure_ascii=False), body_note=body_note)
        elif body_note is not None:
            trace['request']['body_note'] = body_note
    return trace


# Dữ liệu thật: trace ghi bằng traces.record, traffic không giải mã ghi bằng traces.record_hosts (đường của proxy).
PASS_FILLERS = 50  # trace qua nguyên văn thêm vào để danh sách có trang sau (50 dòng / trang)
with tempfile.TemporaryDirectory() as temp:
    path = Path(temp) / 'traces.db'
    now = datetime.now(timezone.utc)
    traces.record(make_trace(now, 1, 'forwarded', 2, minutes=3), path)  # che, rule r1
    traces.record(make_trace(now, 2, 'rejected', 0, minutes=4, body_note='unsent',
                             body={'model': 'claude-x', 'system': '<script>alert(1)</script>',
                                   'messages': [{'role': 'user', 'content': 'câu hỏi [CUSTOMER_NAME_1]'}]}), path)
    traces.record(make_trace(now, 3, 'forwarded', 2, minutes=5, policy=2), path)  # che, rule r2
    traces.record(make_trace(now, 4, 'forwarded', 0, minutes=6, policy=2, passed_through=True,
                             body_note='pass: không quét, không lưu body'), path)  # qua nguyên văn, rule r2
    for i in range(PASS_FILLERS):
        traces.record(make_trace(now, 0x100 + i, 'forwarded', 0, minutes=10 + i), path)
    host = dict(kind='tunnel', host='outside.example', port=443, method='', path='', client_addr='10.9.8.7',
                client_app='browser', count=12, first_seen=(now - timedelta(days=3)).isoformat(timespec='seconds'),
                last_seen=(now - timedelta(seconds=30)).isoformat(timespec='seconds'))
    traces.record_hosts([
        host,
        {**host, 'kind': 'http', 'host': 'plain.example', 'port': 80, 'method': 'GET',
         'path': '/u/<img src=x onerror=alert(1)>', 'client_app': 'curl', 'count': 1,
         'first_seen': (now - timedelta(hours=1)).isoformat(timespec='seconds'),
         'last_seen': (now - timedelta(seconds=45)).isoformat(timespec='seconds')},
        {**host, 'kind': 'refused', 'host': '<img src=x onerror=alert(1)>', 'port': 443, 'method': '', 'path': '',
         'client_addr': '10.9.8.9', 'client_app': 'other', 'count': 2,
         'first_seen': (now - timedelta(hours=2)).isoformat(timespec='seconds'),
         'last_seen': (now - timedelta(seconds=90)).isoformat(timespec='seconds')},
    ], path)
    admin = Admin(Accounts(), Policy(), trace_db=path, services=write_health(Path(temp)))
    admin.log_dir = write_logs(Path(temp) / 'logs')  # tab Logs: file log tạm, không đọc logs/ thật
    make_server(admin, '127.0.0.1', 8079).serve_forever()
