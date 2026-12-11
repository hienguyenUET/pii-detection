function readDelta(event) {
  switch (event.type) {
    case 'response.output_text.delta':
    case 'response.refusal.delta':
      return ['content', event.delta, [event.output_index ?? 0, event.content_index ?? 0].join(':')];
    case 'response.reasoning_summary_text.delta':
      return ['thinking', event.delta, [event.output_index ?? 0, event.summary_index ?? 0].join(':')];
    case 'content_block_start':
      if (event.content_block?.type === 'text') return ['content', event.content_block.text, event.index];
      if (event.content_block?.type === 'thinking') return ['thinking', event.content_block.thinking, event.index];
      break;
    case 'content_block_delta':
      if (event.delta?.type === 'text_delta') return ['content', event.delta.text, event.index];
      if (event.delta?.type === 'thinking_delta') return ['thinking', event.delta.thinking, event.index];
      break;
  }
  return [];
}

export async function* chatDeltas(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  const lastBlock = {};
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error('providerError');
      const frames = (buffer + value).split(/\r?\n\r?\n/);
      buffer = frames.pop();
      for (const frame of frames) {
        const data = frame.split(/\r?\n/).filter(line => line.startsWith('data:'))
          .map(line => line.slice(line.startsWith('data: ') ? 6 : 5)).join('\n');
        if (!data) continue;
        const event = JSON.parse(data);
        // Backend gửi trước: hội thoại đã lưu và câu hỏi đúng như sau khi proxy che dữ liệu.
        if (event.type === 'dept.turn') {
          yield { field: 'turn', turn: event };
          continue;
        }
        if (event.type === 'response.completed' || event.type === 'message_stop') return;
        if (event.type === 'error' || event.type === 'response.failed' || event.type === 'response.incomplete') {
          throw new Error('providerError');
        }
        const [field, text, block] = readDelta(event);
        if (typeof text !== 'string' || !text) continue;
        const newBlock = lastBlock[field] !== undefined && lastBlock[field] !== block;
        lastBlock[field] = block;
        // Khối suy nghĩ mới thay khối cũ; khối trả lời mới nối tiếp sau một dòng trống.
        if (field === 'thinking') yield { field, text, ...(newBlock && { replace: true }) };
        else yield { field, text: (newBlock ? '\n\n' : '') + text };
      }
    }
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new Error('providerError');
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export function paceReply(signal, showText) {
  const revealInterval = 20;
  let queued = '';
  let timer;
  let drained;

  function advance() {
    // Hiện từng ký tự khi hàng đợi ngắn và bắt kịp khi model gửi nhiều chữ cùng lúc.
    let count = Math.ceil(queued.length / 8);
    if (queued.codePointAt(count - 1) > 0xffff) count++;
    const text = queued.slice(0, count);
    queued = queued.slice(count);
    timer = queued ? setTimeout(advance, revealInterval) : undefined;
    showText(text);
    if (timer === undefined) drained?.();
  }

  function stop() {
    clearTimeout(timer);
    timer = undefined;
    queued = '';
    drained?.();
  }

  signal.addEventListener('abort', stop, { once: true });
  return {
    append(text) {
      if (signal.aborted) return;
      queued += text;
      timer ??= setTimeout(advance, revealInterval);
    },
    async finish() {
      if (timer !== undefined) await new Promise(resolve => { drained = resolve; });
      signal.removeEventListener('abort', stop);
    },
  };
}
