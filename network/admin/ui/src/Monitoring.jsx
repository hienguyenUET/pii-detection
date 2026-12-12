import { Children, useEffect, useRef, useState } from 'react';
import { ButtonBase, Checkbox, FormControlLabel, Tab, Tabs, Tooltip, Paper, useMediaQuery } from '@mui/material';
import { FixedButton, FilterSelect, useAdmin } from './ui.jsx';
import { Icon } from './icons.jsx';
import { BLOCKED_BY, MONITOR_TABS, SERVICES, routeOf, appName, metricWindow, num, pct, duration, localTime } from './traceData.js';
import ServiceHealth from './ServiceHealth.jsx';

const MO_RANGES = [['24h', '24 giờ'], ['7d', '7 ngày'], ['30d', '30 ngày'], ['90d', '90 ngày'], ['all', 'Tất cả']];
const compact = new Intl.NumberFormat('vi-VN', { notation: 'compact', maximumFractionDigits: 2 });
const TOKENS = [['input_tokens', 'Token vào'], ['output_tokens', 'Token ra']];
const HTTP = [['1xx', 'cancelled'], ['2xx', 'passed'], ['3xx', 'filtered'], ['4xx', 'error'], ['5xx', 'blocked']];
const GROUPS = [['app', 'Ứng dụng'], ['endpoint', 'Endpoint'], ['model', 'Model']];
const OUTCOMES = [['passed', 'Cho qua'], ['filtered', 'Đã che rồi gửi'], ['blocked', 'Bị chặn'], ['error', 'Lỗi'], ['cancelled', 'Huỷ']];
const STEPS = { total: 'Tổng qua proxy', inspect: 'Inspector', upstream: 'Upstream', policy: 'Đọc cấu hình',
  mask: 'Quét văn bản', images: 'Xử lý ảnh', ...Object.fromEntries(SERVICES), resize: 'Đổi cỡ ảnh',
  image_detect: 'Quét chữ trong ảnh', redact: 'Che ảnh', recheck: 'Kiểm tra lại' };

function tipOn(node, text) {
  return <Tooltip title={<span className="tip-text">{text}</span>} followCursor enterDelay={0} disableInteractive>{node}</Tooltip>;
}

function card(title, hint, body) {
  return <Paper className="card chart" variant="outlined" component="section">
    <h3>{title}</h3>{hint && <p className="muted small">{hint}</p>}{body}
  </Paper>;
}

function hbars(rows, total) {
  const max = total || Math.max(1, ...rows.map(row => row.value));
  return <div className="hbars">{rows.map(({ label, value, cls, onclick, key = label }) => {
    const body = <>
      <span className="hbar-label">{label}</span>
      <span className="hbar-track"><i className={cls} style={{ width: `${100 * value / max}%` }} /></span>
      <span className="hbar-num">{num(value)}{total > 0 && <span className="muted"> ({pct(value, total)})</span>}</span>
    </>;
    return onclick ? <ButtonBase key={key} className="hbar" onClick={onclick} title={`Xem Traces · ${label}`}>{body}</ButtonBase>
      : <div key={key} className="hbar">{body}</div>;
  })}</div>;
}

function httpChart(http, count) {
  let offset = 0;
  const stops = HTTP.map(([key, color]) => {
    const start = offset;
    offset += 100 * (http[key] || 0) / count;
    return `var(--r-${color}) ${start}% ${offset}%`;
  });
  return <div className="mo-http">
    <div className="mo-ring" style={{ background: `conic-gradient(${stops.join(',')})` }}>
      <div><strong>{pct(http['2xx'] || 0, count)}</strong>HTTP 2xx</div>
    </div>
    <div>{HTTP.map(([key, color]) => <div key={key} className="mo-status">
      <i className={`swatch r-${color}`} />{key}<b>{num(http[key] || 0)}</b>
      <span className="muted">{pct(http[key] || 0, count)}</span>
    </div>)}</div>
  </div>;
}

function legend(series) {
  return <div className="legend">{series.map(([key, label]) =>
    <span key={key}><i className={`swatch r-${key}`} />{label}</span>)}</div>;
}

