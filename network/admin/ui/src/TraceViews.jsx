import { Children, useRef, useState } from 'react';
import { FixedButton, useAdmin } from './ui.jsx';
import { SERVICES, SERVICE_NAME, RESULT, BLOCKED_BY, appName, TR_ACTIONS, PLACEHOLDER, num, localTime, duration, parseJson, pretty, fieldText, readResponse, toolsOf, conversationOf, ROLES, PART_LABELS, curlOf } from './traceData.js';
function highlighted(text, services = {}, onPick = null) {
  const nodes = [];
  let last = 0;
  for (const match of String(text).matchAll(PLACEHOLDER)) {
    if (match.index > last) nodes.push(text.slice(last, match.index));
    const ph = match[0];
    const service = services[ph];
    nodes.push(<mark key={match.index} className={`ph ph-${service || "other"}${onPick ? " ph-link" : ""}`} data-ph={ph} title={`${match[1]} · ${SERVICE_NAME[service] || "?"}${onPick ? " · bấm để xem giá trị phát hiện" : ""}`} tabIndex={onPick ? "0" : null} role={onPick ? "button" : null} onClick={onPick ? () => onPick(ph) : null} onKeyDown={onPick ? event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        onPick(ph);
      }
    } : null}>{ph}</mark>);
    last = match.index + match[0].length;
  }
  if (last < String(text).length) nodes.push(String(text).slice(last));
  return nodes;
}
// Placeholder -> service của phát hiện ra nó (giá trị có trong chữ của body thì theo lớp detector).
const codeBlock = (text, services) => <pre className={"code"}>{services ? highlighted(text, services) : text}</pre>;
function resultBadge(row) {
  const key = row.result || (row.action === "rejected" ? "blocked" : "passed");
  const item = RESULT[key] || {
    label: key,
    icon: ""
  };
  return <span className={`badge r-${key}`} title={`${TR_ACTIONS[row.action] || row.action || ""} ${row.status ?? ""}`.trim()}><span className={"r-icon"} aria-hidden={"true"}>{item.icon}</span>{`${item.label} ${row.status ?? ""}`.trim()}</span>;
}
const actionBadge = resultBadge;
function serviceChip(service, extra = "") {
  return <span key={service} className={`chip s-${service}`}>{`${SERVICE_NAME[service] || service}${extra}`}</span>;
}
function serviceChips(row) {
  const found = new Set(row.services || []);
  return SERVICES.filter(([k]) => found.has(k)).map(([k]) => serviceChip(k));
}
function legendServices() {
  return <span className={"legend"}>{SERVICES.map(([k, label], _index) => <span key={_index}><mark className={`ph ph-${k}`}>{"[…]"}</mark>{label}</span>)}</span>;
}
function senderCell(row) {
  return <div><div>{appName(row.client_app)}</div>{row.client_addr ? <div className={"keys mono"}>{row.client_addr}</div> : null}</div>;
}
const FLOW_LAYOUT = {
  client: [1, 0, "Máy người dùng"],
  proxy: [1, 1, "Proxy"],
  inspector: [1, 2, "Inspector (lõi)"],
  endpoint: [1, 3, "Bảng endpoint"],
  dictionary: [0, 4, "Từ điển"],
  regex: [0, 5, "Regex"],
  names: [0, 6, "Rule tên"],
  ner: [0, 7, "NER"],
  resize: [2, 4, "Thu nhỏ ảnh"],
  ocr: [2, 5, "OCR"],
  image_detect: [2, 6, "Tìm trong chữ của ảnh"],
  vlm: [2, 7, "VLM"],
  redact: [2, 8, "Che ảnh"],
  recheck: [2, 9, "Kiểm tra lại ảnh"],
  provider: [1, 10, "Provider AI"],
  result: [1, 11, "Kết quả"]
};
const FLOW_EDGES = [["client", "proxy"], ["proxy", "inspector"], ["inspector", "endpoint"], ["endpoint", "dictionary"], ["dictionary", "regex"], ["regex", "names"], ["names", "ner"], ["ner", "provider"], ["endpoint", "resize"], ["resize", "ocr"], ["ocr", "image_detect"], ["image_detect", "vlm"], ["vlm", "redact"], ["redact", "recheck"], ["recheck", "provider"], ["provider", "result"]];
const FLOW_SERVICE = {
  dictionary: "dictionary",
  regex: "regex",
  names: "names",
  ner: "ner",
  ocr: "ocr",
  vlm: "vlm",
  image_detect: "ocr"
};

