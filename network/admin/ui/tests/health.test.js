import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cellState, position, rangeQuery, restartBlocked, span, uptimeText } from '../src/healthData.js';

test('màu ô của thanh uptime', () => {
  assert.equal(cellState({ up: 600, down: 0, disabled: 0, none: 0 }), 'up');
  assert.equal(cellState({ up: 500, down: 100, disabled: 0, none: 0 }), 'partial');
  assert.equal(cellState({ up: 100, down: 500, disabled: 0, none: 0 }), 'down');
  assert.equal(cellState({ up: 0, down: 0, disabled: 600, none: 0 }), 'disabled');
  assert.equal(cellState({ up: 0, down: 0, disabled: 0, none: 600 }), 'none');
  assert.equal(cellState({ up: 0, down: 0, disabled: 0, none: 0, future: true }), 'future');
  assert.equal(cellState({ up: 60, down: 0, disabled: 0, none: 540 }), 'up'); // ít dữ liệu nhưng không down
});

test('thời lượng và % uptime', () => {
  assert.equal(span(45), '45 giây');
  assert.equal(span(18 * 60), '18 phút');
  assert.equal(span(3 * 3600 + 5 * 60 + 9), '3 giờ 5 phút');
  assert.equal(span(2 * 86400 + 7200 + 60), '2 ngày 2 giờ');
  assert.equal(span(86400 + 60), '1 ngày');
  assert.equal(uptimeText(null), '—');
  assert.equal(uptimeText(100), '100 %');
  assert.equal(uptimeText(99.999), '99,99 %'); // làm tròn xuống: không hiện 100 % khi vẫn có down
});

test('khoá nút restart', () => {
  assert.match(restartBlocked({ available: false, reason: 'x' }, 'ner'), /Không kết nối được/);
  const control = { available: true, mode: 'stack', services: { ner: { managed: false }, vision: { managed: true, restarting: true }, proxy: { managed: true } } };
  assert.match(restartBlocked(control, 'ner'), /không do uv run proxy mở/);
  assert.equal(restartBlocked(control, 'vision'), 'Đang restart');
  assert.equal(restartBlocked(control, 'proxy'), null);
});

test('khoảng thời gian tuỳ chọn', () => {
  assert.deepEqual(rangeQuery('24h'), { range: '24h' });
  const q = rangeQuery('custom', '2026-12-01T00:00', '2026-12-02T00:00');
  assert.equal(Date.parse(q.to) - Date.parse(q.from), 86400000);
  assert.deepEqual(Object.keys(rangeQuery('custom', new Date(Date.now() - 3600000).toISOString().slice(0, 16), '')), ['from']);
  assert.throws(() => rangeQuery('custom', '', ''), /bắt đầu/);
  assert.throws(() => rangeQuery('custom', '2026-12-02T00:00', '2026-12-01T00:00'), /trước/);
  assert.throws(() => rangeQuery('custom', '2026-01-01T00:00', '2026-12-01T00:00'), /90 ngày/);
});

test('vị trí trên thanh', () => {
  const w = { start: '2026-12-01T00:00:00+00:00', end: '2026-12-02T00:00:00+00:00' };
  assert.equal(position('2026-12-01T12:00:00+00:00', w), 50);
  assert.equal(position('2026-11-30T12:00:00+00:00', w), null);
});