function Sources({ groups, toTraces }) {
  const [group, setGroup] = useState('app');
  const rows = groups[group];
  const max = Math.max(1, ...rows.map(row => row.requests));
  const sourceName = name => group === 'app' ? appName(name) : name || 'Không rõ';
  const title = GROUPS.find(([key]) => key === group)[1];
  return <Paper className="card chart" variant="outlined" component="section">
    <div className="mo-source-head"><h3>Request theo nguồn</h3>
      <div role="group" aria-label="Nhóm theo">{GROUPS.map(([key, label]) =>
        <ButtonBase key={key} aria-pressed={key === group} onClick={() => setGroup(key)}>{label}</ButtonBase>)}</div>
    </div>
    <div className="mo-sources" aria-hidden="true">
      {rows.map(({ name, results, requests }) => <div key={name} className="hbar">
        <span className="hbar-label">{sourceName(name)}</span>
        <span className="hbar-track">{OUTCOMES.map(([key, label]) => results[key] > 0 &&
          <i key={key} className={`r-${key}`} title={`${label} · ${num(results[key])}`} style={{ width: `${100 * results[key] / max}%` }} />)}</span>
        <b className="hbar-num">{num(requests)}</b>
      </div>)}
      {legend(OUTCOMES)}
    </div>
    <div className="table-scroll"><table className="grid" aria-label={`Request theo ${title}`}>
      <thead><tr><th>{title}</th><th className="num">Tổng</th>
        {OUTCOMES.map(([key, label]) => <th className="num" key={key}><i className={`swatch r-${key}`} /> {label}</th>)}
        <th className="num">Tỷ lệ chặn</th></tr></thead>
      <tbody>{rows.map(({ name, requests, results }) => {
        const label = sourceName(name);
        // Traces tách theo dấu phẩy, metrics chỉ giữ 100 ký tự đầu của model.
        const exact = name && name.trim() === name && !name.includes(',') && name.length <= 300 && !(group === 'model' && name.length >= 100);
        function cell(n, result, outcome) {
          return <td key={result} className="num">{n && exact ?
            <ButtonBase aria-label={`${label} · ${outcome} · ${num(n)}`} onClick={() => toTraces({ [group]: name, result })}>{num(n)}</ButtonBase>
            : num(n || 0)}</td>;
        }
        return <tr key={name}><td>{label}</td>{cell(requests, '', 'Tổng')}
          {OUTCOMES.map(([key, outcome]) => cell(results[key], key, outcome))}
          <td className="num">{pct(results.blocked || 0, requests)}</td></tr>;
      })}</tbody>
    </table></div>
    <p className="muted small">Tối đa 8 nguồn có nhiều request nhất. Bấm số màu xanh để xem các trace còn lưu.</p>
  </Paper>;
}

