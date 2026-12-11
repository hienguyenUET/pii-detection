import { useEffect, useState } from 'react';
import { Checkbox, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, ListItemText, MenuItem, Paper, TextField } from '@mui/material';
import { ActionMenu, clone, FilterSelect, FixedButton, useAdmin } from './ui.jsx';

const SOURCES = [['ner', 'NER'], ['ocr', 'OCR'], ['vlm', 'VLM']];
const ALL = 'all';
const sourceKeys = SOURCES.map(([key]) => key);
const sections = [['dictionary', 'terms', 'Keyword'], ['regex', 'patterns', 'Regex']];
// Hành động của keyword (dictionary.json "action"; thiếu = mask).
const ACTIONS = [['mask', 'Mask'], ['block', 'Block'], ['pass', 'Cho qua']];
const actionOf = (rule) => rule.action || 'mask';
const actionText = (rule) => ACTIONS.find(([key]) => key === actionOf(rule))[1];
const scopeText = (rule) => !rule.applies_to || rule.applies_to.length === 3 ? 'Tất cả' :
  SOURCES.filter(([key]) => rule.applies_to.includes(key)).map(([, label]) => label).join(', ');

// Keyword không có ô tên rule: sinh tên duy nhất trong danh sách (backend bắt buộc rule không trùng).
function newRuleName(rules) {
  const used = new Set(rules.map(r => r.rule));
  let n = rules.length + 1;
  while (used.has(`keyword_${n}`)) n += 1;
  return `keyword_${n}`;
}

// Một dropdown nhiều lựa chọn: "Tất cả" chọn cả ba lớp; luôn giữ ít nhất một lớp.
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
    slotProps={{ select: { multiple: true, renderValue: () => scopeText({ applies_to: sources }),
      MenuProps: { slotProps: { paper: { className: 'dropdown-menu' } } } } }}>
    <MenuItem value={ALL}><Checkbox size="small" checked={all} /><ListItemText primary="Tất cả" /></MenuItem>
    {SOURCES.map(([key, label]) => <MenuItem key={key} value={key}>
      <Checkbox size="small" checked={sources.includes(key)} /><ListItemText primary={label} />
    </MenuItem>)}
  </TextField>;
}

