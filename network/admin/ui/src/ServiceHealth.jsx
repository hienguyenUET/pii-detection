import { useEffect, useRef, useState } from 'react';
import { Dialog, DialogActions, DialogContent, DialogTitle, Paper, TextField, Tooltip } from '@mui/material';
import { FixedButton, FilterSelect, query, useAdmin } from './ui.jsx';
import { localTime } from './traceData.js';
import {
  CURRENT, DEFAULT_RANGE, HEALTH_RANGES, HEALTH_SERVICES, RESTART_IMPACT, TARGET_NAME, cellState, eventsFor, localInput,
  position, rangeQuery, restartBlocked, resultText, span, uptimeText,
} from './healthData.js';
import './health.css';

const REFRESH_MS = 30000; // bên giám sát lấy mẫu 30 giây / lần
const FAST_REFRESH_MS = 3000; // trong lúc có service đang restart
const CELL_TEXT = { up: 'Chạy', partial: 'Có lúc down', down: 'Down quá nửa thời gian', disabled: 'Đã tắt', none: 'Không có dữ liệu', future: 'Chưa tới' };
const LEGEND = ['up', 'partial', 'down', 'disabled', 'none'];

// Monitoring › Service: mỗi service một panel (uptime / downtime trong khoảng đã chọn, sự cố, restart).
export default function ServiceHealth({ active }) {
  const { api, flash, isAdmin } = useAdmin();
  const [range, setRange] = useState(DEFAULT_RANGE);
  const [custom, setCustom] = useState(() => ({ from: localInput(Date.now() - 7 * 86400000), to: '' }));
  const [params, setParams] = useState({ range: DEFAULT_RANGE });
  const [data, setData] = useState(null), [loading, setLoading] = useState(false);
  const [confirming, setConfirming] = useState(null), [sending, setSending] = useState(false);
  const [customError, setCustomError] = useState('');
  const sequence = useRef(0);

  async function load() {
    const id = ++sequence.current;
    setLoading(true);
    try {
      const value = await api(`/api/services/health?${query(params)}`);
      if (id === sequence.current) setData(value);
    } catch (error) {
      if (id === sequence.current && error.name !== 'AbortError') flash(error.message, true);
    } finally {
      if (id === sequence.current) setLoading(false);
    }
  }
  useEffect(() => () => { sequence.current++; }, []);
  useEffect(() => {
    if (!active) { sequence.current++; return undefined; }
    load();
    const restarting = Object.values(data?.control?.services || {}).some(s => s.restarting);
    const timer = setInterval(load, restarting ? FAST_REFRESH_MS : REFRESH_MS);
    return () => clearInterval(timer);
  }, [active, params, Object.values(data?.control?.services || {}).some(s => s.restarting)]);

  function chooseRange(value) {
    setRange(value);
    setCustomError('');
    if (value !== 'custom') setParams({ range: value });
  }
  function applyCustom(e) {
    e.preventDefault();
    try {
      setParams(rangeQuery('custom', custom.from, custom.to));
      setCustomError('');
    } catch (error) {
      setCustomError(error.message);
    }
  }
  async function restart() {
    const target = confirming;
    setSending(true);
    try {
      await api(`/api/services/${target}/restart`, {});
      flash(`Đã gửi yêu cầu restart ${TARGET_NAME[target]}`);
      setConfirming(null);
      load();
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    } finally {
      setSending(false);
    }
  }

  const control = data?.control;
  const services = data?.services;
  return <>
    <Paper className="card filters" variant="outlined" component="form" onSubmit={applyCustom} aria-label="Khoảng thời gian">
      <FilterSelect label="Khoảng thời gian" value={range} options={HEALTH_RANGES} onChange={e => chooseRange(e.target.value)} />
      {range === 'custom' && <>
        <TextField size="small" type="datetime-local" label="Từ" value={custom.from} required
          onChange={e => setCustom({ ...custom, from: e.target.value })} slotProps={{ inputLabel: { shrink: true } }} />
        <TextField size="small" type="datetime-local" label="Đến (trống = bây giờ)" value={custom.to}
          onChange={e => setCustom({ ...custom, to: e.target.value })} slotProps={{ inputLabel: { shrink: true } }} />
        <FixedButton type="submit" icon="check">Áp dụng</FixedButton>
      </>}
      <span className="spacer" />
      <FixedButton disabled={loading} icon="refresh" onClick={load}>Tải lại</FixedButton>
      {customError && <p className="error hl-error" role="alert">{customError}</p>}
    </Paper>
    {data && <p className="muted small hl-meta">
      {`${localTime(data.window.start)} – ${localTime(data.window.end)} · mỗi ô ${span(data.window.cell_seconds)} · `}
      {control?.available
        ? `Bên giám sát: ${control.mode === 'docker' ? 'container control (Docker)' : 'uv run proxy (stack.py)'}`
        : <span className="warn-text">{`Không kết nối được bên giám sát (${control?.reason || 'không rõ'}): không restart được.`}</span>}
    </p>}
    <div className="hl-legend muted small" aria-label="Chú thích màu">
      {LEGEND.map(state => <span key={state}><i className={`hl-swatch hl-${state}`} />{CELL_TEXT[state]}</span>)}
    </div>
    {!data ? <p role="status">Đang tải…</p> : data.empty
      ? <p className="muted empty">Chưa có số liệu: chạy <code>uv run proxy</code> (máy dev) hoặc container <code>control</code> (Docker) để bắt đầu ghi health.</p>
      : <div className="hl-panels">
        {HEALTH_SERVICES.map(([key, name]) => <Panel key={key} service={key} name={name} item={services[key]} data={data}
          isAdmin={isAdmin} onRestart={setConfirming} />)}
      </div>}
    <Dialog open={!!confirming} onClose={() => !sending && setConfirming(null)} aria-labelledby="restart-title" maxWidth="xs" fullWidth>
      {confirming && <>
        <DialogTitle id="restart-title">{`Restart ${TARGET_NAME[confirming]}?`}</DialogTitle>
        <DialogContent><p>{RESTART_IMPACT[confirming]}</p><p className="muted small">Mỗi service restart tối đa 1 lần / phút. Lần restart được ghi lại cùng tên tài khoản.</p></DialogContent>
        <DialogActions>
          <FixedButton className="ghost" icon="close" disabled={sending} onClick={() => setConfirming(null)}>Huỷ</FixedButton>
          <FixedButton className="danger" variant="contained" icon="refresh" disabled={sending} onClick={restart}>Restart</FixedButton>
        </DialogActions>
      </>}
    </Dialog>
  </>;
}

