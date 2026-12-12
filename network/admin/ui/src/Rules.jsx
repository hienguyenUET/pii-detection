import { useEffect, useState } from 'react';
import { Autocomplete, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, ListItemText, MenuItem, Paper, TextField } from '@mui/material';
import { ActionMenu, clone, FilterSelect, FixedButton, useAdmin } from './ui.jsx';
import { serviceChip } from './TraceViews.jsx';
import JsonTester from './JsonTester.jsx';
import { LABEL, keyHits, keyMatcher, normKey } from './selector.js';

const SOURCES = [['ner', 'NER'], ['ocr', 'OCR'], ['vlm', 'VLM']];
const ALL = 'all';
const sourceKeys = SOURCES.map(([key]) => key);
// Tab con của PII -> phần rule trong bản nháp.
const sections = { keyword: ['dictionary', 'terms', 'Keyword'], regex: ['regex', 'patterns', 'Regex'], keys: ['keys', 'rules', 'Khoá JSON'] };
// Rule theo khoá JSON (docs/design/2026-12-11-json-key-rules.md): hành động và giải thích.
const KEY_ACTIONS = [['mask', 'Mask'], ['block', 'Block']];
const KEY_HELP = { mask: 'Che nguyên giá trị của khoá thành placeholder của nhãn, kể cả khi sai định dạng.',
  block: 'Khoá có giá trị (khác rỗng) là chặn cả request, không gửi gì.' };
const MAX_KEY_CHIPS = 6;
// Body mẫu cho ô Thử (nút "Dùng ví dụ"): dữ liệu giả.
const KEY_EXAMPLE = { model: 'demo', messages: [{ role: 'user', content: 'Tra cứu khách hàng giúp tôi' },
  { role: 'assistant', content: [{ type: 'tool_use', id: 'toolu_demo', name: 'crm_lookup', input: { customer: {
    name: 'Trần Thị Bình', cmnd: '123456789', soDienThoai: '0901 234 567', dia_chi: { duong: '1 Lê Lợi', tinh: 'Hà Nội' },
    ghi_chu: 'Khách VIP' } } }] }] };
// Hai panel của tab NER / OCR: khoá ngưỡng trong policy.detection, tên, giải thích.
const THRESHOLDS = [
  ['ner_min_score', 'NER', 'Ngưỡng NER', 'Span model NER tìm được (tên người, địa chỉ) có confidence từ ngưỡng này trở lên thì được che. Thấp hơn: che nhiều hơn, dễ che nhầm.'],
  ['ocr_min_score', 'OCR', 'Ngưỡng OCR', 'Vùng chữ OCR đọc từ ảnh có điểm nhận dạng dưới ngưỡng này thì ảnh được chuyển cho VLM đọc lại.']
];
// Hành động của keyword (dictionary.json "action"; thiếu = mask).
const ACTIONS = [['mask', 'Mask'], ['block', 'Block'], ['pass', 'Cho qua']];
const actionOf = (rule) => rule.action || 'mask';
const actionText = (rule) => ACTIONS.find(([key]) => key === actionOf(rule))[1];
const appliesAll = (rule) => !rule.applies_to || rule.applies_to.length === sourceKeys.length;
// Áp dụng hiện bằng chip: All, hoặc chip màu theo service (NER / OCR / VLM).
const scopeChips = (rule) => <span className="chips">{appliesAll(rule) ? <span className="chip scope-all">All</span>
  : SOURCES.filter(([key]) => rule.applies_to.includes(key)).map(([key]) => serviceChip(key))}</span>;

// Keyword / rule theo khoá không có ô tên rule: sinh tên duy nhất trong danh sách (backend bắt buộc rule không trùng).
function newRuleName(rules, prefix = 'keyword') {
  const used = new Set(rules.map(r => r.rule));
  let n = rules.length + 1;
  while (used.has(`${prefix}_${n}`)) n += 1;
  return `${prefix}_${n}`;
}
// Tách chữ gõ / dán thành danh sách khoá: dấu phẩy, chấm phẩy hoặc xuống dòng.
const splitKeys = (text) => text.split(/[,;\n]/).map(k => k.trim()).filter(Boolean);

