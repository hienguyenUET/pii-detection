import { useEffect, useRef, useState } from 'react';
import { TextField, Paper, Checkbox, FormControlLabel } from '@mui/material';
import { FixedButton, FilterSelect, clone, useAdmin } from './ui.jsx';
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
    dirty,
    pendingEndpoint,
    setPendingEndpoint
  } = useAdmin();
  const [meta, setMeta] = useState(null),
    [saved, setSaved] = useState(null);
  const [checkMethod, setCheckMethod] = useState('POST');
  const [note, setNote] = useState(''),
    [saving, setSaving] = useState(false),
    [result, setResult] = useState(null);
  const loading = useRef(false);
  const changed = !!draft && !!saved && JSON.stringify(draft) !== JSON.stringify(saved);
  useEffect(() => {
    dirty.current = changed;
  }, [changed, dirty]);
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
  const field = (value, change, label, props = {}) => <TextField value={value ?? ''} disabled={!isAdmin} className={`endpoint-input ${props.className || ''}`} placeholder={props.placeholder} slotProps={{
    htmlInput: {
      'aria-label': label
    }
  }} onChange={e => edit(d => change(d, e.target.value))} />;
  const choice = (options, value, change, label, disabled = !isAdmin) => <FilterSelect options={options} value={value} label={label} disabled={disabled} onChange={e => edit(d => change(d, e.target.value))} />;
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
  if (!draft || !meta) return <p role="status" className="empty">Đang tải bảng endpoint…</p>;
  return <>
    <div className="section-head"><div><h2>Bảng endpoint</h2><p className="muted">Đang sửa từ <b>v{meta.version}</b>. Chỉ host trong danh sách dưới được giải mã HTTPS; host khác đi tunnel. Endpoint xét từ trên xuống, dòng đầu khớp thắng. Request có body không khớp dòng nào bị xử lý theo cột “Chưa cấu hình” của host.</p></div>
      <span id="dirty" className="badge warn" hidden={!changed}>Chưa lưu</span></div>
    <Paper className="card" variant="outlined"><div className="card-head"><h3>Host được giải mã</h3>{isAdmin && <FixedButton className="w-wide" onClick={() => edit(d => d.hosts.push({
          host: '',
          unknown: 'block'
        }))}>+ Thêm host</FixedButton>}</div>
      <div className="table-scroll"><table className="grid"><thead><tr><th>Host</th><th className="c-unknown">Chưa cấu hình</th><th className="num c-count">Endpoint</th><th>Ghi chú</th><th className="c-x" /></tr></thead>
        <tbody>{draft.hosts.map((host, i) => <tr key={i}>
          <td>{field(host.host, (d, v) => {
                  const old = d.hosts[i].host,
                    next = v.trim().toLowerCase();
                  d.hosts[i].host = next;
                  d.endpoints.forEach(r => {
                    if (old && r.host === old) r.host = next;
                  });
                }, `Host ${i + 1}`, {
                  placeholder: 'api.example.com'
                })}</td>
          <td>{choice([['block', 'Chặn'], ['pass', 'Cho qua']], host.unknown || 'block', (d, v) => {
                  d.hosts[i].unknown = v;
                }, `Chưa cấu hình host ${i + 1}`)}</td>
          <td className="num">{draft.endpoints.filter(r => linkedTo(host.host, r.host)).length}</td>
          <td>{field(host.note, (d, v) => {
                  d.hosts[i].note = v;
                }, `Ghi chú host ${i + 1}`)}</td>
          <td>{isAdmin && <FixedButton className="icon danger" aria-label="Xoá host" onClick={() => {
                  const linked = draft.endpoints.filter(r => r.host === host.host);
                  if (host.host && linked.length && !confirm(`Host ${host.host} có ${linked.length} endpoint. Xoá host sẽ xoá luôn các endpoint này?`)) return;
                  edit(d => {
                    d.hosts.splice(i, 1);
                    d.endpoints = d.endpoints.filter(r => !host.host || r.host !== host.host);
                  });
                }}>×</FixedButton>}</td>
        </tr>)}</tbody></table></div></Paper>
    <Paper className="card" variant="outlined"><div className="card-head"><h3>Endpoint</h3>{isAdmin && <FixedButton className="w-wide" disabled={!draft.hosts.some(h => h.host)} onClick={() => edit(d => d.endpoints.push({
          id: '',
          app: '',
          host: d.hosts[0]?.host || '',
          method: 'POST',
          path: '',
          action: 'block'
        }))}>+ Thêm endpoint</FixedButton>}</div>
      <div className="table-scroll"><table className="grid endpoint-grid"><thead><tr>{[['c-order', ''], ['c-on', 'Bật'], ['c-id', 'ID'], ['c-app', 'App'], ['c-host', 'Host'], ['c-method', 'Method'], ['', 'Path (regex)'], ['c-action', 'Hành động'], ['c-parser', 'Parser'], ['c-note', 'Ghi chú'], ['c-x', '']].map(([cls, text], i) => <th key={i} className={cls}>{text}</th>)}</tr></thead>
        <tbody>{draft.endpoints.map((rule, i) => {
              const set = key => (d, v) => {
                d.endpoints[i][key] = v;
              };
              const hosts = draft.hosts.map(h => h.host).filter(Boolean);
              const covered = hosts.some(h => linkedTo(h, rule.host));
              const hostOptions = hosts.map(h => [h, h]);
              if (!hosts.includes(rule.host)) hostOptions.unshift([rule.host || '', rule.host ? `${rule.host}${covered ? '' : ' (chưa khai báo)'}` : '— chọn host —']);
              return <tr key={i} className={rule.enabled === false ? 'disabled' : ''}>
            <td>{isAdmin && <div className="order">{[-1, 1].map(delta => <FixedButton key={delta} className="icon" aria-label={delta < 0 ? 'Lên' : 'Xuống'} disabled={i + delta < 0 || i + delta >= draft.endpoints.length} onClick={() => edit(d => {
                      [d.endpoints[i], d.endpoints[i + delta]] = [d.endpoints[i + delta], d.endpoints[i]];
                    })}>{delta < 0 ? '↑' : '↓'}</FixedButton>)}</div>}</td>
            <td><Checkbox checked={rule.enabled !== false} disabled={!isAdmin} onChange={e => edit(d => {
                    if (e.target.checked) delete d.endpoints[i].enabled;else d.endpoints[i].enabled = false;
                  })} slotProps={{
                    input: {
                      "aria-label": `Bật endpoint ${i + 1}`
                    }
                  }} /></td>
            <td>{field(rule.id, (d, v) => {
                    d.endpoints[i].id = v.trim();
                  }, `ID endpoint ${i + 1}`)}</td>
            <td>{field(rule.app, set('app'), `App endpoint ${i + 1}`)}</td>
            <td><FilterSelect options={hostOptions} value={rule.host || ''} label={`Host endpoint ${i + 1}`} disabled={!isAdmin} aria-invalid={!covered} onChange={e => edit(d => {
                    d.endpoints[i].host = e.target.value;
                  })} /></td>
            <td>{choice(meta.methods.map(m => [m, m === '*' ? 'Mọi method' : m]), rule.method || '*', set('method'), `Method endpoint ${i + 1}`)}</td>
            <td>{field(rule.path, set('path'), `Path endpoint ${i + 1}`, {
                    className: 'mono'
                  })}</td>
            <td>{choice([['mask', 'Che'], ['pass', 'Cho qua'], ['block', 'Chặn']], rule.action, (d, v) => {
                    const r = d.endpoints[i];
                    r.action = v;
                    if (v !== 'mask') delete r.parser;else if (!r.parser && meta.parsers.length) r.parser = meta.parsers[0].name;
                  }, `Hành động endpoint ${i + 1}`)}</td>
            <td>{choice([['', '—'], ...meta.parsers.map(p => [p.name, p.name])], rule.parser || '', (d, v) => {
                    if (v) d.endpoints[i].parser = v;else delete d.endpoints[i].parser;
                  }, `Parser endpoint ${i + 1}`, !isAdmin || rule.action !== 'mask')}</td>
            <td>{field(rule.note, set('note'), `Ghi chú endpoint ${i + 1}`)}</td>
            <td>{isAdmin && <FixedButton className="icon danger" aria-label="Xoá endpoint" onClick={() => edit(d => d.endpoints.splice(i, 1))}>×</FixedButton>}</td>
          </tr>;
            })}</tbody></table></div>
      <p className="muted small">Che: body JSON qua parser, các trường chữ được che rồi mới gửi. Cho qua: gửi nguyên văn, không quét, không lưu body. Chặn: trả lỗi, không gửi gì.</p></Paper>
    <Paper className="card" variant="outlined"><h3>Thử với bảng đang soạn</h3><form className="row" onSubmit={check}>
      <FilterSelect name="method" value={checkMethod} onChange={e => setCheckMethod(e.target.value)} label="Method thử" className="w-method" options={meta.methods.filter(m => m !== '*').map(m => [m, m])} />
      <TextField name="url" type="url" className="grow" placeholder="https://api.anthropic.com/v1/messages" required slotProps={{
          htmlInput: {
            "aria-label": "URL thử"
          }
        }} />
      <FormControlLabel className="inline" control={<Checkbox name="has_body" defaultChecked />} label="Có body" /><FixedButton type="submit">Thử</FixedButton></form>
      <p className="check-result" role="status">{result && <><span className={`badge ${result.decision}`}>{result.label}</span>{result.endpoint && ` theo endpoint ${result.endpoint}`}</>}</p></Paper>
    {isAdmin && <div className="savebar"><TextField value={note} onChange={e => setNote(e.target.value)} className="grow" placeholder="Ghi chú thay đổi (vào lịch sử version)" slotProps={{
        htmlInput: {
          "maxLength": 300,
          "aria-label": "Ghi chú thay đổi"
        }
      }} />
      <FixedButton className="ghost" disabled={saving} onClick={() => setDraft(clone(saved))}>Huỷ thay đổi</FixedButton>
      <FixedButton className="w-wide" disabled={saving} onClick={() => save(false)}>Lưu version mới</FixedButton>
      <FixedButton className="primary w-wide" disabled={saving} onClick={() => save(true)}>{saving ? 'Đang lưu…' : 'Lưu và kích hoạt'}</FixedButton></div>}
  </>;
}
