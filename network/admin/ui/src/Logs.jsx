import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { Checkbox, Chip, FormControlLabel, Paper, TextField } from '@mui/material';
import { FilterSelect, FixedButton, query, useAdmin } from './ui.jsx';
import { localTime, num } from './traceData.js';
import { LOG_LEVELS, LOG_RANGES, LOG_REFRESH_MS, LOG_SERVICES, LOG_SERVICE_NAME, fromOf, logFields, logSummary } from './logData.js';
import './logs.css';

const START = { services: [], level: '', request_id: '', range: '24h' };
const LEVEL_NAME = Object.fromEntries(LOG_LEVELS);
const size = (bytes) => bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.ceil(bytes / 1024)} KB`;

// Tab Logs: log của proxy, inspector, NER, OCR, VLM, vision gộp theo thời gian (đọc chỉ đọc từ các file JSONL).
export default function Logs({ active }) {
  const { api, flash, navigate } = useAdmin();
  const [filters, setFilters] = useState(START);
  const [requestForm, setRequestForm] = useState('');
  const [rows, setRows] = useState([]);
  const [next, setNext] = useState(null);
  const [data, setData] = useState(null);
  const [sources, setSources] = useState([]);
  const [follow, setFollow] = useState(false);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(null);
  const sequence = useRef(0);
  useEffect(() => () => { sequence.current++; }, []);

  const params = useCallback((cursor) => query({
    service: filters.services.join(','), level: filters.level, request_id: filters.request_id,
    from: fromOf(filters.range), limit: 200, before: cursor,
  }), [filters]);
  const load = useCallback(async ({ more = false, quiet = false } = {}) => {
    const id = ++sequence.current;
    setLoading(true);
    try {
      const [value, src] = await Promise.all([api(`/api/logs?${params(more ? next : null)}`),
        more ? Promise.resolve(null) : api('/api/logs/sources')]);
      if (id !== sequence.current) return;
      setData(value);
      setRows((before) => more ? [...before, ...value.logs] : value.logs);
      setNext(value.next);
      if (src) setSources(src.sources);
    } catch (error) {
      if (id === sequence.current && !quiet && error.name !== 'AbortError') flash(error.message, true);
    } finally {
      if (id === sequence.current) setLoading(false);
    }
  }, [api, params, next, flash]);
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => { if (active) { setOpen(null); loadRef.current(); } }, [active, filters]);
  useEffect(() => {
    if (!active || !follow) return undefined;
    const timer = setInterval(() => loadRef.current({ quiet: true }), LOG_REFRESH_MS);
    return () => clearInterval(timer);
  }, [active, follow]);

  const apply = (change) => setFilters((before) => ({ ...before, ...change }));
  const toggleService = (key) => apply({ services: filters.services.includes(key)
    ? filters.services.filter((s) => s !== key) : [...filters.services, key] });
  const byRequest = (id) => { setRequestForm(id); apply({ request_id: id, range: 'all' }); };
  const rowKey = (row, i) => `${row.ts}|${row.service}|${i}`;
  const known = new Set(sources.filter((s) => s.files).map((s) => s.service));

  return <>
    <div className="section-head"><div><h2>Log của các service</h2></div></div>
    <Paper className="card filters log-filters" variant="outlined" component="form" onSubmit={(e) => { e.preventDefault(); apply({ request_id: requestForm.trim() }); }}>
      <div className="log-services" role="group" aria-label="Service">
        {LOG_SERVICES.map(([key, label]) => <Chip key={key} label={label} clickable
          className={`chip log-s log-s-${key}${filters.services.includes(key) ? ' on' : ''}${known.has(key) ? '' : ' missing'}`}
          aria-pressed={filters.services.includes(key)} onClick={() => toggleService(key)} />)}
      </div>
      <FilterSelect label="Mức" className="w-sel" value={filters.level} onChange={(e) => apply({ level: e.target.value })}
        options={[['', 'Mọi mức'], ...LOG_LEVELS]} />
      <FilterSelect label="Khoảng thời gian" className="w-sel" value={filters.range} onChange={(e) => apply({ range: e.target.value })}
        options={LOG_RANGES} />
      <TextField className="grow" value={requestForm} placeholder="request_id" onChange={(e) => setRequestForm(e.target.value)}
        slotProps={{ htmlInput: { 'aria-label': 'Lọc theo request_id', maxLength: 64 } }} />
      <FixedButton type="submit" icon="filter">Lọc</FixedButton>
      <FixedButton className="ghost" icon="close" onClick={() => { setRequestForm(''); setFilters(START); }}>Bỏ lọc</FixedButton>
    </Paper>
    {filters.request_id && <Paper className="card log-request" variant="outlined" role="status">
      <div><strong>Request {filters.request_id}</strong><p className="muted">Mọi dòng log của request này trên tất cả service, theo thứ tự thời gian. Inspector có cache cho NER và vision: lần gọi trúng cache không có dòng log ở NER / vision, và một kết quả cache có thể đến từ lần gọi của request khác.</p></div>
      <div className="row"><FixedButton icon="trace" onClick={() => navigate('traces', { q: filters.request_id, range: '' })}>Mở trace</FixedButton>
        <FixedButton className="ghost" icon="close" onClick={() => { setRequestForm(''); apply({ request_id: '' }); }}>Bỏ request</FixedButton></div>
    </Paper>}
    <div className="trace-toolbar">
      <div className="log-sources muted">{sources.map((s) => <span key={s.service} className="log-source">
        <i className={`log-dot log-s-${s.service}`} aria-hidden="true" />{LOG_SERVICE_NAME[s.service]}: {s.files ? `${size(s.bytes)}${s.files > 1 ? ` · ${s.files} file` : ''}` : 'chưa có file'}
      </span>)}</div>
      <div className="row trace-actions">
        <FormControlLabel className="inline" control={<Checkbox checked={follow} onChange={(e) => setFollow(e.target.checked)} />} label="Theo dõi" />
        <FixedButton disabled={loading} icon="refresh" onClick={() => load()}>Tải lại</FixedButton>
      </div>
    </div>
    {data?.skipped > 0 && <p className="muted">Bỏ qua {num(data.skipped)} dòng không đọc được (JSON hỏng hoặc thiếu thời gian).</p>}
    <Paper className="card" variant="outlined"><div className="table-scroll"><table className="grid logs">
      <thead><tr>{['Thời gian', 'Service', 'Mức', 'Sự kiện', 'Request', 'Tóm tắt', 'Xử lý'].map((h) => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>{rows.map((row, i) => {
        const key = rowKey(row, i), expanded = open === key;
        const toggle = () => setOpen(expanded ? null : key);
        return <Fragment key={key}>
          <tr className={`clickable log-row lvl-${row.level}${expanded ? ' selected' : ''}`} tabIndex={0} aria-expanded={expanded}
            onClick={toggle} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } }}>
            <td className="nowrap">{localTime(row.ts)}</td>
            <td><span className={`chip log-s log-s-${row.service}`}>{LOG_SERVICE_NAME[row.service] || row.service}</span></td>
            <td><span className={`log-level lvl-${row.level}`}>{LEVEL_NAME[row.level] || row.level}</span></td>
            <td>{row.event}{row.status != null ? <span className="muted"> · {row.status}</span> : null}</td>
            <td>{row.request_id ? <button type="button" className="log-req" title={`Xem mọi log của request ${row.request_id}`}
              onClick={(e) => { e.stopPropagation(); byRequest(row.request_id); }}>{row.request_id}</button> : <span className="muted">—</span>}</td>
            <td className="log-summary">{logSummary(row)}</td>
            <td className="num nowrap">{row.duration_ms != null ? `${num(Math.round(row.duration_ms))} ms` : '—'}</td>
          </tr>
          {expanded && <tr className="log-detail"><td colSpan={7}><dl>{logFields(row).map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd>{v}</dd></Fragment>)}</dl></td></tr>}
        </Fragment>;
      })}</tbody>
    </table></div>
    {!rows.length && !loading && <p className="muted empty">Không có dòng log nào theo bộ lọc này.</p>}
    </Paper>
    {next && <div className="row log-more"><FixedButton disabled={loading} icon="more" onClick={() => load({ more: true })}>Tải thêm</FixedButton></div>}
  </>;
}
