const SERVICES = [["dictionary", "Từ điển"], ["regex", "Regex"], ["names", "Rule tên"], ["ner", "NER"], ["key", "Khoá JSON"],
  ["ocr", "OCR"], ["vlm", "VLM"]];
const SERVICE_NAME = Object.fromEntries(SERVICES);
// Kết quả của request: màu trạng thái + biểu tượng + chữ.
const RESULTS = [["passed", "Qua", "✓"], ["filtered", "Đã lọc", "◐"], ["blocked", "Chặn", "⛔"], ["error", "Lỗi", "!"], ["cancelled", "Huỷ", "⊘"]];  // Lỗi (upstream) và Huỷ (client) tách riêng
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
const PAGE_SIZES = [5, 10, 20, 50, 100];  // số dòng mỗi trang của Traces (mặc định 20)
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

// Danh sách Traces (GET /api/activity): chỉ trace, mỗi request một dòng (docs/design/2026-12-12-trace-filters-capture.md).
// Trường của menu Bộ lọc (cùng bản thiết kế, mục 3). facet: lấy gợi ý từ GET /api/activity/facets. Nhiều giá trị = OR.
const CAPTURES = { forward: "HTTP(S) proxy", reverse: "Base URL" };
const FILTER_FIELDS = [
  { key: "host", label: "Host", facet: "host" },
  { key: "method", label: "Method", facet: "method" },
  { key: "path", label: "Path", facet: "path", kind: "path" },
  { key: "app", label: "Ứng dụng", facet: "app", name: (v) => appName(v) },
  { key: "model", label: "Model", facet: "model" },
  { key: "status", label: "HTTP status", facet: "status", extra: ["2xx", "3xx", "4xx", "5xx"] },
  { key: "min_ms", label: "Thời gian xử lý ≥", kind: "number", unit: "ms" },
  { key: "min_tokens", label: "Token ≥", kind: "number" },
  { key: "label", label: "Nhãn", facet: "label" },
  { key: "service", label: "Service", facet: "service", name: (v) => SERVICE_NAME[v] || v },
  { key: "blocked_by", label: "Chặn bởi", facet: "blocked_by", name: (v) => BLOCKED_BY[v] || v },
  { key: "version", label: "Bản sửa", facet: "version", single: true, name: (v) => v === "0" ? "Không rõ" : `r${v}` },
  { key: "endpoint", label: "Endpoint", facet: "endpoint" },
  { key: "capture", label: "Cách bắt", facet: "capture", name: (v) => CAPTURES[v] || v },
  { key: "conversation", label: "Hội thoại", kind: "text" },
];
const FILTER_FIELD = Object.fromEntries(FILTER_FIELDS.map((field) => [field.key, field]));
// Trường luôn hiện trên thanh lọc (cũng là các trường Monitoring mở sang); trường còn lại ở menu Thêm bộ lọc.
const PINNED_FIELDS = ["app", "model", "endpoint", "service", "label", "blocked_by"];
const SORTS = [["time", "Mới nhất"], ["duration", "Chậm nhất"], ["tokens", "Nhiều token nhất"]];
const splitValues = (value) => String(value ?? "").split(",").map((v) => v.trim()).filter(Boolean);
// Chữ của chip: "Model: a, b", "Thời gian xử lý ≥ 500 ms", "Path bắt đầu /v1".
function filterChipLabel(key, value, filters = {}) {
  const field = FILTER_FIELD[key];
  if (!field) return `${key}: ${value}`;
  if (field.kind === "number") return `${field.label} ${num(Number(value))}${field.unit ? ` ${field.unit}` : ""}`;
  const names = splitValues(value).map((v) => (field.name ? field.name(v) : v)).join(", ");
  if (field.kind === "path") return `Path ${filters.path_match === "exact" ? "là" : "bắt đầu"} ${names}`;
  return `${field.label}: ${names}`;
}
const ACTIVITY_PARAMS = ["result", ...FILTER_FIELDS.map((field) => field.key)];
// Tham số GET /api/activity cho trang đầu (range) hoặc trang sau (cửa sổ đã giải quyết ở trang đầu).
// window = {from, to} từ trang đầu; from null = "Tất cả" (range=all).
function activityParams(filters, { window = null, cursor = null, limit = 50 } = {}) {
  const out = {};
  if (filters.q) out.q = filters.q;
  if (filters.q && filters.content === "1") out.content = "1";  // chỉ admin: tìm cả nội dung đã che
  for (const key of ACTIVITY_PARAMS) if (filters[key]) out[key] = filters[key];
  if (filters.path && filters.path_match === "exact") out.path_match = "exact";
  if (filters.sort && filters.sort !== "time") out.sort = filters.sort;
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
// Tham số GET /api/traces/export: export chỉ nhận 1h–30d nên "Tất cả" bỏ mốc, 90 ngày đổi thành from.
// Export (traces.search) chỉ hiểu một giá trị cho mỗi trường dưới đây; trường khác / nhiều giá trị bị bỏ
// (exportSkipped cho biết để báo người dùng). content=1 -> deep=1.
const EXPORT_KEYS = ["q", "result", "version", "blocked_by", "endpoint", "app", "host", "model", "label", "service",
  "conversation"];
const exportable = (key, value) => EXPORT_KEYS.includes(key) && !String(value).includes(",");
function exportParams(filters, now = Date.now()) {
  const params = {};
  for (const [key, value] of Object.entries(filters)) {
    if (["range", "from", "to"].includes(key) || exportable(key, value)) params[key] = value;
  }
  if (filters.q && filters.content === "1") params.deep = "1";
  if (params.range === "all") delete params.range;
  if (params.range === "90d") {
    delete params.range;
    params.from = new Date(now - 90 * 86400000).toISOString();
  }
  return params;
}
// Bộ lọc đang có mà file xuất không áp được (tên hiển thị).
function exportSkipped(filters) {
  return Object.entries(filters).filter(([key, value]) => FILTER_FIELD[key] && value && !exportable(key, value))
    .map(([key]) => FILTER_FIELD[key].label).concat(filters.sort && filters.sort !== "time" ? ["Sắp xếp"] : []);
}

// So sánh với request trước (như diff của claude-tap; mục 3.5): theo từng lượt hội thoại (đã che), system prompt,
// danh sách tool và model. Lượt = vai + chữ của các phần; so khớp bằng dãy con chung dài nhất.
const turnText = (turn) => (turn.parts || []).map((part) => part.text ?? part.name ?? "").join("\n");
function diffTurns(before, after) {
  const a = before.map((t) => `${t.role}\u0000${turnText(t)}`), b = after.map((t) => `${t.role}\u0000${turnText(t)}`);
  const table = Array.from({ length: a.length + 1 }, () => new Array(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
  }
  const out = [];
  let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) out.push({ status: "same", role: after[j].role, text: turnText(after[j++]) }), i++;
    else if (j < b.length && (i >= a.length || table[i][j + 1] >= table[i + 1][j])) out.push({ status: "added", role: after[j].role, text: turnText(after[j++]) });
    else out.push({ status: "removed", role: before[i].role, text: turnText(before[i++]) });
  }
  return out;
}
// Phần khác nhau của hai chuỗi: [đầu chung, phần cũ, phần mới, đuôi chung].
function changedSpan(before, after) {
  let start = 0;
  while (start < before.length && start < after.length && before[start] === after[start]) start++;
  let end = 0;
  while (end < before.length - start && end < after.length - start && before[before.length - 1 - end] === after[after.length - 1 - end]) end++;
  return [after.slice(0, start), before.slice(start, before.length - end), after.slice(start, after.length - end), after.slice(after.length - end)];
}
function compareRequests(beforeBody, afterBody) {
  const split = (body) => {
    const turns = conversationOf(body);
    return { system: turns.filter((t) => t.role === "system").map(turnText).join("\n\n"), turns: turns.filter((t) => t.role !== "system") };
  };
  const before = split(beforeBody), after = split(afterBody);
  const tools = (body) => new Set(toolsOf(body).map((tool) => tool.name));
  const toolsBefore = tools(beforeBody), toolsAfter = tools(afterBody);
  const model = (body) => (body && typeof body === "object" && typeof body.model === "string" ? body.model : null);
  return {
    model: { before: model(beforeBody), after: model(afterBody) },
    system: { changed: before.system !== after.system, parts: changedSpan(before.system, after.system) },
    turns: diffTurns(before.turns, after.turns),
    tools: { added: [...toolsAfter].filter((n) => !toolsBefore.has(n)), removed: [...toolsBefore].filter((n) => !toolsAfter.has(n)) },
  };
}
// Lệnh cURL từ request đã lưu: header bí mật đã bị che (***), body là bản đã che; không chạy lại được nguyên văn.
const shellQuote = (text) => `'${String(text).replace(/'/g, "'\\''")}'`;
function curlOf(request) {
  const lines = ["# Header xác thực đã bị che (***), body là bản đã che: lệnh không gửi lại được nguyên văn.",
    `curl -X ${request?.method || "GET"} ${shellQuote(request?.url || "")}`];
  for (const [name, value] of request?.headers || []) {
    if (!/^(content-length|host|connection|accept-encoding)$/i.test(name)) lines.push(`  -H ${shellQuote(`${name}: ${value}`)}`);
  }
  if (typeof request?.body === "string" && request.body) lines.push(`  --data-raw ${shellQuote(request.body)}`);
  return lines.join(" \\\n").replace(" \\\n", "\n");
}
// Trace ID rút gọn cho cột danh sách: ".." + 6 ký tự cuối (ID đầy đủ nằm trong title).
const shortId = (id) => `..${String(id || "").slice(-6)}`;
// Hash -> màn hình. Link cũ chuyển sang đường mới (canonical); trace id phải đủ 12 ký tự hex.
export const MONITOR_TABS = [
  ["overview", "Tổng quan"], ["sources", "Nguồn"], ["protection", "Bảo vệ dữ liệu"],
  ["performance", "Hiệu năng"], ["usage", "Tài nguyên"], ["services", "Dịch vụ"],
];
const TRACE_ID = /^[0-9a-f]{12}$/;
const route = (hash, tab, sub = "", traceId = null) => ({ hash, tab, sub, traceId });
function routeOf(hash) {
  const [name = "", sub = ""] = String(hash || "").replace(/^#/, "").split("/");
  if (name === "seen" || (name === "traces" && sub === "traffic") || (name === "endpoints" && sub === "seen")) {
    return route("#endpoints/seen", "endpoints", "seen");
  }
  if (name === "rules") return route("#pii/keyword", "pii");
  // Version (tag) đã tạm bỏ (docs/design/2026-12-12-remove-policy-tags.md): #versions, #pii/versions về Keyword.
  if (name === "versions" || (name === "pii" && sub === "versions")) return route("#pii/keyword", "pii", "keyword");
  if (name === "traces") return TRACE_ID.test(sub) ? route(`#traces/${sub}`, "traces", "", sub) : route("#traces", "traces");
  if (name === "monitoring") {
    const page = MONITOR_TABS.some(([key]) => key === sub) ? sub : "overview";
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

export { CAPTURES, FILTER_FIELDS, FILTER_FIELD, PINNED_FIELDS, SORTS, splitValues, filterChipLabel, exportSkipped, compareRequests, changedSpan, curlOf, activityParams, exportParams, metricWindow, shortId, routeOf, rowKey, SERVICES, SERVICE_NAME, RESULTS, RESULT, BLOCKED_BY, appName, TR_ACTIONS, TR_RANGES, PAGE_SIZES, PLACEHOLDER, num, pct, localTime, duration, parseJson, pretty, serviceByPlaceholder, hostPath, fieldText, parseSse, readResponse, toolsOf, conversationOf, ROLES, PART_LABELS };
