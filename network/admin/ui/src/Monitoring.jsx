import { Children, useEffect, useRef, useState } from 'react';
import { ButtonBase, Tab, Tabs, Tooltip, Paper, Checkbox } from '@mui/material';
import { FixedButton, FilterSelect, opts, query, useAdmin } from './ui.jsx';
import { SERVICES, RESULTS, RESULT, BLOCKED_BY, appName, num, pct, duration, localTime } from './traceData.js';
import { flowDiagram, FLOW_LAYOUT, serviceChip } from './TraceViews.jsx';
import ServiceHealth from './ServiceHealth.jsx';
function tipOn(node, text) {
  return <Tooltip title={<span className="tip-text">{typeof text === 'function' ? text() : text}</span>} followCursor enterDelay={0} disableInteractive>{node}</Tooltip>;
}
// "services": uptime / restart service (ServiceHealth.jsx), dữ liệu riêng (health.db), không dùng bộ lọc trace.
const MO_SUBS = [["overview", "Tổng quan"], ["versions", "Version"], ["latency", "Hiệu năng"], ["flow", "Luồng"], ["detections", "Phát hiện"], ["services", "Service"]];
const MO_RANGES = [["24h", "24 giờ"], ["7d", "7 ngày"], ["30d", "30 ngày"], ["90d", "90 ngày"], ["all", "Tất cả"]];
const MO_TO_TRACE_RANGE = {
  "24h": "24h",
  "7d": "7d",
  "30d": "30d",
  "90d": "",
  all: ""
};
const STEP_NAME = {
  total: "Tổng (qua proxy)",
  inspect: "Inspector",
  policy: "Đọc policy",
  mask: "Che chữ của body",
  dictionary: "Từ điển",
  regex: "Regex",
  ner: "NER",
  names: "Rule tên",
  images: "Xử lý ảnh",
  resize: "Thu nhỏ ảnh",
  ocr: "OCR",
  image_detect: "Tìm trong chữ của ảnh",
  vlm: "VLM",
  redact: "Che ảnh",
  recheck: "Kiểm tra lại ảnh",
  upstream: "Provider (upstream)"
};
const RULE_NAME = {
  mask: "Che rồi gửi",
  pass: "Cho qua",
  block: "Chặn",
  unknown: "Không khớp endpoint",
  proxy: "Dừng ở proxy"
};
const PARAM_NAME = {
  ner_min_score: "Ngưỡng điểm NER",
  ocr_min_score: "Ngưỡng điểm OCR",
  allow_labels: "Nhãn cho qua",
  block_labels: "Nhãn cấm",
  allow_unscanned_files: "Cho gửi tệp chưa quét",
  departments: "Phòng ban có policy riêng",
  hosts: "Số host",
  endpoints: "Số endpoint",
  regex_rules: "Số rule regex",
  dictionary_terms: "Số giá trị từ điển",
  name_words: "Số từ của rule tên"
};
const MO_MAX_COMPARE = 4; // traces.MAX_COMPARE; màu của version thứ i khi so sánh: class vc-i (app.css)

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
    });
  const [picked, setPicked] = useState([]),
    [compare, setCompare] = useState(null),
    [loading, setLoading] = useState(false);
  const sequence = useRef(0),
    compareSequence = useRef(0);
  useEffect(() => () => {
    sequence.current++;
    compareSequence.current++;
  }, []);
  async function load() {
    const id = ++sequence.current;
    setLoading(true);
    try {
      const value = await api(`/api/monitoring?${query(filters)}`);
      if (id !== sequence.current) return;
      setData(value);
      if (picked.length > 1 && compare) await loadCompare();
    } catch (error) {
      if (id === sequence.current && error.name !== 'AbortError') flash(error.message, true);
    } finally {
      if (id === sequence.current) setLoading(false);
    }
  }
  async function loadCompare() {
    if (picked.length < 2) return;
    const id = ++compareSequence.current;
    try {
      const {
        version,
        ...rest
      } = filters;
      const value = await api(`/api/monitoring/compare?${query({
        ...rest,
        v: picked.join(',')
      })}`);
      if (id === compareSequence.current) setCompare(value);
    } catch (error) {
      if (id === compareSequence.current && error.name !== 'AbortError') flash(error.message, true);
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
    compareSequence.current++;
    setCompare(null);
    setFilters(value);
  }
  function toTraces(preset) {
    navigate('traces', {
      range: MO_TO_TRACE_RANGE[filters.range || '7d'] ?? '',
      version: filters.version || '',
      endpoint: filters.endpoint || '',
      app: filters.app || '',
      model: filters.model || '',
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
  const PLOT = {
    W: 820,
    H: 220,
    L: 48,
    R: 14,
    T: 14,
    B: 26
  };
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
    const {
      W,
      H,
      L,
      R,
      T,
      B
    } = PLOT;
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
  // Vạch dọc đánh dấu lúc kích hoạt version trong khoảng thời gian của biểu đồ.
  function versionMarks(root, buckets, step) {
    const {
      W,
      H,
      L,
      R,
      T,
      B
    } = PLOT;
    if (!buckets.length) return;
    const start = buckets[0].t,
      end = buckets[buckets.length - 1].t + step * 1000;
    for (const a of (data && data.policy || {}).activations || []) {
      const at = Date.parse(a.at);
      if (!(at >= start && at <= end)) continue;
      const x = L + (W - L - R) * (at - start) / (end - start);
      root.push(tipOn(<g tabIndex={"0"}><line x1={x} x2={x} y1={T} y2={H - B} className={"vmark"} /><rect x={x - 6} y={T} width={12} height={H - T - B} className={"hit"} /><text x={x + 3} y={T + 9} className={"vmark-label"}>{`v${a.version}`}</text></g>, `Kích hoạt version ${a.version}\n${localTime(a.at)}${a.author ? ` · ${a.author}` : ""}`));
    }
  }

  // Cột chồng theo kết quả (qua / đã lọc / bị chặn / lỗi) cho từng ô thời gian.
  function resultTimeline(timeline) {
    if (!timeline || !timeline.buckets.length) return noData();
    const {
      W,
      H,
      L,
      R,
      T,
      B
    } = PLOT;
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
    return <div>{chart(root)}<div className={"legend"}>{RESULTS.map(([k, label, icon], _index) => <span key={_index}><i className={`swatch r-${k}`} />{`${icon} ${label}`}</span>)}<span className={"muted"}>{`mỗi cột ${step >= 86400 ? `${step / 86400} ngày` : `${step / 3600} giờ`} · vạch đứt: kích hoạt version`}</span></div></div>;
  }

  // Đường p95 (một trục, cùng đơn vị ms): tổng thời gian qua proxy và thời gian inspector.
  function latencyTimeline(timeline) {
    if (!timeline || !timeline.buckets.some(b => b.p95_total != null)) return noData("Chưa có số đo thời gian.");
    const {
      W,
      H,
      L,
      R,
      T,
      B
    } = PLOT;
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

  // --- Tổng quan ---------------------------------------------------------------------------------------------------
  function renderMoOverview(data) {
    const o = data.overview,
      t = o.totals,
      r = o.results,
      total = t.requests;
    const p95 = (o.latency.total || {}).p95;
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
    const serviceRows = SERVICES.map(([k, label]) => ({
      key: k,
      label: <span>{serviceChip(k)}</span>,
      value: o.services[k] || 0,
      cls: `svc s-${k}`,
      title: `${label}: ${num(o.services[k] || 0)} giá trị trong ${num(o.service_requests[k] || 0)} request`,
      onclick: () => toTraces({
        service: k
      })
    })).filter(x => x.value);
    const appRows = Object.entries(o.apps).map(([app, n]) => ({
      key: app,
      label: appName(app),
      value: n,
      cls: "r-filtered",
      onclick: () => toTraces({
        app
      })
    }));
    return [<div className={"kpis"}>{kpi("Request", num(total), o.first_hour ? `${localTime(o.first_hour)} → nay` : "")}{kpi("◐ Đã lọc (che rồi gửi)", num(r.filtered), pct(r.filtered, total), () => toTraces({
        result: "filtered"
      }))}{kpi("⛔ Bị chặn", num(r.blocked), pct(r.blocked, total), () => toTraces({
        result: "blocked"
      }))}{kpi("✓ Qua nguyên văn", num(r.passed), pct(r.passed, total), () => toTraces({
        result: "passed"
      }))}{kpi("! Lỗi / huỷ", num(r.failed), pct(r.failed, total), () => toTraces({
        result: "failed"
      }))}{kpi("Giá trị đã che", num(t.masked), `${num(t.allowed)} cho qua theo policy`)}{kpi("p95 thời gian", duration(p95), `p50 ${duration((o.latency.total || {}).p50)}`)}</div>, card("Request theo thời gian", "Theo kết quả. Rê chuột xem số của từng cột.", resultTimeline(data.timeline)), <div className={"charts"}>{card("Bị chặn bởi", "Bước đã chặn request. Bấm để xem các request.", hbars(blockedRows, {
        total: r.blocked
      }))}{card("Service phát hiện", "Số giá trị tìm thấy theo service (rê chuột: số request).", hbars(serviceRows))}{card("Ứng dụng gửi", "Theo User-Agent của request. Danh tính người dùng có ở giai đoạn sau.", hbars(appRows, {
        total
      }))}</div>, card("Độ trễ p95 theo thời gian", "Một trục (ms). Rê chuột xem từng ô.", latencyTimeline(data.timeline))];
  }

  // --- Version (run) -----------------------------------------------------------------------------------------------
  function renderMoVersions(data) {
    const meta = new Map(((data.policy || {}).versions || []).map(v => [v.version, v]));
    const stats = new Map((data.versions || []).map(v => [v.version, v]));
    const all = [...new Set([...meta.keys(), ...stats.keys()])].sort((a, b) => b - a);
    const toggle = (version, on) => {
      const nextPicked = (on ? [...picked, version].slice(-MO_MAX_COMPARE) : picked.filter(v => v !== version)).sort((a, b) => a - b);
      compareSequence.current++;
      setPicked(nextPicked);
      setCompare(null);
    };
    const rows = all.map((version, _index3) => {
      const m = meta.get(version) || {},
        s = stats.get(version);
      const lat = s && s.latency ? s.latency : {};
      return <tr key={_index3} className={picked.includes(version) ? "selected" : ""}><td><Checkbox checked={picked.includes(version)} onChange={event => toggle(version, event.target.checked)} slotProps={{
            input: {
              "aria-label": `Chọn version ${version} để so sánh`
            }
          }} /></td><td><strong>{version ? `v${version}` : "không rõ"}</strong>{m.active ? <span className={"badge active"}>{" đang dùng"}</span> : null}</td><td>{m.created_at ? localTime(m.created_at) : "—"}<div className={"keys"}>{m.author || ""}</div></td><td><div className={"preview"}>{m.note || ""}</div></td><td className={"num"}>{s ? num(s.requests) : "—"}</td><td className={"num"}>{s ? pct(s.results.filtered, s.requests) : "—"}</td><td className={"num"}>{s ? pct(s.results.blocked, s.requests) : "—"}</td><td className={"num"}>{s ? num(s.masked) : "—"}</td><td className={"num"}>{s ? duration((lat.total || {}).p95) : "—"}</td><td className={"num"}>{s ? duration((lat.inspect || {}).p95) : "—"}</td><td>{s ? <div className={"chips"}>{SERVICES.filter(([k]) => s.services[k]).map(([k]) => serviceChip(k, ` ${num(s.services[k])}`))}</div> : null}</td><td>{s ? <FixedButton className={"btn w-btn"} icon="trace" type={"button"} onClick={() => toTraces({
            version: String(version)
          })}>{"Xem trace"}</FixedButton> : null}</td></tr>;
    });
    const ready = picked.length >= 2;
    const out = [card("Các version policy", "Mỗi version là một \"run\": thiết lập (params) bất biến, số liệu đo trong khoảng thời gian đã chọn. Chọn 2–4 version để so sánh.", <div className={"compare-pick"}><FixedButton className={"btn primary w-btn"} icon="compare" type={"button"} disabled={!ready} onClick={async () => {
        await loadCompare();
      }}>{"So sánh"}</FixedButton><FixedButton className={"btn ghost w-btn"} icon="close" type={"button"} disabled={!picked.length} onClick={() => {
        compareSequence.current++;
        setPicked([]);
        setCompare(null);
      }}>{"Bỏ chọn"}</FixedButton><span className={"muted small"}>{picked.length ? `Đã chọn: ${picked.map(v => `v${v}`).join(", ")}` : ""}</span></div>, <table className={"grid"}><thead><tr>{["", "Version", "Tạo lúc / bởi", "Ghi chú", "Request", "Đã lọc", "Bị chặn", "Đã che", "p95 tổng", "p95 inspector", "Service", ""].map((h, i) => <th key={i} className={i >= 4 && i <= 9 ? "num" : ""}>{h}</th>)}</tr></thead><tbody>{rows}</tbody></table>)];
    if (compare && ready) out.push(...compareView(compare));
    return out;
  }
  function compareView(data) {
    const versions = data.versions;
    const head = <tr><th>{""}</th>{versions.map((v, i) => <th key={i} className={"num"}><i className={`swatch vc-${i}`} />{` v${v.version}`}</th>)}</tr>;
    const metric = (label, get, format = num) => <tr><td>{label}</td>{versions.map((v, _index4) => <td key={_index4} className={"num"}>{v.totals ? format(get(v)) : "—"}</td>)}</tr>;
    const p = (step, q) => v => ((v.latency || {})[step] || {})[q];
    const metrics = [metric("Request", v => v.totals.requests), metric("✓ Qua nguyên văn", v => v.results.passed, x => x), metric("◐ Đã lọc", v => `${num(v.results.filtered)} (${pct(v.results.filtered, v.totals.requests)})`, x => x), metric("⛔ Bị chặn", v => `${num(v.results.blocked)} (${pct(v.results.blocked, v.totals.requests)})`, x => x), metric("! Lỗi / huỷ", v => v.results.failed), metric("Giá trị đã che", v => v.totals.masked), metric("Cho qua theo policy", v => v.totals.allowed), ...SERVICES.map(([k, label]) => metric(`Phát hiện bởi ${label}`, v => v.services[k])), ...Object.keys(BLOCKED_BY).filter(by => versions.some(v => v.blocked_by && v.blocked_by[by])).map(by => metric(`Chặn bởi: ${BLOCKED_BY[by]}`, v => v.blocked_by[by] || 0)), ...["total", "inspect", "ner", "ocr", "vlm"].flatMap(step => [metric(`p50 ${STEP_NAME[step]}`, p(step, "p50"), duration), metric(`p95 ${STEP_NAME[step]}`, p(step, "p95"), duration)]), metric("Token vào", v => v.totals.input_tokens), metric("Token ra", v => v.totals.output_tokens)];
    const params = Object.keys(PARAM_NAME).map((key, _index5) => {
      const values = versions.map(v => v.params ? v.params[key] : undefined);
      const shown = values.map(x => x === undefined ? "—" : Array.isArray(x) ? x.length ? x.join(", ") : "(trống)" : x === null ? "—" : String(x));
      const changed = new Set(shown).size > 1;
      return <tr key={_index5}><td>{PARAM_NAME[key]}</td>{shown.map((x, _index6) => <td key={_index6} className={changed ? "changed" : ""}>{x}</td>)}</tr>;
    });
    const metaRow = (label, get) => <tr><td>{label}</td>{versions.map((v, _index7) => <td key={_index7}>{v.meta ? get(v.meta) || "—" : "—"}</td>)}</tr>;
    const diff = data.diff;
    const diffBody = !diff ? noData("Không đọc được nội dung version (kho policy không trả lời).") : !diff.rows.length ? noData("Thiết lập giống hệt nhau.") : <div><table className={"grid"}><thead><tr><th>{"Thiết lập"}</th>{versions.map((v, _index8) => <th key={_index8}>{`v${v.version}`}</th>)}</tr></thead><tbody>{diff.rows.map((row, _index9) => <tr key={_index9}><td><code>{row.path}</code></td>{versions.map((v, _index0) => {
              const x = row.values[v.version];
              return <td key={_index0} className={"changed"}>{x === null || x === undefined ? <span className={"diff-old"}>{"(không có)"}</span> : <code>{Array.isArray(x) ? x.length ? x.join(", ") : "[]" : String(x)}</code>}</td>;
            })}</tr>)}</tbody></table>{diff.truncated ? <p className={"muted small"}>{`Chỉ hiện ${num(diff.rows.length)}/${num(diff.total)} khác biệt.`}</p> : null}</div>;
    return [card("So sánh số liệu", "Cùng bộ lọc và khoảng thời gian; mỗi version chỉ tính lúc nó được dùng.", <table className={"grid"}><thead>{head}</thead><tbody>{metrics}</tbody></table>), card("Request theo thời gian của từng version", "Số request mỗi ô thời gian (một trục).", versionLines(versions)), card("Thiết lập (params)", "Ô tô vàng: khác nhau giữa các version.", <table className={"grid"}><thead>{head}</thead><tbody>{metaRow("Tạo lúc", m => localTime(m.created_at))}{metaRow("Người tạo", m => m.author)}{metaRow("Ghi chú", m => m.note)}{metaRow("sha256", m => String(m.sha256 || "").slice(0, 12))}{params}</tbody></table>), card("Khác biệt chi tiết", "Mọi khoá khác nhau giữa các version (giá trị từ điển chỉ hiện số lượng).", diffBody)];
  }
  function versionLines(versions) {
    const timelines = versions.map(v => v.timeline && v.timeline.buckets || []);
    const base = timelines.find(b => b.length);
    if (!base) return noData();
    const {
      W,
      H,
      L,
      R,
      T,
      B
    } = PLOT;
    const step = versions.find(v => v.timeline).timeline.bucket_seconds;
    const count = b => RESULTS.reduce((sum, [k]) => sum + (b[k] || 0), 0);
    const max = niceMax(Math.max(...timelines.flatMap(b => b.map(count))));
    const root = [];
    const chart = children => <svg className={"plot"} viewBox={`0 0 ${W} ${H}`} role={"img"} aria-label={"Request theo thời gian của từng version"}>{Children.toArray(children)}</svg>;
    axes(root, max, base, step, v => num(Math.round(v)));
    const bw = (W - L - R) / base.length;
    timelines.forEach((buckets, i) => {
      const byTime = new Map(buckets.map(b => [b.t, count(b)]));
      const d = base.map((b, j) => `${j ? "L" : "M"}${(L + bw * (j + 0.5)).toFixed(1)} ${(H - B - (H - T - B) * (byTime.get(b.t) || 0) / max).toFixed(1)}`).join(" ");
      root.push(<path d={d} className={`line vc-${i}`} />);
    });
    base.forEach((b, j) => root.push(tipOn(<rect x={L + bw * j} y={T} width={bw} height={H - T - B} className={"hit"} />, `${timeLabel(b.t, step)}\n${versions.map((v, i) => `v${v.version}: ${num(count(timelines[i].find(x => x.t === b.t) || {}))}`).join("\n")}`)));
    versionMarks(root, base, step);
    return <div>{chart(root)}<div className={"legend"}>{versions.map((v, i) => <span key={i}><i className={`swatch vc-${i}`} />{`v${v.version}`}</span>)}</div></div>;
  }

  // --- Hiệu năng -----------------------------------------------------------------------------------------------------
  function renderMoLatency(data) {
    const o = data.overview;
    const steps = Object.entries(o.latency);
    const max = Math.max(...steps.map(([, l]) => l.p95 || 0), 1);
    const table = <table className={"grid"}><thead><tr>{["Bước", "Số lần", "Trung bình", "p50", "p95", "p99", "Nhỏ nhất", "Lớn nhất", "p95"].map((h, i) => <th key={i} className={i && i < 8 ? "num" : ""}>{h}</th>)}</tr></thead><tbody>{steps.map(([step, l], _index1) => <tr key={_index1}><td>{STEP_NAME[step] || step}</td><td className={"num"}>{num(l.n)}</td>{["avg", "p50", "p95", "p99", "min", "max"].map((q, _index10) => <td key={_index10} className={"num"}>{duration(l[q])}</td>)}<td className={"c-bar"}>{tipOn(<div className={"hbar-track"}><i className={"r-filtered"} style={{
                width: `${(100 * (l.p95 || 0) / max).toFixed(1)}%`
              }} /></div>, `${STEP_NAME[step] || step}: p95 ${duration(l.p95)}`)}</td></tr>)}</tbody></table>;
    const ner = o.ner || {},
      vision = o.vision || {},
      images = o.images || {};
    const models = Object.entries(o.models || {}).flatMap(([kind, list]) => Object.entries(list).map(([model, n], _index11) => <tr key={_index11}><td>{kind.toUpperCase()}</td><td><code>{model}</code></td><td className={"num"}>{num(n)}</td></tr>));
    return [card("Thời gian từng bước", "Ước lượng từ histogram (kẹp trong khoảng nhỏ nhất – lớn nhất đã đo).", table), card("Độ trễ p95 theo thời gian", null, latencyTimeline(data.timeline)), <div className={"charts"}>{card("NER (chữ của body)", null, <dl className={"kv"}><dt>{"Đoạn chữ gửi NER"}</dt><dd>{num(ner.calls || 0)}</dd><dt>{"Lấy từ cache"}</dt><dd>{`${num(ner.cached || 0)} (${pct(ner.cached || 0, ner.calls || 0)})`}</dd></dl>)}{card("Vision (ảnh)", null, <dl className={"kv"}>{Object.entries(vision).flatMap(([kind, n]) => [<dt>{`Lần gọi ${kind.toUpperCase()}`}</dt>, <dd>{num(n)}</dd>])}{[["clean", "Ảnh sạch"], ["masked", "Ảnh đã che"], ["blocked", "Ảnh bị chặn"], ["inconclusive", "Không kết luận"]].flatMap(([k, label]) => [<dt>{label}</dt>, <dd>{num(images[k] || 0)}</dd>])}</dl>)}{card("Model đã dùng", "Số request dùng model ở mỗi bước.", models.length ? <table className={"grid"}><tbody>{models}</tbody></table> : noData())}</div>];
  }

  // --- Luồng ---------------------------------------------------------------------------------------------------------
  function renderMoFlow(data) {
    const o = data.overview,
      nodes = o.nodes || {},
      total = o.totals.requests;
    const graph = {};
    for (const id of Object.keys(FLOW_LAYOUT)) {
      const ran = nodes[`node:${id}`] || 0,
        blocked = nodes[`blocked:${id}`] || 0;
      graph[id] = {
        state: blocked ? "error" : ran ? "ok" : "skip",
        sub: ran || blocked ? `${num(ran)} request${blocked ? ` · ⛔ ${num(blocked)} chặn` : ""}` : "",
        title: `${num(ran)}/${num(total)} request đi qua (${pct(ran, total)})${blocked ? `\n${num(blocked)} request bị chặn tại đây` : ""}`
      };
    }
    return [card("Đồ thị luồng tổng hợp", "Số request đi qua từng bước; viền đỏ: có request bị chặn tại bước đó. Rê chuột xem tỉ lệ.", flowDiagram(graph, {
      caption: "Đồ thị luồng tổng hợp"
    })), card("Ứng dụng → quy tắc endpoint → kết quả", "Độ dày tỉ lệ với số request. Rê chuột xem số.", sankey(o.edges || {}))];
  }

  // Sơ đồ 3 cột: ứng dụng -> quy tắc của endpoint -> kết quả / bước chặn. edges {"app:X|rule:Y": n, "rule:Y|result:Z": n}.
  function sankey(edges) {
    const links = Object.entries(edges).map(([key, value]) => {
      const [from, to] = key.split("|");
      return {
        from,
        to,
        value
      };
    }).filter(l => l.from && l.to && l.value > 0);
    if (!links.length) return noData();
    const column = id => id.startsWith("app:") ? 0 : id.startsWith("rule:") ? 1 : 2;
    const label = id => {
      const [kind, name] = [id.slice(0, id.indexOf(":")), id.slice(id.indexOf(":") + 1)];
      if (kind === "app") return appName(name);
      if (kind === "rule") return RULE_NAME[name] || name;
      if (kind === "by") return `⛔ ${BLOCKED_BY[name] || name}`;
      return `${(RESULT[name] || {}).icon || ""} ${(RESULT[name] || {}).label || name}`;
    };
    const endClass = id => id.startsWith("by:") ? "r-blocked" : id.startsWith("result:") ? `r-${id.slice(7)}` : "app";
    const W = 820,
      H = 300,
      NW = 10,
      PAD = 10,
      cols = [12, 400, 640];
    const inflow = new Map(),
      outflow = new Map();
    for (const l of links) {
      outflow.set(l.from, (outflow.get(l.from) || 0) + l.value);
      inflow.set(l.to, (inflow.get(l.to) || 0) + l.value);
    }
    const ids = [...new Set(links.flatMap(l => [l.from, l.to]))];
    const value = id => Math.max(inflow.get(id) || 0, outflow.get(id) || 0);
    const byCol = [0, 1, 2].map(c => ids.filter(id => column(id) === c).sort((a, b) => value(b) - value(a)));
    const scale = Math.min(...byCol.map(list => (H - PAD * (list.length - 1)) / Math.max(list.reduce((s, id) => s + value(id), 0), 1)));
    const pos = new Map();
    byCol.forEach((list, c) => {
      let y = 0;
      for (const id of list) {
        pos.set(id, {
          x: cols[c],
          y,
          h: Math.max(value(id) * scale, 2),
          outY: y,
          inY: y
        });
        y += value(id) * scale + PAD;
      }
    });
    const root = [];
    const chart = children => <svg className={"plot sankey"} viewBox={`0 0 ${W} ${H + 4}`} role={"img"} aria-label={"Ứng dụng, quy tắc endpoint và kết quả"}>{Children.toArray(children)}</svg>;
    for (const l of links.sort((a, b) => b.value - a.value)) {
      const a = pos.get(l.from),
        b = pos.get(l.to);
      const w = Math.max(l.value * scale, 1);
      const y1 = a.outY + w / 2,
        y2 = b.inY + w / 2;
      a.outY += w;
      b.inY += w;
      const x1 = a.x + NW,
        x2 = b.x,
        mx = (x1 + x2) / 2;
      root.push(tipOn(<path d={`M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`} className={`link ${endClass(l.to)}`} strokeWidth={w} tabIndex={"0"} />, `${label(l.from)} → ${label(l.to)}: ${num(l.value)} request`));
    }
    for (const [id, p] of pos) {
      const c = column(id);
      root.push(tipOn(<g><rect x={p.x} y={p.y} width={NW} height={p.h} rx={2} className={`bar ${c === 2 ? endClass(id) : ""}`} /><text x={p.x + NW + 6} y={p.y + Math.min(p.h / 2, 12) + 4}>{`${label(id)} · ${num(value(id))}`}</text></g>, `${label(id)}: ${num(value(id))} request`));
    }
    return chart(root);
  }

  // --- Phát hiện -----------------------------------------------------------------------------------------------------
  function renderMoDetections(data) {
    const o = data.overview;
    const total = Object.values(o.services).reduce((a, b) => a + b, 0);
    const serviceRows = SERVICES.map(([k, label]) => ({
      key: k,
      label: <span>{serviceChip(k)}</span>,
      value: o.services[k] || 0,
      cls: `svc s-${k}`,
      title: `${label}: ${num(o.services[k] || 0)} giá trị (${pct(o.services[k] || 0, total)}) trong ${num(o.service_requests[k] || 0)} request`,
      onclick: () => toTraces({
        service: k
      })
    }));
    const ACTION = {
      masked: "Che",
      allowed: "Cho qua",
      blocked: "Chặn"
    };
    const labelTable = o.labels.length ? <table className={"grid"}><thead><tr>{["Service", "Nhãn", "Xử lý", "Số giá trị", ""].map((h, i) => <th key={i} className={i === 3 ? "num" : ""}>{h}</th>)}</tr></thead><tbody>{o.labels.slice(0, 100).map((x, _index12) => <tr key={_index12}><td>{serviceChip(x.service)}</td><td><code>{x.label}</code></td><td>{ACTION[x.action] || x.action}</td><td className={"num"}>{num(x.count)}</td><td><FixedButton className={"btn w-btn"} icon="trace" type={"button"} onClick={() => toTraces({
              label: x.label,
              service: x.service
            })}>{"Xem trace"}</FixedButton></td></tr>)}</tbody></table> : noData("Không phát hiện giá trị nào.");
    const ruleTable = o.rules.length ? <table className={"grid"}><thead><tr>{["Service", "Nhãn", "Rule", "Số giá trị"].map((h, i) => <th key={i} className={i === 3 ? "num" : ""}>{h}</th>)}</tr></thead><tbody>{o.rules.slice(0, 100).map((x, _index13) => <tr key={_index13}><td>{serviceChip(x.service)}</td><td><code>{x.label}</code></td><td>{x.rule ? <code>{x.rule}</code> : "—"}</td><td className={"num"}>{num(x.count)}</td></tr>)}</tbody></table> : noData();
    return [card("Theo service", "Mỗi giá trị tính cho một service: có trong chữ của body thì theo lớp detector, chỉ có trong ảnh thì OCR / VLM.", hbars(serviceRows, {
      total
    })), <div className={"charts"}>{card("Theo nhãn", null, labelTable)}{card("Theo rule", null, ruleTable)}</div>];
  }
  const facets = data?.facets || {};
  const select = (key, label, options) => <FilterSelect key={key} label={label} options={options} value={filters[key] ?? ''} onChange={e => updateFilters({
    ...filters,
    [key]: e.target.value
  })} />;
  const pages = {
    overview: renderMoOverview,
    versions: renderMoVersions,
    latency: renderMoLatency,
    flow: renderMoFlow,
    detections: renderMoDetections
  };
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
      {select('version', 'Version policy', opts(facets.versions, 'Mọi version', v => v ? `Version ${v}` : 'Không rõ version'))}
      <FixedButton className="ghost" icon="close" onClick={() => updateFilters({
        range: '7d'
      })}>Bỏ lọc</FixedButton><span className="spacer" /><FixedButton disabled={loading} icon="refresh" onClick={load}>Tải lại</FixedButton>
    </Paper>
    {data?.empty && <p className="muted empty">Chưa có số liệu: proxy chưa ghi request nào.</p>}
    <div key={sub} id="monitor-panel" role="tabpanel" aria-labelledby={`monitor-${sub}`} className="mo-page">
      {!data ? <p role="status">Đang tải…</p> : !data.empty && data.overview ? Children.toArray(pages[sub](data)) : null}
    </div>
    </>}
  </>;
}