// nodes: {id: {state: ok | error | skip, sub: dòng phụ, title: chú thích khi rê chuột}}. Trạng thái luôn có chữ / biểu tượng
// đi kèm (không chỉ dựa vào màu).
function flowDiagram(nodes, {
  caption
} = {}) {
  const W = 150,
    H = 34,
    GX = 180,
    GY = 46,
    PAD = 8;
  const xOf = col => PAD + col * GX,
    yOf = row => PAD + row * GY;
  const width = PAD * 2 + GX * 2 + W,
    height = PAD * 2 + GY * 11 + H;
  const state = id => nodes[id] && nodes[id].state || "skip";
  const root = [];
  root.push(<defs>{["ok", "skip", "error"].map((kind, _index2) => <marker key={_index2} id={`flow-arrow-${kind}`} viewBox={"0 0 8 8"} refX={7} refY={4} markerWidth={7} markerHeight={7} orient={"auto"}><path d={"M0 0 L8 4 L0 8 z"} className={`flow-arrow ${kind}`} /></marker>)}</defs>);
  root.push(<text x={xOf(0)} y={yOf(4) - 5} className={"flow-lane"} textAnchor={"start"}>{"Chữ của body"}</text>, <text x={xOf(2) + W} y={yOf(4) - 5} className={"flow-lane"} textAnchor={"end"}>{"Ảnh (không NER)"}</text>);
  for (const [from, to] of FLOW_EDGES) {
    const [c1, r1] = FLOW_LAYOUT[from],
      [c2, r2] = FLOW_LAYOUT[to];
    const x1 = xOf(c1) + W / 2,
      y1 = yOf(r1) + H,
      x2 = xOf(c2) + W / 2,
      y2 = yOf(r2);
    const kind = state(from) === "skip" || state(to) === "skip" ? "skip" : state(to) === "error" ? "error" : "ok";
    const mid = (y1 + y2) / 2;
    const d = c1 === c2 ? `M${x1} ${y1} L${x2} ${y2 - 2}` : `M${x1} ${y1} C${x1} ${mid} ${x2} ${mid} ${x2} ${y2 - 2}`;
    root.push(<path d={d} className={`flow-edge ${kind}`} markerEnd={`url(#flow-arrow-${kind})`} />);
  }
  for (const [id, [col, row, label]] of Object.entries(FLOW_LAYOUT)) {
    const node = nodes[id] || {};
    const kind = state(id);
    const x = xOf(col),
      y = yOf(row);
    const service = FLOW_SERVICE[id];
    const icon = kind === "error" ? "⛔ " : kind === "skip" ? "" : "";
    root.push(<g className={`flow-node ${kind}`} tabIndex={"0"}><title>{[label, node.title].filter(Boolean).join("\n")}</title><rect x={x} y={y} width={W} height={H} rx={6} />{service ? <rect x={x + 1} y={y + 1} width={4} height={H - 2} rx={2} className={`flow-tag s-${service}`} /> : null}<text x={x + 12} y={y + 14} className={"flow-label"}>{`${icon}${label}`}</text><text x={x + 12} y={y + 27} className={"flow-sub"}>{node.sub || (kind === "skip" ? "không chạy" : "")}</text></g>);
  }
  return <div className={"flow-wrap"}><svg className={"flow"} viewBox={`0 0 ${width} ${height}`} role={"img"} aria-label={caption || "Đồ thị luồng xử lý request"}>{Children.toArray(root)}</svg><div className={"legend flow-legend"}><span><i className={"flow-key ok"} />{"đã chạy"}</span><span><i className={"flow-key error"} />{"⛔ chặn / lỗi tại đây"}</span><span><i className={"flow-key skip"} />{"không chạy"}</span>{SERVICES.map(([k, label], _index3) => <span key={_index3}><i className={`flow-key svc s-${k}`} />{label}</span>)}</div></div>;
}

