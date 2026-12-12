import { useRef, useState } from 'react';
import { FixedButton, useAdmin } from './ui.jsx';
import { Icon } from './icons.jsx';
import { SERVICE_NAME, RESULT, BLOCKED_BY, TR_ACTIONS, appName, num, localTime, duration, hostPath, pretty, parseJson, fieldText, parseSse, readResponse, toolsOf, conversationOf, PART_LABELS, PLACEHOLDER } from './traceData.js';

// Enter / Space kích hoạt phần tử bấm được không phải <button> (dòng bảng, mark role="button").
export const onActivateKey = (callback) => (event) => {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    callback(event);
  }
};

// Placeholder [LOẠI_n] trong chữ: mark có màu theo service. onPick (nếu có) biến mark thành nút bấm được.
export function highlighted(text, services = {}, onPick = null) {
  const nodes = [];
  const source = String(text ?? '');
  const clickable = Boolean(onPick);
  let last = 0;
  for (const match of source.matchAll(PLACEHOLDER)) {
    if (match.index > last) nodes.push(source.slice(last, match.index));
    const ph = match[0];
    const service = services[ph];
    nodes.push(<mark key={match.index} className={`ph ph-${service || 'other'}${clickable ? ' ph-link' : ''}`} data-ph={ph}
      title={`${match[1]} · ${SERVICE_NAME[service] || '?'}${clickable ? ' · bấm để xem giá trị phát hiện' : ''}`}
      tabIndex={clickable ? 0 : null} role={clickable ? 'button' : null} onClick={clickable ? () => onPick(ph) : null}
      onKeyDown={clickable ? onActivateKey(() => onPick(ph)) : null}>{ph}</mark>);
    last = match.index + ph.length;
  }
  if (last < source.length) nodes.push(source.slice(last));
  return nodes;
}

export function useCopy() {
  const { flash } = useAdmin();
  return async (text, what) => {
    try {
      await navigator.clipboard.writeText(text);
      flash(`Đã sao chép ${what}.`);
    } catch {
      flash('Trình duyệt không cho sao chép.', true);
    }
  };
}

export function download(name, text, type = 'application/json') {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const statusText = (span) => span.status === 'error' ? 'Lỗi / bị chặn' : span.status === 'ok' ? 'Thành công' : span.status || 'Không rõ';
export const tokenText = (value) => (value == null ? '— token' : `${num(value)} token`);

// withStatus = false: bảng Traces có cột Status riêng nên badge chỉ ghi kết quả.
// Khoá kết quả của một dòng / trace (passed, filtered, blocked, error, cancelled): badge Kết quả và chip Status cùng màu.
export const resultKey = (row) => row.result || (row.action === 'rejected' ? 'blocked' : 'passed');
export function resultBadge(row, { withStatus = true } = {}) {
  const key = resultKey(row);
  const item = RESULT[key] || { label: key, icon: '' };
  const status = withStatus ? row.status ?? '' : '';
  return <span className={`badge r-${key}`} title={`${TR_ACTIONS[row.action] || row.action || ''} ${status}`.trim()}>
    <span className="r-icon" aria-hidden="true">{item.icon}</span>{`${item.label} ${status}`.trim()}</span>;
}

export function serviceChip(service, extra = '') {
  return <span key={service} className={`chip s-${service}`}>{`${SERVICE_NAME[service] || service}${extra}`}</span>;
}

export function kv(pairs) {
  return <dl className="kv">{pairs.filter(([, v]) => v !== undefined).flatMap(([k, v]) => [
    <dt key={`${k}-0`}>{k}</dt>,
    <dd key={`${k}-1`}>{v === null || v === '' ? '—' : v}</dd>,
  ])}</dl>;
}

// Trạng thái body request: bị chặn (chưa gửi provider), pass / WebSocket (không lưu), không có body.
export const passNote = (note) => /^(pass|handshake)/i.test(note || '');
export function requestNote(note) {
  if (note === 'unsent') return 'Body chưa gửi provider: request bị chặn ở proxy.';
  if (passNote(note)) return `Không lưu body (${note}).`;
  return note;
}

// Response: trạng thái không có body, phân biệt bị chặn với pass / handshake. null = có body để hiện.
export function responseState(t) {
  const response = t.response;
  if (t.action === 'rejected') return 'Proxy đã chặn, không gửi provider.';
  if (!response || !response.body) {
    if (passNote(t.request?.body_note)) return 'Không lưu body phản hồi: endpoint pass hoặc kết nối WebSocket chỉ ghi metadata.';
    return response ? 'Response không có body.' : 'Không có phản hồi được ghi.';
  }
  return null;
}

// JSON thụt lề có tối đa một khoá trên mỗi dòng. Giữ nguyên text và các placeholder bấm được.
function codeLine(line, json, services, onPick) {
  const render = text => services ? highlighted(text, services, onPick) : text;
  if (!json) return render(line);
  const key = line.match(/^\s*"(?:[^"\\]|\\.)*": /)?.[0];
  const value = key ? line.slice(key.length) : line;
  const type = /^\s*"/.test(value) ? 'jt-string' : /^\s*(?:-?\d|true|false|null)/.test(value) ? 'jt-number' : '';
  return <>{key && <span className="jt-key">{render(key)}</span>}<span className={type}>{render(value)}</span></>;
}

