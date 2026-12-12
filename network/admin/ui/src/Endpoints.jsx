import { useEffect, useRef, useState } from 'react';
import { Checkbox, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, ListItemText, MenuItem, Paper, Tab, Tabs, TextField } from '@mui/material';
import { ActionMenu, FixedButton, FilterSelect, clone, time, useAdmin } from './ui.jsx';
import { Icon } from './icons.jsx';
import { ACTION_LABELS, ACTION_OPTIONS, cleanDraft, groupEndpoints, linkedTo, makeId, parserUsers, toLines, withoutDisabled } from './endpointData.js';
import JsonTester from './JsonTester.jsx';
import Traffic from './Traffic.jsx';
import { selectPrompts } from './selector.js';
// Bảng endpoint không thuộc version: mỗi lần Áp dụng / Xoá là ghi cả bảng và proxy dùng ngay (không có Huỷ / Lưu).
// Parser (docs/design/2026-12-11-configurable-parsers.md) nằm trong cùng bảng: card Parser + ô chọn parser của dòng Che PII.
const PARSER_ID = /^[a-z0-9_]{1,40}$/;
const parserChips = (ids) => <span className="chips">{(ids || []).map(id => <span key={id} className="chip parser">{id}</span>)}</span>;
// Endpoint có hai mục: Cấu hình (bảng endpoint, parser) và Đã gặp (Traffic: API đã gặp, host tunnel / HTTP / bị từ chối).
// Cả hai luôn được giữ trong DOM (ẩn bằng hidden) để đổi mục không mất form cấu hình đang sửa.
export default function Endpoints({ active, section = 'config', onSection = () => {} }) {
  const { api, flash, isAdmin, pendingEndpoint, setPendingEndpoint } = useAdmin();
  const [meta, setMeta] = useState(null), [table, setTable] = useState(null);
  const [saving, setSaving] = useState(false);
  const [editor, setEditor] = useState(null);
  // Popup parser: {index (null = thêm), value: {id, name, note, requires / prompts / skip_prefixes dạng chữ nhiều dòng}}.
  const [parserEditor, setParserEditor] = useState(null);
  // Treetable: các endpoint (theo tên host; '' = nhóm "Host chưa khai báo") đang đóng. Mặc định mở hết.
  const [collapsed, setCollapsed] = useState(() => new Set());
  const toggle = key => setCollapsed(before => {
    const next = new Set(before);
    if (!next.delete(key)) next.add(key);
    return next;
  });
  // Thêm sub-endpoint vào endpoint đang đóng thì mở endpoint đó để thấy dòng mới.
  const reveal = ruleHost => setCollapsed(before => new Set([...before].filter(key => !linkedTo(key, ruleHost))));
  const loading = useRef(false);
  async function load() {
    if (loading.current) return;
    loading.current = true;
    try {
      const data = await api('/api/endpoints');
      const { table: loaded, dropped } = withoutDisabled(data.endpoints);
      setMeta(data);
      setTable(loaded);
      if (dropped && isAdmin) flash(`Bảng endpoint có ${dropped} sub-endpoint đã tắt (không có tác dụng). Chúng sẽ bị bỏ ở lần sửa tiếp theo.`);
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    } finally {
      loading.current = false;
    }
  }
  useEffect(() => {
    if (active) load();
  }, [active]);
  // Từ Endpoint › Đã gặp: mở popup thêm endpoint / sub-endpoint đã điền sẵn, bấm Áp dụng mới ghi.
  useEffect(() => {
    if (!active || !table || !pendingEndpoint) return;
    const { kind, ...value } = pendingEndpoint;
    if (kind === 'host') {
      if (table.hosts.some(h => h.host === value.host)) flash(`Endpoint ${value.host} đã có trong bảng.`);
      else setEditor({ type: 'hosts', index: null, value: { action: 'pass', ...value } });
    } else setEditor({ type: 'endpoints', index: null, value: { method: '*', ...value } });
    setPendingEndpoint(null);
  }, [active, table, pendingEndpoint]);
  // Ghi bảng đã sửa; lỗi xung đột (người khác vừa sửa) thì tải lại bảng. Trả true nếu đã ghi.
  async function commit(update, message) {
    const next = clone(table);
    update(next);
    const cleaned = cleanDraft(next);
    setSaving(true);
    try {
      const result = await api('/api/endpoints', { endpoints: cleaned, revision: meta.revision });
      setTable(cleaned);
      setMeta(before => ({ ...before, revision: result.revision }));
      flash(`${message} Proxy áp dụng trong vài giây.`);
      return true;
    } catch (error) {
      if (error.name === 'AbortError') return false;
      flash(error.message, true);
      if (error.status === 409) { setEditor(null); await load(); }
      return false;
    } finally {
      setSaving(false);
    }
  }
  // type 'hosts' = endpoint (host được giải mã), 'endpoints' = sub-endpoint (method + path) của một host.
  function openEditor(type, index = null, parentHost = '') {
    const value = index !== null ? table[type][index] : type === 'hosts'
      ? { host: '', action: 'pass', note: '' }
      : { host: parentHost, method: 'POST', path: '', action: 'block', note: '' };
    setEditor({ type, index, value: { ...(type === 'hosts' ? { action: 'pass' } : { method: '*' }), ...clone(value) } });
  }
  function updateEditor(key, value) {
    setEditor(before => ({ ...before, value: { ...before.value, [key]: value } }));
  }
  async function applyEditor(event) {
    event.preventDefault();
    const { type, index } = editor;
    const value = clone(editor.value);
    value.host = value.host.trim().toLowerCase();
    delete value.parser;  // khoá cũ (một giá trị, chỉ chọn kiểu lỗi); parser prompt nằm ở `parsers`
    if (value.action !== 'mask' || !value.parsers?.length) delete value.parsers;
    if (value.action !== 'mask' || value.restore !== true) delete value.restore;
    if (type === 'endpoints') {
      value.path = value.path.trim();
      // Dòng mới: tự sinh ID; dòng đang sửa giữ ID cũ để trace cũ vẫn khớp.
      if (!value.id) value.id = makeId(value, new Set(table.endpoints.filter((_, j) => j !== index).map(r => r.id)));
    }
    const name = type === 'hosts' ? `endpoint ${value.host}` : `sub-endpoint ${value.path}`;
    const done = await commit(d => {
      if (index === null) d[type].push(value);
      else {
        const oldHost = d[type][index].host;
        d[type][index] = value;
        if (type === 'hosts' && oldHost) d.endpoints.forEach(rule => {
          if (rule.host === oldHost) rule.host = value.host;
        });
      }
    }, `Đã ${index === null ? 'thêm' : 'sửa'} ${name}.`);
    if (done) {
      if (type === 'endpoints') reveal(value.host);
      setEditor(null);
    }
  }
  const field = (key, label, props = {}) => <TextField label={label} value={editor.value[key] ?? ''}
    onChange={e => updateEditor(key, e.target.value)} size="small" fullWidth {...props} />;
  const choice = (key, label, options, disabled = false) => <div className="endpoint-form-choice"><span>{label}</span>
    <FilterSelect options={options} value={editor.value[key] || ''} label={label} disabled={disabled}
      onChange={e => updateEditor(key, e.target.value)} /></div>;
  function openParser(index = null) {
    const value = index === null ? { id: '', name: '', note: '', prompts: [], requires: [], skip_prefixes: [] } : table.parsers[index];
    setParserEditor({ index, value: { id: value.id, name: value.name || '', note: value.note || '',
      requires: (value.requires || []).join('\n'), prompts: (value.prompts || []).join('\n'), skip_prefixes: (value.skip_prefixes || []).join('\n') } });
  }
  // Thêm parser trùng ID: báo ngay trong ô ID (thông báo chung bị popup che).
  const duplicateParser = (state) => state.index === null && (table.parsers || []).some(p => p.id === state.value.id.trim());
  function updateParser(key, value) {
    setParserEditor(before => ({ ...before, value: { ...before.value, [key]: value } }));
  }
  async function applyParser(event) {
    event.preventDefault();
    const { index, value: form } = parserEditor;
    const value = { id: form.id.trim(), name: form.name.trim(), note: form.note.trim(),
      requires: toLines(form.requires), prompts: toLines(form.prompts), skip_prefixes: toLines(form.skip_prefixes) };
    if (duplicateParser(parserEditor)) return;  // ô ID đã báo lỗi
    const done = await commit(d => {
      d.parsers = d.parsers || [];
      if (index === null) d.parsers.push(value); else d.parsers[index] = value;
    }, `Đã ${index === null ? 'thêm' : 'sửa'} parser ${value.id}.`);
    if (done) setParserEditor(null);
  }
  function removeParser(index) {
    const { id } = table.parsers[index], users = parserUsers(table, id);
    if (users.length) {
      flash(`Parser ${id} đang được dùng ở ${users.join(', ')}. Bỏ parser khỏi các dòng đó trước khi xoá.`, true);
      return;
    }
    if (confirm(`Xoá parser ${id}?`)) commit(d => { d.parsers.splice(index, 1); }, `Đã xoá parser ${id}.`);
  }
  const sections = <Tabs value={section} onChange={(_, value) => onSection(value)} aria-label="Mục Endpoint" className="endpoint-sections">
    <Tab value="config" label={<span className="button-label">Cấu hình</span>} id="endpoint-tab-config" aria-controls="endpoint-panel-config" />
    <Tab value="seen" label={<span className="button-label">Đã gặp</span>} id="endpoint-tab-seen" aria-controls="endpoint-panel-seen" />
  </Tabs>;
  const seenPanel = <div id="endpoint-panel-seen" role="tabpanel" aria-labelledby="endpoint-tab-seen" hidden={section !== 'seen'}>
    <Traffic active={active && section === 'seen'} />
  </div>;
  // Khung trang: tiêu đề (kèm người sửa cuối nếu có), tab mục, panel Cấu hình và panel Đã gặp.
  const page = (config, updated = null) => <>
    <div className="section-head"><div><h2>Endpoint</h2></div>{updated}</div>
    {sections}
    <div id="endpoint-panel-config" role="tabpanel" aria-labelledby="endpoint-tab-config" hidden={section !== 'config'}>{config}</div>
    {seenPanel}
  </>;
  if (!table || !meta) return page(<p role="status" className="empty">Đang tải Endpoint…</p>);
  const parsers = table.parsers || [];
  const groups = groupEndpoints(table);
  const actionCell = action => <span className={`badge ${action}`}>{ACTION_LABELS[action] || action}</span>;
  // Trả lại giá trị gốc (docs/design/2026-12-13-restore-placeholders.md): chỉ dòng Che PII, ghi ngay như Bật / Tắt rule.
  const restoreCell = row => row?.action === 'mask' && (row.restore ? <span className="badge on">Bật</span> : <span className="muted small">Không</span>);
  const restoreItem = (row, type, index, name) => row?.action === 'mask' ? [{
    label: row.restore ? 'Tắt trả lại gốc' : 'Bật trả lại gốc', icon: 'power', 'aria-label': `Bật tắt trả lại giá trị gốc cho ${name}`,
    onClick: () => commit(d => { if (row.restore) delete d[type][index].restore; else d[type][index].restore = true; },
      `Đã ${row.restore ? 'tắt' : 'bật'} trả lại giá trị gốc cho ${name}.`)
  }] : [];
  const restoreField = () => editor.value.action === 'mask' && <div>
    <FormControlLabel label="Trả lại giá trị gốc trong phản hồi" control={<Checkbox checked={editor.value.restore === true}
      onChange={e => updateEditor('restore', e.target.checked)} />} />
    <p className="muted small">Placeholder ([EMAIL_1]...) trong câu trả lời của provider được đổi lại thành chữ gốc trước khi tới người dùng. Mỗi cách viết một placeholder. Hội thoại lưu phía provider (previous_response_id) chưa được trả lại.</p>
  </div>;
  const updated = meta.updated_by && <span className="muted small">Sửa lần cuối bởi {meta.updated_by} lúc {time(meta.updated_at)}</span>;
  return page(<>
    <Paper className="card endpoint-card" variant="outlined"><div className="card-head"><div><h3>Endpoint</h3></div>
      {isAdmin && <ActionMenu className="w-wide" disabled={saving} items={[
        { label: 'Thêm endpoint', icon: 'add', onClick: () => openEditor('hosts') }
      ]} />}</div>
      <div className="table-scroll"><table className="grid endpoint-grid" role="treegrid" aria-label="Endpoint"><thead><tr><th>Endpoint</th><th className="ep-col-method">Method</th><th className="ep-col-action">Hành động</th><th className="ep-col-parser">Parser</th><th className="ep-col-restore">Trả lại gốc</th><th>Ghi chú</th>{isAdmin && <th className="endpoint-actions-col">Thao tác</th>}</tr></thead>
        <tbody>{groups.map(({ host, index, subs }) => {
          const key = host ? host.host : '', open = !collapsed.has(key), name = host ? host.host || `endpoint ${index + 1}` : 'Host chưa khai báo';
          return [
          <tr key={`h${index}`} className="ep-parent" aria-level={1} aria-expanded={subs.length ? open : undefined}>
            <td><div className="tree-cell">
              {subs.length ? <button type="button" className="tree-toggle" aria-expanded={open} aria-label={`Mở / đóng sub-endpoint của ${name}`}
                onClick={() => toggle(key)}><Icon name={open ? 'more' : 'next'} size={16} /></button> : <span className="tree-toggle" aria-hidden="true" />}
              {host ? <code>{host.host || '—'}</code>
                : <span className="error small">Host chưa khai báo</span>}
            </div></td>
            <td>{host && <MethodChip method="*" />}</td>
            <td>{host && actionCell(host.action || 'pass')}</td>
            <td>{host?.action === 'mask' && parserChips(host.parsers)}</td>
            <td>{restoreCell(host)}</td>
            <td>{host?.note || ''}</td>
            {isAdmin && <td>{host && <ActionMenu aria-label={`Thao tác endpoint ${index + 1}`} disabled={saving} items={[
              { label: 'Sửa', icon: 'edit', 'aria-label': `Sửa endpoint ${index + 1}`, onClick: () => openEditor('hosts', index) },
              { label: 'Thêm sub-endpoint', icon: 'add', 'aria-label': `Thêm sub-endpoint cho endpoint ${index + 1}`, disabled: !host.host, onClick: () => openEditor('endpoints', null, host.host) },
              ...restoreItem(host, 'hosts', index, `endpoint ${host.host}`),
              { label: 'Xoá', icon: 'delete', className: 'danger', 'aria-label': `Xoá endpoint ${index + 1}`, onClick: () => {
                if (!confirm(subs.length ? `Xoá endpoint ${host.host} và ${subs.length} sub-endpoint?` : `Xoá endpoint ${host.host}?`)) return;
                const gone = new Set(subs.map(([, j]) => j));
                commit(d => {
                  d.hosts.splice(index, 1);
                  d.endpoints = d.endpoints.filter((_, j) => !gone.has(j));
                }, `Đã xoá endpoint ${host.host}.`);
              } }
            ]} />}</td>}
          </tr>,
          ...(open ? subs : []).map(([rule, j], k) => <tr key={`s${j}`} aria-level={2} className={`ep-sub${k === subs.length - 1 ? ' last' : ''}`}>
            <td><div className="tree-cell tree-child"><code>{rule.path || '—'}</code></div></td>
            <td><MethodChip method={rule.method} /></td>
            <td>{actionCell(rule.action)}</td>
            <td>{rule.action === 'mask' && parserChips(rule.parsers)}</td>
            <td>{restoreCell(rule)}</td>
            <td>{rule.note || ''}</td>
            {isAdmin && <td><ActionMenu aria-label={`Thao tác sub-endpoint ${j + 1}`} disabled={saving} items={[
              { label: 'Sửa', icon: 'edit', 'aria-label': `Sửa sub-endpoint ${j + 1}`, onClick: () => openEditor('endpoints', j) },
              ...restoreItem(rule, 'endpoints', j, `sub-endpoint ${rule.path || j + 1}`),
              { label: 'Xoá', icon: 'delete', className: 'danger', 'aria-label': `Xoá sub-endpoint ${j + 1}`, onClick: () => {
                if (confirm(`Xoá sub-endpoint ${rule.path || j + 1}?`)) commit(d => { d.endpoints.splice(j, 1); }, `Đã xoá sub-endpoint ${rule.path || j + 1}.`);
              } }
            ]} /></td>}
          </tr>)
        ];
        })}{!table.hosts.length && !table.endpoints.length && <tr><td colSpan={isAdmin ? 7 : 6} className="muted">Chưa có endpoint. Proxy không giải mã host nào, mọi traffic đi tunnel.</td></tr>}</tbody></table></div>
</Paper>
    <Paper className="card endpoint-card" variant="outlined"><div className="card-head"><div><h3>Parser</h3>
      <p className="muted small">Chỉ ra phần người dùng gõ trong body JSON để NER / OCR chỉ chạy trên đó. Dòng Che PII gán nhiều parser thì gộp phần prompt của mọi parser dùng được; không parser nào dùng được thì NER / OCR trên mọi phần. Dictionary, keyword, regex, rule tên luôn quét mọi chuỗi.</p></div>
      {isAdmin && <ActionMenu className="w-wide" disabled={saving} items={[
        { label: 'Thêm parser', icon: 'add', onClick: () => openParser() }
      ]} />}</div>
      <div className="table-scroll"><table className="grid parser-grid" aria-label="Parser"><thead><tr>
        {['STT', 'ID', 'Tên', 'Prompt', 'Bỏ qua', 'Dùng ở'].map(h => <th key={h} className={h === 'STT' || h === 'Bỏ qua' ? 'num' : undefined}>{h}</th>)}
        {isAdmin && <th>Thao tác</th>}
      </tr></thead><tbody>{parsers.map((parser, i) => {
        const users = parserUsers(table, parser.id);
        return <tr key={parser.id}>
          <td className="num">{i + 1}</td><td><code>{parser.id}</code></td>
          <td>{parser.name || parser.id}{parser.note && <p className="muted small">{parser.note}</p>}</td>
          <td className="rule-content"><code>{(parser.prompts || []).join('\n')}</code>
            {parser.requires?.length ? <p className="muted small">Bắt buộc có: {parser.requires.join(', ')}</p> : null}</td>
          <td className="num">{(parser.skip_prefixes || []).length}</td>
          <td>{users.length ? <span className="chips">{users.map(u => <span key={u} className="chip parser">{u}</span>)}</span> : <span className="muted">—</span>}</td>
          {isAdmin && <td><ActionMenu aria-label={`Thao tác parser ${i + 1}`} disabled={saving} items={[
            { label: 'Sửa', icon: 'edit', 'aria-label': `Sửa parser ${i + 1}`, onClick: () => openParser(i) },
            { label: 'Xoá', icon: 'delete', className: 'danger', 'aria-label': `Xoá parser ${i + 1}`, onClick: () => removeParser(i) }
          ]} /></td>}
        </tr>;
      })}{!parsers.length && <tr><td colSpan={isAdmin ? 7 : 6} className="muted">Chưa có parser. Dòng Che PII quét NER / OCR trên mọi phần của body.</td></tr>}</tbody></table></div>
    </Paper>
    {active && parsers.length > 0 && <Paper className="card" variant="outlined"><div className="card-head"><div><h3>Thử parser với JSON mẫu</h3></div></div>
      <ParserTester parsers={parsers} /></Paper>}
    <Dialog open={!!parserEditor} onClose={() => setParserEditor(null)} fullWidth maxWidth="md" aria-labelledby="parser-editor-title">
      {parserEditor && <form onSubmit={applyParser}>
        <DialogTitle id="parser-editor-title">{parserEditor.index === null ? 'Thêm parser' : `Sửa parser ${parserEditor.value.id}`}</DialogTitle>
        <DialogContent className="rule-form">
          <p className="muted small">Mỗi dòng một selector đi trong body JSON, ngăn bằng dấu chấm. <code>[]</code> = mọi phần tử của mảng, <code>[role=user]</code> = phần tử có role là user, <code>[type=text|image]</code> = một trong các giá trị, <code>[type=message|null]</code> = kể cả khi thiếu khoá, <code>*</code> = mọi khoá. Ví dụ: <code>messages[role=user].content[type=text|image]</code>.</p>
          <TextField label="ID" size="small" fullWidth required value={parserEditor.value.id} disabled={parserEditor.index !== null}
            onChange={e => updateParser('id', e.target.value.toLowerCase())}
            slotProps={{ htmlInput: { pattern: PARSER_ID.source.slice(1, -1) } }}
            error={duplicateParser(parserEditor)}
            helperText={duplicateParser(parserEditor) ? `Đã có parser ${parserEditor.value.id.trim()}.` : 'a-z, 0-9, _ (tối đa 40). Không đổi được sau khi tạo: trace ghi ID này.'} />
          <TextField label="Tên" size="small" fullWidth value={parserEditor.value.name} onChange={e => updateParser('name', e.target.value)} />
          <TextField label="Bắt buộc có" fullWidth multiline minRows={1} value={parserEditor.value.requires}
            onChange={e => updateParser('requires', e.target.value)}
            helperText="Body phải có mọi selector này thì parser mới được dùng, ví dụ messages." />
          <TextField label="Prompt" fullWidth multiline minRows={3} required value={parserEditor.value.prompts}
            onChange={e => updateParser('prompts', e.target.value)}
            helperText="Phần người dùng gõ. Nút cuối là chuỗi hoặc object (part) thì được tính; mảng thì dùng [] hoặc bộ lọc để đi vào." />
          <TextField label="Bỏ qua phần bắt đầu bằng" fullWidth multiline minRows={2} value={parserEditor.value.skip_prefixes}
            onChange={e => updateParser('skip_prefixes', e.target.value)}
            helperText="Mỗi dòng một chuỗi (ít nhất 3 ký tự), ví dụ <system-reminder>: ngữ cảnh ứng dụng tự chèn, không phải câu người dùng gõ." />
          <TextField label="Ghi chú" size="small" fullWidth multiline value={parserEditor.value.note} onChange={e => updateParser('note', e.target.value)} />
          <details className="group"><summary>Thử với JSON mẫu (parser đang sửa, chưa Áp dụng)</summary>
            <JsonTester evaluate={parserEvaluate([{ id: parserEditor.value.id.trim() || 'parser', requires: toLines(parserEditor.value.requires),
              prompts: toLines(parserEditor.value.prompts), skip_prefixes: toLines(parserEditor.value.skip_prefixes) }])} example={PARSER_EXAMPLE} /></details>
        </DialogContent>
        <DialogActions><FixedButton className="ghost" icon="close" onClick={() => setParserEditor(null)}>Huỷ</FixedButton><FixedButton type="submit" className="primary" icon="check" disabled={saving}>Áp dụng</FixedButton></DialogActions>
      </form>}
    </Dialog>
    <Dialog open={!!editor} onClose={() => setEditor(null)} fullWidth maxWidth="sm" aria-labelledby="endpoint-editor-title">
      {editor && <form onSubmit={applyEditor}>
        <DialogTitle id="endpoint-editor-title">{editor.index === null ? 'Thêm' : 'Sửa'} {editor.type === 'hosts' ? 'endpoint' : 'sub-endpoint'}</DialogTitle>
        <DialogContent className="endpoint-editor">
          <p className="muted small">Áp dụng là ghi luôn: proxy dùng bảng mới trong vài giây.</p>
          {editor.type === 'hosts' ? <>
            {field('host', 'Endpoint', { required: true, autoFocus: true, placeholder: 'api.example.com' })}
            <div className="endpoint-form-choice"><span>Method</span>
              <FilterSelect options={[['*', 'ALL']]} value="*" label="Method" disabled onChange={() => {}} /></div>
            {choice('action', 'Hành động', ACTION_OPTIONS)}
            {editor.value.action === 'mask' && <TextField select label="Parser" size="small" fullWidth value={editor.value.parsers || []}
              onChange={e => updateEditor('parsers', parsers.map(p => p.id).filter(id => e.target.value.includes(id)))}
              disabled={!parsers.length}
              helperText={parsers.length ? 'NER / OCR chỉ chạy trên phần prompt gộp từ các parser dùng được. Không chọn: NER / OCR trên mọi phần.' : 'Chưa có parser: thêm ở card Parser.'}
              slotProps={{ select: { multiple: true, renderValue: ids => parserChips(ids),
                MenuProps: { slotProps: { paper: { className: 'dropdown-menu' } } } } }}>
              {parsers.map(p => <MenuItem key={p.id} value={p.id}>
                <Checkbox size="small" checked={(editor.value.parsers || []).includes(p.id)} /><ListItemText primary={p.name || p.id} secondary={p.id} />
              </MenuItem>)}
            </TextField>}
            {restoreField()}
            {field('note', 'Ghi chú')}
          </> : <>
            {field('path', 'Path', { required: true, autoFocus: true, placeholder: '/v1/messages' })}
            {choice('method', 'Method', meta.methods.map(m => [m, methodLabel(m)]))}
            {choice('action', 'Hành động', ACTION_OPTIONS)}
            {editor.value.action === 'mask' && <TextField select label="Parser" size="small" fullWidth value={editor.value.parsers || []}
              onChange={e => updateEditor('parsers', parsers.map(p => p.id).filter(id => e.target.value.includes(id)))}
              disabled={!parsers.length}
              helperText={parsers.length ? 'NER / OCR chỉ chạy trên phần prompt gộp từ các parser dùng được. Không chọn: NER / OCR trên mọi phần.' : 'Chưa có parser: thêm ở card Parser.'}
              slotProps={{ select: { multiple: true, renderValue: ids => parserChips(ids),
                MenuProps: { slotProps: { paper: { className: 'dropdown-menu' } } } } }}>
              {parsers.map(p => <MenuItem key={p.id} value={p.id}>
                <Checkbox size="small" checked={(editor.value.parsers || []).includes(p.id)} /><ListItemText primary={p.name || p.id} secondary={p.id} />
              </MenuItem>)}
            </TextField>}
            {restoreField()}
            {field('note', 'Ghi chú')}
          </>}
        </DialogContent>
        <DialogActions><FixedButton className="ghost" icon="close" onClick={() => setEditor(null)}>Huỷ</FixedButton><FixedButton type="submit" className="primary" icon="check" disabled={saving}>Áp dụng</FixedButton></DialogActions>
      </form>}
    </Dialog>
  </>, updated);
}
// Ô Thử parser (docs/design/2026-12-11-json-key-rules.md mục 3.2): chạy parser bằng bản JS (selector.js) trong trình
// duyệt, tô phần được tính là prompt và phần bị skip_prefixes loại. JSON mẫu không gửi lên server.
const PARSER_EXAMPLE = { model: 'demo', system: [{ type: 'text', text: 'You are a coding assistant' }], messages: [
  { role: 'user', content: [{ type: 'text', text: '<system-reminder>ngữ cảnh công cụ tự chèn</system-reminder>' },
    { type: 'text', text: 'Gửi hợp đồng cho Trần Thị Bình' }] },
  { role: 'assistant', content: [{ type: 'tool_use', id: 'toolu_demo', name: 'Read', input: { file_path: 'khach.txt' } }] },
  { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'toolu_demo', content: 'Khách: Trần Thị Bình' }] }] };
