import { useEffect, useRef, useState } from 'react';
import { TextField, Paper, Checkbox, FormControlLabel, Dialog, DialogTitle, DialogContent, DialogActions } from '@mui/material';
import { ActionMenu, FixedButton, FilterSelect, clone, useAdmin } from './ui.jsx';
import { cleanDraft, linkedTo } from './endpointData.js';
export default function Endpoints({
  active
}) {
  const {
    api,
    flash,
    isAdmin,
    draft,
    setDraft,
    markDirty,
    pendingEndpoint,
    setPendingEndpoint
  } = useAdmin();
  const [meta, setMeta] = useState(null),
    [saved, setSaved] = useState(null);
  const [checkMethod, setCheckMethod] = useState('POST');
  const [note, setNote] = useState(''),
    [saving, setSaving] = useState(false),
    [result, setResult] = useState(null);
  const [editor, setEditor] = useState(null);
  const loading = useRef(false);
  const changed = !!draft && !!saved && JSON.stringify(draft) !== JSON.stringify(saved);
  useEffect(() => {
    markDirty('endpoints', changed);
  }, [changed, markDirty]);
  async function load() {
    if (loading.current) return;
    loading.current = true;
    try {
      const data = await api('/api/endpoints');
      setMeta(data);
      setSaved(clone(data.endpoints));
      setDraft(clone(data.endpoints));
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    } finally {
      loading.current = false;
    }
  }
  useEffect(() => {
    if (active && (!draft || !meta)) load();
  }, [active, draft]);
  useEffect(() => {
    if (!active || !draft || !meta || !pendingEndpoint) return;
    setDraft(d => ({
      ...d,
      endpoints: [...d.endpoints, pendingEndpoint]
    }));
    setPendingEndpoint(null);
  }, [active, draft, meta, pendingEndpoint]);
  function edit(update) {
    setDraft(before => {
      const next = clone(before);
      update(next);
      return next;
    });
  }
  function openEditor(type, index = null) {
    const value = index !== null ? draft[type][index] : type === 'hosts'
      ? { host: '', unknown: 'block', note: '' }
      : { id: '', app: '', host: draft.hosts.find(h => h.host)?.host || '', method: 'POST', path: '', action: 'block', note: '' };
    setEditor({ type, index, value: { ...(type === 'hosts' ? { unknown: 'block' } : { method: '*' }), ...clone(value) } });
  }
  function updateEditor(key, value) {
    setEditor(before => {
      const next = { ...before, value: { ...before.value, [key]: value } };
      if (key === 'action') {
        if (value !== 'mask') delete next.value.parser;
        else if (!next.value.parser && meta.parsers.length) next.value.parser = meta.parsers[0].name;
      }
      return next;
    });
  }
  function applyEditor(event) {
    event.preventDefault();
    const { type, index } = editor;
    const value = clone(editor.value);
    value.host = value.host.trim().toLowerCase();
    if (type === 'endpoints') value.id = value.id.trim();
    edit(d => {
      if (index === null) d[type].push(value);
      else {
        const oldHost = d[type][index].host;
        d[type][index] = value;
        if (type === 'hosts' && oldHost) d.endpoints.forEach(rule => {
          if (rule.host === oldHost) rule.host = value.host;
        });
      }
    });
    setEditor(null);
  }
  const field = (key, label, props = {}) => <TextField label={label} value={editor.value[key] ?? ''}
    onChange={e => updateEditor(key, e.target.value)} size="small" fullWidth {...props} />;
  const choice = (key, label, options, disabled = false) => <div className="endpoint-form-choice"><span>{label}</span>
    <FilterSelect options={options} value={editor.value[key] || ''} label={label} disabled={disabled}
      onChange={e => updateEditor(key, e.target.value)} /></div>;
  async function save(activate) {
    setSaving(true);
    try {
      const data = await api('/api/endpoints', {
        endpoints: cleanDraft(draft),
        base_version: meta.version,
        note,
        activate
      });
      flash(`${data.created ? `Đã tạo v${data.version}` : `Không có gì mới (trùng v${data.version})`}${activate ? ', đã kích hoạt: proxy áp dụng trong vài giây' : ', chưa kích hoạt (xem tab Version)'}.`);
      setNote('');
      await load();
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    } finally {
      setSaving(false);
    }
  }
  async function check(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      setResult(await api('/api/check', {
        endpoints: cleanDraft(draft),
        method: form.get('method'),
        url: form.get('url'),
        has_body: form.get('has_body') === 'on'
      }));
    } catch (error) {
      setResult({
        decision: 'block',
        label: error.message
      });
    }
  }
  if (!draft || !meta) return <p role="status" className="empty">Đang tải Endpoint config…</p>;
  return <>
    <div className="section-head"><div><h2>Endpoint config</h2></div>
      <span id="dirty" className="badge warn" hidden={!changed}>Chưa lưu</span></div>
    <Paper className="card endpoint-card" variant="outlined"><div className="card-head"><div><h3>1. Host được kiểm tra HTTPS</h3>
      <p className="muted small">Proxy giải mã HTTPS để kiểm tra các host này; host khác đi qua tunnel. Chọn cách xử lý request có body chưa khớp endpoint.</p></div>
      {isAdmin && <ActionMenu items={[
        { label: 'Thêm host', icon: 'add', onClick: () => openEditor('hosts') }
      ]} />}</div>
      <div className="table-scroll"><table className="grid host-grid" aria-label="Host được kiểm tra HTTPS"><thead><tr><th>Host</th><th>Không khớp endpoint</th><th className="num">Số endpoint</th><th>Ghi chú</th>{isAdmin && <th className="endpoint-actions-col">Thao tác</th>}</tr></thead>
        <tbody>{draft.hosts.map((host, i) => <tr key={i}>
          <td><code>{host.host || '—'}</code></td>
          <td><span className={`badge ${host.unknown || 'block'}`}>{host.unknown === 'pass' ? 'Cho qua' : 'Chặn'}</span></td>
          <td className="num">{draft.endpoints.filter(r => linkedTo(host.host, r.host)).length}</td>
          <td>{host.note || '—'}</td>
          {isAdmin && <td><ActionMenu aria-label={`Thao tác host ${i + 1}`} items={[
            { label: 'Sửa', icon: 'edit', 'aria-label': `Sửa host ${i + 1}`, onClick: () => openEditor('hosts', i) },
            { label: 'Xoá', icon: 'delete', className: 'danger', 'aria-label': `Xoá host ${i + 1}`, onClick: () => {
              const linked = draft.endpoints.filter(r => r.host === host.host);
              if (!confirm(linked.length ? `Xoá host ${host.host} và ${linked.length} endpoint thuộc host này?` : `Xoá host ${host.host}?`)) return;
              edit(d => {
                d.hosts.splice(i, 1);
                d.endpoints = d.endpoints.filter(r => !host.host || r.host !== host.host);
              });
            } }
          ]} /></td>}
        </tr>)}{!draft.hosts.length && <tr><td colSpan={isAdmin ? 5 : 4} className="muted">Chưa có host. Thêm host trước khi cấu hình endpoint.</td></tr>}</tbody></table></div></Paper>
    <Paper className="card endpoint-card" variant="outlined"><div className="card-head"><div><h3>2. Quy tắc endpoint</h3>
      <p className="muted small">Mỗi endpoint thuộc một host ở trên. Xét từ trên xuống, áp dụng quy tắc đầu tiên khớp host, method và path.</p></div>
      {isAdmin && <ActionMenu className="w-wide" items={[
        { label: 'Thêm endpoint', icon: 'add', disabled: !draft.hosts.some(h => h.host), onClick: () => openEditor('endpoints') }
      ]} />}</div>
      <div className="table-scroll"><table className="grid endpoint-grid" aria-label="Quy tắc endpoint"><thead><tr><th>Endpoint / App</th><th>Host</th><th>Method</th><th>Path (regex) / Ghi chú</th><th>Hành động / Parser</th><th>Trạng thái</th>{isAdmin && <th className="endpoint-actions-col">Thao tác</th>}</tr></thead>
        <tbody>{draft.endpoints.map((rule, i) => <tr key={i} className={rule.enabled === false ? 'disabled' : ''}>
          <td><b>{rule.id || 'Chưa đặt ID'}</b><div className="muted small">{rule.app || '—'}</div></td>
          <td><code>{rule.host || '—'}</code>{!draft.hosts.some(h => linkedTo(h.host, rule.host)) && <div className="error small">Host chưa khai báo</div>}</td>
          <td>{!rule.method || rule.method === '*' ? 'Mọi method' : rule.method}</td>
          <td><code>{rule.path || '—'}</code>{rule.note && <div className="muted small">{rule.note}</div>}</td>
          <td><span className={`badge ${rule.action}`}>{{ mask: 'Che', pass: 'Cho qua', block: 'Chặn' }[rule.action]}</span>{rule.parser && <div className="muted small">{rule.parser}</div>}</td>
          <td><span className={`badge ${rule.enabled === false ? 'off' : 'on'}`}>{rule.enabled === false ? 'Tắt' : 'Bật'}</span></td>
          {isAdmin && <td><ActionMenu aria-label={`Thao tác endpoint ${i + 1}`} items={[
            { label: 'Sửa', icon: 'edit', 'aria-label': `Sửa endpoint ${i + 1}`, onClick: () => openEditor('endpoints', i) },
            { label: 'Xoá', icon: 'delete', className: 'danger', 'aria-label': `Xoá endpoint ${i + 1}`, onClick: () => {
              if (confirm(`Xoá endpoint ${rule.id || i + 1}?`)) edit(d => d.endpoints.splice(i, 1));
            } }
          ]} /></td>}
        </tr>)}{!draft.endpoints.length && <tr><td colSpan={isAdmin ? 7 : 6} className="muted">Chưa có quy tắc endpoint. Request có body được xử lý theo cấu hình host ở trên.</td></tr>}</tbody></table></div>
      <p className="muted small">Che: body JSON qua parser, các trường chữ được che rồi mới gửi. Cho qua: gửi nguyên văn, không quét, không lưu body. Chặn: trả lỗi, không gửi gì.</p></Paper>
    <Dialog open={!!editor} onClose={() => setEditor(null)} fullWidth maxWidth="sm" aria-labelledby="endpoint-editor-title">
      {editor && <form onSubmit={applyEditor}>
        <DialogTitle id="endpoint-editor-title">{editor.index === null ? 'Thêm' : 'Sửa'} {editor.type === 'hosts' ? 'host' : 'endpoint'}</DialogTitle>
        <DialogContent className="endpoint-editor">
          <p className="muted small">Áp dụng vào bản nháp. Lưu version và kích hoạt để proxy sử dụng.</p>
          {editor.type === 'hosts' ? <>
            {field('host', 'Host', { required: true, autoFocus: true, placeholder: 'api.example.com' })}
            {choice('unknown', 'Request có body không khớp endpoint', [['block', 'Chặn'], ['pass', 'Cho qua']])}
            {field('note', 'Ghi chú')}
          </> : <>
            {field('id', 'ID endpoint', { required: true, autoFocus: true })}
            {field('app', 'App')}
            {choice('host', 'Host endpoint', [...new Set([editor.value.host, ...draft.hosts.map(h => h.host)].filter(Boolean))].map(h => [h, h]))}
            {choice('method', 'Method endpoint', meta.methods.map(m => [m, m === '*' ? 'Mọi method' : m]))}
            {field('path', 'Path (regex)', { required: true })}
            {choice('action', 'Hành động endpoint', [['mask', 'Che'], ['pass', 'Cho qua'], ['block', 'Chặn']])}
            {choice('parser', 'Parser endpoint', [['', '—'], ...meta.parsers.map(p => [p.name, p.name])], editor.value.action !== 'mask')}
            {field('note', 'Ghi chú')}
            <FormControlLabel control={<Checkbox checked={editor.value.enabled !== false} onChange={e => updateEditor('enabled', e.target.checked)} />} label="Bật endpoint" />
          </>}
        </DialogContent>
        <DialogActions><FixedButton className="ghost" icon="close" onClick={() => setEditor(null)}>Huỷ</FixedButton><FixedButton type="submit" className="primary" icon="check">Áp dụng</FixedButton></DialogActions>
      </form>}
    </Dialog>
    <Paper className="card" variant="outlined"><h3>Thử với bảng đang soạn</h3><form className="row" onSubmit={check}>
      <FilterSelect name="method" value={checkMethod} onChange={e => setCheckMethod(e.target.value)} label="Method thử" className="w-method" options={meta.methods.filter(m => m !== '*').map(m => [m, m])} />
      <TextField name="url" type="url" className="grow" placeholder="https://api.anthropic.com/v1/messages" required slotProps={{
          htmlInput: {
            "aria-label": "URL thử"
          }
        }} />
      <FormControlLabel className="inline" control={<Checkbox name="has_body" defaultChecked />} label="Có body" /><FixedButton type="submit" icon="play">Thử</FixedButton></form>
      <p className="check-result" role="status">{result && <><span className={`badge ${result.decision}`}>{result.label}</span>{result.endpoint && ` theo endpoint ${result.endpoint}`}</>}</p></Paper>
    {isAdmin && <div className="savebar"><TextField value={note} onChange={e => setNote(e.target.value)} className="grow" placeholder="Ghi chú thay đổi (vào lịch sử version)" slotProps={{
        htmlInput: {
          "maxLength": 300,
          "aria-label": "Ghi chú thay đổi"
        }
      }} />
      <ActionMenu aria-label="Thao tác bản nháp endpoint" className="primary w-wide" disabled={saving} label={saving ? 'Đang lưu…' : 'Thao tác'} items={[
        { label: 'Lưu version mới', icon: 'save', onClick: () => save(false) },
        { label: 'Lưu và kích hoạt', icon: 'activate', onClick: () => save(true) },
        { label: 'Huỷ thay đổi', icon: 'undo', onClick: () => setDraft(clone(saved)) }
      ]} /></div>}
  </>;
}