export default function Monitoring({ active }) {
  const { api, navigate } = useAdmin();
  const [sub, setSub] = useState(() => {
    const route = routeOf(location.hash);
    return route.tab === 'monitoring' ? route.sub : 'overview';
  });
  const [data, setData] = useState(null);
  const [range, setRange] = useState('7d');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [auto, setAuto] = useState(true);
  const sequence = useRef(0);
  const onServices = sub === 'services';
  useEffect(() => {
    const sync = () => {
      if (location.hash.startsWith('#monitoring')) setSub(routeOf(location.hash).sub || 'overview');
    };
    window.addEventListener('popstate', sync);
    return () => window.removeEventListener('popstate', sync);
  }, []);

  async function load() {
    const id = ++sequence.current;
    setLoading(true);
    try {
      const value = await api(`/api/monitoring?range=${range}`);
      if (id !== sequence.current) return;
      setData({ ...value, updated: new Date() });
      setError('');
    } catch (e) {
      if (id === sequence.current && e.name !== 'AbortError') setError(e.message);
    } finally {
      if (id === sequence.current) setLoading(false);
    }
  }
  useEffect(() => {
    if (!active || onServices) return;
    load();
    return () => { sequence.current++; };
  }, [active, range, onServices]);
  useEffect(() => {
    if (active) history.replaceState(null, '', `#monitoring/${sub}`);
  }, [active, sub]);
  useEffect(() => {
    if (!active || onServices || !auto || loading) return;
    const timer = setInterval(() => { if (!document.hidden) load(); }, 30000);
    return () => clearInterval(timer);
  }, [active, onServices, auto, loading, range]);

  function changeRange(value) {
    if (value === range) return;
    setRange(value);
    setData(null);
    setError('');
  }
  function toTraces(preset) {
    navigate('traces', { ...metricWindow(data.window), source: 'monitoring', ...preset });
  }

  const narrow = useMediaQuery('(max-width: 600px)');
  const W = narrow ? 340 : 620, H = 212, L = 65, R = 16, T = 20, B = 28;
  const noData = text => <p className="muted mo-empty">{text}</p>;
  // Trục 4 khoảng: bước tròn (1 / 2 / 2,5 / 5 × 10^n) để vạch chia là số chẵn.
  function niceMax(value) {
    if (!(value > 0)) return 4;
    const raw = value / 4;
    const exp = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map(m => m * exp).find(m => m >= raw);
    return step * 4;
  }
  function timeLabel(ms, step) {
    const d = new Date(ms);
    return step >= 86400 ? d.toLocaleDateString("vi-VN", {
      day: "2-digit",
      month: "2-digit"
    }) : d.toLocaleString("vi-VN", {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false
    });
  }
  function axes(root, max, buckets, step, format = num) {
    for (let i = 0; i <= 4; i += 1) {
      const y = T + (H - T - B) * (1 - i / 4);
      root.push(<line x1={L} x2={W - R} y1={y} y2={y} className={i ? "grid-line" : "axis"} />, <text x={L - 6} y={y + 3} className={"tick"} textAnchor={"end"}>{format(max * i / 4)}</text>);
    }
    const every = Math.max(1, Math.ceil(buckets.length / (narrow ? 2 : 5)));
    const bw = (W - L - R) / buckets.length;
    buckets.forEach((b, i) => {
      if (i % every) return;
      root.push(<text x={Math.min(W - 42, L + bw * (i + 0.5))} y={H - 8} className={"tick"} textAnchor="middle">{timeLabel(b.t, step)}</text>);
    });
  }
  function columns(timeline, series, title) {
    if (!timeline || !timeline.buckets.length) return noData("Chưa có request.");
    const buckets = timeline.buckets,
      step = timeline.bucket_seconds;
    const totals = buckets.map(b => series.reduce((sum, [k]) => sum + b[k], 0));
    const max = Math.max(4, Math.ceil(niceMax(Math.max(...totals)) / 4) * 4);
    const root = [];
    const chart = children => <svg className="plot" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title}>{Children.toArray(children)}</svg>;
    axes(root, max, buckets, step, v => v >= 1e6 ? compact.format(v) : num(Math.round(v)));
    const bw = (W - L - R) / buckets.length;
    const gap = bw > 6 ? 2 : 0;
    buckets.forEach((b, i) => {
      const x = L + bw * i + gap / 2;
      let y = H - B;
      const g = [];
      const order = series.map(([key]) => key).filter(k => b[k]);
      order.forEach((key, j) => {
        const h = (H - T - B) * b[key] / max;
        y -= h;
        g.push(<rect x={x} y={y + (j ? 1 : 0)} width={Math.max(bw - gap, 1)} height={Math.max(h - (j ? 1 : 0), 0.5)} rx={j === order.length - 1 && bw > 8 ? 2 : 0} className={`r-${key}`} />);
      });
      g.unshift(<rect x={L + bw * i} y={T} width={bw} height={H - T - B} className={"hit"} />);
      root.push(tipOn(<g tabIndex={totals[i] ? 0 : -1}>{Children.toArray(g)}</g>, `${timeLabel(b.t, step)}\n${series.map(([k, label]) => `${label}: ${num(b[k])}`).join("\n")}${series === OUTCOMES ? `\nGiá trị đã che: ${num(b.masked)}` : ''}`));
    });
    return <div>{chart(root)}{series.length > 1 && legend(series)}</div>;
  }

  // Đường p95 (một trục, cùng đơn vị ms): tổng thời gian qua proxy và thời gian inspector.
  function latencyTimeline(timeline) {
    if (!timeline || !timeline.buckets.some(b => b.p95_total != null)) return noData("Chưa có số đo thời gian.");
    const buckets = timeline.buckets,
      step = timeline.bucket_seconds;
    const series = [["p95_total", "Tổng (qua proxy)", "line-total"], ["p95_inspect", "Inspector", "line-inspect"]];
    const max = niceMax(Math.max(...buckets.flatMap(b => series.map(([k]) => b[k] || 0))));
    const root = [];
    const chart = children => <svg className="plot" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={"Độ trễ p95 theo thời gian"}>{Children.toArray(children)}</svg>;
    axes(root, max, buckets, step, v => duration(v));
    const bw = (W - L - R) / buckets.length;
    const xOf = i => L + bw * (i + 0.5),
      yOf = v => H - B - (H - T - B) * v / max;

    for (const [key, , cls] of series) {
      let d = "",
        pen = false;
      buckets.forEach((b, i) => {
        if (b[key] == null) {
          pen = false;
          return;
        }
        d += `${pen ? "L" : "M"}${xOf(i).toFixed(1)} ${yOf(b[key]).toFixed(1)} `;
        pen = true;
      });
      root.push(<path d={d} className={`line ${cls}`} />);
      buckets.forEach((b, i) => {
        if (b[key] != null) root.push(<circle cx={xOf(i)} cy={yOf(b[key])} r={2.5} className={`${cls}-dot`} />);
      });
    }
    buckets.forEach((b, i) => {
      root.push(tipOn(<g className={"plot-hit"} tabIndex={b.p95_total != null ? 0 : -1}><line x1={xOf(i)} x2={xOf(i)} y1={T} y2={H - B} className={"crosshair"} /><rect x={L + bw * i} y={T} width={bw} height={H - T - B} className={"hit"} /></g>, `${timeLabel(b.t, step)}\n${series.map(([k, label]) => `p95 ${label}: ${duration(b[k])}`).join("\n")}`));
    });
    return <div>{chart(root)}<div className={"legend"}>{series.map(([, label, cls], _index2) => <span key={_index2}><i className={`swatch ${cls}-sw`} />{label}</span>)}</div></div>;
  }

  function renderMetrics() {
    const { overview: o, timeline, groups } = data;
    const { totals: t, results: r, latency, images, failures = {}, http = {} } = o;
    const total = t.requests;
    if (!total) return <p className="empty muted" role="status">Không có request trong khoảng này.</p>;
    const step = timeline.bucket_seconds;
    const interval = `Mỗi cột ${step >= 86400 ? step / 86400 + ' ngày' : step / 3600 + ' giờ'}`;
    if (sub === 'sources') return groups?.app ? <Sources groups={groups} toTraces={toTraces} /> : noData('Chưa có số liệu theo nguồn.');

    if (sub === 'protection') {
      const scanned = o.passed_scanned;
      const blockedRows = Object.entries(o.blocked_by).map(([by, value]) => ({
        key: by, label: by === 'policy_error' ? 'Lỗi cấu hình' : BLOCKED_BY[by] || by || 'Không rõ', value, cls: 'r-blocked',
        onclick: () => toTraces({ result: 'blocked', blocked_by: by })
      }));
      const detectors = SERVICES.filter(([key]) => o.service_requests[key]).map(([key, label]) => ({
        key, label, value: o.service_requests[key], cls: `svc s-${key}`, onclick: () => toTraces({ service: key })
      }));
      const labels = new Map();
      for (const { label, count } of o.labels) labels.set(label, (labels.get(label) || 0) + count);
      const topLabels = [...labels].sort((a, b) => b[1] - a[1]).slice(0, 6);
      return <>
        <div className="mo-split">
          {card('Giá trị đã che theo thời gian', `${interval} · ${num(t.masked)} giá trị đã che, ${num(t.allowed)} được phép`,
            t.masked ? columns(timeline, [['masked', 'Giá trị đã che']], 'Giá trị đã che theo thời gian') : noData('Không có giá trị đã che.'))}
          {card('Nguyên nhân chặn', `${num(r.blocked)} request bị chặn · ${pct(r.blocked, total)} tổng request`, <>
            {r.blocked ? hbars(blockedRows, r.blocked) : noData('Không có request bị chặn.')}
            <h3 className="mo-divider">Cho qua không che</h3>
            <p className="muted small">Nhóm không quét gồm cả request rỗng và handshake WebSocket.</p>
            {scanned == null || !r.passed ? noData('Chưa có số liệu quét.') : hbars([
              { label: 'Có bước quét', value: scanned, cls: 'r-passed' },
              { label: 'Không có bước quét', value: r.passed - scanned, cls: 'r-cancelled' },
            ], r.passed)}
          </>)}
        </div>
        <div className="mo-pair">
          {card('Request theo bộ dò', 'Tỷ lệ trên tổng request. Một request có thể khớp nhiều bộ dò.',
            detectors.length ? hbars(detectors, total) : noData('Chưa có phát hiện.'))}
          {card('Nhãn phổ biến', 'Tối đa 6 nhãn có nhiều lượt phát hiện nhất.',
            topLabels.length ? hbars(topLabels.map(([label, value]) => ({
              label, value, cls: 'r-filtered', onclick: () => toTraces({ label }),
            }))) : noData('Chưa có nhãn.'))}
        </div>
      </>;
    }

    if (sub === 'usage') return <>
      {t.requests_with_usage ? <div className="mo-split">
        {card('Token theo thời gian', interval, columns(timeline, TOKENS, 'Token vào và ra theo thời gian'))}
        {card('Sử dụng token', `Có số liệu từ ${num(t.requests_with_usage)} / ${num(total)} request.`, hbars([
          ...TOKENS.map(([key, label]) => ({ label, value: t[key], cls: `r-${key}` })),
          { label: 'Đọc cache', value: t.cache_read_tokens, cls: 'r-passed' },
          { label: 'Ghi cache', value: t.cache_write_tokens, cls: 'r-cancelled' },
        ]))}
      </div> : card('Sử dụng token', null, noData('Chưa có số liệu token.'))}
      <div className="mo-pair">
        {card('Lượt xử lý', 'Số văn bản gửi tới NER và số lần gọi OCR, VLM.', hbars([
          { label: 'Văn bản NER', value: o.ner.calls || 0, cls: 's-ner' },
          { label: 'OCR', value: o.vision.ocr || 0, cls: 's-ocr' },
          { label: 'VLM', value: o.vision.vlm || 0, cls: 's-vlm' },
        ]))}
        {card('Kết quả xử lý ảnh', 'Số ảnh theo từng kết quả.', Object.keys(images).length ? hbars([
          { label: 'Sạch', value: images.clean || 0, cls: 'r-passed' },
          { label: 'Đã che', value: images.masked || 0, cls: 'r-filtered' },
          { label: 'Bị chặn', value: images.blocked || 0, cls: 'r-blocked' },
          { label: 'Chưa rõ', value: images.inconclusive || 0, cls: 'r-cancelled' },
        ]) : noData('Chưa có ảnh được xử lý.'))}
      </div>
    </>;

    if (sub === 'performance') {
      const steps = Object.entries(STEPS).filter(([key]) => latency[key]);
      const max = Math.max(1, ...steps.map(([key]) => latency[key].p95));
      return <div className="mo-pair">
        {card('Độ trễ p95 theo thời gian', '95% request hoàn tất trong khoảng thời gian này hoặc nhanh hơn.', latencyTimeline(timeline))}
        {card('Độ trễ theo bước', 'Các bước có thể lồng nhau. Hai cột dùng cùng thang thời gian.',
          steps.length ? <div className="table-scroll"><table className="grid" aria-label="Độ trễ theo bước">
            <thead><tr><th>Bước</th><th className="num">Mẫu</th><th className="num">p50</th><th className="num">p95</th></tr></thead>
            <tbody>{steps.map(([key, label]) =>
              <tr key={key}><td>{label}</td><td className="num">{num(latency[key].n)}</td>
                {['p50', 'p95'].map(q => <td key={q} className="num mo-percentile">{duration(latency[key][q])}
                  <span className="hbar-track"><i className={q} style={{ width: `${100 * latency[key][q] / max}%` }} /></span>
                </td>)}</tr>)}</tbody>
          </table></div> : noData('Chưa có số đo thời gian.'))}
      </div>;
    }

    const sent = r.passed + r.filtered;
    const httpCount = Object.values(http).reduce((a, b) => a + b, 0);
    const unknownFailures = r.error - (failures.upstream_error || 0);  // lỗi không rõ loại (dữ liệu cũ)
    return <>
      <div className="kpis">
        <ButtonBase className="kpi clickable" onClick={() => toTraces({})} title="Xem tất cả request trong Traces">
          <span className="kpi-label"><Icon name="compare" size={15} /> Tổng request</span>
          <span className="kpi-value">{num(total)}</span>
          <span className="kpi-hint">Đã gửi {num(sent)} · {pct(sent, total)}</span>
        </ButtonBase>
        {OUTCOMES.map(([key, label]) => <ButtonBase key={key} className="kpi clickable"
          onClick={() => toTraces({ result: key })} title={`Mở Traces · ${label}`}>
          <span className="kpi-label"><i className={`swatch r-${key}`} />{label}</span>
          <span className="kpi-value">{num(r[key])}</span>
          <span className="kpi-hint">{pct(r[key], total)} tổng request</span>
        </ButtonBase>)}
      </div>
      <div className="mo-split">
        {card('Request theo thời gian', interval, columns(timeline, OUTCOMES, 'Số request theo thời gian và kết quả'))}
        {card('Phản hồi HTTP từ upstream', `Có mã phản hồi cho ${num(httpCount)} / ${num(sent)} request đã gửi.`, <>
          {httpCount ? httpChart(http, httpCount) : noData('Chưa ghi nhận mã phản hồi.')}
          <h3 className="mo-divider">Lỗi kết nối và huỷ</h3>
          {r.error || r.cancelled ? hbars([
            { label: 'Lỗi upstream', value: failures.upstream_error || 0, cls: 'r-error' },
            { label: 'Client huỷ', value: failures.cancelled || 0, cls: 'r-cancelled' },
            ...(unknownFailures ? [{ label: 'Chưa phân loại', value: unknownFailures, cls: 'r-error' }] : []),
          ]) : <p className="muted small">Không có lỗi kết nối hoặc request bị huỷ.</p>}
        </>)}
      </div>
    </>;
  }

  return <>
    <div className="section-head"><div><h2>Monitoring</h2></div></div>
    <Tabs value={sub} onChange={(_, value) => setSub(value)} className="mo-tabs" aria-label="Monitoring">
      {MONITOR_TABS.map(([key, label]) => <Tab key={key} value={key} label={label} id={`monitor-${key}`} aria-controls="monitor-panel" />)}
    </Tabs>
    {onServices ? <div id="monitor-panel" role="tabpanel" aria-labelledby="monitor-services" className="mo-services"><ServiceHealth active={active} /></div> :
      <div id="monitor-panel" role="tabpanel" aria-labelledby={`monitor-${sub}`} className="mo-page">
        <Paper variant="outlined" className="card filters">
          <FilterSelect label="Khoảng thời gian" options={MO_RANGES} value={range}
            onChange={e => changeRange(e.target.value)} />
          <FixedButton className="ghost" icon="close" onClick={() => changeRange('7d')}>Bỏ lọc</FixedButton>
          <span className="spacer" />
          <FormControlLabel className="inline" control={<Checkbox size="small" checked={auto} onChange={e => setAuto(e.target.checked)} />} label="Tự tải mỗi 30 giây" />
          <FixedButton disabled={loading} icon="refresh" onClick={load}>Tải lại</FixedButton>
        </Paper>
        {error && <p role="alert" className="error">Không tải được số liệu. {error}</p>}
        {data && <div className="mo-caption muted">
          <span>Chỉ tính request proxy đã xử lý. Kết nối không giải mã xem tại Endpoint › Đã gặp.</span>
          <span>Cập nhật lúc {localTime(data.updated, false)}</span>
        </div>}
        {!data ? !error && <p role="status">Đang tải…</p> : data.empty ?
          <p className="muted empty" role="status">Proxy chưa ghi số liệu request.</p> : renderMetrics()}
      </div>}
  </>;
}