// Luồng của một request (t.flow từ API): thời gian và số giá trị tìm thấy ở từng bước.
function flowGraph(flow) {
  const nodes = {};
  for (const node of flow.nodes || []) {
    const parts = [];
    if (node.ms !== undefined && node.ms !== null) parts.push(duration(node.ms));
    if (node.hits) parts.push(`${num(node.hits)} giá trị`);
    if (node.id === "client" && node.app) parts.push(appName(node.app));
    if (node.id === "inspector" && node.version) parts.push(`version ${node.version}`);
    if (node.id === "endpoint" && node.state !== "skip") parts.push(node.endpoint ? `${node.endpoint} · ${node.rule || ""}` : "không khớp");
    if (node.id === "provider" && node.status) parts.push(`HTTP ${node.status}`);
    if (node.id === "result") parts.push((RESULT[node.result] || {}).label || node.result || "");
    if (node.blocked_by) parts.push(BLOCKED_BY[node.blocked_by] || node.blocked_by);
    nodes[node.id] = {
      state: node.state,
      sub: parts.filter(Boolean).join(" · "),
      title: node.blocked_by ? `Chặn bởi: ${BLOCKED_BY[node.blocked_by] || node.blocked_by}` : ""
    };
  }
  return flowDiagram(nodes, {
    caption: "Luồng xử lý của request"
  });
}
function kv(pairs) {
  return <dl className={"kv"}>{pairs.filter(([, v]) => v !== undefined).map(([k, v]) => [<dt key={k + "-0"}>{k}</dt>, <dd key={k + "-1"}>{v === null || v === "" ? "—" : v}</dd>])}</dl>;
}
function detailSummary(t, copy) {
  const out = [kv([["Người gửi", <span>{appName(t.client_app)}{t.client_addr ? <span className={"keys mono"}>{` · ${t.client_addr}`}</span> : null}</span>], ["Endpoint", t.endpoint ? <code>{t.endpoint}</code> : "không khớp dòng nào"], ["Model", t.model], ["Kiểu API", t.provider], ["Kết quả", <span>{actionBadge(t)}{t.reason ? ` ${t.reason}` : ""}</span>], ["Chặn bởi", t.blocked_by ? <span className={"block-text"}>{BLOCKED_BY[t.blocked_by] || t.blocked_by}</span> : undefined], ["Service phát hiện", (t.services || []).length ? <span className={"chips"}>{serviceChips(t)}</span> : null], ["Đã che / cho qua", `${num(t.masked)} / ${num(t.allowed)}`], ["Nhãn cấm", t.blocked.length ? t.blocked.join(", ") : null], ["Tệp chưa quét", num(t.unscanned_files || 0)], ["Token vào / ra", `${num(t.input_tokens)} / ${num(t.output_tokens)}`], ["Cache đọc / ghi", `${num(t.cache_read_tokens)} / ${num(t.cache_write_tokens)}`], ["Policy", t.policy ? `v${t.policy.version} (${String(t.policy.sha256 || "").slice(0, 12)})` : null]])];
  if (t.flow) out.push(<h4>{"Luồng của request"}</h4>, flowGraph(t.flow));
  out.push(<h4>{"Các bước xử lý"}</h4>, <Waterfall spans={t.spans || []} total={t.duration_ms} />);
  if (t.policy) out.push(<details><summary>{"Policy đã áp dụng"}</summary>{codeBlock(pretty(t.policy))}</details>);
  out.push(<div className={"row actions"}><FixedButton className={"btn w-wide"} onClick={() => copy(curlOf(t), "lệnh curl")}>{"Sao chép curl"}</FixedButton><FixedButton className={"btn w-wide"} onClick={() => download(`trace-${t.id}.json`, JSON.stringify(stripDetail(t), null, 2))}>{"Tải trace JSON"}</FixedButton><FixedButton className={"btn w-btn"} onClick={() => copy(t.id, "id")}>{"Sao chép id"}</FixedButton></div>);
  return out;
}
const stripDetail = t => {
  const {
    body,
    methods,
    ...rest
  } = t;
  return rest;
};
function copyIcon() {
  return <svg width={16} height={16} viewBox={"0 0 16 16"} fill={"none"} stroke={"currentColor"} strokeWidth={1.4} aria-hidden={"true"}><rect x={5.5} y={5.5} width={8} height={8} rx={1.5} /><path d={"M10.5 3.5v-.5A1.5 1.5 0 0 0 9 1.5H4A1.5 1.5 0 0 0 2.5 3v5A1.5 1.5 0 0 0 4 9.5h.5"} /></svg>;
}
const FINDING_ACTIONS = {
  masked: ["Che", "mask"],
  allowed: ["Cho qua", "pass"],
  blocked: ["Chặn", "block"]
};
const MATCH_KIND = {
  dictionary: "Khớp bản ghi trong từ điển (không có điểm)",
  regex: "Khớp mẫu regex (không có điểm)"
};

