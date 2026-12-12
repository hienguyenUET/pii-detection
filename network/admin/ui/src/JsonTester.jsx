import { useState } from 'react';
import { TextField } from '@mui/material';
import { FixedButton } from './ui.jsx';

// Ô "Thử với JSON mẫu" (docs/design/2026-12-11-json-key-rules.md mục 3.2): admin dán body mẫu, trang tô màu phần rule
// theo khoá sẽ thay / phần parser tính là prompt. Chạy hoàn toàn trong trình duyệt: JSON mẫu không gửi lên server,
// không lưu; component bị bỏ (rời tab, đóng popup, đăng xuất) là mất. Dữ liệu mẫu là không tin cậy: React escape chữ.
const MAX_CHARS = 200_000, MAX_NODES = 3000;

// evaluate(body) -> { mark(path) -> {className, chip, title} | null, summary: ReactNode }. Lỗi (rule / parser đang sửa
// sai) -> Error: hiện thông báo thay cho cây.
export default function JsonTester({ evaluate, example, label = 'JSON mẫu', note }) {
  const [text, setText] = useState('');
  let body, error = '';
  if (text.trim()) {
    if (text.length > MAX_CHARS) error = `JSON mẫu tối đa ${MAX_CHARS.toLocaleString('vi-VN')} ký tự.`;
    else {
      try { body = JSON.parse(text); } catch (e) { error = `JSON không hợp lệ: ${e.message}`; }
      if (!error && (body === null || typeof body !== 'object' || Array.isArray(body))) error = 'Body phải là một JSON object.';
    }
  }
  let result = null;
  if (body && !error) {
    try { result = evaluate(body); } catch (e) { error = e.message; }
  }
  return <div className="json-tester">
    <p className="muted small">Chạy ngay trong trình duyệt: JSON mẫu không gửi lên server, không lưu, mất khi rời trang. {note}</p>
    <TextField label={label} multiline minRows={4} maxRows={12} fullWidth value={text}
      onChange={e => setText(e.target.value)} slotProps={{ htmlInput: { className: 'mono', spellCheck: false, 'aria-label': label } }}
      placeholder='{"messages": [...]}' />
    <div className="json-tester-actions">
      {example && <FixedButton icon="add" onClick={() => setText(JSON.stringify(example, null, 2))}>Dùng ví dụ</FixedButton>}
      <FixedButton className="ghost" icon="close" disabled={!text} onClick={() => setText('')}>Xoá</FixedButton>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {result && <>
      <div className="json-tester-summary" role="status">{result.summary}</div>
      <JsonTree body={body} mark={result.mark} />
    </>}
  </div>;
}

// Cây JSON chỉ đọc, đường dẫn cùng dạng với Python (`a.b[0].c`). Nút được đánh dấu bọc trong khung màu + chip.
function JsonTree({ body, mark }) {
  let count = 0, cut = false;
  const join = (path, key) => path ? `${path}.${key}` : key;
  function node(name, value, path, depth, last) {
    if (++count > MAX_NODES) { cut = true; return null; }
    const m = path ? mark(path) : null;
    const pad = { '--depth': depth };
    const head = name === null ? null : <span className="jt-key">{JSON.stringify(name)}: </span>;
    const comma = last ? '' : ',';
    const chip = m && <span className={`chip jt-chip ${m.chipClass || ''}`} title={m.title || ''}>{m.chip}</span>;
    let inner;
    if (value !== null && typeof value === 'object') {
      const entries = Array.isArray(value) ? value.map((v, i) => [null, v, `${path}[${i}]`]) : Object.entries(value).map(([k, v]) => [k, v, join(path, k)]);
      const [open, close] = Array.isArray(value) ? ['[', ']'] : ['{', '}'];
      inner = !entries.length ? <div className="jt-line" style={pad}>{head}{open}{close}{comma}{chip}</div> : <>
        <div className="jt-line" style={pad}>{head}{open}{chip}</div>
        {entries.map(([k, v, p], i) => node(k, v, p, depth + 1, i === entries.length - 1))}
        <div className="jt-line" style={pad}>{close}{comma}</div>
      </>;
    } else {
      inner = <div className="jt-line" style={pad}>{head}<span className={`jt-value jt-${value === null ? 'null' : typeof value}`}>{JSON.stringify(value)}</span>{comma}{chip}</div>;
    }
    return <div key={path || 'root'} className={m ? `jt-mark ${m.className}` : undefined}>{inner}</div>;
  }
  const tree = node(null, body, '', 0, true);
  return <div className="json-tree mono" aria-label="Kết quả thử">{tree}{cut && <p className="muted small">Chỉ hiện {MAX_NODES.toLocaleString('vi-VN')} nút đầu.</p>}</div>;
}
