import assert from 'node:assert/strict';
import { test } from 'node:test';
import { chatDeltas, paceReply } from './chatStream.js';

function stream(events) {
  const bytes = new TextEncoder().encode(events.map(event =>
    `event: ${event.type}\r\ndata: ${JSON.stringify(event)}\r\n\r\n`).join(''));
  return new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  });
}

async function collect(events) {
  const deltas = [];
  for await (const delta of chatDeltas(stream(events))) deltas.push(delta);
  return deltas;
}

test('streams OpenAI thinking and Markdown across network and UTF-8 boundaries', async () => {
  assert.deepEqual(await collect([
    { type: 'response.reasoning_summary_text.delta', delta: 'Đang suy nghĩ' },
    { type: 'response.output_text.delta', delta: '**Xin' },
    { type: 'response.output_text.delta', delta: ' chào**' },
    { type: 'response.refusal.delta', content_index: 1, delta: 'Từ chối' },
    { type: 'response.completed' },
  ]), [
    { field: 'thinking', text: 'Đang suy nghĩ' },
    { field: 'content', text: '**Xin' },
    { field: 'content', text: ' chào**' },
    { field: 'content', text: '\n\nTừ chối' },
  ]);
});

test('passes on the saved turn with the masked question before the answer', async () => {
  const turn = { type: 'dept.turn', conversation: { id: 'c'.repeat(24), title: 'Email [EMAIL_1]' },
    question: { id: 7, content: 'Email [EMAIL_1]' } };
  assert.deepEqual(await collect([turn, { type: 'response.output_text.delta', delta: 'OK' }, { type: 'response.completed' }]), [
    { field: 'turn', turn },
    { field: 'content', text: 'OK' },
  ]);
});

test('a new thinking block replaces the previous one', async () => {
  assert.deepEqual(await collect([
    { type: 'response.reasoning_summary_text.delta', summary_index: 0, delta: 'Bước 1' },
    { type: 'response.reasoning_summary_text.delta', summary_index: 0, delta: ' tiếp' },
    { type: 'response.reasoning_summary_text.delta', summary_index: 1, delta: 'Bước 2' },
    { type: 'response.completed' },
  ]), [
    { field: 'thinking', text: 'Bước 1' },
    { field: 'thinking', text: ' tiếp' },
    { field: 'thinking', text: 'Bước 2', replace: true },
  ]);
});

test('streams Claude summaries, omits signatures, and fails for a missing completion event', async () => {
  const events = [
    { type: 'content_block_delta', index: 0, delta: { type: 'thinking_delta', thinking: 'Lập kế hoạch' } },
    { type: 'content_block_delta', index: 0, delta: { type: 'signature_delta', signature: 'opaque' } },
    { type: 'content_block_delta', index: 1, delta: { type: 'text_delta', text: '# Câu trả lời' } },
  ];
  assert.deepEqual(await collect([...events, { type: 'message_stop' }]), [
    { field: 'thinking', text: 'Lập kế hoạch' },
    { field: 'content', text: '# Câu trả lời' },
  ]);
  await assert.rejects(collect(events), /providerError/);
  await assert.rejects(collect([{ type: 'error' }]), /providerError/);
});

test('reveals a single large delta progressively, even after the stream has ended', async () => {
  const controller = new AbortController();
  const text = '🌏 Xin chào, đây là một câu trả lời được gửi trong cùng một gói.';
  const chunks = [];
  const firstChunk = Promise.withResolvers();
  const reply = paceReply(controller.signal, chunk => {
    chunks.push(chunk);
    firstChunk.resolve(chunk);
  });
  reply.append(text);
  const finished = reply.finish();
  assert.deepEqual(chunks, []);
  const first = await firstChunk.promise;
  assert.ok(first.startsWith('🌏') && first.length < text.length);
  await finished;
  assert.equal(chunks.join(''), text);
});

test('stopping drops the queued characters and keeps the part already shown', async () => {
  const controller = new AbortController();
  const firstChunk = Promise.withResolvers();
  let shown = '';
  const reply = paceReply(controller.signal, chunk => {
    shown += chunk;
    firstChunk.resolve(shown);
  });
  reply.append('Nội dung này sẽ dừng ở ký tự đầu tiên.');
  const first = await firstChunk.promise;
  controller.abort();
  await reply.finish();
  assert.equal(shown, first);
  assert.ok(first.length > 0 && first.length < 'Nội dung này sẽ dừng ở ký tự đầu tiên.'.length);
});
