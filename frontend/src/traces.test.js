import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { bucketLabel, bucketRange, conversationOf, curlOf, diffText, formatDuration, methodByPlaceholder, niceTicks,
  parseSse, readResponse, rehypePlaceholders, splitPlaceholders, structuralDiff, toolsOf } from './traces.js';

test('placeholders are split out with their label', () => {
  assert.deepEqual(splitPlaceholders('Gọi [CUSTOMER_NAME_1] qua [PHONE_12].'), [
    { text: 'Gọi ' }, { text: '[CUSTOMER_NAME_1]', label: 'CUSTOMER_NAME' }, { text: ' qua ' },
    { text: '[PHONE_12]', label: 'PHONE' }, { text: '.' },
  ]);
  assert.deepEqual(splitPlaceholders('[x_1] [Email_1]'), [{ text: '[x_1] [Email_1]' }]);
});

test('SSE with the dept.masked prelude and Responses events', () => {
  const body = 'event: dept.masked\ndata: {"type": "dept.masked", "texts": ["Email [EMAIL_1]"]}\n\n'
    + 'event: response.output_text.delta\ndata: {"type": "response.output_text.delta", "delta": "Xin "}\n\n'
    + 'data: {"type": "response.output_text.delta", "delta": "chào"}\r\n\r\n'
    + 'data: {"type": "response.completed", "response": {"usage": {"input_tokens": 12, "output_tokens": 3}}}\n\n';
  const events = parseSse(body);
  assert.deepEqual(events.map(event => event.event),
    ['dept.masked', 'response.output_text.delta', 'response.output_text.delta', 'response.completed']);
  const read = readResponse({ content_type: 'text/event-stream', body });
  assert.equal(read.answer, 'Xin chào');
  assert.deepEqual(read.usage, { input: 12, output: 3 });
});

test('Anthropic stream, chat completions and JSON errors', () => {
  const anthropic = [
    { type: 'message_start', message: { usage: { input_tokens: 5, output_tokens: 1 } } },
    { type: 'content_block_delta', delta: { type: 'thinking_delta', thinking: 'hmm' } },
    { type: 'content_block_delta', delta: { type: 'text_delta', text: 'OK' } },
    { type: 'message_delta', usage: { output_tokens: 9 } },
  ].map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('');
  const read = readResponse({ content_type: 'text/event-stream; charset=utf-8', body: anthropic });
  assert.deepEqual([read.answer, read.thinking, read.usage], ['OK', 'hmm', { input: 5, output: 9 }]);
  const chat = readResponse({ content_type: 'text/event-stream', body: 'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\ndata: [DONE]\n\n' });
  assert.equal(chat.answer, 'Hi');
  assert.equal(chat.events[1].data, '[DONE]');
  const error = readResponse({ content_type: 'application/json', body: '{"type":"error","error":{"type":"permission_error","message":"Phòng HR bị chặn"}}' });
  assert.equal(error.error, 'Phòng HR bị chặn');
  assert.equal(readResponse(null).kind, 'empty');
});

const withoutRaw = turns => turns.map(({ raw, ...turn }) => turn);

test('conversation from Anthropic and Responses bodies', () => {
  assert.deepEqual(withoutRaw(conversationOf({ system: 'Hệ thống', messages: [
    { role: 'user', content: [{ type: 'text', text: 'Tệp đính kèm: a.png' }, { type: 'image', source: { media_type: 'image/png', data: '<base64>' } }] },
    { role: 'assistant', content: [{ type: 'thinking', thinking: 'x', signature: 's' }, { type: 'text', text: 'Đã xem' }] },
  ] })), [
    { role: 'system', parts: [{ kind: 'text', text: 'Hệ thống' }] },
    { role: 'user', parts: [{ kind: 'text', text: 'Tệp đính kèm: a.png' }, { kind: 'file', text: 'image/png' }] },
    { role: 'assistant', parts: [{ kind: 'thinking', text: '' }, { kind: 'text', text: 'Đã xem' }] },
  ]);
  const responses = conversationOf({ instructions: 'Sys', input: 'Hỏi [EMAIL_1]' });
  assert.deepEqual(withoutRaw(responses), [
    { role: 'system', parts: [{ kind: 'text', text: 'Sys' }] }, { role: 'user', parts: [{ kind: 'text', text: 'Hỏi [EMAIL_1]' }] },
  ]);
  assert.deepEqual(responses.map(turn => turn.raw), [{ instructions: 'Sys' }, { input: 'Hỏi [EMAIL_1]' }]);
  const message = { role: 'user', content: [{ type: 'text', text: 'Hi' }] };
  assert.equal(conversationOf({ system: 'S', messages: [message] })[1].raw, message);
  assert.deepEqual(conversationOf(undefined), []);
});

