import { useCallback, useEffect, useRef, useState } from 'react';
import { Checkbox, Chip, FormControlLabel, Paper, TextField } from '@mui/material';
import { FilterSelect, FixedButton, query, useAdmin } from './ui.jsx';
import { ACTIVITY_TYPES, BLOCKED_BY, RESULTS, TR_RANGES, TR_REFRESH_MS, TRACE_ONLY, activityParams, appName, duration, exportParams, hostPort, kindBadge, localTime, num, parseJson, rowKey, serviceByPlaceholder, shortId } from './traceData.js';
import { download, onActivateKey, resultBadge } from './TraceViews.jsx';
import { TraceDialog } from './TraceDialog.jsx';

// Danh sách Traces: một bảng hợp nhất (trace + traffic không giải mã) qua GET /api/activity; chi tiết mở ở panel phủ.
const DEFAULT = { range: '24h', type: 'all' };
// Khoá preset từ Monitoring có chip gỡ được; source = 'monitoring' chỉ đổi thông báo khi danh sách rỗng.
const CHIP_LABELS = {
  version: (v) => `Bản sửa: r${v}`,
  blocked_by: (v) => `Chặn bởi: ${BLOCKED_BY[v] || v}`,
  endpoint: (v) => `Endpoint: ${v}`,
  app: (v) => `Ứng dụng: ${appName(v)}`,
};
const RESULT_OPTIONS = [['', 'Mọi kết quả'], ...RESULTS.map(([key, label]) => [key, label])];
const fromPreset = (preset) => {
  const next = { ...DEFAULT };
  for (const [key, value] of Object.entries(preset)) {
    if (key === 'source') continue;
    if (key === 'range') next.range = value || 'all';
    else if (value === '' || value == null) continue;
    else next[key] = String(value);
  }
  if (next.from || next.to) delete next.range;
  if (TRACE_ONLY.some((key) => next[key]) && next.type !== 'decrypted') next.type = 'decrypted';
  return next;
};
// ISO (UTC) <-> giá trị ô datetime-local (giờ máy).
const toLocalInput = (iso) => {
  if (!iso) return '';
  const date = new Date(iso);
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
};
const fromLocalInput = (value) => (value ? new Date(value).toISOString() : '');
// Bộ lọc bỏ mọi mốc thời gian (range / from / to) để đặt mốc mới.
const withoutTime = ({ range, from, to, ...rest }) => rest;

function rowLabel(row) {
  if (row.kind === 'trace') return 'Đã giải mã';
  if (row.kind === 'tunnel') return `Tunnel · ${num(row.count)} kết nối`;
  if (row.kind === 'http') return `HTTP · ${num(row.count)} request`;
  return `CONNECT bị từ chối · ${num(row.count)} lần`;
}

// Một dòng danh sách. onOpen chỉ có với admin (viewer không mở chi tiết, dòng không bấm được).
function ActivityRow({ row, selected, onOpen, isAdmin }) {
  const key = rowKey(row), trace = row.kind === 'trace';
  const className = [trace ? `r-row-${row.result}` : `kind-${row.kind}`, onOpen && 'clickable', selected && 'selected'].filter(Boolean).join(' ');
  return <tr data-rowkey={key} className={className}
    tabIndex={onOpen ? 0 : undefined} aria-selected={onOpen ? selected : undefined}
    onClick={onOpen ? () => onOpen(row) : undefined} onKeyDown={onOpen ? onActivateKey(() => onOpen(row)) : undefined}>
    <td className="c-target">{(trace || row.kind === 'http') && <div className="mono" title={`${row.method} ${row.path}`}><strong>{row.method}</strong> {row.path}</div>}
      <div className="mono keys" title={hostPort(row)}>{hostPort(row)}</div></td>
    <td>{trace ? <>{resultBadge(row)}{row.blocked_by && <div className="keys block-text">{BLOCKED_BY[row.blocked_by] || row.blocked_by}</div>}
      {row.policy_version ? <div className="keys">{`rule r${row.policy_version}`}</div> : null}</> : '—'}</td>
    <td className="c-id mono" title={trace ? row.key : undefined}>{trace ? shortId(row.key) : '—'}</td>
    {isAdmin && <td className="c-input">{trace && row.preview
      ? <span className="input-link" title={row.preview}>{row.preview}</span> : '—'}</td>}
    <td className="c-time">{localTime(row.ts)}</td>
    <td className="c-kind"><span className={`badge ${kindBadge(row.kind)}`}>{rowLabel(row)}</span></td>
    <td className="num">{trace ? num(row.tokens) : '—'}</td>
    <td className="num">{trace ? duration(row.duration_ms) : '—'}</td>
  </tr>;
}