// Khối code có số dòng bên trái và nút sao chép. Placeholder tô màu (và bấm được nếu có onPick).
export function NumberedCode({ text, services, onPick, json = false, label = 'nội dung' }) {
  const copy = useCopy();
  const source = String(text ?? '');
  return <div className="code-box">
    <FixedButton className="ghost icon code-copy" aria-label={`Sao chép ${label}`} title="Sao chép" onClick={() => copy(source, label)}>
      <Icon name="copy" size={16} /></FixedButton>
    <pre className="code numbered"><code>{source.split('\n').map((line, i) => <span key={i} className="code-line">
      <span className="ln" aria-hidden="true">{i + 1}</span><span className="lc">{codeLine(line, json, services, onPick)}</span></span>)}</code></pre>
  </div>;
}

// Đưa một placeholder vào tầm nhìn: mở các details chứa nó, tô nhấp nháy rồi cuộn tới.
const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
function pulse(node) {
  node.classList.remove('pulse');
  void node.offsetWidth;
  node.classList.add('pulse');
}
function openAncestors(node, stop) {
  for (let up = node.parentElement; up && up !== stop; up = up.parentElement) if (up.tagName === 'DETAILS') up.open = true;
}
// Che dữ liệu -> Chi tiết: mở đúng phát hiện chứa placeholder rồi cuộn tới.
export function revealEntity(root, ph) {
  const items = [...(root?.querySelectorAll('.entity') || [])].filter(item => item.dataset.ph === ph);
  if (!items.length) return;
  items.forEach(item => { item.open = true; pulse(item); });
  openAncestors(items[0], root);
  items[0].scrollIntoView({ block: 'nearest', behavior: reduced() ? 'instant' : 'smooth' });
}
// Chi tiết -> tab Request: cuộn tới placeholder trong body đã che.
export function revealBody(root, ph) {
  const marks = [...(root?.querySelectorAll('mark.ph') || [])].filter(mark => mark.dataset.ph === ph);
  if (!marks.length) return;
  marks.forEach(pulse);
  for (const mark of marks) openAncestors(mark, root);
  marks[0].scrollIntoView({ block: 'center', behavior: reduced() ? 'instant' : 'smooth' });
}

const ROLE_ICONS = { user: 'person', assistant: 'assistant', tool: 'terminal', system: 'settings' };
const ROLE_LABELS = { system: 'System', user: 'User', assistant: 'Assistant', tool: 'Tool' };

// Một lượt hội thoại: chữ (placeholder tô màu), tool call và kết quả tool dạng JSON có số dòng.
export function TurnCard({ turn, methods, onPick }) {
  return <div className={`turn role-${turn.role}`}>
    <div className="turn-role"><Icon name={ROLE_ICONS[turn.role] || 'trace'} size={16} />{ROLE_LABELS[turn.role] || turn.role}</div>
    {turn.parts.map((part, i) => {
      if (part.kind === 'text') return <div key={i} className="turn-text">{highlighted(part.text, methods, onPick)}</div>;
      if (part.kind === 'tool_call') return <div key={i} className="turn-part">
        <div className="turn-note">Assistant dùng <code>{`ƒ ${part.name || '?'}`}</code></div>
        <NumberedCode json text={part.text} services={methods} onPick={onPick} label="tham số tool" /></div>;
      if (part.kind === 'tool_result') return <div key={i} className="turn-part">
        <div className="turn-note">Tool được gọi trong <code>{part.name || '?'}</code></div>
        <NumberedCode text={part.text} services={methods} onPick={onPick} label="kết quả tool" /></div>;
      if (part.kind === 'thinking') return <details key={i} className="turn-part"><summary>Suy luận</summary>
        <div className="turn-text">{part.text}</div></details>;
      return <div key={i} className="turn-part"><div className="turn-note">{PART_LABELS[part.kind] || part.kind}</div>
        {part.text && <NumberedCode text={part.text} services={methods} onPick={onPick} label="nội dung" />}</div>;
    })}
  </div>;
}