test('helpers', () => {
  assert.deepEqual(methodByPlaceholder([{ placeholder: '[EMAIL_1]', method: 'regex' }, { placeholder: null, method: 'dictionary' },
    { placeholder: '[EMAIL_1]', method: 'dictionary' }]), { '[EMAIL_1]': 'regex' });
  assert.equal(formatDuration(42.4), '42 ms');
  assert.equal(formatDuration(0.46), '0.5 ms');
  assert.equal(formatDuration(3), '3 ms');
  assert.equal(formatDuration(1534), '1.53 s');
  assert.equal(formatDuration(null), '—');
});

test('axis ticks and bucket labels', () => {
  assert.deepEqual(niceTicks(7), [0, 2, 4, 6, 8]);
  assert.deepEqual(niceTicks(353), [0, 100, 200, 300, 400]);
  assert.deepEqual(niceTicks(1), [0, 1]);
  assert.deepEqual(niceTicks(0), [0, 1]);
  assert.deepEqual(niceTicks(12000), [0, 5000, 10000, 15000]);
  const ms = Date.UTC(2026, 11, 5, 7, 45);
  assert.match(bucketLabel(ms, 900, false, 'en-GB'), /^\d\d:\d\d$/);
  assert.match(bucketLabel(ms, 86400, false, 'en-GB'), /^\d\d\/12$/);
  assert.match(bucketRange(ms, 900, 'en-GB'), /–/);
});

test('tool calls and results in requests and responses', () => {
  assert.deepEqual(conversationOf({ messages: [
    { role: 'assistant', content: [{ type: 'tool_use', id: 't1', name: 'lookup', input: { id: 'KH001' } }] },
    { role: 'user', content: [{ type: 'tool_result', tool_use_id: 't1', content: [{ type: 'text', text: '[CUSTOMER_NAME_1]' }] }] },
  ] }).map(turn => turn.parts[0]), [
    { kind: 'tool_call', name: 'lookup', text: '{\n  "id": "KH001"\n}' },
    { kind: 'tool_result', name: 't1', error: false, text: '[CUSTOMER_NAME_1]' },
  ]);
  const chat = conversationOf({ messages: [
    { role: 'assistant', content: null, tool_calls: [{ id: 'c1', type: 'function', function: { name: 'f', arguments: '{"a":1}' } }] },
    { role: 'tool', tool_call_id: 'c1', content: 'ok' },
  ] });
  assert.deepEqual(chat.map(turn => [turn.role, turn.parts.map(part => part.kind)]), [['assistant', ['tool_call']], ['tool', ['tool_result']]]);
  const responses = conversationOf({ input: [{ type: 'function_call', name: 'g', arguments: '{}', call_id: 'x' },
    { type: 'function_call_output', call_id: 'x', output: 'done' }] });
  assert.deepEqual(responses.map(turn => turn.parts[0].kind), ['tool_call', 'tool_result']);

  const anthropic = [
    { type: 'content_block_start', index: 1, content_block: { type: 'tool_use', name: 'lookup' } },
    { type: 'content_block_delta', index: 1, delta: { type: 'input_json_delta', partial_json: '{"id": ' } },
    { type: 'content_block_delta', index: 1, delta: { type: 'input_json_delta', partial_json: '"KH002"}' } },
  ].map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('');
  assert.deepEqual(readResponse({ content_type: 'text/event-stream', body: anthropic }).toolCalls,
    [{ name: 'lookup', arguments: '{\n  "id": "KH002"\n}' }]);
  const chatStream = 'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"f","arguments":"{\\"a\\""}}]}}]}\n\n'
    + 'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":":1}"}}]}}]}\n\n';
  assert.deepEqual(readResponse({ content_type: 'text/event-stream', body: chatStream }).toolCalls, [{ name: 'f', arguments: '{\n  "a": 1\n}' }]);

  assert.deepEqual(toolsOf({ tools: [
    { name: 'lookup', description: 'Tìm khách', input_schema: { type: 'object' } },
    { type: 'function', function: { name: 'f', parameters: { type: 'object' } } },
    { type: 'function', name: 'g', description: 'G' },
    { type: 'web_search' },
  ] }).map(tool => [tool.name, tool.type, Boolean(tool.schema)]), [['lookup', null, true], ['f', null, true], ['g', null, false], ['web_search', 'web_search', false]]);
});

