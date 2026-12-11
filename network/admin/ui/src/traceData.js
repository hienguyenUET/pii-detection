const SERVICES = [["dictionary", "Từ điển"], ["regex", "Regex"], ["names", "Rule tên"], ["ner", "NER"], ["ocr", "OCR"],
  ["vlm", "VLM"]];
const SERVICE_NAME = Object.fromEntries(SERVICES);
const LAYER_NAME = { dictionary: "từ điển", regex: "regex", names: "rule tên", ner: "NER" };
// Kết quả của request: màu trạng thái + biểu tượng + chữ.
const RESULTS = [["passed", "Qua", "✓"], ["filtered", "Đã lọc", "◐"], ["blocked", "Bị chặn", "⛔"], ["failed", "Lỗi / huỷ", "!"]];
const RESULT = Object.fromEntries(RESULTS.map(([key, label, icon]) => [key, { label, icon }]));
const BLOCKED_BY = { endpoint: "Endpoint config", label: "Nhãn cấm", keyword: "Keyword bị chặn", image: "Ảnh không che được", file: "Tệp chưa quét",
  format: "Request không hợp lệ", policy_error: "Policy / cấu hình lỗi", detection_error: "Detector lỗi",
  ner_error: "NER lỗi", vision_error: "Vision lỗi", inspector_error: "Inspector không trả lời", proxy_error: "Lỗi proxy" };
const APPS = { "claude-code": "Claude Code", codex: "Codex", "claude-desktop": "Claude Desktop",
  "chatgpt-desktop": "ChatGPT Desktop", "sdk-anthropic": "SDK Anthropic", "sdk-openai": "SDK OpenAI", browser: "Trình duyệt",
  curl: "curl", other: "Khác" };
const appName = (key) => APPS[key] || key || "Không rõ";
const TR_ACTIONS = { forwarded: "Đã gửi", rejected: "Bị chặn", cancelled: "Client huỷ", upstream_error: "Lỗi upstream",
  dry_run: "Dry-run" };
const TR_RANGES = [["1h", "1 giờ"], ["24h", "24 giờ"], ["7d", "7 ngày"], ["30d", "30 ngày"], ["", "Tất cả"],
  ["custom", "Tự chọn"]];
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
    events.push({ event: name || (json && typeof json.type === "string" ? json.type : "message"), data: json ?? data.join("\n") });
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

const SKIP_HEADERS = new Set(["host", "content-length", "connection", "accept-encoding", "transfer-encoding", "proxy-connection"]);
const quote = (text) => `'${String(text).replace(/'/g, "'\\''")}'`;
function curlOf(t) {
  const request = t.request || {};
  const lines = [`curl -X ${request.method || t.method || "POST"} ${quote(request.url || "")}`];
  for (const [name, value] of request.headers || []) {
    if (SKIP_HEADERS.has(name.toLowerCase())) continue;
    if (String(value).includes("***")) {
      const scheme = String(value).replace("***", "").trim();
      lines.push(`-H "${name}: ${scheme ? `${scheme} ` : ""}$TOKEN"`);
    } else lines.push(`-H ${quote(`${name}: ${value}`)}`);
  }
  if (request.body !== null && request.body !== undefined) {
    const body = parseJson(request.body);
    lines.push(`--data-binary ${quote(body === undefined ? request.body : JSON.stringify(body))}`);
  }
  return lines.join(" \\\n  ");
}


export { SERVICES, SERVICE_NAME, LAYER_NAME, RESULTS, RESULT, BLOCKED_BY, APPS, appName, TR_ACTIONS, TR_RANGES, TR_REFRESH_MS, PLACEHOLDER, NUM, num, pct, localTime, duration, parseJson, pretty, prettyArgs, serviceByPlaceholder, hostPath, fieldText, parseSse, readResponse, textOf, toolsOf, FILE_TYPES, THINKING_TYPES, partsOf, conversationOf, ROLES, PART_LABELS, SKIP_HEADERS, quote, curlOf };
