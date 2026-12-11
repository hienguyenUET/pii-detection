// Đọc trace của proxy cho trang Traces: tách placeholder, đọc luồng SSE, dựng hội thoại từ body request.
// Body trong trace là bản đã che (đúng thứ gửi lên provider), nên chỉ có placeholder, không có giá trị gốc.

export const METHODS = ['dictionary', 'regex', 'ner'];
const PLACEHOLDER = /\[([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*?)_(\d+)\]/g;

// "Email [EMAIL_1] và [PHONE_2]" -> [{ text: 'Email ' }, { text: '[EMAIL_1]', label: 'EMAIL' }, ...]
export function splitPlaceholders(text) {
  const parts = [];
  let last = 0;
  for (const match of text.matchAll(PLACEHOLDER)) {
    if (match.index > last) parts.push({ text: text.slice(last, match.index) });
    parts.push({ text: match[0], label: match[1] });
    last = match.index + match[0].length;
  }
  if (last < text.length) parts.push({ text: text.slice(last) });
  return parts;
}

export function parseJson(text) {
  if (typeof text !== 'string' || !text.trim()) return undefined;
  try { return JSON.parse(text); } catch { return undefined; }
}

// Luồng SSE thô -> [{ event, data }]; data là JSON nếu đọc được, không thì chuỗi.
export function parseSse(text) {
  const events = [];
  for (const frame of text.split(/\r?\n\r?\n/)) {
    if (!frame.trim()) continue;
    let name = '';
    const data = [];
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith('event:')) name = line.slice(6).trim();
      else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
    }
    if (!name && !data.length) continue;
    const raw = data.join('\n');
    const json = parseJson(raw);
    events.push({ event: name || (json && typeof json.type === 'string' ? json.type : 'message'), data: json ?? raw });
  }
  return events;
}

function textOf(content) {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content.map(block => typeof block?.text === 'string' ? block.text : '').filter(Boolean).join('\n\n');
}

export function prettyArguments(value) {
  if (typeof value !== 'string') return JSON.stringify(value ?? {}, null, 2);
  const json = parseJson(value);
  return json === undefined ? value : JSON.stringify(json, null, 2);
}

// Câu trả lời, phần suy luận, lời gọi công cụ và token từ các event SSE của Messages, Responses hoặc Chat Completions.
function fromEvents(events) {
  const answer = [];
  const thinking = [];
  const tools = new Map(); // khoá (index / item id) -> { name, arguments }
  const tool = (key, name) => {
    if (!tools.has(key)) tools.set(key, { name: name || '', arguments: '' });
    const found = tools.get(key);
    if (name) found.name = name;
    return found;
  };
  let usage = null;
  let error = '';
  for (const { data } of events) {
    if (!data || typeof data !== 'object') continue;
    const type = data.type;
    if (type === 'content_block_start' && data.content_block?.type === 'text' && data.content_block.text) answer.push(data.content_block.text);
    if (type === 'content_block_start' && data.content_block?.type === 'tool_use') tool(`a${data.index}`, data.content_block.name);
    if (type === 'content_block_delta') {
      if (data.delta?.type === 'text_delta') answer.push(data.delta.text || '');
      if (data.delta?.type === 'thinking_delta') thinking.push(data.delta.thinking || '');
      if (data.delta?.type === 'input_json_delta') tool(`a${data.index}`).arguments += data.delta.partial_json || '';
    }
    if (type === 'response.output_text.delta' || type === 'response.refusal.delta') answer.push(data.delta || '');
    if (type === 'response.reasoning_summary_text.delta') thinking.push(data.delta || '');
    if (type === 'response.output_item.added' && data.item?.type === 'function_call') tool(`r${data.item.id}`, data.item.name);
    if (type === 'response.function_call_arguments.delta') tool(`r${data.item_id}`).arguments += data.delta || '';
    if (type === 'response.function_call_arguments.done') tool(`r${data.item_id}`).arguments = data.arguments || '';
    if (Array.isArray(data.choices)) {
      answer.push(data.choices[0]?.delta?.content || '');
      for (const call of data.choices[0]?.delta?.tool_calls || []) {
        tool(`c${call.index}`, call.function?.name).arguments += call.function?.arguments || '';
      }
    }
    if (type === 'message_start' && data.message?.usage) usage = { input: data.message.usage.input_tokens, output: data.message.usage.output_tokens };
    if (type === 'message_delta' && data.usage) usage = { input: usage?.input, output: data.usage.output_tokens };
    if (type === 'response.completed' && data.response?.usage) usage = { input: data.response.usage.input_tokens, output: data.response.usage.output_tokens };
    if (data.usage?.prompt_tokens !== undefined) usage = { input: data.usage.prompt_tokens, output: data.usage.completion_tokens };
    if (type === 'error' || type === 'response.failed') error = data.error?.message || data.response?.error?.message || type;
  }
  const toolCalls = [...tools.values()].map(call => ({ name: call.name, arguments: prettyArguments(call.arguments) }));
  return { answer: answer.join(''), thinking: thinking.join(''), toolCalls, usage, error };
}