// Hội thoại (trong tab Tóm tắt; tab Chat đã bỏ vì proxy bắt mọi traffic): Inputs có nút "Hiện các lượt trước", Output có token và lượt Assistant.
export function ChatView({ t, methods, onPick }) {
  const [past, setPast] = useState(false);
  const request = t.request || {};
  const hasBody = request.body !== null && request.body !== undefined;
  const turns = conversationOf(t.body);
  const system = turns.filter(turn => turn.role === 'system');
  const messages = turns.filter(turn => turn.role !== 'system');
  const lastUser = messages.map(turn => turn.role).lastIndexOf('user');
  const hidden = past || lastUser < 1 ? 0 : lastUser;  // các lượt trước lượt user cuối
  const response = readResponse(t.response);
  const state = responseState(t);
  const note = request.body_note;
  return <div className="chat">
    <section className="chat-block" aria-label="Inputs">
      <div className="chat-head"><h4>Inputs</h4><span className="token-badge">{tokenText(t.input_tokens)}</span></div>
      {!hasBody ? <p className="muted">{note ? requestNote(note) : 'Request không có body.'}</p> : <>
        {note === 'unsent' && <p className="warn-text">{requestNote(note)}</p>}
        {note && note !== 'unsent' && <p className="muted small">Ghi chú: {requestNote(note)}</p>}
        {request.body_truncated && <p className="warn-text">Body dài, chỉ lưu phần đầu.</p>}
        {!turns.length ? <NumberedCode text={request.body} services={methods} onPick={onPick} label="body request" /> : <>
          {hidden > 0 && <button type="button" className="link-btn chat-past" onClick={() => setPast(true)}>
            <Icon name="up" size={16} /> Hiện các lượt trước ({num(hidden)})</button>}
          {past && lastUser >= 1 && <button type="button" className="link-btn chat-past" onClick={() => setPast(false)}>
            <Icon name="down" size={16} /> Ẩn các lượt trước</button>}
          {system.length > 0 && <details className="chat-system"><summary>System prompt</summary>
            {system.map((turn, i) => <TurnCard key={i} turn={turn} methods={methods} onPick={onPick} />)}</details>}
          {messages.slice(hidden).map((turn, i) => <TurnCard key={i + hidden} turn={turn} methods={methods} onPick={onPick} />)}
        </>}
      </>}
    </section>
    <section className="chat-block" aria-label="Output">
      <div className="chat-head"><h4>Output</h4><span className="token-badge">{tokenText(t.output_tokens)}</span></div>
      {state ? <p className={t.action === 'rejected' ? 'block-text' : 'muted'}>{state}</p> : <>
        {response.error && <p className="error" role="alert">Lỗi: {response.error}</p>}
        {response.thinking && <details className="turn-part"><summary>Suy luận</summary><div className="turn-text">{response.thinking}</div></details>}
        {response.answer && <TurnCard turn={{ role: 'assistant', parts: [{ kind: 'text', text: response.answer }] }} methods={methods} />}
        {response.tools.map((call, i) => <div key={i} className="turn-part">
          <div className="turn-note">Assistant dùng <code>{`ƒ ${call.name || '?'}`}</code></div>
          <NumberedCode json text={call.args} label="tham số tool" /></div>)}
        {!response.answer && !response.tools.length && !response.thinking && !response.error && <NumberedCode text={response.kind === 'sse' ? t.response.body : pretty(parseJson(t.response.body) ?? t.response.body)} label="response" />}
      </>}
    </section>
  </div>;
}

