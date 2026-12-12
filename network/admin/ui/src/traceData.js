const SERVICES = [["dictionary", "Từ điển"], ["regex", "Regex"], ["names", "Rule tên"], ["ner", "NER"], ["key", "Khoá JSON"],
  ["ocr", "OCR"], ["vlm", "VLM"]];
const SERVICE_NAME = Object.fromEntries(SERVICES);
// Kết quả của request: màu trạng thái + biểu tượng + chữ.
const RESULTS = [["passed", "Qua", "✓"], ["filtered", "Đã lọc", "◐"], ["blocked", "Bị chặn", "⛔"], ["failed", "Lỗi / huỷ", "!"]];
const RESULT = Object.fromEntries(RESULTS.map(([key, label, icon]) => [key, { label, icon }]));
const BLOCKED_BY = { endpoint: "Endpoint", label: "Nhãn cấm", keyword: "Keyword bị chặn", key: "Khoá JSON bị chặn", image: "Ảnh không che được", file: "Tệp chưa quét",
  format: "Request không hợp lệ", policy_error: "Policy / cấu hình lỗi", detection_error: "Detector lỗi",
  ner_error: "NER lỗi", vision_error: "Vision lỗi", inspector_error: "Inspector không trả lời", proxy_error: "Lỗi proxy" };
const APPS = { "claude-code": "Claude Code", codex: "Codex", "claude-desktop": "Claude Desktop",
  "chatgpt-desktop": "ChatGPT Desktop", "sdk-anthropic": "SDK Anthropic", "sdk-openai": "SDK OpenAI", browser: "Trình duyệt",
  curl: "curl", other: "Khác" };
const appName = (key) => APPS[key] || key || "Không rõ";
const TR_ACTIONS = { forwarded: "Đã gửi", rejected: "Proxy chặn", cancelled: "Client huỷ", upstream_error: "Lỗi upstream",
  dry_run: "Dry-run" };
const TR_RANGES = [["1h", "1 giờ"], ["24h", "24 giờ"], ["7d", "7 ngày"], ["30d", "30 ngày"], ["90d", "90 ngày"],
  ["all", "Tất cả"], ["custom", "Tự chọn"]];