function fromJson(json) {
  if (!json || typeof json !== 'object') return { answer: '', thinking: '', toolCalls: [], usage: null, error: '' };
  const error = typeof json.error === 'object' && json.error ? json.error.message || '' : '';
  let answer = '';
  let thinking = '';
  let toolCalls = [];
  if (Array.isArray(json.content)) {
    answer = json.content.filter(block => block?.type === 'text').map(block => block.text).join('\n\n');
    thinking = json.content.filter(block => block?.type === 'thinking').map(block => block.thinking).join('\n\n');
    toolCalls = json.content.filter(block => block?.type === 'tool_use').map(block => ({ name: block.name, arguments: prettyArguments(block.input) }));
  } else if (Array.isArray(json.output)) {
    answer = json.output.filter(item => item?.type === 'message').map(item => textOf(item.content)).join('\n\n');
    toolCalls = json.output.filter(item => item?.type === 'function_call').map(item => ({ name: item.name, arguments: prettyArguments(item.arguments) }));
  } else if (Array.isArray(json.choices)) {
    answer = json.choices[0]?.message?.content || '';
    toolCalls = (json.choices[0]?.message?.tool_calls || []).map(call => ({ name: call.function?.name, arguments: prettyArguments(call.function?.arguments) }));
  }
  const raw = json.usage;
  const usage = raw ? { input: raw.input_tokens ?? raw.prompt_tokens, output: raw.output_tokens ?? raw.completion_tokens } : null;
  return { answer, thinking, toolCalls, usage, error };
}

// Phản hồi proxy đã trả cho client (trace.response) -> { kind, events, json, answer, thinking, usage, error }.
export function readResponse(response) {
  if (!response?.body) return { kind: 'empty', events: [], answer: '', thinking: '', toolCalls: [], usage: null, error: '' };
  if (response.content_type?.startsWith('text/event-stream')) {
    const events = parseSse(response.body);
    return { kind: 'sse', events, ...fromEvents(events) };
  }
  const json = parseJson(response.body);
  if (json !== undefined) return { kind: 'json', events: [], json, ...fromJson(json) };
  return { kind: 'text', events: [], answer: '', thinking: '', toolCalls: [], usage: null, error: '' };
}

const FILE_TYPES = new Set(['image', 'document', 'input_image', 'input_file', 'input_audio', 'image_url', 'file']);
const THINKING_TYPES = new Set(['thinking', 'redacted_thinking', 'reasoning']);

function partsOf(content) {
  if (typeof content === 'string') return [{ kind: 'text', text: content }];
  if (!Array.isArray(content)) return content == null ? [] : [{ kind: 'other', text: JSON.stringify(content, null, 2) }];
  return content.map(block => {
    if (typeof block === 'string') return { kind: 'text', text: block };
    const type = block?.type;
    if (typeof block?.text === 'string' && ['text', 'input_text', 'output_text'].includes(type)) return { kind: 'text', text: block.text };
    if (FILE_TYPES.has(type)) return { kind: 'file', text: block.filename || block.source?.media_type || type };
    if (THINKING_TYPES.has(type)) return { kind: 'thinking', text: '' };
    if (type === 'tool_use' || type === 'server_tool_use') return { kind: 'tool_call', name: block.name, text: prettyArguments(block.input) };
    if (type === 'tool_result' || type?.endsWith('_tool_result')) {
      return { kind: 'tool_result', name: block.tool_use_id, error: Boolean(block.is_error),
        text: typeof block.content === 'string' ? block.content : textOf(block.content) || JSON.stringify(block.content ?? '', null, 2) };
    }
    return { kind: 'other', text: JSON.stringify(block, null, 2) };
  });
}