function PrettyRequest({ t, methods, onPick }) {
  const turns = conversationOf(t.body);
  const system = turns.filter(turn => turn.role === 'system');
  const messages = turns.filter(turn => turn.role !== 'system');
  const tools = toolsOf(t.body);
  const parameters = t.body && typeof t.body === 'object' && !Array.isArray(t.body)
    ? Object.fromEntries(Object.entries(t.body).filter(([key]) => !['system', 'instructions', 'messages', 'input', 'tools'].includes(key))) : {};
  if (!turns.length) return <NumberedCode json={t.body !== undefined} text={t.body === undefined ? t.request.body : pretty(t.body)}
    services={methods} onPick={onPick} label="body request" />;
  return <>
    {system.length > 0 && <details className="payload-section" open><summary>System prompt</summary>
      {system.map((turn, i) => <TurnCard key={i} turn={turn} methods={methods} onPick={onPick} />)}</details>}
    {messages.map((turn, i) => <TurnCard key={i} turn={turn} methods={methods} onPick={onPick} />)}
    {tools.length > 0 && <details className="payload-section"><summary>Tools · {tools.length}</summary>
      {tools.map((tool, i) => <details key={i} className="tool"><summary><b>{tool.name}</b>{tool.type ? <span className="keys">{` (${tool.type})`}</span> : null}</summary>
        {tool.description ? <p className="tool-desc">{highlighted(tool.description, methods)}</p> : null}
        {tool.schema ? <NumberedCode json text={pretty(tool.schema)} label="schema tool" /> : <p className="muted">Không có schema.</p>}</details>)}</details>}
    {Object.keys(parameters).length > 0 && <details className="payload-section"><summary>Parameters</summary>
      <NumberedCode json text={pretty(parameters)} label="parameters" /></details>}
  </>;
}

function PrettyResponse({ response, methods }) {
  const read = readResponse(response);
  return <>
    {read.error && <p className="error" role="alert">Lỗi: {read.error}</p>}
    {read.thinking && <details className="payload-section"><summary>Suy luận</summary><div className="turn-text">{highlighted(read.thinking, methods)}</div></details>}
    {read.answer && <TurnCard turn={{ role: 'assistant', parts: [{ kind: 'text', text: read.answer }] }} methods={methods} />}
    {read.tools.map((call, index) => <details key={index} className="payload-section tool-call" open>
      <summary>Gọi tool: <code>{call.name || '?'}</code></summary><NumberedCode json text={call.args} services={methods} label="tham số tool" /></details>)}
    {!read.answer && !read.tools.length && !read.thinking && !read.error &&
      <NumberedCode json text={pretty(parseJson(response.body) ?? response.body)} services={methods} label="response" />}
  </>;
}

export function ViewSwitch({ label, options, value, onChange }) {
  return <div className="mini-toggle" role="group" aria-label={label}>
    {options.map(mode => <button key={mode} type="button" aria-pressed={value === mode}
      onClick={() => onChange(mode)}>{mode}</button>)}
  </div>;
}

function PayloadSection({ title, count, controls, children }) {
  const [open, setOpen] = useState(true);
  return <section className="io-section" aria-label={title}>
    <div className="io-head">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name={open ? 'down' : 'next'} size={16} />{title}
        {count != null && <span className="io-count">{count}</span>}
      </button>
      {controls}
    </div>
    {open && <div className="io-content">{children}</div>}
  </section>;
}

// Giữ thứ tự và cả những header trùng tên.
function HttpHeaders({ headers }) {
  return <PayloadSection title="Headers" count={headers.length}>
    {headers.length ? <table className="grid headers"><tbody>{headers.map(([name, value], i) =>
      <tr key={i}><th scope="row" className="mono">{name}</th><td className="mono">{value}</td></tr>)}</tbody></table>
      : <p className="muted">Không có header được ghi.</p>}
  </PayloadSection>;
}

