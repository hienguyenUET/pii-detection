import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cleanDraft, linkedTo, suggestId } from '../src/endpointData.js';
import { readResponse, serviceByPlaceholder, curlOf } from '../src/traceData.js';

test('giữ host wildcard, làm sạch bản nháp và gợi ý ID', () => {
  assert.equal(linkedTo('*.example.test', 'api.example.test'), true);
  assert.equal(linkedTo('*.example.test', 'badexample.test'), false);
  assert.equal(linkedTo('example.test', 'api.example.test'), false);
  const draft = { hosts: [{ host: 'example.test', note: '' }], endpoints: [{ enabled: false, note: '' }] };
  assert.deepEqual(cleanDraft(draft), { hosts: [{ host: 'example.test' }], endpoints: [{ enabled: false }] });
  assert.equal(draft.hosts[0].note, '');
  assert.equal(suggestId({ host: 'api.example.test', path: '/v1/items/{id}' }), 'example-v1-items');
});

test('ghép SSE, giữ màu service và quote curl', () => {
  const response = readResponse({ content_type: 'text/event-stream', body: 'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Xin chào"}}\n\ndata: [DONE]\n\n' });
  assert.equal(response.answer, 'Xin chào');
  assert.deepEqual(serviceByPlaceholder([{ placeholder: '[NAME_1]', service: 'ocr' }, { placeholder: '[NAME_1]', service: 'ner', sources: ['text'] }]), { '[NAME_1]': 'ner' });
  assert.match(curlOf({ request: { url: 'https://example.test', body: "it's", headers: [['authorization', 'Bearer ***']] } }), /\$TOKEN/);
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
