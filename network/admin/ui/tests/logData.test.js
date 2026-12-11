import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fromOf, logFields, logSummary } from '../src/logData.js';

test('tóm tắt dòng log theo service, chỉ từ trường đã có', () => {
  assert.equal(logSummary({ service: 'ner', event: 'call', texts: 1, chars: 812, spans: 2, labels: { PERSON_NAME: 2 } }),
    '1 đoạn · 812 ký tự · 2 span (PERSON_NAME 2)');
  assert.equal(logSummary({ service: 'ocr', width: 40, height: 20, regions: 2, chars: 9, empty_regions: 1 }),
    '40×20 · 2 vùng · 9 ký tự · 1 vùng không đọc được');
  assert.equal(logSummary({ service: 'vlm', event: 'error', error: 'ValueError' }), 'lỗi ValueError');
  assert.equal(logSummary({ service: 'vision', event: 'ready', device: 'mps', load_ms: 4200 }), 'thiết bị mps · nạp 4.2 s');
  assert.equal(logSummary({ service: 'proxy', method: 'POST', host: 'api.example.test', path: '/v1/messages', masked: { PHONE: 1 } }),
    'POST api.example.test/v1/messages · che PHONE 1');
  assert.equal(logSummary({ service: 'khac' }), '');
});

test('chi tiết bỏ các cột đã hiện, khoảng thời gian', () => {
  assert.deepEqual(logFields({ ts: 'x', service: 'ner', level: 'info', event: 'call', labels: { A: 1 }, legible: false }),
    [['labels', '{"A":1}'], ['legible', 'false']]);
  assert.equal(fromOf('1h', Date.parse('2026-12-11T10:00:00Z')), '2026-12-11T09:00:00.000Z');
  assert.equal(fromOf('all'), '');
});
