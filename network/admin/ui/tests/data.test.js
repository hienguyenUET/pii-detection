import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cleanDraft, groupEndpoints, linkedTo, makeId, suggestId, withoutDisabled } from '../src/endpointData.js';
import { activityParams, compareRequests, curlOf, exportParams, exportSkipped, filterChipLabel, metricWindow, readResponse, routeOf, rowKey, serviceByPlaceholder } from '../src/traceData.js';

test('giữ host wildcard, làm sạch bản nháp và gợi ý ID', () => {
  assert.equal(linkedTo('*.example.test', 'api.example.test'), true);
  assert.equal(linkedTo('*.example.test', 'badexample.test'), false);
  assert.equal(linkedTo('example.test', 'api.example.test'), false);
  const draft = { hosts: [{ host: 'example.test', note: '' }], endpoints: [{ id: 'a', note: '' }] };
  assert.deepEqual(cleanDraft(draft), { hosts: [{ host: 'example.test' }], endpoints: [{ id: 'a' }] });
  // Sub-endpoint không còn bật / tắt: dòng đã tắt của version cũ bị bỏ, khoá enabled không ghi lại.
  const old = { hosts: [], endpoints: [{ id: 'on', enabled: true }, { id: 'off', enabled: false }, { id: 'x' }] };
  assert.deepEqual(withoutDisabled(old), { table: { hosts: [], endpoints: [{ id: 'on' }, { id: 'x' }] }, dropped: 1 });
  assert.equal(draft.hosts[0].note, '');
  assert.equal(suggestId({ host: 'api.example.test', path: '/v1/items/{id}' }), 'example-v1-items');
});

test('nhóm sub-endpoint dưới endpoint cha đầu tiên bao nó, giữ chỉ số gốc', () => {
  const draft = { hosts: [{ host: '*.example.test' }, { host: 'api.example.test' }],
    endpoints: [{ id: 'a', host: 'api.example.test' }, { id: 'b', host: 'other.test' }, { id: 'c', host: 'x.example.test' }] };
  const groups = groupEndpoints(draft);
  assert.deepEqual(groups.map(g => [g.host?.host ?? null, g.subs.map(([r, j]) => `${r.id}${j}`)]),
    [['*.example.test', ['a0', 'c2']], ['api.example.test', []], [null, ['b1']]]);
  assert.deepEqual(cleanDraft({ hosts: [{ host: 'h', unknown: 'block', action: 'block' }], endpoints: [] }).hosts, [{ host: 'h', action: 'block' }]);
});

test('tự sinh ID sub-endpoint không trùng, đúng mẫu của server', () => {
  const rule = { host: 'api.anthropic.com', method: 'POST', path: '/v1/messages(/count_tokens)?' };
  assert.equal(makeId(rule, new Set()), 'anthropic-post-v1-messages-count_tokens');
  assert.equal(makeId(rule, new Set(['anthropic-post-v1-messages-count_tokens'])), 'anthropic-post-v1-messages-count_tokens-2');
  assert.equal(makeId({ host: '*.example.test', method: '*', path: '/' }, new Set()), 'example-all');
  const long = makeId({ host: 'a.test', method: 'GET', path: '/x'.repeat(80) }, new Set());
  assert.match(long, /^[A-Za-z0-9_.-]{1,60}$/);
});

test('ghép SSE, giữ màu service', () => {
  const response = readResponse({ content_type: 'text/event-stream', body: 'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Xin chào"}}\n\ndata: [DONE]\n\n' });
  assert.equal(response.answer, 'Xin chào');
  assert.deepEqual(serviceByPlaceholder([{ placeholder: '[NAME_1]', service: 'ocr' }, { placeholder: '[NAME_1]', service: 'ner', sources: ['text'] }]), { '[NAME_1]': 'ner' });
});

test('đọc request của Messages và Responses, giữ suy luận và tool result', async () => {
  const { conversationOf } = await import('../src/traceData.js');
  const turns = conversationOf({ system: 'System', messages: [
    { role: 'assistant', content: [{ type: 'thinking', thinking: 'Kiểm tra' }, { type: 'tool_use', name: 'lookup', input: { id: 1 } }] },
    { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'call_1', content: 'Kết quả', is_error: true }] }
  ] });
  assert.equal(turns[0].role, 'system');
  assert.equal(turns[1].parts[0].text, 'Kiểm tra');
  assert.equal(turns[1].parts[1].name, 'lookup');
  assert.equal(turns[2].parts[0].error, true);
  const responses = conversationOf({ instructions: 'Instructions', input: [
    { type: 'function_call', name: 'lookup', arguments: '{"id":1}' },
    { type: 'function_call_output', call_id: 'call_1', output: 'Kết quả' }
  ] });
  assert.deepEqual(responses.map(turn => turn.role), ['system', 'assistant', 'tool']);
});