test('text and structural diff', () => {
  assert.deepEqual(diffText('Xin chào bạn', 'Xin chào anh'), [{ type: 'same', text: 'Xin chào ' }, { type: 'del', text: 'bạn' }, { type: 'add', text: 'anh' }]);
  assert.deepEqual(diffText('山田さん', '山本さん'), [{ type: 'same', text: '山' }, { type: 'del', text: '田' }, { type: 'add', text: '本' }, { type: 'same', text: 'さん' }]);
  assert.deepEqual(diffText('', 'a'), [{ type: 'add', text: 'a' }]);
  const before = { model: 'a', system: 'Bạn là trợ lý', messages: [{ role: 'user', content: 'Hỏi 1' }], tools: [{ name: 'x' }] };
  const after = { model: 'b', system: 'Bạn là trợ lý', messages: [{ role: 'user', content: 'Hỏi 1' }, { role: 'assistant', content: 'Đáp' },
    { role: 'user', content: 'Hỏi 2' }], tools: [{ name: 'y' }] };
  const diff = structuralDiff(before, after);
  assert.deepEqual(diff.params, [{ key: 'model', before: 'a', after: 'b' }]);
  assert.equal(diff.system.changed, false);
  assert.deepEqual([diff.messages.prefix, diff.messages.suffix], [1, 0]);
  assert.deepEqual(diff.messages.changes.map(change => [change.type, change.role, change.index]), [['added', 'assistant', 1], ['added', 'user', 2]]);
  assert.deepEqual(diff.tools, { added: ['y'], removed: ['x'], changed: [], total: 1 });
  const edited = structuralDiff({ messages: [{ role: 'user', content: 'Gọi [PHONE_1]' }] }, { messages: [{ role: 'user', content: 'Gọi [PHONE_2]' }] });
  assert.equal(edited.messages.changes[0].type, 'changed');
});

test('curl of a trace keeps keys out', () => {
  const trace = { provider: 'openai', request: { method: 'POST', upstream_url: 'https://api.openai.com/v1/responses',
    upstream_headers: [['authorization', 'Bearer ***'], ['content-type', 'application/json'], ['content-length', '12']],
    body: '{"input": "it\'s [EMAIL_1]"}' } };
  const curl = curlOf(trace);
  assert.match(curl, /^curl -X POST 'https:\/\/api\.openai\.com\/v1\/responses'/);
  assert.match(curl, /-H "authorization: Bearer \$OPENAI_API_KEY"/);
  assert.doesNotMatch(curl, /content-length|\*\*\*/);
  assert.match(curl, /--data-binary '\{"input": "it'\\''s \[EMAIL_1\]"\}'/);
  const rejected = curlOf({ provider: 'anthropic', path: '/v1/messages', request: { method: 'POST', url: '/v1/messages', headers: [['x-api-key', '***']] } });
  assert.match(rejected, /"\$PROXY_URL\/v1\/messages"/);
  assert.match(rejected, /-H "x-api-key: \$DEVICE_TOKEN"/);
});

test('markdown keeps placeholders highlighted', () => {
  const html = renderToStaticMarkup(createElement(ReactMarkdown, { skipHtml: true, remarkPlugins: [remarkGfm],
    rehypePlugins: [[rehypePlaceholders, { methods: { '[CUSTOMER_NAME_1]': 'dictionary' } }]] },
  '**Khách** [CUSTOMER_NAME_1] gọi `[PHONE_2]`\n\n| a |\n|---|\n| [EMAIL_1] |'));
  assert.match(html, /<strong>Khách<\/strong> <mark class="ph ph--dictionary" title="CUSTOMER_NAME">\[CUSTOMER_NAME_1\]<\/mark> gọi/);
  assert.match(html, /<code><mark class="ph ph--other" title="PHONE">\[PHONE_2\]<\/mark><\/code>/);
  assert.match(html, /<td><mark class="ph ph--other" title="EMAIL">\[EMAIL_1\]<\/mark><\/td>/);
});
