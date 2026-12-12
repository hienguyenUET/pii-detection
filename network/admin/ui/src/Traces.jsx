import { useCallback, useEffect, useRef, useState } from 'react';
import { Checkbox, FormControlLabel, Paper, TextField } from '@mui/material';
import { FilterSelect, FixedButton, query, useAdmin } from './ui.jsx';
import { CAPTURES, PAGE_SIZES, RESULTS, SORTS, TR_RANGES, activityParams, duration, exportParams, exportSkipped, localTime, num, parseJson, rowKey, serviceByPlaceholder } from './traceData.js';
import { FilterMenu } from './TraceFilters.jsx';
import { download, onActivateKey, resultBadge, resultKey } from './TraceViews.jsx';
import { TraceDialog } from './TraceDialog.jsx';

// Danh sách Traces qua GET /api/activity: mỗi request proxy đã xử lý một dòng, như mitmweb / MLflow
// (docs/design/2026-12-12-trace-filters-capture.md). Traffic không giải mã xem ở Endpoint › Đã gặp. Chi tiết mở ở
// panel phủ.
const DEFAULT = { range: '24h' };
const PAGE_SIZE = 20;
// Preset từ Monitoring đặt các khoá của menu Bộ lọc (thành chip gỡ được); source = 'monitoring' chỉ đổi thông báo
// khi danh sách rỗng.
const RESULT_OPTIONS = [['', 'Mọi kết quả'], ...RESULTS.map(([key, label]) => [key, label])];
const fromPreset = (preset) => {
  const next = { ...DEFAULT };
  for (const [key, value] of Object.entries(preset)) {
    if (key === 'source' || key === 'type') continue;  // type: preset cũ có Loại, nay chỉ còn trace
    if (key === 'range') next.range = value || 'all';
    else if (value === '' || value == null) continue;
    else next[key] = String(value);
  }
  if (next.from || next.to) delete next.range;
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

// Một dòng danh sách. onOpen chỉ có với admin (viewer không mở chi tiết, dòng không bấm được).
// Chip thời lượng: chậm (≥ 1 giây) và rất chậm (≥ 10 giây) đổi màu, luôn kèm số.
const durationTier = (ms) => (ms == null ? '' : ms >= 10000 ? 'very-slow' : ms >= 1000 ? 'slow' : 'fast');

function ActivityRow({ row, index, selected, onOpen }) {
  const key = rowKey(row);
  const className = [`r-row-${row.result}`, onOpen && 'clickable', selected && 'selected'].filter(Boolean).join(' ');
  return <tr data-rowkey={key} className={className}
    tabIndex={onOpen ? 0 : undefined} aria-selected={onOpen ? selected : undefined}
    onClick={onOpen ? () => onOpen(row) : undefined} onKeyDown={onOpen ? onActivateKey(() => onOpen(row)) : undefined}>
    <td className="num c-no">{num(index)}</td>
    <td className="c-id mono">{row.key}</td>
    <td className="c-target"><div className="mono" title={`${row.method || ''} ${row.path}`}><strong>{row.method}</strong> {row.path}</div>
      <div className="mono keys" title={row.host}>{row.host}{row.model ? ` · ${row.model}` : ''}
        {row.capture === 'reverse' && <span className="badge capture" title="Client gọi qua base URL (reverse proxy)">{CAPTURES.reverse}</span>}</div></td>
    <td>{resultBadge(row, { withStatus: false })}</td>
    <td className="num c-status">{row.status == null ? '—'
      : <span className={`chip status-chip st-${resultKey(row)}`}>{row.status}</span>}</td>
    <td className="c-dur">{row.duration_ms == null ? '—'
      : <span className={`chip dur-chip ${durationTier(row.duration_ms)}`}>{duration(row.duration_ms)}</span>}</td>
    <td className="c-time">{localTime(row.ts)}</td>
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
  // Phân trang bằng cursor: cursors[i] mở trang i (trang 0 không cần); window = cửa sổ thời gian trang 0 trả về,
  // giữ nguyên cho các trang sau để trace mới không làm dịch trang.
  const [paging, setPaging] = useState({ page: 0, cursors: [null], window: null, total: 0 });
  const [pageSize, setPageSize] = useState(PAGE_SIZE);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [detail, setDetail] = useState(null);
  const [detailError, setDetailError] = useState('');
  const sequence = useRef(0), detailSequence = useRef(0), loadingRef = useRef(false), lastKey = useRef(null);
  const exports = useRef(new AbortController());
  useEffect(() => () => { exports.current.abort(); sequence.current++; detailSequence.current++; }, []);

  // Trang 0 (range, lấy lại cửa sổ và tổng số) hoặc trang page (cursor + cửa sổ của trang 0).
  const fetchPage = useCallback(async (page = 0) => {
    const id = ++sequence.current;
    setLoading(true);
    loadingRef.current = true;
    try {
      const params = page ? activityParams(filters, { window: paging.window, cursor: paging.cursors[page], limit: pageSize })
        : activityParams(filters, { limit: pageSize });
      const data = await api(`/api/activity?${query(params)}`);
      if (id !== sequence.current) return;
      setRows(data.rows);
      setPaging(before => {
        const cursors = page ? before.cursors.slice(0, page + 1) : [null];
        if (data.next) cursors[page + 1] = data.next;
        return { page, cursors, window: page ? before.window : data.window, total: page ? before.total : data.total ?? data.rows.length };
      });
      setError('');
    } catch (failure) {
      if (id === sequence.current && failure.name !== 'AbortError') setError(failure.message);
    } finally {
      if (id === sequence.current) {
        setLoading(false);
        loadingRef.current = false;
      }
    }
  }, [api, filters, paging, pageSize]);
  const fetchRef = useRef(fetchPage);
  fetchRef.current = fetchPage;

  useEffect(() => {
    if (active) fetchRef.current();
    else {
      sequence.current++;
      setLoading(false);
      loadingRef.current = false;
    }
  }, [active, filters, pageSize]);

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

  const selected = traceId ? { kind: 'trace', key: traceId } : null;
  const selectedKey = selected ? rowKey(selected) : null;
  const index = selectedKey ? rows.findIndex(row => rowKey(row) === selectedKey) : -1;
  const before = index > 0 ? rows[index - 1] : null;
  const after = index >= 0 && index < rows.length - 1 ? rows[index + 1] : null;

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
    if (traceId && !isAdmin) onTrace(null, 'replace');
  }, [traceId, isAdmin]);

  function show(row, mode = 'push') {
    lastKey.current = rowKey(row);
    onTrace(row.key, mode);
  }
  function close() {
    const key = lastKey.current;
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
    changeMany({ [key]: value });
  }
  function changeMany(changes) {
    const next = { ...filters };
    setFromMonitor(false);
    for (const [key, value] of Object.entries(changes)) {
      if (value === '' || value == null) delete next[key];
      else next[key] = value;
    }
    if (!next.q) delete next.content;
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
      const skipped = exportSkipped(filters);
      const notes = [response.headers.get('x-traces-truncated') === '1' && 'Chỉ xuất 200 trace mới nhất theo bộ lọc.',
        skipped.length && `File xuất không áp bộ lọc: ${skipped.join(', ')} (chỉ áp được một giá trị mỗi trường).`].filter(Boolean);
      if (notes.length) setError(notes.join(' '));
    } catch (failure) {
      if (failure.name !== 'AbortError') setError(failure.message);
    }
  }

  const pages = Math.max(1, Math.ceil(paging.total / pageSize));
  const firstRow = rows.length ? paging.page * pageSize + 1 : 0;
  const hasNext = Boolean(paging.cursors[paging.page + 1]);
  const timeValue = customPending || filters.from || filters.to ? 'custom' : filters.range || '24h';
  const nav = { hasPrev: !!before, hasNext: !!after, onPrev: showPrev, onNext: showNext };
  const columns = [['#', 'num c-no'], ['Trace ID', 'c-id'], ['Đích', 'c-target'], ['Kết quả', 'c-result'], ['Status', 'num c-status'],
    ['Thời lượng', 'c-dur'], ['Thời điểm', 'c-time']];
  return <>
    <div className="activity">
      <div className="trace-toolbar"><h2>Traces</h2><div className="row trace-actions">
        <FixedButton icon="refresh" disabled={loading} onClick={() => fetchRef.current(0)}>Tải lại</FixedButton>
        {isAdmin && <FixedButton className="w-wide" icon="download" aria-label="Xuất trace JSONL" title="Xuất trace JSONL" onClick={exportTraces}>Xuất JSONL</FixedButton>}
      </div></div>
      <Paper className="card filters" component="form" variant="outlined" onSubmit={event => { event.preventDefault(); change('q', text.trim()); }}>
        <TextField className="grow" value={text} placeholder={filters.content === '1' ? 'Tìm id, host, path, ứng dụng hoặc nội dung đã che' : 'Tìm id, host, path hoặc ứng dụng'}
          onChange={event => setText(event.target.value)}
          slotProps={{ htmlInput: { 'aria-label': 'Tìm kiếm', maxLength: 200 } }} />
        {isAdmin && <FormControlLabel className="inline" label="Tìm cả nội dung" control={<Checkbox checked={filters.content === '1'}
          onChange={event => changeMany({ q: text.trim(), content: event.target.checked ? '1' : '' })} />} />}
        <FilterSelect label="Thời gian" value={timeValue} options={TR_RANGES} onChange={event => pickRange(event.target.value)} />
        {timeValue === 'custom' && <span className="row">
          <TextField type="datetime-local" value={custom.from} onChange={event => setCustom({ ...custom, from: event.target.value })} slotProps={{ htmlInput: { 'aria-label': 'Từ' } }} />→
          <TextField type="datetime-local" value={custom.to} onChange={event => setCustom({ ...custom, to: event.target.value })} slotProps={{ htmlInput: { 'aria-label': 'Đến' } }} />
          <FixedButton icon="check" onClick={applyCustom}>Áp dụng</FixedButton></span>}
        <FilterSelect label="Kết quả" value={filters.result || ''} options={RESULT_OPTIONS} onChange={event => change('result', event.target.value)} />
        <FilterSelect label="Sắp xếp" value={filters.sort || 'time'} options={SORTS} onChange={event => change('sort', event.target.value === 'time' ? '' : event.target.value)} />
        <FilterMenu filters={filters} onChange={changeMany} active={active} />
        <FixedButton className="ghost" icon="close" onClick={reset}>Bỏ lọc</FixedButton>
      </Paper>
      {error && <p className="error" role="alert">{error}</p>}
      <Paper className="table-scroll" variant="outlined"><table className="grid traces" aria-label="Traces">
        <thead><tr>{columns.map(([h, cls]) => <th key={h} className={cls || undefined}>{h}</th>)}</tr></thead>
        <tbody>{rows.map((row, i) => <ActivityRow key={rowKey(row)} row={row} index={paging.page * pageSize + i + 1} selected={rowKey(row) === selectedKey} onOpen={isAdmin ? show : null} />)}</tbody></table>
        {!rows.length && <p className="muted empty">{loading ? 'Đang tải…' : fromMonitor
          ? 'Không còn trace chi tiết khớp trong thời gian lưu.' : 'Không có request nào khớp bộ lọc. Traffic không giải mã (tunnel, HTTP thường) xem ở Endpoint › Đã gặp.'}</p>}
      </Paper>
      <nav className="pager" aria-label="Phân trang Traces">
        <span className="muted pager-label" aria-hidden="true">Số dòng mỗi trang</span>
        <FilterSelect className="page-size" label="Số dòng mỗi trang" value={pageSize} options={PAGE_SIZES.map(n => [n, String(n)])}
          onChange={event => setPageSize(Number(event.target.value))} />
        <span className="pager-info" role="status">{rows.length
          ? `${num(firstRow)}–${num(firstRow + rows.length - 1)} / ${num(paging.total)} · Trang ${num(paging.page + 1)} / ${num(pages)}`
          : '0 / 0'}</span>
        <span className="pager-buttons">
          <FixedButton className="ghost" icon="first" disabled={loading || paging.page === 0} onClick={() => fetchRef.current(0)}>Trang đầu</FixedButton>
          <FixedButton className="ghost" icon="prev" disabled={loading || paging.page === 0} onClick={() => fetchRef.current(paging.page - 1)}>Trước</FixedButton>
          <FixedButton className="ghost" endIcon="next" disabled={loading || !hasNext} onClick={() => fetchRef.current(paging.page + 1)}>Sau</FixedButton></span>
      </nav>
    </div>
    <TraceDialog open={!!selected} onClose={close} nav={nav} trace={detail && detail.id === traceId ? detail : null}
      error={detailError} isAdmin={isAdmin} />
  </>;
}