// Khối "Thông tin che dữ liệu": trạng thái, endpoint / parser / policy, tóm tắt theo nhãn và danh sách giá trị.
function maskingPanel(t, findings, entities) {
  const spans = t.spans || [];
  const maskSpan = spans.find(s => s.name === "mask");
  const parser = maskSpan && maskSpan.attributes ? maskSpan.attributes.parser : null;
  const mode = maskSpan ? "Che trước khi gửi provider" : t.action === "rejected" ? "Chặn, không gửi provider" : "Không che (cho qua)";
  const totals = action => {
    const map = new Map();
    for (const f of findings) if (f.action === action) map.set(f.label, (map.get(f.label) || 0) + (f.count || 0));
    return [...map];
  };
  const masked = totals("masked"),
    allowed = totals("allowed");
  const blocked = t.blocked || [];
  const services = SERVICES.map(([k]) => k).filter(k => (t.services || []).includes(k));
  const summaryChips = [...masked.map(([label, n], _index4) => <span key={_index4} className={"badge mask"}>{`${label}: ${num(n)}`}</span>), ...allowed.map(([label, n], _index5) => <span key={_index5} className={"badge pass"} title={"Policy cho gửi nguyên văn"}>{`${label}: ${num(n)} (cho qua)`}</span>), ...blocked.map((label, _index6) => <span key={_index6} className={"badge block"} title={"Nhãn cấm: request bị chặn"}>{`${label} (nhãn cấm)`}</span>)];
  return <details className={"panel"} open={true}><summary className={"panel-head"}><h3>{"Thông tin che dữ liệu"}</h3>{actionBadge(t)}<span className={"badge mask"}>{`${num(t.masked || 0)} giá trị đã che`}</span>{t.allowed ? <span className={"badge pass"}>{`${num(t.allowed)} cho qua`}</span> : null}</summary><div className={"panel-body"}><div className={"box"}>{kv([["Endpoint", t.endpoint ? <code>{t.endpoint}</code> : "không khớp dòng nào"], ["Parser", parser ? <code>{parser}</code> : null], ["Chế độ", mode], ["Trạng thái", <span>{actionBadge(t)}{t.reason ? ` ${t.reason}` : ""}</span>], ["Service", services.length ? <span className={"chips"}>{services.map(s => serviceChip(s))}</span> : null], ["Chặn bởi", t.blocked_by ? <span className={"block-text"}>{BLOCKED_BY[t.blocked_by] || t.blocked_by}</span> : undefined], ["Tệp chưa quét", t.unscanned_files ? num(t.unscanned_files) : undefined], ["Policy", t.policy ? `v${t.policy.version}` : null]])}<h4>{"Tóm tắt theo nhãn"}</h4>{summaryChips.length ? <div className={"chips"}>{summaryChips}</div> : <p className={"muted"}>{"Không phát hiện giá trị nào."}</p>}</div>{findings.length ? <details className={"group"} open={true}><summary>{`Giá trị phát hiện (${findings.length})`}</summary><p className={"muted small"}>{"Trace không lưu giá trị gốc. Vị trí tính trên body đã che: chỗ placeholder nằm trong trường."}</p>{entities}</details> : null}</div></details>;
}