function Panel({ service, name, item, data, isAdmin, onRestart }) {
  const [all, setAll] = useState(false);
  const target = data.targets[service];
  const blocked = restartBlocked(data.control, target);
  const restarting = data.control?.services?.[target]?.restarting;
  const [statusText, statusClass] = CURRENT[item.current] || CURRENT.unknown;
  const events = eventsFor(data.events, target);
  const incidents = all ? item.incidents : item.incidents.slice(0, 3);
  const cellMs = data.window.cell_seconds * 1000, start = Date.parse(data.window.start);
  const button = <FixedButton className="w-wide" icon="refresh" disabled={!!blocked} aria-label={`Restart ${name}`}
    onClick={() => onRestart(target)}>{restarting ? 'Đang restart' : 'Restart'}</FixedButton>;
  return <Paper className="card hl-panel" variant="outlined" component="section" aria-label={`Service ${name}`}>
    <div className="hl-head">
      <h3><span className={`chip log-s log-s-${service}`}>{name}</span></h3>
      <span className={`badge ${statusClass}`}>{statusText}</span>
      <span className="spacer" />
      {isAdmin && (blocked ? <Tooltip title={blocked}><span>{button}</span></Tooltip> : button)}
    </div>
    {target === 'vision' && <p className="muted small hl-note">OCR và VLM chạy chung process vision: restart một bên là restart cả hai.</p>}
    <div className="hl-stats">
      <Stat label="Uptime" value={uptimeText(item.uptime)} hint="khi có dữ liệu" />
      <Stat label="Down" value={span(item.down_seconds)} hint={`${item.incident_count} sự cố`} />
      <Stat label="Không có dữ liệu" value={span(item.none_seconds)} hint="giám sát tắt" />
      <Stat label="Healthz" value={item.latency_ms == null ? '—' : `${item.latency_ms} ms`} hint="trung bình" />
    </div>
    <div className="hl-bar-wrap">
      <div className="hl-bar" role="img" aria-label={`Uptime của ${name}: ${uptimeText(item.uptime)}, down ${span(item.down_seconds)}`}>
        {item.cells.map((cell, i) => {
          const state = cellState(cell);
          const from = new Date(start + i * cellMs), to = new Date(start + (i + 1) * cellMs);
          const tip = `${localTime(from)} – ${localTime(to)}\n${CELL_TEXT[state]}${cell.down ? ` · down ${span(cell.down)}` : ''}${cell.none && state !== 'future' ? ` · không có dữ liệu ${span(cell.none)}` : ''}`;
          return <Tooltip key={i} title={<span className="tip-text">{tip}</span>} disableInteractive enterDelay={0}><i className={`hl-cell hl-${state}`} /></Tooltip>;
        })}
      </div>
      <div className="hl-marks" aria-hidden="true">
        {events.filter(e => e.result === 'requested').map((e, i) => {
          const left = position(e.at, data.window);
          return left == null ? null : <Tooltip key={i} title={`${localTime(e.at)}: restart bởi ${e.actor || '?'}`}><i className="hl-mark" style={{ left: `${left}%` }} /></Tooltip>;
        })}
      </div>
      <div className="hl-axis muted small"><span>{localTime(data.window.start)}</span><span>{localTime(data.window.end)}</span></div>
    </div>
    <h4>Sự cố</h4>
    {incidents.length ? <ul className="hl-list">{incidents.map((x, i) => <li key={i}>
      <span className="badge block">{x.end ? span(x.seconds) : 'đang diễn ra'}</span>
      <span>{`${localTime(x.start)} – ${x.end ? localTime(x.end) : 'bây giờ'}`}</span>
    </li>)}</ul> : <p className="muted small">Không có sự cố trong khoảng này.</p>}
    {item.incidents.length > 3 && <FixedButton className="ghost" onClick={() => setAll(!all)}>{all ? 'Thu gọn' : `Xem cả ${item.incidents.length}`}</FixedButton>}
    {events.length > 0 && <>
      <h4>Restart</h4>
      <ul className="hl-list">{events.slice(0, 5).map((e, i) => <li key={i}>
        <span className={`badge ${e.result === 'failed' ? 'block' : e.result === 'ok' ? 'active' : 'warn'}`}>{resultText(e.result)}</span>
        <span>{`${localTime(e.at)}${e.actor ? ` · ${e.actor}` : ''}`}</span>
      </li>)}</ul>
    </>}
  </Paper>;
}

function Stat({ label, value, hint }) {
  return <div className="hl-stat"><div className="kpi-label">{label}</div><div className="hl-value">{value}</div><div className="kpi-hint">{hint}</div></div>;
}