// Body request (đã che) -> [{ role, parts }]: system / instructions trước, rồi messages hoặc input.
export function conversationOf(body) {
  if (!body || typeof body !== 'object') return [];
  // raw: đúng phần JSON của body mà lượt này đến từ (chế độ xem JSON).
  const turns = [];
  if (body.system) turns.push({ role: 'system', parts: partsOf(body.system), raw: { system: body.system } });
  if (typeof body.instructions === 'string' && body.instructions) {
    turns.push({ role: 'system', parts: partsOf(body.instructions), raw: { instructions: body.instructions } });
  }
  const items = typeof body.input === 'string' ? [{ role: 'user', content: body.input }]
    : Array.isArray(body.messages) ? body.messages : Array.isArray(body.input) ? body.input : [];
  for (const item of items) {
    if (!item || typeof item !== 'object') continue;
    const raw = typeof body.input === 'string' ? { input: body.input } : item;
    if (item.role === 'tool') { // Chat Completions: kết quả công cụ
      turns.push({ role: 'tool', raw, parts: [{ kind: 'tool_result', name: item.tool_call_id,
        text: typeof item.content === 'string' ? item.content : textOf(item.content) }] });
    } else if (item.role) {
      const parts = partsOf(item.content);
      for (const call of item.tool_calls || []) {
        parts.push({ kind: 'tool_call', name: call.function?.name, text: prettyArguments(call.function?.arguments) });
      }
      turns.push({ role: ['developer', 'system'].includes(item.role) ? 'system' : item.role, parts, raw });
    } else if (item.type === 'function_call' || item.type === 'custom_tool_call') { // Responses
      turns.push({ role: 'assistant', raw, parts: [{ kind: 'tool_call', name: item.name, text: prettyArguments(item.arguments ?? item.input) }] });
    } else if (item.type === 'function_call_output' || item.type === 'custom_tool_call_output') {
      turns.push({ role: 'tool', raw, parts: [{ kind: 'tool_result', name: item.call_id,
        text: typeof item.output === 'string' ? item.output : JSON.stringify(item.output, null, 2) }] });
    } else {
      turns.push({ role: item.type || 'item', raw, parts: THINKING_TYPES.has(item.type) ? [{ kind: 'thinking', text: '' }]
        : [{ kind: 'other', text: JSON.stringify(item, null, 2) }] });
    }
  }
  return turns;
}

// Plugin rehype cho react-markdown: tô placeholder trong cây HTML đã dựng từ markdown, giống chế độ plain.
export function rehypePlaceholders({ methods = {} } = {}) {
  const mark = part => ({ type: 'element', tagName: 'mark', children: [{ type: 'text', value: part.text }],
    properties: { className: ['ph', `ph--${methods[part.text] || 'other'}`], title: part.label } });
  const visit = node => {
    if (!node.children) return;
    node.children = node.children.flatMap(child => {
      if (child.type !== 'text') {
        visit(child);
        return [child];
      }
      const parts = splitPlaceholders(child.value);
      if (!parts.some(part => part.label)) return [child];
      return parts.map(part => part.label ? mark(part) : { type: 'text', value: part.text });
    });
  };
  return tree => visit(tree);
}

// Placeholder -> phương pháp đã phát hiện ra nó (để tô màu trong body / hội thoại).
export function methodByPlaceholder(findings = []) {
  const map = {};
  for (const finding of findings) {
    if (finding.placeholder && !map[finding.placeholder]) map[finding.placeholder] = finding.method;
  }
  return map;
}

export function prettyBody(text) {
  const json = parseJson(text);
  return json === undefined ? text || '' : JSON.stringify(json, null, 2);
}