export default function Rules({ active }) {
  const { api, flash, isAdmin, markDirty, refreshEndpoints } = useAdmin();
  const [meta, setMeta] = useState(null), [saved, setSaved] = useState(null), [draft, setDraft] = useState(null);
  const [editor, setEditor] = useState(null), [note, setNote] = useState(''), [saving, setSaving] = useState(false);
  const changed = !!draft && JSON.stringify(draft) !== JSON.stringify(saved);
  useEffect(() => { markDirty('rules', changed); }, [changed, markDirty]);
  async function load() {
    try {
      const data = await api('/api/rules');
      const value = { rules: data.rules, detection: data.detection };
      setMeta(data); setSaved(clone(value)); setDraft(clone(value));
    } catch (error) { if (error.name !== 'AbortError') flash(error.message, true); }
  }
  useEffect(() => { if (active && isAdmin && !changed) load(); }, [active, isAdmin]);
  function edit(update) {
    setDraft(before => { const next = clone(before); update(next); return next; });
  }
  function open(section, list, index = null) {
    const value = index === null ? { rule: section === 'regex' ? '' : newRuleName(draft.rules[section][list]),
      label: section === 'regex' ? '' : 'KEYWORD', enabled: true, note: '',
      ...(section === 'regex' ? { pattern: '' } : { values: [], action: 'mask' }) } : clone(draft.rules[section][list][index]);
    setEditor({ section, list, index, value });
  }
  function update(key, value) { setEditor(before => ({ ...before, value: { ...before.value, [key]: value } })); }
  function apply(event) {
    event.preventDefault();
    const value = clone(editor.value);
    if (editor.section === 'names') {
      Object.values(value).filter(v => Array.isArray(v?.words)).forEach(v => { v.words = v.words.map(w => w.trim()).filter(Boolean); });
    } else {
      value.rule = value.rule.trim(); value.label = value.label.trim();
      // Block / cho qua ẩn ô mask value nhưng backend vẫn cần nhãn (trace, block_labels).
      if (editor.section === 'dictionary' && !value.label) value.label = 'KEYWORD';
      if (value.values) value.values = value.values.map(v => v.trim()).filter(Boolean);
    }
    edit(d => {
      if (editor.section === 'names') d.rules.names = value;
      else if (editor.index === null) d.rules[editor.section][editor.list].push(value);
      else d.rules[editor.section][editor.list][editor.index] = value;
    });
    setEditor(null);
  }
  async function save(activate) {
    setSaving(true);
    try {
      const result = await api('/api/rules', { ...draft, base_version: meta.version, note, activate });
      flash(`${result.created ? 'Đã tạo' : 'Đã lưu'} v${result.version}${activate ? ', đã kích hoạt.' : ', chưa kích hoạt.'}`);
      setSaved(clone(draft)); setNote('');
      if (activate) { refreshEndpoints(); await load(); }
    } catch (error) { if (error.name !== 'AbortError') flash(error.message, true); }
    finally { setSaving(false); }
  }
  if (!isAdmin) return <><h2>Rule Configuration</h2><p>Chỉ quản trị viên được xem và sửa rule vì keyword có thể chứa dữ liệu nội bộ.</p></>;
  if (!draft) return <p role="status">Đang tải rule…</p>;
  const field = (key, label, props = {}) => <TextField size="small" label={label} value={editor.value[key] ?? ''}
    onChange={e => update(key, e.target.value)} fullWidth {...props} />;
  return <>
    <div className="section-head"><div><h2>Rule Configuration</h2></div>
      {changed && <span className="badge warn">Rule chưa lưu</span>}</div>
    {sections.map(([section, list, title]) => <Paper className="card endpoint-card" variant="outlined" key={section}>
      <div className="card-head"><h3>{title}</h3><ActionMenu className="w-wide" items={[
        { label: `Thêm ${title.toLowerCase()}`, icon: 'add', onClick: () => open(section, list) }
      ]} /></div>
      <div className="table-scroll"><table className="grid rule-grid" aria-label={`Rule ${title}`}><thead><tr>
        {(section === 'regex' ? ['Rule / Nhãn', 'Nội dung', 'Áp dụng', 'Trạng thái']
          : ['STT', 'Keyword', 'Hành động', 'Mask value', 'Áp dụng', 'Trạng thái', 'Ghi chú']).map(h => <th key={h} className={h === 'STT' ? 'num' : undefined}>{h}</th>)}
        <th>Thao tác</th>
      </tr></thead><tbody>{draft.rules[section][list].map((rule, i) => <tr key={i}>
        {section === 'regex' ? <>
          <td><code>{rule.rule}</code><div className="keys">{rule.label}</div></td>
          <td className="rule-content"><code>{rule.pattern}</code>{rule.note && <p className="muted small">{rule.note}</p>}</td>
        </> : <>
          <td className="num">{i + 1}</td>
          <td className="rule-content"><code>{rule.values.join('\n')}</code></td>
          <td><span className={`badge ${actionOf(rule)}`}>{actionText(rule)}</span></td>
          <td className="rule-mask">{actionOf(rule) === 'mask' ? <code>[{rule.label}_n]</code> : <span className="muted">—</span>}</td>
        </>}
        <td>{scopeText(rule)}</td><td><span className={`badge ${rule.enabled === false ? 'off' : 'on'}`}>{rule.enabled === false ? 'Tắt' : 'Bật'}</span></td>
        {section !== 'regex' && <td className="rule-note">{rule.note}</td>}
        <td><ActionMenu aria-label={`Thao tác ${title} ${i + 1}`} items={[
          { label: 'Sửa', icon: 'edit', 'aria-label': `Sửa ${title} ${i + 1}`, onClick: () => open(section, list, i) },
          { label: rule.enabled === false ? 'Bật' : 'Tắt', icon: 'power', 'aria-label': `Bật tắt ${title} ${i + 1}`,
            onClick: () => edit(d => { d.rules[section][list][i].enabled = rule.enabled === false; }) },
          { label: 'Xoá', icon: 'delete', className: 'danger', 'aria-label': `Xoá ${title} ${i + 1}`, onClick: () => {
            if (confirm(`Xoá rule ${rule.rule}?`)) edit(d => d.rules[section][list].splice(i, 1));
          } }
        ]} /></td>
      </tr>)}</tbody></table></div>
    </Paper>)}
    <Paper className="card endpoint-card" variant="outlined"><div className="card-head"><div><h3>Rule tên người</h3>
      <p className="muted">Chỉnh danh sách họ, xưng hô, kính ngữ và từ loại trừ. Phạm vi: {scopeText(draft.rules.names)}.</p></div>
      <ActionMenu className="w-wide" items={[
        { label: 'Sửa rule tên', icon: 'edit', onClick: () => setEditor({ section: 'names', value: clone(draft.rules.names) }) }
      ]} /></div></Paper>
    <Paper className="card rule-settings" variant="outlined"><h3>Ngưỡng phát hiện</h3><div className="row">
      {[['ner_min_score', 'Ngưỡng NER'], ['ocr_min_score', 'Ngưỡng OCR']].map(([key, label]) => <TextField key={key} label={label} size="small" type="number"
        value={draft.detection[key]} slotProps={{ htmlInput: { min: 0, max: 1, step: 0.05 } }}
        onChange={e => edit(d => { d.detection[key] = e.target.value === '' ? '' : Number(e.target.value); })} />)}
    </div></Paper>
    <Paper className="card rule-settings" variant="outlined"><div className="row">
      <TextField label="Ghi chú version rule" size="small" value={note} onChange={e => setNote(e.target.value)} />
      <ActionMenu aria-label="Thao tác bản nháp rule" className="primary w-wide" disabled={saving} label={saving ? 'Đang lưu rule…' : 'Thao tác'} items={[
        { label: 'Lưu version rule', icon: 'save', disabled: !changed, onClick: () => save(false) },
        { label: 'Lưu và kích hoạt rule', icon: 'activate', disabled: !changed, onClick: () => save(true) },
        { label: 'Huỷ sửa rule', icon: 'undo', disabled: !changed, onClick: () => { setDraft(clone(saved)); setNote(''); } },
        { label: 'Tải lại rule', icon: 'refresh', onClick: () => { if (!changed || confirm('Bỏ thay đổi rule và tải lại?')) load(); } }
      ]} />
    </div></Paper>
    <Dialog open={!!editor} onClose={() => setEditor(null)} fullWidth maxWidth="md">
      {editor && <form onSubmit={apply}><DialogTitle>{editor.section === 'names' ? 'Sửa rule tên người' : editor.section === 'regex' ? 'Sửa regex' : 'Sửa keyword'}</DialogTitle>
        <DialogContent className="rule-form">
          {editor.section === 'dictionary' ? <>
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
          </> : editor.section === 'names' ? <>
            <Scope value={editor.value} onChange={sources => update('applies_to', sources)} />
            {Object.entries(editor.value).filter(([, v]) => Array.isArray(v?.words)).map(([key, value]) =>
              <TextField key={key} label={key} helperText={value.note} value={value.words.join('\n')} multiline minRows={2} fullWidth
                onChange={e => update(key, { ...value, words: e.target.value.split('\n') })} />)}
          </> : <>
            <Scope value={editor.value} onChange={sources => update('applies_to', sources)} />
            {field('rule', 'Tên rule', { required: true })}{field('label', 'Nhãn', { required: true, helperText: 'CHỮ_HOA, ví dụ PROJECT_NAME' })}
            {field('pattern', 'Regex Python', { required: true, multiline: true, minRows: 2, helperText: 'Nhập trực tiếp \\d, không cần escape JSON. Nhóm (?P<v>...) chỉ che phần giá trị.' })}
            <FormControlLabel label="Không phân biệt hoa thường" control={<Checkbox checked={!!editor.value.ignore_case} onChange={e => update('ignore_case', e.target.checked)} />} />
            <FilterSelect label="Kiểm tra bổ sung" value={editor.value.check || ''} options={[["", 'Không kiểm tra thêm'], ['luhn', 'Luhn (số thẻ)']]} onChange={e => update('check', e.target.value || null)} />
            <FilterSelect label="Chuẩn hoá giá trị" value={editor.value.canonical || ''} options={[["", 'NFKC (mặc định)'], ['lower', 'Chữ thường']]} onChange={e => update('canonical', e.target.value || null)} />
            {field('note', 'Ghi chú rule', { multiline: true })}
          </>}
        </DialogContent><DialogActions><FixedButton icon="close" onClick={() => setEditor(null)}>Huỷ</FixedButton><FixedButton type="submit" className="primary" icon="check">Áp dụng</FixedButton></DialogActions>
      </form>}
    </Dialog>
  </>;
}
