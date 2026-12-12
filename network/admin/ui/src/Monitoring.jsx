import { Children, useEffect, useRef, useState } from 'react';
import { ButtonBase, Tab, Tabs, Tooltip, Paper } from '@mui/material';
import { FixedButton, FilterSelect, opts, query, useAdmin } from './ui.jsx';
import { BLOCKED_BY, RESULTS, metricWindow, num, pct, duration, localTime } from './traceData.js';
import ServiceHealth from './ServiceHealth.jsx';

function tipOn(node, text) {
  return <Tooltip title={<span className="tip-text">{typeof text === 'function' ? text() : text}</span>} followCursor enterDelay={0} disableInteractive>{node}</Tooltip>;
}
// "services": uptime / restart service (ServiceHealth.jsx), dữ liệu riêng (health.db), không dùng bộ lọc trace.
const MO_SUBS = [["overview", "Tổng quan"], ["services", "Dịch vụ"]];
const MO_RANGES = [["24h", "24 giờ"], ["7d", "7 ngày"], ["30d", "30 ngày"], ["90d", "90 ngày"], ["all", "Tất cả"]];
const PLOT = { W: 820, H: 220, L: 48, R: 14, T: 14, B: 26 };
// Tỷ lệ theo request (rates của /api/monitoring là phân số 0–1).
const rate = (value) => value == null ? '—' : `${(100 * value).toFixed(value && value < 0.1 ? 1 : 0)}%`;