// Một dropdown nhiều lựa chọn: "All" chọn cả ba lớp; luôn giữ ít nhất một lớp.
function Scope({ value, onChange }) {
  const sources = value.applies_to || sourceKeys;
  const all = sources.length === sourceKeys.length;
  function change(event) {
    const picked = event.target.value;
    if (picked.includes(ALL)) { if (!all) onChange(sourceKeys); return; }
    const next = sourceKeys.filter(key => picked.includes(key));
    if (next.length) onChange(next);
  }
  return <TextField select label="Áp dụng" size="small" fullWidth value={sources} onChange={change}
    slotProps={{ select: { multiple: true, renderValue: () => scopeChips({ applies_to: sources }),
      MenuProps: { slotProps: { paper: { className: 'dropdown-menu' } } } } }}>
    <MenuItem value={ALL}><Checkbox size="small" checked={all} /><ListItemText primary="All" /></MenuItem>
    {SOURCES.map(([key, label]) => <MenuItem key={key} value={key}>
      <Checkbox size="small" checked={sources.includes(key)} /><ListItemText primary={label} />
    </MenuItem>)}
  </TextField>;
}

// Mỗi thao tác sửa rule (Áp dụng trong popup, Bật/Tắt, Xoá) gửi ngay: server tạo một bản sửa và kích hoạt,
// proxy dùng trong vài giây. Riêng ngưỡng NER / OCR: mỗi panel có Lưu / Huỷ, chỉ gửi khi bấm Lưu (hoặc Enter).
// Rule tên người không có tab: vẫn chạy ở backend (names.json), sửa bằng file + import.
export default function Rules({ active, view }) {
  const { api, flash, isAdmin } = useAdmin();
  const [data, setData] = useState(null), [revision, setRevision] = useState(null);
  const [editor, setEditor] = useState(null), [saving, setSaving] = useState(false);
  // Danh sách khoá kỹ thuật của server (cho kiểm tra khoá và ô Thử), ô tìm của bảng Khoá JSON, chữ đang gõ ở ô Khoá.
  const [keyMeta, setKeyMeta] = useState(null), [keyFilter, setKeyFilter] = useState(''), [keyInput, setKeyInput] = useState('');
  // Ô ngưỡng đang sửa (chưa lưu): {ner_min_score: '0.6'}; Lưu / Enter mới gửi, Huỷ bỏ phần đang sửa.
  const [typing, setTyping] = useState({});
  async function load() {
    try {
      const result = await api('/api/rules');
      setData({ rules: result.rules, detection: result.detection }); setRevision(result.revision); setTyping({});
      setKeyMeta(result.key_meta);
    } catch (error) { if (error.name !== 'AbortError') flash(error.message, true); }
  }
  useEffect(() => { if (active && isAdmin) load(); }, [active, isAdmin]);
  // Gửi một phần rule đã sửa. Thành công: cập nhật bảng; xung đột (người khác vừa sửa): tải lại. Trả true nếu đã ghi.
  async function commit(part, value, message) {
    setSaving(true);
    try {
      const result = await api('/api/rules', { section: part, value, revision });
      setData(before => {
        const next = clone(before);
        if (part === 'detection') next.detection = value; else next.rules[part] = value;
        return next;
      });
      setRevision(result.revision);
      flash(`${message} Proxy áp dụng trong vài giây (bản sửa r${result.revision}).`);
      return true;
    } catch (error) {
      if (error.name === 'AbortError') return false;
      flash(error.message, true);
      if (error.status === 409) { setEditor(null); await load(); }
      return false;
    } finally { setSaving(false); }
  }
  // Sửa danh sách rule của một phần (dictionary.terms / regex.patterns) rồi gửi.
  function change(section, list, update, message) {
    const value = clone(data.rules[section]);
    update(value[list]);
    return commit(section, value, message);
  }
  function open(section, list, index = null) {
    setKeyInput('');
    if (section === 'keys') {
      const rules = data.rules.keys.rules;
      setEditor({ section, list, index, value: index === null ? { rule: newRuleName(rules, 'key'), label: '', keys: [], action: 'mask', enabled: true, note: '' } : clone(rules[index]) });
      return;
    }
    const value = index === null ? { rule: section === 'regex' ? '' : newRuleName(data.rules[section][list]),
      label: section === 'regex' ? '' : 'KEYWORD', enabled: true, note: '',
      ...(section === 'regex' ? { pattern: '' } : { values: [], action: 'mask' }) } : clone(data.rules[section][list][index]);
    setEditor({ section, list, index, value });
  }
  function update(key, value) { setEditor(before => ({ ...before, value: { ...before.value, [key]: value } })); }
  // Rule theo khoá: danh sách rule nếu Áp dụng popup đang mở (để kiểm tra khoá trùng và cho ô Thử trong popup).
  // withInput: tính cả khoá còn đang gõ trong ô Khoá (lúc Áp dụng), không tính khi đang gõ để khỏi báo lỗi giữa chừng.
  function keyRulesWithEditor(withInput = false) {
    const rules = clone(data.rules.keys.rules);
    const value = { ...editor.value, keys: [...editor.value.keys, ...(withInput ? splitKeys(keyInput) : [])] };
    if (editor.index === null) rules.push(value); else rules[editor.index] = value;
    return { rules, index: editor.index === null ? rules.length - 1 : editor.index };
  }
  function addKeys(text) {
    const keys = splitKeys(text);
    if (!keys.length) return;
    update('keys', [...editor.value.keys, ...keys.filter(k => !editor.value.keys.includes(k))]);
    setKeyInput('');
  }
  async function applyKeyRule() {
    const { rules, index } = keyRulesWithEditor(true);
    const value = rules[index];
    value.label = value.label.trim();
    value.keys = [...new Set(value.keys.map(k => k.trim()).filter(Boolean))];
    if (!LABEL.test(value.label)) { flash('Nhãn phải là CHỮ_HOA (A-Z, 0-9, _), ví dụ PHONE.', true); return; }
    if (!value.keys.length) { flash('Cần ít nhất một khoá.', true); return; }
    const errors = keyMatcher(rules, keyMeta).errors.filter(e => e.rule === index);
    if (errors.length) { flash(`Khoá ${errors[0].key}: ${errors[0].message}`, true); return; }
    if (!value.note) delete value.note;
    const done = await commit('keys', { ...data.rules.keys, rules }, `Đã ${editor.index === null ? 'thêm' : 'sửa'} rule theo khoá ${value.label}.`);
    if (done) { setEditor(null); setKeyInput(''); }
  }
  async function apply(event) {
    event.preventDefault();
    if (editor.section === 'keys') { await applyKeyRule(); return; }
    const value = clone(editor.value);
    value.rule = value.rule.trim(); value.label = value.label.trim();
    // Block / cho qua ẩn ô mask value nhưng backend vẫn cần nhãn (trace, block_labels).
    if (editor.section === 'dictionary' && !value.label) value.label = 'KEYWORD';
    if (value.values) value.values = value.values.map(v => v.trim()).filter(Boolean);
    const what = editor.section === 'regex' ? 'regex' : 'keyword';
    const done = await change(editor.section, editor.list, items => {
      if (editor.index === null) items.push(value); else items[editor.index] = value;
    }, `Đã ${editor.index === null ? 'thêm' : 'sửa'} ${what}.`);
    if (done) setEditor(null);
  }
  // Ngưỡng NER / OCR: panel đã sửa khác giá trị đang chạy thì mới bật Lưu / Huỷ.
  const changed = (key) => key in typing && String(typing[key]).trim() !== String(data.detection[key]);
  const discard = (key) => setTyping(({ [key]: _, ...rest }) => rest);
  // Lưu một panel: giá trị phải từ 0 đến 1 (sai thì báo lỗi, giữ ô để sửa tiếp). Panel kia đang sửa vẫn giữ nguyên.
  async function saveThreshold(key, label) {
    if (!changed(key)) return;
    const text = String(typing[key]).trim(), number = Number(text);
    if (text === '' || !Number.isFinite(number) || number < 0 || number > 1) {
      flash(`${label} phải là số từ 0 đến 1.`, true);
      return;
    }
    if (number === data.detection[key]) { discard(key); return; }
    if (await commit('detection', { ...data.detection, [key]: number }, `Đã đổi ${label} thành ${number}.`)) discard(key);
  }
  if (!isAdmin) return null;  // PiiPage chỉ hiện Version cho viewer
  if (!data) return <p role="status">Đang tải rule…</p>;
  // Nhãn đã dùng ở keyword / regex / rule theo khoá: gợi ý cho ô Nhãn (vẫn gõ được nhãn mới).
  const knownLabels = () => [...new Set([...data.rules.dictionary.terms, ...data.rules.regex.patterns, ...data.rules.keys.rules]
    .map(r => r.label).filter(Boolean))].sort();
  function keyForm() {
    const { rules, index } = keyRulesWithEditor();
    const errors = keyMatcher(rules, keyMeta).errors.filter(e => e.rule === index);
    const errorOf = (key) => errors.find(e => e.key === key);
    const label = editor.value.label;
    return <>
      <Autocomplete freeSolo options={knownLabels()} value={label} inputValue={label}
        onInputChange={(_, value) => update('label', value.toUpperCase())} onChange={(_, value) => update('label', (value || '').toUpperCase())}
        slotProps={{ paper: { className: 'dropdown-menu' } }}
        renderInput={params => <TextField {...params} label="Nhãn" size="small" required
          error={!!label && !LABEL.test(label)}
          helperText={`Chọn nhãn có sẵn hoặc gõ nhãn mới (CHỮ_HOA). Giá trị được che thành [${label || 'NHÃN'}_1], [${label || 'NHÃN'}_2]…`} />} />
      <TextField label="Khoá" size="small" fullWidth value={keyInput}
        onChange={e => {
          const text = e.target.value;
          if (/[,;\n]/.test(text)) addKeys(text); else setKeyInput(text);
        }}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); addKeys(keyInput); } }}
        onPaste={e => { const text = e.clipboardData.getData('text'); if (/[,;\n]/.test(text)) { e.preventDefault(); addKeys(keyInput + text); } }}
        helperText="Gõ một khoá rồi Enter; dán danh sách ngăn bằng dấu phẩy hoặc xuống dòng để thêm nhiều khoá. Khoá chung chung (name, id, content...) phải kèm khoá cha: customer.name." />
      <div className="key-chips" aria-label="Các khoá của rule">
        {editor.value.keys.map(key => {
          const error = errorOf(key);
          return <Chip key={key} size="small" color={error ? 'error' : 'default'} variant="outlined"
            label={<span>{key}<span className="key-norm"> → {key.split('.').map(normKey).join('.') || '∅'}</span></span>}
            title={error ? error.message : 'Dạng so khớp sau chuẩn hoá'}
            onDelete={() => update('keys', editor.value.keys.filter(k => k !== key))} />;
        })}
        {!editor.value.keys.length && <span className="muted small">Chưa có khoá.</span>}
      </div>
      {errors.length > 0 && <p className="error" role="alert">{errors.map(e => `${e.key}: ${e.message}`).join('; ')}</p>}
      <TextField select label="Hành động" size="small" fullWidth value={editor.value.action || 'mask'}
        onChange={e => update('action', e.target.value)} helperText={KEY_HELP[editor.value.action || 'mask']}
        slotProps={{ select: { MenuProps: { slotProps: { paper: { className: 'dropdown-menu' } } } } }}>
        {KEY_ACTIONS.map(([key, text]) => <MenuItem key={key} value={key}>{text}</MenuItem>)}
      </TextField>
      <TextField size="small" label="Ghi chú" value={editor.value.note ?? ''} onChange={e => update('note', e.target.value)} fullWidth multiline />
      <details className="group"><summary>Thử với JSON mẫu (rule đang sửa, chưa Áp dụng)</summary>
        {keyTester(rules.map((r, i) => i === index ? { ...r, enabled: true } : r))}</details>
    </>;
  }
  const field = (key, label, props = {}) => <TextField size="small" label={label} value={editor.value[key] ?? ''}
    onChange={e => update(key, e.target.value)} fullWidth {...props} />;
  const ruleTable = ([section, list, title]) => <Paper className="card endpoint-card" variant="outlined">
    <div className="card-head"><h3>{title}</h3><ActionMenu className="w-wide" disabled={saving} items={[
      { label: `Thêm ${title.toLowerCase()}`, icon: 'add', onClick: () => open(section, list) }
    ]} /></div>
    <div className="table-scroll"><table className="grid rule-grid" aria-label={`Rule ${title}`}><thead><tr>
      {(section === 'regex' ? ['STT', 'Rule / Nhãn', 'Nội dung', 'Áp dụng', 'Trạng thái']
        : ['STT', 'Keyword', 'Hành động', 'Mask value', 'Áp dụng', 'Trạng thái', 'Ghi chú']).map(h => <th key={h} className={h === 'STT' ? 'num' : undefined}>{h}</th>)}
      <th>Thao tác</th>
    </tr></thead><tbody>{data.rules[section][list].map((rule, i) => <tr key={i}>
      <td className="num">{i + 1}</td>
      {section === 'regex' ? <>
        <td><code>{rule.rule}</code><div className="keys">{rule.label}</div></td>
        <td className="rule-content"><code>{rule.pattern}</code>{rule.note && <p className="muted small">{rule.note}</p>}</td>
      </> : <>
        <td className="rule-content"><code>{rule.values.join('\n')}</code></td>
        <td><span className={`badge ${actionOf(rule)}`}>{actionText(rule)}</span></td>
        <td className="rule-mask">{actionOf(rule) === 'mask' ? <code>[{rule.label}_n]</code> : <span className="muted">—</span>}</td>
      </>}
      <td>{scopeChips(rule)}</td><td><span className={`badge ${rule.enabled === false ? 'off' : 'on'}`}>{rule.enabled === false ? 'Tắt' : 'Bật'}</span></td>
      {section !== 'regex' && <td className="rule-note">{rule.note}</td>}
      <td><ActionMenu aria-label={`Thao tác ${title} ${i + 1}`} disabled={saving} items={[
        { label: 'Sửa', icon: 'edit', 'aria-label': `Sửa ${title} ${i + 1}`, onClick: () => open(section, list, i) },
        { label: rule.enabled === false ? 'Bật' : 'Tắt', icon: 'power', 'aria-label': `Bật tắt ${title} ${i + 1}`,
          onClick: () => change(section, list, items => { items[i].enabled = rule.enabled === false; },
            `Đã ${rule.enabled === false ? 'bật' : 'tắt'} ${rule.rule}.`) },
        { label: 'Xoá', icon: 'delete', className: 'danger', 'aria-label': `Xoá ${title} ${i + 1}`, onClick: () => {
          if (confirm(`Xoá rule ${rule.rule}?`)) change(section, list, items => { items.splice(i, 1); }, `Đã xoá ${rule.rule}.`);
        } }
      ]} /></td>
    </tr>)}</tbody></table></div>
  </Paper>;
  // Bảng Khoá JSON: ô tìm khớp nhãn, tên rule hoặc khoá (theo dạng chuẩn hoá: gõ sdt thấy rule che so_dien_thoai...).
  const keyTable = () => {
    const rules = data.rules.keys.rules, q = keyFilter.trim(), nq = normKey(q);
    const shown = rules.map((rule, i) => [rule, i]).filter(([rule]) => !q || rule.label.includes(q.toUpperCase()) || rule.rule.includes(q)
      || (rule.keys || []).some(k => nq && normKey(k).includes(nq)));
    const errors = keyMeta ? keyMatcher(rules, keyMeta).errors : [];
    return <Paper className="card endpoint-card" variant="outlined">
      <div className="card-head"><div><h3>Khoá JSON</h3>
        <p className="muted small">Khoá trong body JSON khớp rule thì che <b>nguyên giá trị</b> thành placeholder của nhãn, kể cả khi sai định dạng. Không phân biệt hoa thường, dấu, <code>_</code> <code>-</code> và khoảng trắng: <code>so dien thoai</code> khớp cả <code>soDienThoai</code>. Một tên khoá khớp ở mọi độ sâu; khoá chung chung như <code>name</code> thì ghi kèm khoá cha (<code>customer.name</code>). Dictionary, regex, rule tên, NER vẫn quét mọi chuỗi khác.</p></div>
        <ActionMenu className="w-wide" disabled={saving || !keyMeta} items={[{ label: 'Thêm rule', icon: 'add', onClick: () => open('keys', 'rules') }]} /></div>
      <TextField size="small" label="Tìm khoá hoặc nhãn" value={keyFilter} onChange={e => setKeyFilter(e.target.value)} className="key-filter" />
      {errors.length > 0 && <p className="error" role="alert">Bảng có khoá không hợp lệ: {errors.map(e => `${e.key} (${e.message})`).join('; ')}</p>}
      <div className="table-scroll"><table className="grid rule-grid" aria-label="Rule Khoá JSON"><thead><tr>
        {['STT', 'Nhãn', 'Khoá', 'Hành động', 'Trạng thái', 'Ghi chú', 'Thao tác'].map(h => <th key={h} className={h === 'STT' ? 'num' : undefined}>{h}</th>)}
      </tr></thead><tbody>{shown.map(([rule, i]) => <tr key={rule.rule}>
        <td className="num">{i + 1}</td>
        <td><code>[{rule.label}_n]</code><div className="keys">{rule.rule}</div></td>
        <td><span className="chips">{rule.keys.slice(0, MAX_KEY_CHIPS).map(k => <span key={k} className="chip parser">{k}</span>)}
          {rule.keys.length > MAX_KEY_CHIPS && <span className="chip scope-all" title={rule.keys.slice(MAX_KEY_CHIPS).join(', ')}>+{rule.keys.length - MAX_KEY_CHIPS}</span>}</span></td>
        <td><span className={`badge ${rule.action || 'mask'}`}>{(KEY_ACTIONS.find(([k]) => k === (rule.action || 'mask')) || [, rule.action])[1]}</span></td>
        <td><span className={`badge ${rule.enabled === false ? 'off' : 'on'}`}>{rule.enabled === false ? 'Tắt' : 'Bật'}</span></td>
        <td className="rule-note">{rule.note}</td>
        <td><ActionMenu aria-label={`Thao tác Khoá JSON ${i + 1}`} disabled={saving} items={[
          { label: 'Sửa', icon: 'edit', 'aria-label': `Sửa Khoá JSON ${i + 1}`, onClick: () => open('keys', 'rules', i) },
          { label: rule.enabled === false ? 'Bật' : 'Tắt', icon: 'power', 'aria-label': `Bật tắt Khoá JSON ${i + 1}`,
            onClick: () => change('keys', 'rules', items => { items[i].enabled = rule.enabled === false; },
              `Đã ${rule.enabled === false ? 'bật' : 'tắt'} ${rule.rule}.`) },
          { label: 'Xoá', icon: 'delete', className: 'danger', 'aria-label': `Xoá Khoá JSON ${i + 1}`, onClick: () => {
            if (confirm(`Xoá rule ${rule.rule}?`)) change('keys', 'rules', items => { items.splice(i, 1); }, `Đã xoá ${rule.rule}.`);
          } }
        ]} /></td>
      </tr>)}{!shown.length && <tr><td colSpan={7} className="muted">{rules.length ? 'Không có rule khớp ô tìm.' : 'Chưa có rule theo khoá.'}</td></tr>}</tbody></table></div>
    </Paper>;
  };
  // Ô Thử: tô các giá trị rule theo khoá (đang bật, hoặc cả rule đang sửa trong popup) sẽ thay.
  const keyEvaluate = (rules) => (body) => {
    const hits = keyHits(rules, body, keyMeta), count = Object.keys(hits).length;
    const blocked = [...new Set(Object.values(hits).filter(h => h.action === 'block').map(h => h.rule))];
    const numbers = {}, placeholder = {};
    for (const [path, hit] of Object.entries(hits)) {
      if (hit.action === 'block') continue;
      numbers[hit.label] = (numbers[hit.label] || 0) + 1;
      placeholder[path] = `[${hit.label}_${numbers[hit.label]}]`;
    }
    return { mark: path => hits[path] ? { className: hits[path].action === 'block' ? 'jt-block' : 'jt-hit',
      chip: hits[path].action === 'block' ? `chặn · ${hits[path].rule}` : `${placeholder[path]} · ${hits[path].rule}`, title: hits[path].rule } : null,
    summary: blocked.length ? <span className="block-text">Request sẽ bị chặn (rule {blocked.join(', ')}).</span>
      : count ? `${count} giá trị sẽ bị thay bằng placeholder.` : 'Không khoá nào khớp rule đang bật.' };
  };
  const keyTester = (rules, note) => <JsonTester evaluate={keyEvaluate(rules)} example={KEY_EXAMPLE}
    note={note || 'Chỉ chạy rule theo khoá: dictionary, regex, rule tên, NER không chạy ở đây. Số placeholder là xem trước (cùng giá trị ở chỗ khác có thể dùng chung placeholder).'} />;
  return <>
    {view === 'keys' && keyMeta && <>
      {keyTable()}
      {active && <Paper className="card" variant="outlined"><div className="card-head"><div><h3>Thử với JSON mẫu</h3></div></div>
        {keyTester(data.rules.keys.rules)}</Paper>}
    </>}
    {sections[view] && view !== 'keys' && ruleTable(sections[view])}
    {view === 'detection' && <Paper className="card" variant="outlined"><div className="card-head"><div><h3>Ngưỡng NER / OCR</h3>
      <p className="muted small">Giá trị từ 0 đến 1. Mỗi panel lưu riêng: bấm Lưu (hoặc Enter) mới áp dụng, Huỷ để bỏ thay đổi.</p></div></div>
      <div className="threshold-panels">{THRESHOLDS.map(([key, name, label, help]) => <section key={key} className="threshold-panel" aria-label={`Panel ${name}`}>
        <h4>{name}</h4>
        <TextField label={label} size="small" type="number" disabled={saving} value={key in typing ? typing[key] : data.detection[key]}
          slotProps={{ htmlInput: { min: 0, max: 1, step: 0.05 } }}
          onChange={e => setTyping(before => ({ ...before, [key]: e.target.value }))}
          onKeyDown={e => {
            if (e.key === 'Enter') { e.preventDefault(); saveThreshold(key, label); }
            if (e.key === 'Escape') discard(key);
          }} />
        <p className="muted small">{help}</p>
        <div className="threshold-actions">
          <FixedButton icon="close" aria-label={`Huỷ ${name}`} disabled={saving || !changed(key)} onClick={() => discard(key)}>Huỷ</FixedButton>
          <FixedButton className="primary" icon="check" aria-label={`Lưu ${name}`} disabled={saving || !changed(key)}
            onClick={() => saveThreshold(key, label)}>Lưu</FixedButton>
        </div>
      </section>)}</div></Paper>}
    <Dialog open={!!editor} onClose={() => setEditor(null)} fullWidth maxWidth="md">
      {editor && <form onSubmit={apply}><DialogTitle>{editor.section === 'regex' ? 'Sửa regex' : editor.section === 'keys' ? (editor.index === null ? 'Thêm rule theo khoá JSON' : `Sửa rule ${editor.value.rule}`) : 'Sửa keyword'}</DialogTitle>
        <DialogContent className="rule-form">
          {editor.section === 'keys' ? keyForm() : editor.section === 'dictionary' ? <>
            <TextField label="Keyword (mỗi dòng một giá trị)" value={editor.value.values.join('\n')} multiline minRows={4} fullWidth required
              onChange={e => update('values', e.target.value.split('\n'))} />
            <TextField select label="Hành động" size="small" fullWidth value={actionOf(editor.value)}
              onChange={e => update('action', e.target.value)}
              helperText={{ mask: 'Thay keyword bằng placeholder rồi gửi.', block: 'Gặp keyword là chặn cả request, không gửi gì.',
                pass: 'Gửi nguyên keyword; NER, regex, rule tên không che phần chữ này nữa.' }[actionOf(editor.value)]}
              slotProps={{ select: { MenuProps: { slotProps: { paper: { className: 'dropdown-menu' } } } } }}>
              {ACTIONS.map(([key, label]) => <MenuItem key={key} value={key}>{label}</MenuItem>)}
            </TextField>
            {actionOf(editor.value) === 'mask' && field('label', 'Mask value', { required: true, onChange: e => update('label', e.target.value.toUpperCase()),
              slotProps: { htmlInput: { pattern: '[A-Z][A-Z0-9_]{1,40}' } },
              helperText: `Chữ hoa, số, _. Keyword được che thành [${editor.value.label || 'KEYWORD'}_1], [${editor.value.label || 'KEYWORD'}_2]…` })}
            <Scope value={editor.value} onChange={sources => update('applies_to', sources)} />
            {field('note', 'Ghi chú', { multiline: true })}
          </> : <>
            <Scope value={editor.value} onChange={sources => update('applies_to', sources)} />
            {field('rule', 'Tên rule', { required: true })}{field('label', 'Nhãn', { required: true, helperText: 'CHỮ_HOA, ví dụ PROJECT_NAME' })}
            {field('pattern', 'Regex Python', { required: true, multiline: true, minRows: 2, helperText: 'Nhập trực tiếp \\d, không cần escape JSON. Nhóm (?P<v>...) chỉ che phần giá trị.' })}
            <FormControlLabel label="Không phân biệt hoa thường" control={<Checkbox checked={!!editor.value.ignore_case} onChange={e => update('ignore_case', e.target.checked)} />} />
            <FilterSelect label="Kiểm tra bổ sung" value={editor.value.check || ''} options={[["", 'Không kiểm tra thêm'], ['luhn', 'Luhn (số thẻ)']]} onChange={e => update('check', e.target.value || null)} />
            <FilterSelect label="Chuẩn hoá giá trị" value={editor.value.canonical || ''} options={[["", 'NFKC (mặc định)'], ['lower', 'Chữ thường']]} onChange={e => update('canonical', e.target.value || null)} />
            {field('note', 'Ghi chú rule', { multiline: true })}
          </>}
        </DialogContent><DialogActions><FixedButton icon="close" onClick={() => setEditor(null)}>Huỷ</FixedButton><FixedButton type="submit" className="primary" icon="check" disabled={saving}>Áp dụng</FixedButton></DialogActions>
      </form>}
    </Dialog>
  </>;
}