const parserEvaluate = (list) => (body) => {
  const { prompts, each } = selectPrompts(list, body);
  const prompt = new Set(prompts || []), skipped = new Set(each.flatMap(e => e.skipped));
  return {
    mark: path => prompt.has(path) ? { className: 'jt-prompt', chip: 'prompt: NER / OCR' }
      : skipped.has(path) ? { className: 'jt-skip', chip: 'bỏ qua (skip_prefixes)' } : null,
    summary: <>{prompts ? `NER / OCR chỉ chạy trên ${prompts.length} phần prompt (tô vàng); dictionary, keyword, regex, rule tên vẫn quét mọi chuỗi.`
      : 'Không parser nào dùng được: NER / OCR chạy trên mọi phần của body.'}
      <ul className="small">{each.map(e => <li key={e.id}><code>{e.id}</code>: {e.paths ? `dùng được, ${e.paths.length} phần prompt` : `không dùng được (${e.reason})`}</li>)}</ul></>
  };
};
function ParserTester({ parsers }) {
  const [picked, setPicked] = useState(() => new Set(parsers.map(p => p.id)));
  const chosen = parsers.filter(p => picked.has(p.id));
  return <>
    <div className="parser-test-pick" role="group" aria-label="Parser để thử">{parsers.map(p => <label key={p.id}>
      <Checkbox size="small" checked={picked.has(p.id)} onChange={e => setPicked(before => {
        const next = new Set(before);
        if (e.target.checked) next.add(p.id); else next.delete(p.id);
        return next;
      })} />{p.name || p.id} <code>{p.id}</code></label>)}</div>
    {chosen.length ? <JsonTester evaluate={parserEvaluate(chosen)} example={PARSER_EXAMPLE}
      note="Chọn các parser gán cho một dòng Che PII để xem phần prompt gộp." />
      : <p className="muted small">Chọn ít nhất một parser.</p>}
  </>;
}

// Method dạng chip, mỗi method một màu cố định (luôn kèm chữ); '*' hiện là ALL.
const methodLabel = method => (!method || method === '*' ? 'ALL' : method);
function MethodChip({ method }) {
  const label = methodLabel(method);
  return <span className={`method-chip m-${label.toLowerCase()}`}>{label}</span>;
}