test('response JSON, Chat Completions, Responses và SSE có suy luận + tool', () => {
  const read = body => readResponse({ body: JSON.stringify(body) });
  assert.equal(read({ choices: [{ message: { content: [{ type: 'text', text: 'Trả lời' }], reasoning_content: 'Nghĩ' } }] }).answer, 'Trả lời');
  assert.equal(read({ output: [{ type: 'reasoning', summary: [{ type: 'summary_text', text: 'Nghĩ' }] }] }).thinking, 'Nghĩ');
  const streamed = readResponse({ content_type: 'text/event-stream', body: [
    { type: 'content_block_start', index: 0, content_block: { type: 'thinking', thinking: 'Nghĩ' } },
    { type: 'content_block_delta', index: 0, delta: { type: 'thinking_delta', thinking: ' thêm' } },
    { type: 'content_block_start', index: 1, content_block: { type: 'tool_use', name: 'lookup', input: {} } },
    { type: 'content_block_delta', index: 1, delta: { type: 'input_json_delta', partial_json: '{"id":1}' } }
  ].map(data => `data: ${JSON.stringify(data)}\n\n`).join('') });
  assert.equal(streamed.thinking, 'Nghĩ thêm');
  assert.deepEqual(streamed.tools, [{ name: 'lookup', args: '{\n  "id": 1\n}' }]);
  assert.equal(readResponse({ body: 'plain text' }).answer, 'plain text');
});

test('hash Traces / Endpoint: danh sách, chi tiết, link cũ chuyển hướng', () => {
  assert.deepEqual(routeOf('#traces'), { hash: '#traces', tab: 'traces', sub: '', traceId: null });
  assert.equal(routeOf('#traces/00000000000a').traceId, '00000000000a');
  assert.equal(routeOf('#traces/XYZ').hash, '#traces');  // id không đúng 12 ký tự hex: về danh sách
  assert.equal(routeOf('#traces/requests').hash, '#traces');
  assert.equal(routeOf('#traces/traffic').hash, '#endpoints/seen');
  assert.equal(routeOf('#seen').hash, '#endpoints/seen');
  assert.equal(routeOf('#endpoints/seen').sub, 'seen');
  assert.equal(routeOf('#endpoints').sub, 'config');
  assert.equal(routeOf('#rules').hash, '#pii/keyword');
  assert.equal(routeOf('#versions').hash, '#pii/keyword');  // Version (tag) đã tạm bỏ
  assert.equal(routeOf('#pii/versions').hash, '#pii/keyword');
  assert.equal(routeOf('#khong-co').tab, 'endpoints');
});

test('tham số /api/activity: Loại, cửa sổ đã giải quyết và trang sau', () => {
  assert.deepEqual(activityParams({ range: '24h' }), { range: '24h', limit: '50' });
  assert.deepEqual(activityParams({ range: 'all', q: 'abc', app: 'codex' }), { range: 'all', q: 'abc', app: 'codex', limit: '50' });
  // Trang sau dùng đúng cửa sổ của trang đầu, không tính lại range.
  const window = { from: '2026-12-11T04:05:00+00:00', to: '2026-12-12T04:05:00+00:00' };
  assert.deepEqual(activityParams({ range: '1h' }, { window, cursor: 'abc' }),
    { from: window.from, to: window.to, cursor: 'abc', limit: '50' });
  assert.deepEqual(activityParams({ range: '90d' }, { window: { from: null, to: null }, cursor: 'x' }), { range: 'all', cursor: 'x', limit: '50' });
  assert.deepEqual(activityParams({ from: '2026-12-01T00:00:00.000Z', to: '2026-12-02T00:00:00.000Z', result: 'blocked' }),
    { from: '2026-12-01T00:00:00.000Z', to: '2026-12-02T00:00:00.000Z', result: 'blocked', limit: '50' });
});