export default function Monitoring({
  active
}) {
  const {
    api,
    flash,
    navigate
  } = useAdmin();
  const [sub, setSub] = useState(() => {
    const name = location.hash.split('/')[1];
    return MO_SUBS.some(([key]) => key === name) ? name : 'overview';
  });
  const [data, setData] = useState(null),
    [filters, setFilters] = useState({
      range: '7d'
    }),
    [loading, setLoading] = useState(false);
  const sequence = useRef(0);
  useEffect(() => () => {
    sequence.current++;
  }, []);
  // Back / Forward và sửa hash bằng tay: tab theo #monitoring/<tab>; tab đã bỏ (hoặc thiếu) về Tổng quan.
  useEffect(() => {
    const sync = () => {
      if (!location.hash.startsWith('#monitoring')) return;
      const name = location.hash.split('/')[1];
      setSub(MO_SUBS.some(([key]) => key === name) ? name : 'overview');
    };
    window.addEventListener('popstate', sync);
    return () => window.removeEventListener('popstate', sync);
  }, []);
  async function load() {
    const id = ++sequence.current;
    setLoading(true);
    try {
      const value = await api(`/api/monitoring?${query(filters)}`);
      if (id === sequence.current) setData(value);
    } catch (error) {
      if (id === sequence.current && error.name !== 'AbortError') flash(error.message, true);
    } finally {
      if (id === sequence.current) setLoading(false);
    }
  }
  const onServices = sub === 'services';
  useEffect(() => {
    if (active) {
      history.replaceState(null, '', `#monitoring/${sub}`);
      if (!onServices) load();
    } else sequence.current++;
  }, [active, filters, onServices]);
  function updateFilters(value) {
    setFilters(value);
  }
  // Mở Traces với đúng cửa sổ thời gian của metrics đang xem, bản sửa đang lọc (nếu có) và preset (kết quả / nguyên nhân).
  function toTraces(preset) {
    navigate('traces', {
      ...metricWindow(data && data.window),
      type: 'decrypted',
      version: filters.version || '',
      source: 'monitoring',
      ...preset
    });
  }
  const card = (title, hint, ...body) => <Paper className={"card chart"} variant="outlined" component="section"><h3>{title}</h3>{hint ? <p className={"muted small"}>{hint}</p> : null}{body}</Paper>;
  const noData = (text = "Không có số liệu trong khoảng đã chọn.") => <p className={"muted"}>{text}</p>;
  function kpi(label, value, hint, onClick) {
    const content = <><div className="kpi-label">{label}</div><div className="kpi-value">{value}</div><div className="kpi-hint">{hint || ''}</div></>;
    return onClick ? <ButtonBase className="kpi clickable" onClick={onClick} title="Xem các request này ở tab Traces">{content}</ButtonBase> : <div className="kpi">{content}</div>;
  }
  function hbars(rows, {
    total,
    unit = ''
  } = {}) {
    if (!rows.length) return noData();
    const max = Math.max(...rows.map(r => r.value), 1);
    return <div className="hbars">{rows.map(r => {
        const content = <><span className="hbar-label">{r.label}</span><span className="hbar-track"><i className={r.cls || 'r-filtered'} style={{
              width: `${(100 * r.value / max).toFixed(2)}%`
            }} /></span><span className="hbar-num">{num(r.value)}{unit}</span></>;
        return <Tooltip key={r.key} title={<span className="tip-text">{r.title || `${typeof r.label === 'string' ? r.label : r.key}: ${num(r.value)}${unit}${total ? ` (${pct(r.value, total)})` : ''}`}</span>} followCursor>
        {r.onclick ? <ButtonBase className="hbar" onClick={r.onclick}>{content}</ButtonBase> : <div className="hbar">{content}</div>}
      </Tooltip>;
      })}</div>;
  }

  // --- trục thời gian ------------------------------------------------------------------------------------------------
  const {
    W,
    H,
    L,
    R,
    T,
    B
  } = PLOT;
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
    const every = Math.max(1, Math.ceil(buckets.length / 6));
    const bw = (W - L - R) / buckets.length;
    buckets.forEach((b, i) => {
      if (i % every) return;
      root.push(<text x={L + bw * (i + 0.5)} y={H - 8} className={"tick"} textAnchor={"middle"}>{timeLabel(b.t, step)}</text>);
    });
  }
  // Vạch dọc đánh dấu lúc kích hoạt bản sửa trong khoảng thời gian của biểu đồ. policy = null (kho policy không đọc
  // được) thì không có vạch, số liệu vẫn vẽ.
  function versionMarks(root, buckets, step) {
    if (!buckets.length) return;
    const start = buckets[0].t,
      end = buckets[buckets.length - 1].t + step * 1000;
    for (const a of (data && data.policy || {}).activations || []) {
      const at = Date.parse(a.at);
      if (!(at >= start && at <= end)) continue;
      const x = L + (W - L - R) * (at - start) / (end - start);
      root.push(tipOn(<g tabIndex={"0"}><line x1={x} x2={x} y1={T} y2={H - B} className={"vmark"} /><rect x={x - 6} y={T} width={12} height={H - T - B} className={"hit"} /><text x={x + 3} y={T + 9} className={"vmark-label"}>{`r${a.version}`}</text></g>, `Kích hoạt rN: r${a.version}\n${localTime(a.at)}${a.author ? ` · ${a.author}` : ""}`));
    }
  }

  // Cột chồng theo kết quả (qua / đã lọc / bị chặn / lỗi) cho từng ô thời gian.
  function resultTimeline(timeline) {
    if (!timeline || !timeline.buckets.length) return noData();
    const buckets = timeline.buckets,
      step = timeline.bucket_seconds;
    const totals = buckets.map(b => RESULTS.reduce((sum, [k]) => sum + b[k], 0));
    const max = niceMax(Math.max(...totals));
    const root = [];
    const chart = children => <svg className={"plot"} viewBox={`0 0 ${W} ${H}`} role={"img"} aria-label={"Số request theo thời gian và kết quả"}>{Children.toArray(children)}</svg>;
    axes(root, max, buckets, step, v => num(Math.round(v)));
    const bw = (W - L - R) / buckets.length;
    const gap = bw > 6 ? 2 : 0;
    buckets.forEach((b, i) => {
      const x = L + bw * i + gap / 2;
      let y = H - B;
      const g = [];
      const order = ["passed", "filtered", "blocked", "failed"].filter(k => b[k]);
      order.forEach((key, j) => {
        const h = (H - T - B) * b[key] / max;
        y -= h;
        g.push(<rect x={x} y={y + (j ? 1 : 0)} width={Math.max(bw - gap, 1)} height={Math.max(h - (j ? 1 : 0), 0.5)} rx={j === order.length - 1 && bw > 8 ? 2 : 0} className={`r-${key}`} />);
      });
      g.unshift(<rect x={L + bw * i} y={T} width={bw} height={H - T - B} className={"hit"} />);
      root.push(tipOn(<g tabIndex={"0"}>{g}</g>, `${timeLabel(b.t, step)}\n${RESULTS.map(([k, label]) => `${label}: ${num(b[k])}`).join("\n")}\nGiá trị đã che: ${num(b.masked)}`));
    });
    versionMarks(root, buckets, step);
    return <div>{chart(root)}<div className={"legend"}>{RESULTS.map(([k, label, icon], _index) => <span key={_index}><i className={`swatch r-${k}`} />{`${icon} ${label}`}</span>)}<span className={"muted"}>{`mỗi cột ${step >= 86400 ? `${step / 86400} ngày` : `${step / 3600} giờ`} · vạch đứt: kích hoạt bản sửa`}</span></div></div>;
  }

  // Đường p95 (một trục, cùng đơn vị ms): tổng thời gian qua proxy và thời gian inspector.
  function latencyTimeline(timeline) {
    if (!timeline || !timeline.buckets.some(b => b.p95_total != null)) return noData("Chưa có số đo thời gian.");
    const buckets = timeline.buckets,
      step = timeline.bucket_seconds;
    const series = [["p95_total", "Tổng (qua proxy)", "line-total"], ["p95_inspect", "Inspector", "line-inspect"]];
    const max = niceMax(Math.max(...buckets.flatMap(b => series.map(([k]) => b[k] || 0))));
    const root = [];
    const chart = children => <svg className={"plot"} viewBox={`0 0 ${W} ${H}`} role={"img"} aria-label={"Độ trễ p95 theo thời gian"}>{Children.toArray(children)}</svg>;
    axes(root, max, buckets, step, v => duration(v));
    const bw = (W - L - R) / buckets.length;
    const xOf = i => L + bw * (i + 0.5),
      yOf = v => H - B - (H - T - B) * v / max;
    const ends = [];
    for (const [key, label, cls] of series) {
      let d = "",
        pen = false,
        last = null;
      buckets.forEach((b, i) => {
        if (b[key] == null) {
          pen = false;
          return;
        }
        d += `${pen ? "L" : "M"}${xOf(i).toFixed(1)} ${yOf(b[key]).toFixed(1)} `;
        pen = true;
        last = [i, b[key]];
      });
      root.push(<path d={d} className={`line ${cls}`} />);
      buckets.forEach((b, i) => {
        if (b[key] != null) root.push(<circle cx={xOf(i)} cy={yOf(b[key])} r={2.5} className={`${cls}-dot`} />);
      });
      if (last) ends.push({
        x: Math.min(xOf(last[0]) + 4, W - R - 90),
        y: yOf(last[1]) - 6,
        label
      });
    }
    // Nhãn trực tiếp ở cuối đường: dãn cách để không đè nhau.
    ends.sort((a, b) => a.y - b.y).forEach((end, i) => {
      if (i && end.y - ends[i - 1].y < 12) end.y = ends[i - 1].y + 12;
      root.push(<text x={end.x} y={end.y} className={"tick"}>{end.label}</text>);
    });
    buckets.forEach((b, i) => {
      root.push(tipOn(<g className={"plot-hit"} tabIndex={"0"}><line x1={xOf(i)} x2={xOf(i)} y1={T} y2={H - B} className={"vmark crosshair"} /><rect x={L + bw * i} y={T} width={bw} height={H - T - B} className={"hit"} /></g>, `${timeLabel(b.t, step)}\n${series.map(([k, label]) => `p95 ${label}: ${duration(b[k])}`).join("\n")}`));
    });
    versionMarks(root, buckets, step);
    return <div>{chart(root)}<div className={"legend"}>{series.map(([, label, cls], _index2) => <span key={_index2}><i className={`swatch ${cls}-sw`} />{label}</span>)}</div></div>;
  }

  // Bảng "Theo bản sửa": mỗi bản sửa trong khoảng (kể cả khi đang lọc một bản sửa), sắp rN giảm dần.
  function versionTable(versions) {
    if (!versions.length) return card("Theo bản sửa", null, noData());
    const selected = filters.version ? Number(filters.version) : null;
    const rows = [...versions].sort((a, b) => b.version - a.version);
    return card("Theo bản sửa", "Tỷ lệ là theo request, không theo giá trị PII. Chỉ có bản sửa đã có request trong khoảng; không suy ra thời gian chạy hay quan hệ nhân quả.",
      <div className={"table-scroll"}><table className={"grid"} aria-label={"Theo bản sửa"}>
        <thead><tr>{["Bản sửa", "Giờ có request", "Request", "% đã che rồi gửi", "% bị chặn", "p95 tổng"].map((h, i) => <th key={i} className={i >= 2 ? "num" : ""}>{h}</th>)}</tr></thead>
        <tbody>{rows.map(v => {
          const isSelected = selected === v.version;
          return <tr key={v.version} className={isSelected ? "selected" : ""} aria-current={isSelected ? "true" : undefined}>
            <td><strong>{v.version ? `r${v.version}` : "Không rõ"}</strong></td>
            <td>{`${localTime(v.first_hour)} – ${localTime(v.last_hour)}`}</td>
            <td className={"num"}>{num(v.requests)}</td>
            <td className={"num"}>{rate(v.rates && v.rates.filtered)}</td>
            <td className={"num"}>{rate(v.rates && v.rates.blocked)}</td>
            <td className={"num"}>{duration(((v.latency || {}).total || {}).p95)}</td>
          </tr>;
        })}</tbody></table></div>);
  }

  // --- Tổng quan ---------------------------------------------------------------------------------------------------
  function renderOverview(data) {
    const o = data.overview,
      t = o.totals,
      r = o.results,
      total = t.requests;
    const latency = o.latency.total || {};
    const blockedRows = Object.entries(o.blocked_by).map(([by, n]) => ({
      key: by,
      label: BLOCKED_BY[by] || by,
      value: n,
      cls: "r-blocked",
      onclick: () => toTraces({
        result: "blocked",
        blocked_by: by
      })
    }));
    return <>
      <div className={"kpis"}>
        {kpi("Request đã ghi nhận", num(total), o.first_hour ? `${localTime(o.first_hour)} → nay` : "")}
        {kpi("Đã che rồi gửi", num(r.filtered), pct(r.filtered, total), () => toTraces({ result: "filtered" }))}
        {kpi("Bị chặn", num(r.blocked), pct(r.blocked, total), () => toTraces({ result: "blocked" }))}
        {kpi("Lỗi / huỷ", num(r.failed), pct(r.failed, total), () => toTraces({ result: "failed" }))}
        {kpi("p95 tổng", duration(latency.p95), `p50 ${duration(latency.p50)}`)}
      </div>
      {card("Request theo thời gian", "Theo kết quả. Rê chuột xem số của từng cột.", resultTimeline(data.timeline))}
      {card("p95 tổng / inspector", "Một trục (ms). Rê chuột xem từng ô.", latencyTimeline(data.timeline))}
      {card("Nguyên nhân chặn", "Bước đã chặn request. Bấm để xem các request.", hbars(blockedRows, { total: r.blocked }))}
      {versionTable(data.versions || [])}
    </>;
  }

  const facets = data?.facets || {};
  const select = (key, label, options) => <FilterSelect key={key} label={label} options={options} value={filters[key] ?? ''} onChange={e => updateFilters({
    ...filters,
    [key]: e.target.value
  })} />;
  return <>
    <div className="section-head"><div><h2>Monitoring</h2></div></div>
    <Tabs value={sub} onChange={(_, value) => {
      setSub(value);
      history.replaceState(null, '', `#monitoring/${value}`);
    }} variant="scrollable" scrollButtons="auto" aria-label="Monitoring">
      {MO_SUBS.map(([key, label]) => <Tab key={key} value={key} label={label} id={`monitor-${key}`} aria-controls="monitor-panel" />)}
    </Tabs>
    {onServices ? <div id="monitor-panel" role="tabpanel" aria-labelledby="monitor-services" className="mo-services"><ServiceHealth active={active} /></div> : <>
    <Paper className="card filters" onSubmit={e => {
      e.preventDefault();
      load();
    }} variant="outlined" component="form">
      {select('range', 'Khoảng thời gian', MO_RANGES)}
      {select('version', 'Bản sửa', opts(facets.versions, 'Mọi bản sửa', v => v ? `r${v}` : 'Không rõ'))}
      <FixedButton className="ghost" icon="close" onClick={() => updateFilters({
        range: '7d'
      })}>Bỏ lọc</FixedButton><span className="spacer" /><FixedButton disabled={loading} icon="refresh" onClick={load}>Tải lại</FixedButton>
    </Paper>
    {data?.empty && <p className="muted empty">Chưa có số liệu: proxy chưa ghi request nào.</p>}
    <div key={sub} id="monitor-panel" role="tabpanel" aria-labelledby={`monitor-${sub}`} className="mo-page">
      {!data ? <p role="status">Đang tải…</p> : !data.empty && data.overview ? renderOverview(data) : null}
    </div>
    </>}
  </>;
}