function HttpBody({ side, t, view, onChange, parsed, methods, onPick }) {
  const request = side === 'request';
  const message = t[side] || {};
  const { body, body_note } = message;
  const note = request ? requestNote(body_note) || (!body && 'Request không có body.') : responseState(t);
  const truncated = request ? message.body_truncated : message.truncated;
  const json = view === 'JSON';
  const asText = json && parsed === undefined;
  const controls = body && <ViewSwitch label="Cách xem Body" options={['Plain', 'JSON', 'Pretty']} value={view} onChange={onChange} />;
  return <PayloadSection title="Body" controls={controls}>
    {note && <p className={body_note === 'unsent' ? 'warn-text' : 'muted'}>{note}</p>}
    {truncated && <p className="warn-text">Body dài, chỉ lưu phần đầu.</p>}
    {body && asText && <p className="muted small">Không đọc được JSON. Body được giữ dưới dạng chuỗi.</p>}
    {body && view !== 'Pretty' && <NumberedCode json={json} text={json ? JSON.stringify(asText ? body : parsed, null, 2) : body}
      services={methods} onPick={request ? onPick : null} label={`body ${side}`} />}
    {body && view === 'Pretty' && request && <PrettyRequest t={t} methods={methods} onPick={onPick} />}
    {view === 'Pretty' && !request && !note && <PrettyResponse response={message} methods={methods} />}
  </PayloadSection>;
}

export function HttpMessage({ side, t, view, onChange, methods, onPick }) {
  const copy = useCopy();
  const request = side === 'request';
  const label = request ? 'Request' : 'Response';
  const message = request ? { method: t.method, url: t.path, ...t.request } : t.response;
  const { headers = [], body, ...meta } = message || {};
  const firstLine = request ? [meta.method, meta.url].filter(Boolean).join(' ') : meta.status_line || t.status;
  const info = request ? [t.model, t.input_tokens != null && tokenText(t.input_tokens)]
    : [meta.content_type, meta.size != null && `${num(meta.size)} byte`, t.output_tokens != null && tokenText(t.output_tokens)];
  let parsed;
  if (view === 'JSON' && body) {
    if (meta.content_type?.startsWith('text/event-stream')) {
      const events = parseSse(body);
      if (events.length) parsed = events;
    } else parsed = parseJson(body);
  }

  function copyMessage() {
    if (view === 'JSON') return copy(pretty({ ...meta, headers, body: parsed === undefined ? body : parsed }), label);
    const head = [firstLine, ...headers.map(([name, value]) => `${name}: ${value}`)].join('\n');
    return copy(body == null ? head : `${head}\n\n${body}`, label);
  }

  return <section className="exchange" aria-label={label}>
    {message && <div className="io-line">
      <strong className="mono">{firstLine}</strong>
      <span className="io-meta">{info.filter(Boolean).join(' · ')}</span>
      <FixedButton className="ghost icon" aria-label={`Sao chép ${label}`} onClick={copyMessage}
        title={`Sao chép toàn bộ ${label} (${view === 'JSON' ? 'JSON' : 'Plain'})`}><Icon name="copy" size={16} /></FixedButton>
    </div>}
    <HttpHeaders headers={headers} />
    <HttpBody side={side} t={t} view={view} onChange={onChange} parsed={parsed} methods={methods} onPick={onPick} />
  </section>;
}

export function AttributesView({ span }) {
  if (!span) return <p className="muted">Chưa chọn span.</p>;
  const attrs = Object.entries(span.attributes || {});
  return <>
    <h4>Span · {span.name}</h4>
    {kv([['Trạng thái', statusText(span)], ['Bắt đầu', `+${duration(span.start_ms || 0)}`], ['Thời lượng', duration(span.duration_ms)],
      ['Lỗi', span.error ? <span className="block-text">{span.error}</span> : undefined],
      ...attrs.map(([key, value]) => [key, <span className="mono">{typeof value === 'string' ? value : pretty(value)}</span>])])}
  </>;
}

// Events: SSE events của response (mỗi event thu gọn được) và lỗi của span.
export function EventsView({ t, span }) {
  const read = readResponse(t.response);
  const events = read.kind === 'sse' ? read.events : [];
  return <>
    {span?.error && <p className="error" role="alert">{span.error}</p>}
    {events.length ? <div className="events">{events.map((event, i) => <details key={i} className="event-item">
      <summary className="mono">{`${i + 1}. ${event.event}`}</summary><NumberedCode json text={pretty(event.data)} label="event" /></details>)}</div>
      : <p className="muted">Không có event.</p>}
  </>;
}

// Tab Che dữ liệu: kết quả chung, từng nhãn (mở ra giá trị), Policy và Chi tiết.
const FINDING_ACTIONS = { masked: ['Che', 'mask'], allowed: ['Cho qua', 'pass'], blocked: ['Chặn', 'block'] };
const EXACT_MATCH = { dictionary: 'Khớp bản ghi trong từ điển (không có điểm)', regex: 'Khớp mẫu regex (không có điểm)' };
const FINDING_SOURCES = { text: 'chữ của body', ocr: 'ảnh (OCR)', vlm: 'ảnh (VLM)' };

