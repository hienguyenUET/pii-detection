import { useCallback, useEffect, useRef, useState } from 'react';
import { Chip, Drawer, Tab, Tabs, useMediaQuery, TextField, Paper, Checkbox, FormControlLabel } from '@mui/material';
import { FilterSelect, FixedButton, query, useAdmin } from './ui.jsx';
import { RESULTS, RESULT, BLOCKED_BY, SERVICES, TR_RANGES, appName, duration, hostPath, localTime, num, parseJson, serviceByPlaceholder } from './traceData.js';
import TraceView, { download, highlighted, resultBadge, senderCell, serviceChips } from './TraceViews.jsx';
const FILTER_NAMES = {
  blocked_by: 'Chặn bởi',
  service: 'Service',
  label: 'Nhãn',
  app: 'Ứng dụng',
  client: 'Máy',
  version: 'Version',
  host: 'Host',
  endpoint: 'Endpoint',
  model: 'Model'
};
const DETAIL_TABS = [['summary', 'Tổng quan'], ['request', 'Request'], ['response', 'Phản hồi'], ['tools', 'Tool'], ['chat', 'Hội thoại'], ['headers', 'Header']];
export default function Traces({
  active,
  preset
}) {
  const {
    api,
    isAdmin,
    flash,
    clearSession
  } = useAdmin();
  const [filters, setFilters] = useState({
      range: '24h'
    }),
    [form, setForm] = useState({
      range: '24h'
    });
  const [data, setData] = useState(null),
    [rows, setRows] = useState([]),
    [next, setNext] = useState(null);
  const [auto, setAuto] = useState(true),
    [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(null),
    [detail, setDetail] = useState(null),
    [detailError, setDetailError] = useState(''),
    [detailTab, setDetailTab] = useState('summary');
  const sequence = useRef(0),
    detailSequence = useRef(0);
  const exports = useRef(new AbortController());
  useEffect(() => () => exports.current.abort(), []);
  const reduced = useMediaQuery('(prefers-reduced-motion: reduce)');
  useEffect(() => () => {
    sequence.current++;
    detailSequence.current++;
  }, []);
  useEffect(() => {
    if (preset) {
      const value = {
        range: '24h',
        ...preset
      };
      setForm(value);
      setFilters(value);
    }
  }, [preset]);
  const load = useCallback(async ({
    more = false,
    quiet = false
  } = {}) => {
    const id = ++sequence.current;
    setLoading(true);
    try {
      const value = await api(`/api/traces?${query({
        ...filters,
        ...(more ? {
          cursor: next
        } : {})
      })}`);
      if (id !== sequence.current) return;
      setData(value);
      setRows(before => more ? [...before, ...value.traces] : value.traces);
      setNext(value.next);
    } catch (error) {
      if (id === sequence.current && !quiet && error.name !== 'AbortError') flash(error.message, true);
    } finally {
      if (id === sequence.current) setLoading(false);
    }
  }, [api, filters, next, flash]);
  useEffect(() => {
    if (active) load();else {
      sequence.current++;
      setLoading(false);
    }
  }, [active, filters]);
  useEffect(() => {
    if (!active || !auto || rows.length > 50) return;
    const timer = setInterval(() => {
      if (!document.hidden && !loading) load({
        quiet: true
      });
    }, 5000);
    return () => clearInterval(timer);
  }, [active, auto, rows.length, loading, load]);
  function apply(value) {
    setForm(value);
    if (value.range === 'custom' && !value.from && !value.to) return;
    const f = {
      ...value
    };
    if (f.range === 'custom') {
      f.range = '';
      for (const key of ['from', 'to']) if (f[key]) f[key] = new Date(f[key]).toISOString();
    } else {
      delete f.from;
      delete f.to;
    }
    if (!isAdmin) {
      delete f.deep;
      delete f.client;
    }
    setFilters(f);
  }
  function change(key, value) {
    const f = {
      ...form,
      [key]: value
    };
    if (key === 'range' && value === 'custom') setForm(f);else apply(f);
  }
  const openTrace = useCallback(async id => {
    if (!isAdmin) return;
    const seq = ++detailSequence.current;
    setOpen(id);
    setDetail(null);
    setDetailError('');
    try {
      const t = await api(`/api/traces/${encodeURIComponent(id)}`);
      if (seq !== detailSequence.current) return;
      setDetail({
        ...t,
        body: parseJson(t.request?.body),
        methods: serviceByPlaceholder(t.findings || [])
      });
    } catch (error) {
      if (seq === detailSequence.current && error.name !== 'AbortError') setDetailError(error.message);
    }
  }, [api, isAdmin]);
  const close = useCallback(() => {
    detailSequence.current++;
    setOpen(null);
  }, []);
  useEffect(() => {
    if (!active) close();
  }, [active, close]);
  useEffect(() => {
    if (!open || !active) return;
    const keydown = event => {
      if (['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName) || event.target.isContentEditable) return;
      if (event.key === 'Escape') close();
      if (['ArrowLeft', 'k'].includes(event.key) && detail?.previous_id) {
        event.preventDefault();
        openTrace(detail.previous_id);
      }
      if (['ArrowRight', 'j'].includes(event.key) && detail?.next_id) {
        event.preventDefault();
        openTrace(detail.next_id);
      }
    };
    document.addEventListener('keydown', keydown);
    return () => document.removeEventListener('keydown', keydown);
  }, [open, active, detail, close, openTrace]);
  async function exportTraces() {
    try {
      const response = await fetch(`/api/traces/export?${query(filters)}`, {
        credentials: 'same-origin',
        signal: exports.current.signal
      });
      if (response.status === 401) clearSession();
      if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || `Lỗi ${response.status}`);
      download(`traces-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '')}.jsonl`, await response.text(), 'application/x-ndjson');
      if (response.headers.get('x-traces-truncated') === '1') flash('Chỉ xuất 200 trace mới nhất theo bộ lọc.');
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    }
  }
  const select = (key, label, options) => <FilterSelect key={key} label={label} options={options} value={form[key] ?? ''} onChange={e => change(key, e.target.value)} />;
  const totals = data?.analytics?.totals;
  return <>
    <div className="section-head"><div><h2>Trace request</h2><p className="muted">Từng request có body hoặc bị chặn trên các host được giải mã: ai gửi, đã lọc hay bị chặn, service phát hiện. Body là bản đã che; token, cookie đã ẩn. Chi tiết, xuất và IP máy chỉ dành cho admin. Số liệu tổng hợp ở tab Monitoring.</p></div></div>
    <Paper className="card filters" onSubmit={e => {
      e.preventDefault();
      apply(form);
    }} variant="outlined" component="form">
      <TextField className="grow" value={form.q || ''} placeholder={isAdmin ? 'Tìm id, path, model, IP, câu hỏi đã che…' : 'Tìm id, path, model, endpoint…'} onChange={e => setForm({
        ...form,
        q: e.target.value
      })} slotProps={{
        htmlInput: {
          "aria-label": "Tìm trace",
          "maxLength": 200
        }
      }} />
      {select('range', 'Khoảng thời gian', TR_RANGES)}
      {form.range === 'custom' && <span className="row"><TextField type="datetime-local" value={form.from || ''} onChange={e => setForm({
          ...form,
          from: e.target.value
        })} slotProps={{
          htmlInput: {
            "aria-label": "Từ"
          }
        }} />→<TextField type="datetime-local" value={form.to || ''} onChange={e => setForm({
          ...form,
          to: e.target.value
        })} slotProps={{
          htmlInput: {
            "aria-label": "Đến"
          }
        }} /><FixedButton type="submit">Áp dụng</FixedButton></span>}
      {select('result', 'Kết quả', [['', 'Mọi kết quả'], ...RESULTS.map(([k, label]) => [k, label])])}
      <FixedButton type="submit">Tìm</FixedButton><FixedButton className="ghost" onClick={() => apply({
        range: '24h'
      })}>Bỏ lọc</FixedButton><span className="spacer" />
      {Object.entries(filters).some(([key, value]) => FILTER_NAMES[key] && value) && <div className="active-filters" aria-label="Bộ lọc từ Monitoring">
        {Object.entries(filters).filter(([key, value]) => FILTER_NAMES[key] && value).map(([key, value]) => {
          const label = `${FILTER_NAMES[key]}: ${key === 'service' ? SERVICES.find(([name]) => name === value)?.[1] || value : key === 'blocked_by' ? BLOCKED_BY[value] || value : key === 'app' ? appName(value) : value}`;
          const remove = () => {
            const next = {
              ...form
            };
            delete next[key];
            apply(next);
          };
          return <Chip key={key} className="active-filter" label={label} aria-label={`Bỏ lọc ${label}`} onClick={remove} onDelete={remove} />;
        })}
      </div>}
    </Paper>
    {data?.empty && <p className="muted empty">Chưa có file trace: proxy chưa ghi request nào (hoặc PROXY_TRACE_KEEP=0).</p>}
    <div className="trace-toolbar"><div className="result-counts">{totals && <><span className="muted">{num(totals.requests)} request theo bộ lọc:</span>
      {[['filtered', totals.detected_requests - totals.blocked_requests], ['blocked', totals.rejected]].map(([key, n]) => <FixedButton key={key} className={`badge r-${key}`} onClick={() => apply({
            ...form,
            result: key
          })}>{RESULT[key].icon} {RESULT[key].label}: {num(Math.max(n, 0))}</FixedButton>)}</>}</div>
      <div className="row trace-actions"><FormControlLabel className="inline" control={<Checkbox checked={auto} onChange={e => setAuto(e.target.checked)} />} label="Tự tải lại" />
      <FixedButton disabled={loading} onClick={() => load()}>Tải lại</FixedButton>{isAdmin && <FixedButton onClick={exportTraces}>Xuất JSONL</FixedButton>}</div></div>
    <Paper className="card" variant="outlined"><div className="table-scroll"><table className="grid traces"><thead><tr>{['Thời gian', 'Request', 'Người gửi', 'Endpoint · version', 'Kết quả', 'Service phát hiện', 'Token vào / ra', 'Xử lý', ...(isAdmin ? ['Câu hỏi (đã che) / lý do'] : [])].map(h => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>{rows.map(row => {
              const [host, path] = hostPath(row.path);
              return <tr key={row.id} className={`r-row-${row.result} ${isAdmin ? 'clickable' : ''} ${open === row.id ? 'selected' : ''}`} tabIndex={isAdmin ? 0 : undefined} onClick={isAdmin ? () => openTrace(row.id) : undefined} onKeyDown={isAdmin ? e => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  openTrace(row.id);
                }
              } : undefined}>
          <td className="c-time">{localTime(row.ts)}</td><td><div className="mono">{row.method} {path}</div><div className="keys">{host}</div></td><td>{senderCell(row)}</td>
          <td>{row.endpoint ? <code>{row.endpoint}</code> : '—'}<div className="keys">{row.policy_version ? `version ${row.policy_version}` : ''}</div></td>
          <td>{resultBadge(row)}{row.blocked_by && <div className="keys block-text">{BLOCKED_BY[row.blocked_by] || row.blocked_by}</div>}</td>
          <td><div className="chips">{serviceChips(row)}{row.masked ? <span className="keys">{num(row.masked)} che</span> : null}{row.blocked?.length ? <span className="chip m-block">{row.blocked.join(', ')}</span> : null}</div></td>
          <td className="num">{row.input_tokens == null && row.output_tokens == null ? '—' : `${num(row.input_tokens)} / ${num(row.output_tokens)}`}</td><td className="num">{duration(row.duration_ms)}</td>
          {isAdmin && <td><div className="preview">{row.preview ? highlighted(row.preview) : row.reason || ''}</div></td>}
        </tr>;
            })}</tbody></table></div>
      {!rows.length && <p className="muted empty">{loading ? 'Đang tải…' : 'Không có request nào khớp bộ lọc.'}</p>}
      {next && <div className="row center"><FixedButton disabled={loading} onClick={() => load({
          more: true
        })}>Tải thêm</FixedButton></div>}
    </Paper>
    <Drawer anchor="right" open={!!open && active} onClose={close} transitionDuration={reduced ? 0 : {
      enter: 280,
      exit: 200
    }} slotProps={{
      paper: {
        className: 'trace-drawer',
        role: 'dialog',
        'aria-modal': true,
        'aria-labelledby': 'tr-detail-title'
      }
    }}>
      <div className="drawer-head"><div className="grow"><div id="tr-detail-title" className="drawer-title">{detail ? <>{resultBadge(detail)}<span className="mono">{detail.method} {detail.path}</span></> : 'Chi tiết request'}</div>
        <div className="muted small">{detail && `${localTime(detail.ts)} · ${duration(detail.duration_ms)} · id ${detail.id}`}</div></div>
        <FixedButton disabled={!detail?.previous_id} onClick={() => openTrace(detail.previous_id)}>← Trước</FixedButton><FixedButton disabled={!detail?.next_id} onClick={() => openTrace(detail.next_id)}>Sau →</FixedButton>
        <FixedButton className="ghost icon" aria-label="Đóng" title="Đóng (Esc)" onClick={close}>×</FixedButton></div>
      <Tabs value={detailTab} onChange={(_, value) => setDetailTab(value)} variant="scrollable" scrollButtons="auto" aria-label="Chi tiết trace">
        {DETAIL_TABS.map(([key, label]) => <Tab key={key} value={key} label={label} id={`detail-${key}`} aria-controls="trace-detail-panel" />)}
      </Tabs>
      <div id="trace-detail-panel" role="tabpanel" aria-labelledby={`detail-${detailTab}`} className="drawer-body" key={`${detail?.id}/${detailTab}`}>
        {detailError ? <p className="error" role="alert">{detailError}</p> : detail ? <TraceView trace={detail} tab={detailTab} /> : <p role="status" className="muted">Đang tải…</p>}
      </div>
    </Drawer>
  </>;
}