export function formatDuration(ms) {
  if (ms == null) return '—';
  if (ms < 10) return `${Number(ms.toFixed(1))} ms`;
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)} s`;
}

// Vạch trục y: bắt đầu từ 0, bước 1 / 2 / 5 × 10^n (tối thiểu 1 vì đều là số đếm), đỉnh phủ được giá trị lớn nhất.
export function niceTicks(max, count = 4) {
  if (!(max > 0)) return [0, 1];
  const raw = max / count;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = Math.max(1, [1, 2, 5, 10].map(factor => factor * magnitude).find(value => value >= raw));
  const ticks = [];
  for (let value = 0; value < max + step; value += step) ticks.push(value);
  return ticks.length > 1 ? ticks : [0, step];
}

// Nhãn cho một khoảng (bucket) của biểu đồ theo thời gian, theo giờ máy người xem.
export function bucketLabel(ms, seconds, spansDays, language) {
  const date = new Date(ms);
  const day = { day: '2-digit', month: '2-digit' };
  const time = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
  if (seconds >= 86400) return date.toLocaleDateString(language, day);
  return date.toLocaleString(language, spansDays ? { ...day, ...time } : time);
}

export function bucketRange(ms, seconds, language) {
  const end = new Date(ms + seconds * 1000);
  const start = new Date(ms);
  const day = { day: '2-digit', month: '2-digit' };
  const time = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
  if (seconds >= 86400) {
    return seconds === 86400 ? start.toLocaleDateString(language, { ...day, year: 'numeric' })
      : `${start.toLocaleDateString(language, day)} – ${new Date(end - 1).toLocaleDateString(language, day)}`;
  }
  return `${start.toLocaleString(language, { ...day, ...time })} – ${end.toLocaleTimeString(language, time)}`;
}

// Công cụ khai báo trong body request (Messages, Chat Completions, Responses) -> [{ name, type, description, schema }].
export function toolsOf(body) {
  if (!Array.isArray(body?.tools)) return [];
  return body.tools.filter(tool => tool && typeof tool === 'object').map(tool => {
    const fn = tool.function && typeof tool.function === 'object' ? tool.function : tool;
    return {
      name: fn.name || tool.type || '?',
      type: tool.type && tool.type !== 'function' && tool.type !== 'custom' ? tool.type : null,
      description: fn.description || '',
      schema: fn.input_schema ?? fn.parameters ?? fn.format ?? null,
    };
  });
}

// ---- So sánh hai request liên tiếp (diff có cấu trúc, như claude-tap) ----

// Chữ Hán / kana tách từng ký tự (tiếng Nhật không có dấu cách), chữ Latin / Việt theo từ, khoảng trắng riêng.
const TOKEN = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]|[\p{L}\p{M}\p{N}_]+|\s+|[^\s]/gu;
const MAX_CELLS = 250000;

function merge(parts) {
  const out = [];
  for (const part of parts) {
    if (!part.text) continue;
    const last = out[out.length - 1];
    if (last && last.type === part.type) last.text += part.text;
    else out.push({ ...part });
  }
  return out;
}

// Diff chữ: [{ type: 'same' | 'add' | 'del', text }]. Bỏ phần đầu / cuối giống nhau rồi LCS trên phần giữa;
// phần giữa quá lớn thì coi như thay cả khối.
export function diffText(before = '', after = '') {
  if (before === after) return before ? [{ type: 'same', text: before }] : [];
  const a = before.match(TOKEN) || [];
  const b = after.match(TOKEN) || [];
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }
  const head = { type: 'same', text: a.slice(0, start).join('') };
  const tail = { type: 'same', text: a.slice(endA).join('') };
  const midA = a.slice(start, endA);
  const midB = b.slice(start, endB);
  let middle;
  if (midA.length * midB.length > MAX_CELLS) {
    middle = [{ type: 'del', text: midA.join('') }, { type: 'add', text: midB.join('') }];
  } else {
    const n = midA.length;
    const m = midB.length;
    const table = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        table[i][j] = midA[i] === midB[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
      }
    }
    middle = [];
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (midA[i] === midB[j]) { middle.push({ type: 'same', text: midA[i] }); i++; j++; }
      else if (table[i + 1][j] >= table[i][j + 1]) middle.push({ type: 'del', text: midA[i++] });
      else middle.push({ type: 'add', text: midB[j++] });
    }
    while (i < n) middle.push({ type: 'del', text: midA[i++] });
    while (j < m) middle.push({ type: 'add', text: midB[j++] });
  }
  return merge([head, ...middle, tail]);
}

function turnText(turn) {
  return turn.parts.map(part => part.kind === 'text' ? part.text
    : `[${part.kind}${part.name ? ` ${part.name}` : ''}]${part.text ? `\n${part.text}` : ''}`).join('\n\n');
}

const MESSAGE_KEYS = new Set(['messages', 'system', 'input', 'instructions', 'tools', 'prompt']);

// Hai body request (đã che) -> những gì đã đổi: tham số, system prompt, tin nhắn (giống nhau ở đầu / cuối,
// sửa, bỏ, thêm) và công cụ.
export function structuralDiff(before, after) {
  const params = [];
  for (const key of new Set([...Object.keys(before || {}), ...Object.keys(after || {})])) {
    if (MESSAGE_KEYS.has(key)) continue;
    const a = JSON.stringify(before?.[key]);
    const b = JSON.stringify(after?.[key]);
    if (a !== b) params.push({ key, before: before?.[key], after: after?.[key] });
  }
  const split = body => {
    const turns = conversationOf(body);
    return {
      system: turns.filter(turn => turn.role === 'system').map(turnText).join('\n\n'),
      messages: turns.filter(turn => turn.role !== 'system').map(turn => ({ role: turn.role, text: turnText(turn) })),
    };
  };
  const a = split(before);
  const b = split(after);
  const same = (x, y) => x.role === y.role && x.text === y.text;
  let prefix = 0;
  while (prefix < a.messages.length && prefix < b.messages.length && same(a.messages[prefix], b.messages[prefix])) prefix++;
  let suffix = 0;
  while (suffix < a.messages.length - prefix && suffix < b.messages.length - prefix
    && same(a.messages[a.messages.length - 1 - suffix], b.messages[b.messages.length - 1 - suffix])) suffix++;
  const midA = a.messages.slice(prefix, a.messages.length - suffix);
  const midB = b.messages.slice(prefix, b.messages.length - suffix);
  const changes = [];
  const paired = Math.min(midA.length, midB.length);
  let i = 0;
  for (; i < paired && midA[i].role === midB[i].role; i++) {
    changes.push({ type: 'changed', role: midB[i].role, index: prefix + i, parts: diffText(midA[i].text, midB[i].text) });
  }
  midA.slice(i).forEach((message, offset) => changes.push({ type: 'removed', role: message.role, index: prefix + i + offset, text: message.text }));
  midB.slice(i).forEach((message, offset) => changes.push({ type: 'added', role: message.role, index: prefix + i + offset, text: message.text }));
  const toolsA = new Map(toolsOf(before).map(tool => [tool.name, JSON.stringify(tool)]));
  const toolsB = new Map(toolsOf(after).map(tool => [tool.name, JSON.stringify(tool)]));
  return {
    params,
    system: { changed: a.system !== b.system, parts: diffText(a.system, b.system) },
    messages: { before: a.messages.length, after: b.messages.length, prefix, suffix, changes },
    tools: {
      added: [...toolsB.keys()].filter(name => !toolsA.has(name)),
      removed: [...toolsA.keys()].filter(name => !toolsB.has(name)),
      changed: [...toolsB.keys()].filter(name => toolsA.has(name) && toolsA.get(name) !== toolsB.get(name)),
      total: toolsB.size,
    },
  };
}

// ---- Sao chép / tải về ----

const SKIP_HEADERS = new Set(['host', 'content-length', 'connection', 'accept-encoding', 'transfer-encoding', 'cookie', 'x-auth-user']);
const quote = text => `'${String(text).replace(/'/g, `'\\''`)}'`;