// Một giá trị phát hiện: tiêu đề (nhãn, placeholder, phương pháp, điểm NER), mở ra xem rule, xử lý, vị trí.
function entityItem(f, body, onPickBody, key) {
  const [actionLabel, actionClass] = FINDING_ACTIONS[f.action] || [f.action, 'warn'];
  const hasScore = f.score !== undefined && f.score !== null;
  const ph = f.placeholder;
  const service = f.service || f.method;
  // Mark nằm trong <summary>: chặn sự kiện để bấm không đóng / mở chi tiết.
  const pickBody = event => {
    event.preventDefault();
    event.stopPropagation();
    onPickBody(ph);
  };
  const phMark = () => <mark className={`ph ph-${service} ph-link`} data-ph={ph} title="Bấm để xem trong body" tabIndex={0} role="button"
    onClick={pickBody} onKeyDown={onActivateKey(pickBody)}>{ph}</mark>;
  return <details key={key} className="entity" data-ph={ph || ''}>
    <summary><span className="entity-label">{f.label}</span>{ph ? phMark() : <span className={`badge ${actionClass}`}>{actionLabel}</span>}{serviceChip(service)}
      {hasScore ? <span className="score">{`Điểm: ${Number(f.score).toFixed(2)}`}</span> : null}{f.count > 1 ? <span className="keys">{`× ${num(f.count)}`}</span> : null}</summary>
    {kv([['Nhãn', f.label], ['Placeholder', ph ? phMark() : '— (cho qua, giữ nguyên giá trị)'],
      ['Service', <span>{serviceChip(service)}{f.rule && f.rule !== f.method ? [' ', <code key="rule">{f.rule}</code>] : null}</span>],
      ['Tìm thấy ở', (f.sources || []).map(s => FINDING_SOURCES[s] || s).join(', ') || null],
      ['Xử lý', <span className={`badge ${actionClass}`}>{actionLabel}</span>],
      ['Độ tin cậy', hasScore ? <span className="score">{Number(f.score).toFixed(2)}</span> : EXACT_MATCH[f.method] || null],
      ['Bản ghi', f.record ? <code>{f.record}</code> : undefined], ['Số lần', num(f.count)], ['Vị trí', positions(f, body)]])}
  </details>;
}

function positions(f, body) {
  const fields = f.fields || [];
  if (!fields.length) return null;
  return <div className="positions">{fields.map((path, i) => {
    const text = f.placeholder && body !== undefined ? fieldText(body, path) : undefined;
    const ranges = [];
    if (text !== undefined) {
      for (let at = text.indexOf(f.placeholder); at >= 0 && ranges.length < 10; at = text.indexOf(f.placeholder, at + 1)) {
        ranges.push(`ký tự ${num(at + 1)}–${num(at + f.placeholder.length)}`);
      }
    }
    return <div key={i}><code>{path}</code>{ranges.length ? ` · ${ranges.join(', ')}` : ''}</div>;
  })}</div>;
}

// Kết quả chung của request: đã lọc / bị chặn / qua, kèm số lượng.
// Một badge kết quả (kèm HTTP status), dòng số trung tính và "Chặn bởi" chỉ khi request bị chặn.
export function ResultCard({ t }) {
  const key = t.result || (t.action === 'rejected' ? 'blocked' : 'passed');
  const item = RESULT[key] || { label: key, icon: '' };
  const blocked = t.blocked || [];
  return <div className="box result-card"><h4>Kết quả chung</h4>
    <div className="chips"><span className={`badge r-${key}`}>{`${item.icon} ${item.label}${t.status != null ? ` · HTTP ${t.status}` : ''}`}</span></div>
    <p className="result-counts">{`Đã che ${num(t.masked || 0)} · Cho qua ${num(t.allowed || 0)} · Chặn ${num(blocked.length)}`}</p>
    {key === 'blocked' && t.blocked_by && <p className="result-by">Chặn bởi: <span className="block-text">{BLOCKED_BY[t.blocked_by] || t.blocked_by}</span></p>}
  </div>;
}

