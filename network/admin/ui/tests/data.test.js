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