// Một giá trị phát hiện: tiêu đề (nhãn, placeholder, phương pháp, điểm NER), mở ra xem rule, xử lý, vị trí.
function entityItem(f, body, toBody, hover, key) {
  const [actionLabel, actionClass] = FINDING_ACTIONS[f.action] || [f.action, "warn"];
  const hasScore = f.score !== undefined && f.score !== null;
  const ph = f.placeholder;
  const service = f.service || f.method;
  const phMark = (cls = "") => <mark className={`ph ph-${service}${cls}`} data-ph={ph} title={"Bấm để xem trong body"} tabIndex={"0"} role={"button"} onClick={event => {
    event.preventDefault();
    event.stopPropagation();
    toBody(ph);
  }} onKeyDown={event => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      event.stopPropagation();
      toBody(ph);
    }
  }}>{ph}</mark>;
  const item = <details key={key} className={"entity"} data-ph={ph || ""} onMouseEnter={() => hover(ph, true)} onMouseLeave={() => hover(ph, false)}><summary><span className={"entity-label"}>{f.label}</span>{ph ? phMark(" ph-link") : <span className={`badge ${actionClass}`}>{actionLabel}</span>}{serviceChip(service)}{hasScore ? <span className={"score"}>{`Điểm: ${Number(f.score).toFixed(2)}`}</span> : null}{f.count > 1 ? <span className={"keys"}>{`× ${num(f.count)}`}</span> : null}</summary>{kv([["Nhãn", f.label], ["Placeholder", ph ? phMark(" ph-link") : "— (cho qua, giữ nguyên giá trị)"], ["Service", <span>{serviceChip(service)}{f.rule && f.rule !== f.method ? [" ", <code>{f.rule}</code>] : null}</span>], ["Tìm thấy ở", (f.sources || []).map(s => ({
      text: "chữ của body",
      ocr: "ảnh (OCR)",
      vlm: "ảnh (VLM)"
    })[s] || s).join(", ") || null], ["Xử lý", <span className={`badge ${actionClass}`}>{actionLabel}</span>], ["Độ tin cậy", hasScore ? <span className={"score"}>{Number(f.score).toFixed(2)}</span> : MATCH_KIND[f.method] || null], ["Bản ghi", f.record ? <code>{f.record}</code> : undefined], ["Số lần", num(f.count)], ["Vị trí", positions(f, body)]])}</details>;
  return item;
}
function detailResponse(t) {
  const response = t.response;
  if (!response) {
    return <p className={"muted"}>{t.action === "rejected" ? "Request bị chặn, không gửi đi: không có phản hồi của provider." : "Không lưu phản hồi (chỉ endpoint che mới lưu)."}</p>;
  }
  const read = readResponse(response);
  const out = [kv([["Dòng trạng thái", response.status_line], ["Content-Type", response.content_type], ["Kích thước", `${num(response.size)} byte${response.truncated ? " (chỉ lưu phần đầu)" : ""}`]])];
  if (read.error) out.push(<p className={"error"}>{`Lỗi: ${read.error}`}</p>);
  if (read.thinking) out.push(<details><summary>{"Suy luận"}</summary>{codeBlock(read.thinking, t.methods)}</details>);
  if (read.answer) out.push(<h4>{"Câu trả lời"}</h4>, codeBlock(read.answer, t.methods));
  for (const call of read.tools) out.push(<h4>{`Gọi tool: ${call.name || "?"}`}</h4>, codeBlock(call.args));
  if (read.kind === "sse") {
    out.push(<details><summary>{`${read.events.length} event SSE`}</summary><div className={"events"}>{read.events.map((e, _index7) => <details key={_index7}><summary className={"mono"}>{e.event}</summary>{codeBlock(pretty(e.data))}</details>)}</div></details>);
  }
  out.push(<details open={!read.answer && !read.tools.length ? true : null}><summary>{"Body thô"}</summary>{codeBlock(read.kind === "json" ? pretty(parseJson(response.body)) : response.body, t.methods)}</details>);
  return out;
}
function detailTools(t) {
  const tools = toolsOf(t.body);
  if (!tools.length) return <p className={"muted"}>{"Request không khai báo tool."}</p>;
  return [<p className={"muted small"}>{`${tools.length} tool trong body request.`}</p>, ...tools.map((x, _index8) => <details key={_index8} className={"tool"}><summary><b>{x.name}</b>{x.type ? <span className={"keys"}>{` (${x.type})`}</span> : null}</summary>{x.description ? <p className={"tool-desc"}>{highlighted(x.description, t.methods)}</p> : null}{x.schema ? codeBlock(pretty(x.schema)) : <p className={"muted"}>{"Không có schema."}</p>}</details>)];
}
function detailChat(t) {
  const turns = conversationOf(t.body);
  if (!turns.length) return <p className={"muted"}>{"Không dựng được hội thoại từ body này."}</p>;
  return <div className={"turns"}>{turns.map((turn, _index9) => <div key={_index9} className={`turn role-${turn.role}`}><div className={"turn-role"}>{ROLES[turn.role] || turn.role}</div>{turn.parts.map(part => part.kind === "text" ? <div className={"turn-text"}>{highlighted(part.text, t.methods)}</div> : <div className={`turn-part ${part.error ? "error" : ""}`}><div className={"keys"}>{`${PART_LABELS[part.kind] || part.kind}${part.name ? `: ${part.name}` : ""}`}</div>{part.text ? <pre className={"code"}>{highlighted(part.text, t.methods)}</pre> : null}</div>)}</div>)}</div>;
}
function headerTable(headers) {
  if (!headers || !headers.length) return <p className={"muted"}>{"Không có."}</p>;
  return <table className={"grid headers"}><tbody>{headers.map(([name, value], _index0) => <tr key={_index0}><td className={"mono"}>{name}</td><td className={"mono"}>{value}</td></tr>)}</tbody></table>;
}
function detailHeaders(t) {
  return [<p className={"muted small"}>{"Header chứa token, key, cookie đã được thay bằng ***."}</p>, <h4>{"Request (client gửi, đi nguyên văn tới provider)"}</h4>, headerTable((t.request || {}).headers), <h4>{"Phản hồi"}</h4>, headerTable((t.response || {}).headers)];
}
export { highlighted, resultBadge, serviceChip, serviceChips, senderCell, flowDiagram, FLOW_LAYOUT };
function Waterfall({
  spans,
  total
}) {
  const [selected, setSelected] = useState(null);
  if (!spans.length) return <p className="muted">Không có span.</p>;
  const end = Math.max(total || 0, ...spans.map(s => (s.start_ms || 0) + (s.duration_ms || 0)), 0.1);
  return <div><div className="spans">{spans.map((span, i) => {
        const left = (span.start_ms || 0) / end * 100;
        const width = Math.max((span.duration_ms || 0) / end * 100, 0.6);
        return <button key={i} type="button" className={`span-row ${span.status === 'error' ? 'error' : ''}`} title="Xem thuộc tính" onClick={() => setSelected(span)}>
      <span className="span-name" style={{
            paddingLeft: (span.depth || 0) * 14
          }}>{span.name}</span>
      <span className="span-track"><i style={{
              left: `${left}%`,
              width: `${Math.min(width, 100 - left)}%`
            }} /></span>
      <span className="span-ms">{duration(span.duration_ms)}</span>
    </button>;
      })}</div>{selected && <pre className="code span-info">{selected.name + '\n' + pretty({
        ...selected.attributes,
        ...(selected.error ? {
          error: selected.error
        } : {})
      })}</pre>}</div>;
}
function useCopy() {
  const {
    flash
  } = useAdmin();
  return async (text, what) => {
    try {
      await navigator.clipboard.writeText(text);
      flash(`Đã sao chép ${what}.`);
    } catch {
      flash('Trình duyệt không cho sao chép.', true);
    }
  };
}
export function download(name, text, type = 'application/json') {
  const url = URL.createObjectURL(new Blob([text], {
    type
  }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function RequestView({
  t
}) {
  const copy = useCopy();
  const request = t.request || {};
  const hasBody = request.body !== null && request.body !== undefined;
  const [prettyBody, setPrettyBody] = useState(t.body !== undefined);
  const bodyRef = useRef(null);
  const entitiesRef = useRef(null);
  const pulse = node => {
    node.classList.remove("pulse");
    void node.offsetWidth; // chạy lại hiệu ứng khi bấm liên tiếp
    node.classList.add("pulse");
  };
  const toEntity = ph => {
    const items = [...entitiesRef.current.querySelectorAll(".entity")].filter(item => item.dataset.ph === ph);
    if (!items.length) return;
    items.forEach(item => {
      item.open = true;
      pulse(item);
    });
    for (let node = entitiesRef.current.parentElement; node; node = node.parentElement) if (node.tagName === "DETAILS") node.open = true;
    items[0].scrollIntoView({
      block: "nearest",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth"
    });
  };
  const toBody = ph => {
    const marks = [...bodyRef.current.querySelectorAll("mark.ph")].filter(m => m.dataset.ph === ph);
    marks.forEach(pulse);
    if (marks.length) marks[0].scrollIntoView({
      block: "center",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth"
    });
  };
  const hover = (ph, on) => bodyRef.current.querySelectorAll("mark.ph").forEach(m => {
    if (m.dataset.ph === ph) m.classList.toggle("hl", on);
  });
  const pre = <pre className={"code"} ref={bodyRef}>{highlighted(prettyBody ? JSON.stringify(t.body, null, 2) : request.body, t.methods, toEntity)}</pre>;
  const toggle = <FixedButton className={"btn w-btn"} title={"Đổi cách hiển thị body"} onClick={() => setPrettyBody(value => !value)}>{prettyBody ? "Xem thô" : "Xem đẹp"}</FixedButton>;
  let requestPanel;
  if (hasBody) {
    requestPanel = <section className={"panel"}><div className={"panel-head"}><h3>{"Request"}</h3>{legendServices()}<span className={"spacer"} />{t.body !== undefined ? toggle : null}<FixedButton className={"btn icon"} title={"Sao chép body"} aria-label={"Sao chép body"} onClick={() => copy(request.body, "body")}>{copyIcon()}</FixedButton></div><div className={"panel-body"}>{request.body_note ? <p className={"muted small"}>{`Ghi chú: ${request.body_note}`}</p> : null}{request.body_truncated ? <p className={"warn-text"}>{"Body dài, chỉ lưu phần đầu."}</p> : null}{pre}</div></section>;
  } else {
    requestPanel = <section className={"panel"}><div className={"panel-head"}><h3>{"Request"}</h3></div><div className={"panel-body"}><p className={"muted"}>{request.body_note ? `Không lưu body (${request.body_note}).` : "Request không có body."}</p></div></section>;
  }
  const findings = t.findings || [];
  const entities = <div className={"entities"} ref={entitiesRef}>{findings.map((f, i) => entityItem(f, t.body, toBody, hover, i))}</div>;
  return <>{requestPanel}{maskingPanel(t, findings, entities)}</>;
}
export default function TraceView({
  trace,
  tab
}) {
  const copy = useCopy();
  const views = {
    summary: () => detailSummary(trace, copy),
    request: () => <RequestView key={trace.id} t={trace} />,
    response: () => detailResponse(trace),
    tools: () => detailTools(trace),
    chat: () => detailChat(trace),
    headers: () => detailHeaders(trace)
  };
  return <>{Children.toArray(views[tab]())}</>;
}
function positions(f, body) {
  const fields = f.fields || [];
  if (!fields.length) return null;
  return <div className={"positions"}>{fields.map((path, _index11) => {
      const text = f.placeholder && body !== undefined ? fieldText(body, path) : undefined;
      const ranges = [];
      if (text !== undefined) {
        for (let at = text.indexOf(f.placeholder); at >= 0 && ranges.length < 10; at = text.indexOf(f.placeholder, at + 1)) {
          ranges.push(`ký tự ${num(at + 1)}–${num(at + f.placeholder.length)}`);
        }
      }
      return <div key={_index11}><code>{path}</code>{ranges.length ? ` · ${ranges.join(", ")}` : ""}</div>;
    })}</div>;
}