// Chi tiết của trace: nhận dạng, token, thời gian, ứng dụng (IP chỉ admin).
export function DetailsCard({ t, isAdmin }) {
  const copy = useCopy();
  const [host, path] = hostPath(t.path);
  return <div className="box details-card"><h4>Chi tiết</h4>
    {kv([
      ['Trace ID', <span className="trace-id-line"><code>{t.id}</code>
        <FixedButton className="ghost icon" aria-label="Sao chép Trace ID" title="Sao chép Trace ID" onClick={() => copy(t.id, 'Trace ID')}><Icon name="copy" size={16} /></FixedButton></span>],
      ['Token', `vào ${num(t.input_tokens)} · ra ${num(t.output_tokens)}${t.cache_read_tokens != null ? ` · cache đọc ${num(t.cache_read_tokens)}` : ''}`],
      ['Thời lượng', duration(t.duration_ms)],
      ['HTTP', t.status != null ? `HTTP ${t.status}` : 'không có HTTP status'],
      ['Thời điểm', localTime(t.ts)],
      ['Ứng dụng', appName(t.client_app)],
      ['IP máy', isAdmin ? (t.client_addr || null) : undefined],
      ['Model', t.model || null],
      ['Đích', `${t.method || ''} ${host}${path}`.trim()],
    ])}
  </div>;
}

function labelGroups(findings) {
  const map = new Map();
  for (const f of findings) {
    if (!map.has(f.label)) map.set(f.label, { label: f.label, count: 0, services: new Set(), items: [] });
    const group = map.get(f.label);
    group.count += f.count || 0;
    group.services.add(f.service || f.method);
    group.items.push(f);
  }
  return [...map.values()];
}

export function MaskingColumn({ t, onJump, isAdmin }) {
  const ref = useRef(null);
  const findings = t.findings || [];
  const spans = t.spans || [];
  const maskSpan = spans.find(s => s.name === 'mask');
  const parser = maskSpan?.attributes?.parser ?? null;
  const pass = !maskSpan && !findings.length && passNote(t.request?.body_note);
  const mode = maskSpan ? 'Che trước khi gửi provider' : t.action === 'rejected' ? 'Chặn, không gửi provider'
    : pass ? 'Không quét (endpoint pass)' : 'Không che (cho qua)';
  const total = findings.reduce((sum, f) => sum + (f.count || 0), 0);
  const openAll = () => ref.current?.querySelectorAll('details').forEach(node => { node.open = true; });
  return <section className="mask-col td-mask" aria-label="Che dữ liệu" ref={ref}>
    <div className="td-col-head">
      <h3>Che dữ liệu</h3>
      <span className="badge mask">{num(total)}</span>
      <span className="spacer" />
      <button type="button" className="link-btn" onClick={openAll}>Mở tất cả</button>
    </div>
    <ResultCard t={t} />
    {pass ? <p className="muted">Không quét: endpoint pass gửi nguyên văn và không lưu body, nên không có giá trị nào được che.</p>
      : findings.length ? labelGroups(findings).map(group => <details key={group.label} className="label-group">
        <summary><span className="entity-label">{group.label}</span>{[...group.services].map(s => serviceChip(s))}<span className="keys">{`× ${num(group.count)}`}</span></summary>
        <div className="label-items">{group.items.map((f, i) => entityItem(f, t.body, onJump, i))}</div>
      </details>) : <p className="muted">Không phát hiện giá trị nào.</p>}
    <div className="box"><h4>Policy</h4>{kv([
      ['Endpoint', t.endpoint ? <code>{t.endpoint}</code> : 'không khớp dòng nào'],
      ['Rule', t.policy ? `r${t.policy.version}${t.policy.endpoints_revision != null ? ` · bảng endpoint lần ${t.policy.endpoints_revision}` : ''}` : (t.policy_version ? `r${t.policy_version}` : null)],
      ['Parser', parser ? <code>{parser}</code> : null],
      ['Chế độ', mode],
      ['Chặn bởi', t.blocked_by ? <span className="block-text">{BLOCKED_BY[t.blocked_by] || t.blocked_by}</span> : undefined],
      ['Tệp chưa quét', t.unscanned_files ? num(t.unscanned_files) : undefined],
    ])}</div>
    <DetailsCard t={t} isAdmin={isAdmin} />
  </section>;
}