test('tham số xuất trace: bỏ Loại, Tất cả bỏ mốc, 90 ngày thành from', () => {
  const now = Date.parse('2026-12-12T00:00:00.000Z');
  assert.deepEqual(exportParams({ range: 'all', result: 'blocked' }, now), { result: 'blocked' });
  assert.deepEqual(exportParams({ range: '90d' }, now), { from: '2026-09-13T00:00:00.000Z' });
  assert.deepEqual(exportParams({ range: '7d' }, now), { range: '7d' });
});

test('khoá dòng gộp và trace khác nhau kể cả cùng khoá số', () => {
  assert.notEqual(rowKey({ kind: 'trace', key: '42' }), rowKey({ kind: 'tunnel', key: '42' }));
});

test('hash Monitoring: giữ tab hợp lệ, link cũ về Tổng quan', () => {
  assert.equal(routeOf('#monitoring/versions').hash, '#monitoring/overview');
  assert.equal(routeOf('#monitoring/latency').hash, '#monitoring/overview');
  assert.equal(routeOf('#monitoring').hash, '#monitoring/overview');
  assert.equal(routeOf('#monitoring/services').hash, '#monitoring/services');
  for (const tab of ['overview', 'sources', 'protection', 'performance', 'usage', 'services']) {
    assert.equal(routeOf(`#monitoring/${tab}`).sub, tab);
  }
});

test('cửa sổ Traces từ metrics: làm tròn đầu giờ, biên trên loại trừ, Tất cả giữ cửa sổ mở', () => {
  assert.deepEqual(metricWindow([null, null]), { range: 'all' });
  assert.deepEqual(metricWindow(['2026-09-13T10:20:00+00:00', '2026-12-12T10:20:05+00:00']),
    { from: '2026-09-13T10:00:00.000Z', to: '2026-12-12T10:20:06.000Z' });
});

test('bộ lọc mới: tham số activity, export bỏ phần không áp được, chữ của chip', () => {
  assert.deepEqual(activityParams({ range: '24h', model: 'a,b', path: '/v1', path_match: 'exact', sort: 'duration', min_ms: '500' }),
    { model: 'a,b', path: '/v1', path_match: 'exact', sort: 'duration', min_ms: '500', range: '24h', limit: '50' });
  assert.deepEqual(activityParams({ range: '24h', content: '1' }), { range: '24h', limit: '50' });  // content cần q
  assert.deepEqual(activityParams({ range: '24h', q: 'x', content: '1', sort: 'time' }), { q: 'x', content: '1', range: '24h', limit: '50' });
  assert.deepEqual(exportParams({ range: '7d', host: 'a,b', model: 'm', q: 'x', content: '1', min_ms: '5' }), { range: '7d', model: 'm', q: 'x', deep: '1' });
  assert.deepEqual(exportSkipped({ host: 'a,b', model: 'm', min_ms: '5', sort: 'tokens' }), ['Host', 'Thời gian xử lý ≥', 'Sắp xếp']);
  assert.equal(filterChipLabel('path', '/v1', { path_match: 'exact' }), 'Path là /v1');
  assert.equal(filterChipLabel('app', 'codex,curl'), 'Ứng dụng: Codex, curl');
  assert.equal(filterChipLabel('capture', 'reverse'), 'Cách bắt: Base URL');
});

test('so sánh hai request và lệnh cURL', () => {
  const diff = compareRequests(
    { model: 'a', system: 'Bạn là A', messages: [{ role: 'user', content: 'hi' }, { role: 'user', content: 'cũ' }], tools: [{ name: 'x' }] },
    { model: 'b', system: 'Bạn là B', messages: [{ role: 'user', content: 'hi' }, { role: 'assistant', content: 'yo' }], tools: [{ name: 'y' }] });
  assert.deepEqual(diff.model, { before: 'a', after: 'b' });
  assert.deepEqual(diff.system, { changed: true, parts: ['Bạn là ', 'A', 'B', ''] });
  assert.deepEqual(diff.turns.map((t) => [t.status, t.text]), [['same', 'hi'], ['added', 'yo'], ['removed', 'cũ']]);
  assert.deepEqual(diff.tools, { added: ['y'], removed: ['x'] });
  const curl = curlOf({ method: 'POST', url: 'https://a/v1', headers: [['authorization', 'Bearer ***'], ['content-length', '9']], body: "{\"a\":\"it's\"}" });
  assert.match(curl, /^# Header xác thực đã bị che/);
  assert.match(curl, /-H 'authorization: Bearer \*\*\*'/);
  assert.doesNotMatch(curl, /content-length/);
  assert.match(curl, /--data-raw '\{"a":"it'\\''s"\}'/);
});