// Lệnh cURL gửi lại đúng request đã lên provider (body đã che). Key không có trong trace: thay bằng biến
// môi trường ($ANTHROPIC_API_KEY / $OPENAI_API_KEY); request không tới provider thì gửi lại proxy ($PROXY_URL).
export function curlOf(trace) {
  const request = trace?.request || {};
  const upstream = Boolean(request.upstream_url);
  const url = upstream ? request.upstream_url : `$PROXY_URL${request.url || trace?.path || ''}`;
  const secret = upstream ? (trace.provider === 'openai' ? '$OPENAI_API_KEY' : '$ANTHROPIC_API_KEY') : '$DEVICE_TOKEN';
  const lines = [`curl -X ${request.method || trace?.method || 'POST'} ${upstream ? quote(url) : `"${url}"`}`];
  for (const [name, value] of (upstream ? request.upstream_headers : request.headers) || []) {
    if (SKIP_HEADERS.has(name.toLowerCase())) continue;
    if (String(value).includes('***')) {
      const scheme = String(value).replace('***', '').trim();
      lines.push(`-H "${name}: ${scheme ? `${scheme} ` : ''}${secret}"`);
    } else {
      lines.push(`-H ${quote(`${name}: ${value}`)}`);
    }
  }
  if (request.body != null) lines.push(`--data-binary ${quote(request.body)}`);
  return lines.join(' \\\n  ');
}

export function download(name, text, type = 'application/json') {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = Object.assign(document.createElement('a'), { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