const TR_REFRESH_MS = 5000;
const PLACEHOLDER = /\[([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*?)_(\d+)\]/g;
const NUM = new Intl.NumberFormat("vi-VN");

const num = (value) => value === null || value === undefined ? "—" : NUM.format(value);
const pct = (part, total) => total ? `${(100 * part / total).toFixed(part && part / total < 0.1 ? 1 : 0)}%` : "—";
function localTime(ts, withDate = true) {
  if (!ts) return "—";
  const date = new Date(ts);
  return withDate ? date.toLocaleString("vi-VN", { hour12: false }) : date.toLocaleTimeString("vi-VN", { hour12: false });
}
function duration(ms) {
  if (ms === null || ms === undefined) return "—";
  if (ms < 10) return `${Number(ms.toFixed(1))} ms`;
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)} s`;
}
function parseJson(text) {
  if (typeof text !== "string" || !text.trim()) return undefined;
  try { return JSON.parse(text); } catch { return undefined; }
}
const pretty = (value) => typeof value === "string" ? value : JSON.stringify(value ?? null, null, 2);
function prettyArgs(value) {
  if (typeof value !== "string") return JSON.stringify(value ?? {}, null, 2);
  const json = parseJson(value);
  return json === undefined ? value : JSON.stringify(json, null, 2);
}
function serviceByPlaceholder(findings = []) {
  const map = {};
  for (const f of findings) if (f.placeholder && (!map[f.placeholder] || (f.sources || []).includes("text"))) map[f.placeholder] = f.service || f.method;
  return map;
}
const hostPath = (path) => {
  const text = path || "";
  const cut = text.indexOf("/");
  return cut > 0 ? [text.slice(0, cut), text.slice(cut)] : ["", text];
};
function fieldText(body, path) {
  let node = body;
  for (const [, key, index] of String(path).matchAll(/([^.[\]]+)|\[(\d+)\]/g)) {
    if (node === null || typeof node !== "object") return undefined;
    node = index !== undefined ? node[Number(index)] : node[key];
  }
  return typeof node === "string" ? node : undefined;
}
// Phản hồi: ghép luồng SSE (Messages, Responses, Chat Completions) hoặc JSON thành câu trả lời.
function parseSse(text) {
  const events = [];
  for (const frame of text.split(/\r?\n\r?\n/)) {
    if (!frame.trim()) continue;
    let name = "";
    const data = [];
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith("event:")) name = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
    }
    if (!name && !data.length) continue;
    const json = parseJson(data.join("\n"));
    events.push({ event: name || (json && typeof json.type === "string" ? json.type : "message"), data: json === undefined ? data.join("\n") : json });
  }
  return events;
}

function readResponse(response) {
  const empty = { kind: "empty", events: [], answer: "", thinking: "", tools: [], error: "" };
  if (!response || !response.body) return empty;
  const answer = [], thinking = [], tools = new Map();
  let error = "";
  const tool = (key, name) => {
    if (!tools.has(key)) tools.set(key, { name: name || "", args: "" });
    if (name) tools.get(key).name = name;
    return tools.get(key);
  };
  if ((response.content_type || "").startsWith("text/event-stream")) {
    const events = parseSse(response.body);
    for (const { data } of events) {
      if (!data || typeof data !== "object") continue;
      const type = data.type;
      const block = data.content_block || {};
      if (type === "content_block_start" && block.type === "text" && block.text) answer.push(block.text);
      if (type === "content_block_start" && block.type === "thinking" && block.thinking) thinking.push(block.thinking);
      if (type === "content_block_start" && block.type === "tool_use") {
        const call = tool(`a${data.index}`, block.name);
        if (block.input && Object.keys(block.input).length) call.args = JSON.stringify(block.input);
      }
      if (type === "content_block_delta") {
        const d = data.delta || {};
        if (d.type === "text_delta") answer.push(d.text || "");
        if (d.type === "thinking_delta") thinking.push(d.thinking || "");
        if (d.type === "input_json_delta") tool(`a${data.index}`).args += d.partial_json || "";
      }
      if (type === "response.output_text.delta" || type === "response.refusal.delta") answer.push(data.delta || "");
      if (type === "response.reasoning_summary_text.delta") thinking.push(data.delta || "");
      if (type === "response.output_item.added" && data.item && data.item.type === "function_call") tool(`r${data.item.id}`, data.item.name);
      if (type === "response.function_call_arguments.delta") tool(`r${data.item_id}`).args += data.delta || "";
      if (type === "response.function_call_arguments.done") tool(`r${data.item_id}`).args = data.arguments || "";
      if (Array.isArray(data.choices)) {
        const delta = (data.choices[0] || {}).delta || {};
        answer.push(delta.content || "");
        for (const call of delta.tool_calls || []) tool(`c${call.index}`, call.function && call.function.name).args += (call.function && call.function.arguments) || "";
      }
      if (type === "error" || type === "response.failed") error = (data.error && data.error.message) || type;
    }
    return { kind: "sse", events, answer: answer.join(""), thinking: thinking.join(""),
      tools: [...tools.values()].map((c) => ({ name: c.name, args: prettyArgs(c.args) })), error };
  }
  const json = parseJson(response.body);
  if (json === undefined || typeof json !== "object" || json === null) return { ...empty, kind: "text", answer: typeof json === "string" ? json : response.body };
  let text = "", think = "", calls = [];
  if (Array.isArray(json.content)) {
    text = json.content.filter((b) => b && b.type === "text").map((b) => b.text).join("\n\n");
    think = json.content.filter((b) => b && b.type === "thinking").map((b) => b.thinking).join("\n\n");
    calls = json.content.filter((b) => b && b.type === "tool_use").map((b) => ({ name: b.name, args: prettyArgs(b.input) }));
  } else if (Array.isArray(json.output)) {
    text = json.output.filter((i) => i && i.type === "message").map((i) => textOf(i.content)).join("\n\n");
    think = json.output.filter((i) => i && i.type === "reasoning").map((i) => textOf(i.summary)).join("\n\n");
    calls = json.output.filter((i) => i && i.type === "function_call").map((i) => ({ name: i.name, args: prettyArgs(i.arguments) }));
  } else if (Array.isArray(json.choices)) {
    const message = (json.choices[0] || {}).message || {};
    text = textOf(message.content) || message.refusal || "";
    think = message.reasoning_content || "";
    calls = (message.tool_calls || []).map((c) => ({ name: c.function && c.function.name, args: prettyArgs(c.function && c.function.arguments) }));
  }
  return { kind: "json", events: [], answer: text, thinking: think, tools: calls,
    error: json.error && typeof json.error === "object" ? json.error.message || "" : "" };
}
function textOf(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content.map((b) => (b && typeof b.text === "string" ? b.text : "")).filter(Boolean).join("\n\n");
}

function toolsOf(body) {
  if (!body || !Array.isArray(body.tools)) return [];
  return body.tools.filter((x) => x && typeof x === "object").map((x) => {
    const fn = x.function && typeof x.function === "object" ? x.function : x;
    return { name: fn.name || x.type || "?", type: x.type && !["function", "custom"].includes(x.type) ? x.type : null,
      description: fn.description || "", schema: fn.input_schema ?? fn.parameters ?? fn.format ?? null };
  });
}

const FILE_TYPES = new Set(["image", "document", "input_image", "input_file", "input_audio", "image_url", "file"]);
const THINKING_TYPES = new Set(["thinking", "redacted_thinking", "reasoning"]);
function partsOf(content) {
  if (typeof content === "string") return [{ kind: "text", text: content }];
  if (!Array.isArray(content)) return content === null || content === undefined ? [] : [{ kind: "other", text: pretty(content) }];
  return content.map((b) => {
    if (typeof b === "string") return { kind: "text", text: b };
    const type = b && b.type;
    if (b && typeof b.text === "string" && ["text", "input_text", "output_text"].includes(type)) return { kind: "text", text: b.text };
    if (FILE_TYPES.has(type)) return { kind: "file", text: b.filename || (b.source && b.source.media_type) || type };
    if (THINKING_TYPES.has(type)) return { kind: "thinking", text: b.thinking || textOf(b.summary) };
    if (type === "tool_use" || type === "server_tool_use") return { kind: "tool_call", name: b.name, text: prettyArgs(b.input) };
    if (type === "tool_result" || (type || "").endsWith("_tool_result")) {
      return { kind: "tool_result", name: b.tool_use_id, error: Boolean(b.is_error),
        text: typeof b.content === "string" ? b.content : textOf(b.content) || pretty(b.content ?? "") };
    }
    return { kind: "other", text: pretty(b) };
  });
}
function conversationOf(body) {
  if (!body || typeof body !== "object") return [];
  const turns = [];
  if (body.system) turns.push({ role: "system", parts: partsOf(body.system) });
  if (typeof body.instructions === "string" && body.instructions) turns.push({ role: "system", parts: partsOf(body.instructions) });
  const items = typeof body.input === "string" ? [{ role: "user", content: body.input }]
    : Array.isArray(body.messages) ? body.messages : Array.isArray(body.input) ? body.input : [];
  for (const item of items) {
    if (!item || typeof item !== "object") continue;
    if (item.role === "tool") {
      turns.push({ role: "tool", parts: [{ kind: "tool_result", name: item.tool_call_id,
        text: typeof item.content === "string" ? item.content : textOf(item.content) }] });
    } else if (item.role) {
      const parts = partsOf(item.content);
      for (const call of item.tool_calls || []) parts.push({ kind: "tool_call", name: call.function && call.function.name, text: prettyArgs(call.function && call.function.arguments) });
      turns.push({ role: ["developer", "system"].includes(item.role) ? "system" : item.role, parts });
    } else if (item.type === "function_call" || item.type === "custom_tool_call") {
      turns.push({ role: "assistant", parts: [{ kind: "tool_call", name: item.name, text: prettyArgs(item.arguments ?? item.input) }] });
    } else if (item.type === "function_call_output" || item.type === "custom_tool_call_output") {
      turns.push({ role: "tool", parts: [{ kind: "tool_result", name: item.call_id, text: typeof item.output === "string" ? item.output : pretty(item.output) }] });
    } else {
      turns.push({ role: item.type || "item", parts: THINKING_TYPES.has(item.type) ? [{ kind: "thinking", text: "" }] : [{ kind: "other", text: pretty(item) }] });
    }
  }
  return turns;
}
const ROLES = { system: "System", user: "Người dùng", assistant: "Assistant", tool: "Tool" };
const PART_LABELS = { file: "Tệp (không quét được chữ)", thinking: "Suy luận", tool_call: "Gọi tool",
  tool_result: "Kết quả tool", other: "Khối khác" };

// Danh sách Traces (GET /api/activity, docs/design/2026-12-12-traces-monitoring-redesign.md mục 4).
const ACTIVITY_TYPES = [["all", "Tất cả"], ["decrypted", "Đã giải mã"], ["undecrypted", "Không giải mã"]];
// Bộ lọc chỉ áp cho trace: chọn một trong số này thì Loại chuyển sang Đã giải mã (nếu đang Tất cả).
const TRACE_ONLY = ["result", "version", "blocked_by", "endpoint"];
const ACTIVITY_KINDS = { trace: "Đã giải mã", tunnel: "Tunnel", http: "HTTP", refused: "CONNECT bị từ chối" };
// Class badge theo loại dòng (dòng gộp lạ dùng màu tunnel).
const KIND_BADGE = { trace: "mask", tunnel: "tunnel", http: "http", refused: "block" };
const kindBadge = (kind) => KIND_BADGE[kind] || "tunnel";
const hostPort = (row) => `${row.host}${row.port != null ? `:${row.port}` : ""}`;
const ACTIVITY_PARAMS = ["app", "endpoint", "blocked_by", "result", "version"];
// Tham số GET /api/activity cho trang đầu (range) hoặc trang sau (cửa sổ đã giải quyết ở trang đầu).
// window = {from, to} từ trang đầu; from null = "Tất cả" (range=all).
function activityParams(filters, { window = null, cursor = null, limit = 50 } = {}) {
  const out = {};
  if (filters.type && filters.type !== "all") out.type = filters.type;
  if (filters.q) out.q = filters.q;
  for (const key of ACTIVITY_PARAMS) if (filters[key]) out[key] = filters[key];
  if (window) {
    if (window.from) out.from = window.from;
    if (window.to) out.to = window.to;
    if (!window.from) out.range = "all";
  } else if (filters.from || filters.to) {
    if (filters.from) out.from = filters.from;
    if (filters.to) out.to = filters.to;
  } else {
    out.range = filters.range || "24h";
  }
  if (cursor) out.cursor = cursor;
  out.limit = String(limit);
  return out;
}
// Tham số GET /api/traces/export: không có Loại; export chỉ nhận 1h–30d nên "Tất cả" bỏ mốc, 90 ngày đổi thành from.
function exportParams(filters, now = Date.now()) {
  const { type, ...params } = filters;
  if (params.range === "all") delete params.range;
  if (params.range === "90d") {
    delete params.range;
    params.from = new Date(now - 90 * 86400000).toISOString();
  }
  return params;
}
// Trace ID rút gọn cho cột danh sách: ".." + 6 ký tự cuối (ID đầy đủ nằm trong title).
const shortId = (id) => `..${String(id || "").slice(-6)}`;
// Hash -> màn hình. Link cũ chuyển sang đường mới (canonical); trace id phải đủ 12 ký tự hex.
const TRACE_ID = /^[0-9a-f]{12}$/;
const route = (hash, tab, sub = "", traceId = null) => ({ hash, tab, sub, traceId });
function routeOf(hash) {
  const [name = "", sub = ""] = String(hash || "").replace(/^#/, "").split("/");
  if (name === "seen" || (name === "traces" && sub === "traffic") || (name === "endpoints" && sub === "seen")) {
    return route("#endpoints/seen", "endpoints", "seen");
  }
  if (name === "rules") return route("#pii/keyword", "pii");
  if (name === "versions") return route("#pii/versions", "pii");
  if (name === "traces") return TRACE_ID.test(sub) ? route(`#traces/${sub}`, "traces", "", sub) : route("#traces", "traces");
  // Monitoring còn Tổng quan và Dịch vụ; #monitoring/versions và #monitoring/latency (đã bỏ) về Tổng quan.
  if (name === "monitoring") {
    const page = sub === "services" ? "services" : "overview";
    return route(`#monitoring/${page}`, "monitoring", page);
  }
  if (name === "pii" || name === "logs") return route(`#${name}${sub ? `/${sub}` : ""}`, name, sub);
  return route("#endpoints", "endpoints", "config");
}
// Khoá dòng trong danh sách: trace dùng id, host gộp dùng loại + khoá của API.
const rowKey = (row) => `${row.kind}:${row.key}`;
// Cửa sổ Traces tương ứng với cửa sổ metrics của Monitoring (window = [từ, đến] từ /api/monitoring; [null, null] = Tất cả).
// Từ làm tròn xuống đầu giờ như metric_filters() (metrics tính theo giờ). Đến là biên trên loại trừ: mốc đến của API
// là "hour <= đến", nên đổi sang "< đến + 1 giây". Không dùng range để 90 ngày không bị đổi thành Tất cả.
const HOUR_MS = 3600 * 1000;
function metricWindow(window) {
  const [since, until] = window || [];
  if (!since && !until) return { range: "all" };
  const out = {};
  if (since) out.from = new Date(Math.floor(Date.parse(since) / HOUR_MS) * HOUR_MS).toISOString();
  if (until) out.to = new Date(Date.parse(until) + 1000).toISOString();
  return out;
}

export { ACTIVITY_TYPES, TRACE_ONLY, ACTIVITY_KINDS, kindBadge, hostPort, activityParams, exportParams, metricWindow, shortId, routeOf, rowKey, SERVICES, SERVICE_NAME, RESULTS, RESULT, BLOCKED_BY, appName, TR_ACTIONS, TR_RANGES, TR_REFRESH_MS, PLACEHOLDER, num, pct, localTime, duration, parseJson, pretty, serviceByPlaceholder, hostPath, fieldText, parseSse, readResponse, toolsOf, conversationOf, ROLES, PART_LABELS };