export default function Traces({ active, preset, traceId, onTrace }) {
  const { api, isAdmin, clearSession } = useAdmin();
  const [filters, setFilters] = useState(() => (preset ? fromPreset(preset) : DEFAULT));
  const [text, setText] = useState(() => filters.q || '');
  const [custom, setCustom] = useState({ from: '', to: '' });
  const [customPending, setCustomPending] = useState(false);
  const [fromMonitor, setFromMonitor] = useState(false);  // mở từ Monitoring: rỗng thì nói rõ là hết thời gian lưu
  const [rows, setRows] = useState([]);
  const [cursor, setCursor] = useState({ next: null, window: null });
  const [paged, setPaged] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [auto, setAuto] = useState(true);
  const [connection, setConnection] = useState(null);  // dòng gộp đang mở (không có URL, không gọi chi tiết)
  const [detail, setDetail] = useState(null);
  const [detailError, setDetailError] = useState('');
  const sequence = useRef(0), detailSequence = useRef(0), loadingRef = useRef(false), lastKey = useRef(null);
  const exports = useRef(new AbortController());
  useEffect(() => () => { exports.current.abort(); sequence.current++; detailSequence.current++; }, []);

  // Trang đầu (range) hoặc trang sau (cursor + cửa sổ đã giải quyết ở trang đầu).
  const fetchPage = useCallback(async ({ more = false, quiet = false } = {}) => {
    const id = ++sequence.current;
    setLoading(true);
    loadingRef.current = true;
    try {
      const params = more ? activityParams(filters, { window: cursor.window, cursor: cursor.next }) : activityParams(filters);
      const data = await api(`/api/activity?${query(params)}`);
      if (id !== sequence.current) return;
      setRows(before => (more ? [...before, ...data.rows] : data.rows));
      setCursor({ next: data.next, window: more ? cursor.window : data.window });
      setPaged(more);
      setError('');
    } catch (failure) {
      if (id === sequence.current && !quiet && failure.name !== 'AbortError') setError(failure.message);
    } finally {
      if (id === sequence.current) {
        setLoading(false);
        loadingRef.current = false;
      }
    }
  }, [api, filters, cursor]);
  const fetchRef = useRef(fetchPage);
  fetchRef.current = fetchPage;

  useEffect(() => {
    if (active) fetchRef.current();
    else {
      sequence.current++;
      setLoading(false);
      loadingRef.current = false;
    }
  }, [active, filters]);

  // Preset từ Monitoring (Logs cũng dùng): áp bộ lọc mới.
  useEffect(() => {
    if (!preset) {
      setFromMonitor(false);
      return;
    }
    const next = fromPreset(preset);
    setFilters(next);
    setText(next.q || '');
    setCustomPending(false);
    setFromMonitor(preset.source === 'monitoring');
    setCustom({ from: toLocalInput(next.from), to: toLocalInput(next.to) });
  }, [preset]);

  const selected = traceId ? { kind: 'trace', key: traceId } : connection;
  const selectedKey = selected ? rowKey(selected) : null;
  const index = selectedKey ? rows.findIndex(row => rowKey(row) === selectedKey) : -1;
  const before = index > 0 ? rows[index - 1] : null;
  const after = index >= 0 && index < rows.length - 1 ? rows[index + 1] : null;

  // Auto refresh 5 giây: chỉ trang đầu; tạm dừng khi đang mở chi tiết hoặc đã tải thêm.
  useEffect(() => {
    if (!active || !auto || paged || selectedKey) return undefined;
    const timer = setInterval(() => {
      if (!document.hidden && !loadingRef.current) fetchRef.current({ quiet: true });
    }, TR_REFRESH_MS);
    return () => clearInterval(timer);
  }, [active, auto, paged, selectedKey]);

  // Chi tiết trace: chỉ admin, chỉ trace đang mở theo URL (kể cả ngoài trang đầu).
  useEffect(() => {
    if (!active || !traceId || !isAdmin) {
      detailSequence.current++;
      setDetail(null);
      setDetailError('');
      return undefined;
    }
    const seq = ++detailSequence.current;
    setDetail(null);
    setDetailError('');
    api(`/api/traces/${encodeURIComponent(traceId)}`).then(trace => {
      if (seq !== detailSequence.current) return;
      setDetail({ ...trace, body: parseJson(trace.request?.body), methods: serviceByPlaceholder(trace.findings || []) });
    }).catch(failure => {
      if (seq === detailSequence.current && failure.name !== 'AbortError') setDetailError(failure.message);
    });
    return undefined;
  }, [active, traceId, isAdmin, api]);

  // Viewer không có chi tiết: link #traces/<id> chỉ quay về danh sách.
  useEffect(() => {
    if (traceId && !isAdmin) {
      setConnection(null);
      onTrace(null, 'replace');
    }
  }, [traceId, isAdmin]);

  function show(row, mode = 'push') {
    lastKey.current = rowKey(row);
    if (row.kind === 'trace') {
      setConnection(null);
      onTrace(row.key, mode);
    } else {
      onTrace(null, 'replace');
      setConnection(row);
    }
  }
  function close() {
    const key = lastKey.current;
    setConnection(null);
    if (traceId) onTrace(null, 'replace');
    if (key) requestAnimationFrame(() => [...document.querySelectorAll('tr[data-rowkey]')].find(node => node.dataset.rowkey === key)?.focus());
  }
  const showPrev = () => before && show(before, 'replace');
  const showNext = () => after && show(after, 'replace');
  // Phím tắt khi đang mở chi tiết: Esc đóng, ↑ / k và ↓ / j chuyển dòng. Không có deps: đăng ký lại mỗi lần render
  // để handler luôn thấy before / after mới nhất. Bỏ qua khi tiêu điểm ở tab, menu hoặc ô nhập.
  useEffect(() => {
    if (!selected || !active) return undefined;
    const keydown = event => {
      if (['INPUT', 'SELECT', 'TEXTAREA'].includes(event.target.tagName) || event.target.isContentEditable) return;
      if (event.target.closest?.('[role=tab], [role=tablist], [role=menu], [role=listbox]')) return;
      if (event.key === 'Escape') close();
      if (['ArrowUp', 'k'].includes(event.key) && before) {
        event.preventDefault();
        showPrev();
      }
      if (['ArrowDown', 'j'].includes(event.key) && after) {
        event.preventDefault();
        showNext();
      }
    };
    document.addEventListener('keydown', keydown);
    return () => document.removeEventListener('keydown', keydown);
  });

  function change(key, value) {
    const next = { ...filters };
    setFromMonitor(false);
    if (value === '' || value == null) delete next[key];
    else next[key] = value;
    // Không giải mã chỉ có tunnel / HTTP / CONNECT: bộ lọc chỉ dành cho trace bị bỏ (API trả 400 nếu còn).
    if (key === 'type' && value === 'undecrypted') for (const traceKey of TRACE_ONLY) delete next[traceKey];
    // Chọn bộ lọc chỉ dành cho trace thì Loại chuyển sang Đã giải mã.
    if (TRACE_ONLY.includes(key) && value && next.type !== 'decrypted') next.type = 'decrypted';
    setFilters(next);
  }
  function pickRange(value) {
    setFromMonitor(false);
    if (value === 'custom') {
      setCustomPending(true);
      return;
    }
    setCustomPending(false);
    setFilters({ ...withoutTime(filters), range: value });
  }
  function applyCustom() {
    setFromMonitor(false);
    const next = withoutTime(filters);
    if (custom.from) next.from = fromLocalInput(custom.from);
    if (custom.to) next.to = fromLocalInput(custom.to);
    if (!next.from && !next.to) return;
    setCustomPending(false);
    setFilters(next);
  }
  function reset() {
    setFromMonitor(false);
    setCustomPending(false);
    setText('');
    setCustom({ from: '', to: '' });
    setFilters(DEFAULT);
  }
  async function exportTraces() {
    try {
      const response = await fetch(`/api/traces/export?${query(exportParams(filters))}`, { credentials: 'same-origin', signal: exports.current.signal });
      if (response.status === 401) clearSession();
      if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || `Lỗi ${response.status}`);
      download(`traces-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '')}.jsonl`, await response.text(), 'application/x-ndjson');
      if (response.headers.get('x-traces-truncated') === '1') setError('Chỉ xuất 200 trace mới nhất theo bộ lọc.');
    } catch (failure) {
      if (failure.name !== 'AbortError') setError(failure.message);
    }
  }

  const timeValue = customPending || filters.from || filters.to ? 'custom' : filters.range || '24h';
  const chips = Object.keys(CHIP_LABELS).filter(key => filters[key]);
  const nav = { hasPrev: !!before, hasNext: !!after, onPrev: showPrev, onNext: showNext };
  const columns = [['Đích', 'c-target'], ['Kết quả', 'c-result'], ['Trace ID', 'c-id'], ...(isAdmin ? [['Input', 'c-input']] : []), ['Thời điểm', 'c-time'], ['Loại', 'c-kind'],
    ['Token', 'num c-token'], ['Thời lượng', 'num c-dur']];
  return <>
    <div className="activity">
      <div className="trace-toolbar"><h2>Traces</h2><div className="row trace-actions">
        <FormControlLabel className="inline" control={<Checkbox checked={auto} onChange={event => setAuto(event.target.checked)} />} label="Tự tải 5 giây" />
        <FixedButton icon="refresh" disabled={loading} onClick={() => fetchRef.current()}>Tải lại</FixedButton>
        {isAdmin && <FixedButton className="w-wide" icon="download" aria-label="Xuất trace JSONL" title="Xuất trace JSONL" onClick={exportTraces}>Xuất JSONL</FixedButton>}
      </div></div>
      <Paper className="card filters" component="form" variant="outlined" onSubmit={event => { event.preventDefault(); change('q', text.trim()); }}>
        <TextField className="grow" value={text} placeholder="Tìm id, host, path hoặc ứng dụng" onChange={event => setText(event.target.value)}
          slotProps={{ htmlInput: { 'aria-label': 'Tìm kiếm', maxLength: 200 } }} />
        <FilterSelect label="Thời gian" value={timeValue} options={TR_RANGES} onChange={event => pickRange(event.target.value)} />
        {timeValue === 'custom' && <span className="row">
          <TextField type="datetime-local" value={custom.from} onChange={event => setCustom({ ...custom, from: event.target.value })} slotProps={{ htmlInput: { 'aria-label': 'Từ' } }} />→
          <TextField type="datetime-local" value={custom.to} onChange={event => setCustom({ ...custom, to: event.target.value })} slotProps={{ htmlInput: { 'aria-label': 'Đến' } }} />
          <FixedButton icon="check" onClick={applyCustom}>Áp dụng</FixedButton></span>}
        <FilterSelect label="Loại" value={filters.type || 'all'} options={ACTIVITY_TYPES} onChange={event => change('type', event.target.value)} />
        <FilterSelect label="Kết quả" value={filters.result || ''} options={RESULT_OPTIONS} onChange={event => change('result', event.target.value)} />
        <FixedButton className="ghost" icon="close" onClick={reset}>Bỏ lọc</FixedButton>
        <span className="spacer" />
        {chips.length > 0 && <div className="active-filters" aria-label="Bộ lọc đang áp dụng">
          {chips.map(key => {
            const label = CHIP_LABELS[key](filters[key]);
            return <Chip key={key} className="active-filter" label={label} aria-label={`Bỏ lọc ${label}`} onDelete={() => change(key, '')} onClick={() => change(key, '')} />;
          })}
        </div>}
      </Paper>
      {error && <p className="error" role="alert">{error}</p>}
      <Paper className="table-scroll" variant="outlined"><table className="grid traces" aria-label="Traces">
        <thead><tr>{columns.map(([h, cls]) => <th key={h} className={cls || undefined}>{h}</th>)}</tr></thead>
        <tbody>{rows.map(row => <ActivityRow key={rowKey(row)} row={row} isAdmin={isAdmin} selected={rowKey(row) === selectedKey} onOpen={isAdmin ? show : null} />)}</tbody></table>
        {!rows.length && <p className="muted empty">{loading ? 'Đang tải…' : fromMonitor
          ? 'Không còn trace chi tiết khớp trong thời gian lưu.' : 'Không có hoạt động nào khớp bộ lọc.'}</p>}
        {cursor.next && <div className="row center"><FixedButton disabled={loading} icon="more" onClick={() => fetchRef.current({ more: true })}>Tải thêm</FixedButton></div>}
      </Paper>
    </div>
    <TraceDialog open={!!selected} onClose={close} nav={nav} trace={detail && detail.id === traceId ? detail : null}
      connection={connection} error={detailError} isAdmin={isAdmin} />
  </>;
}
