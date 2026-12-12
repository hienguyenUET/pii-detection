// Bản JS của rule theo khoá JSON (proxy/keyrules.py + detector.MaskSession) và parser prompt (proxy/parsers.py), chỉ
// dùng cho ô "Thử với JSON mẫu": chạy trong trình duyệt, JSON mẫu không gửi lên server. Inspector mới là nơi quyết định.
// Hai bản không được lệch nhau: proxy/testdata/selector_cases.json là ca kiểm thử chung của test Python (test_keys.py)
// và test JS (tests/selector.test.js). Danh sách khoá kỹ thuật lấy từ server (/api/rules -> key_meta).

// --- rule theo khoá ----------------------------------------------------------------------------------------------------
const CJK = /[぀-ヿ㐀-鿿ｦ-ﾟ]/;
export const LABEL = /^[A-Z][A-Z0-9_]{1,40}$/;
const MAX_KEY_LEN = 80, MAX_SEGMENTS = 5;

// `Số điện thoại`, `so_dien_thoai`, `soDienThoai` -> `sodienthoai` (keyrules.norm_key).
export function normKey(text) {
  const lowered = String(text).normalize('NFKC').toLowerCase().replace(/đ/g, 'd');
  let out = '';
  for (const ch of lowered) out += CJK.test(ch) ? ch : ch.normalize('NFD').replace(/\p{Mn}/gu, '');
  return out.normalize('NFC').replace(/[\s_-]+/g, '');
}

// `customer.name` -> ['customer', 'name']; sai -> Error với thông báo như server (keyrules.parse_key).
export function parseKey(text, meta) {
  if (typeof text !== 'string' || !text.trim() || text.length > MAX_KEY_LEN) throw new Error(`khoá phải là chuỗi không rỗng, tối đa ${MAX_KEY_LEN} ký tự`);
  const reserved = new Set(meta.reserved);
  const segments = text.trim().split('.').map(normKey);
  if (segments.length > MAX_SEGMENTS) throw new Error(`tối đa ${MAX_SEGMENTS} cấp`);
  if (segments.some(s => !s)) throw new Error('có cấp rỗng (thừa dấu chấm?)');
  if (segments.length === 1) {
    if (segments[0].length < 2) throw new Error('quá ngắn');
    if (reserved.has(segments[0])) throw new Error(`là khoá kỹ thuật / cấu trúc message, không dùng một mình được: ghi kèm khoá cha, ví dụ customer.${text.trim()}`);
  } else if (segments.every(s => reserved.has(s))) throw new Error('chỉ gồm khoá kỹ thuật / cấu trúc message');
  return segments;
}

// Danh sách rule (keys.json "rules") -> { match(keys), errors }. errors: [{ rule (chỉ số), key, message }] cho từng khoá
// sai / trùng, kể cả rule đang tắt (một khoá chỉ thuộc một rule). Chỉ rule bật được dùng để che.
export function keyMatcher(rules, meta) {
  const owner = new Map(), single = new Map(), multi = new Map(), errors = [];
  rules.forEach((rule, index) => {
    for (const text of rule.keys || []) {
      let key;
      try { key = parseKey(text, meta); } catch (error) { errors.push({ rule: index, key: text, message: error.message }); continue; }
      const id = key.join('.');
      if (owner.has(id)) {
        const other = owner.get(id);
        errors.push({ rule: index, key: text, message: other === index ? 'bị trùng trong rule này' : `đã có ở rule ${rules[other].rule}` });
        continue;
      }
      owner.set(id, index);
      if (rule.enabled === false) continue;
      if (key.length === 1) single.set(key[0], rule);
      else {
        const list = multi.get(key[key.length - 1]) || [];
        list.push([key, rule]);
        list.sort((a, b) => b[0].length - a[0].length);
        multi.set(key[key.length - 1], list);
      }
    }
  });
  function match(keys) {
    if (!keys.length) return null;
    for (const [key, rule] of multi.get(keys[keys.length - 1]) || []) {
      const tail = keys.slice(-key.length);
      if (tail.length === key.length && tail.every((s, i) => s === key[i])) return rule;
    }
    return single.get(keys[keys.length - 1]) || null;
  }
  return { match, errors };
}

const isObject = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);

// Các khoá top-level được quét (parsers.text_fields + bỏ khoá kỹ thuật như MaskSession.mask_fields).
export function textFields(body, meta) {
  const top = new Set(meta.top_keys), skip = skipper(meta);
  return Object.keys(body).filter(key => !top.has(key) && !key.endsWith('_id') && !key.endsWith('Id') && !skip(key));
}

function skipper(meta) {
  const keys = new Set(meta.skip_keys);
  return (key) => keys.has(key) || key.endsWith('_id') || key.endsWith('Id');
}

// Giá trị bị rule theo khoá thay: { đường dẫn: { label, rule, action } }, đường dẫn cùng dạng với trace / Python.
export function keyHits(rules, body, meta) {
  const { match } = keyMatcher(rules, meta), skip = skipper(meta), types = new Set(meta.skip_types), hits = {};
  function value(obj, path, rule) {
    if (Array.isArray(obj)) obj.forEach((item, i) => value(item, `${path}[${i}]`, rule));
    else if (isObject(obj)) {
      if (types.has(obj.type)) return;
      for (const [k, v] of Object.entries(obj)) if (!skip(k)) value(v, `${path}.${k}`, rule);
    } else if (obj === null || (typeof obj === 'string' && !obj.trim())) return;
    else if (['string', 'number', 'boolean'].includes(typeof obj)) hits[path] = { label: rule.label, rule: rule.rule, action: rule.action || 'mask' };
  }
  function walk(obj, path, keys) {
    if (Array.isArray(obj)) obj.forEach((item, i) => walk(item, `${path}[${i}]`, keys));
    else if (isObject(obj) && !types.has(obj.type)) for (const [k, v] of Object.entries(obj)) child(k, v, path ? `${path}.${k}` : k, keys);
  }
  function child(key, obj, path, keys) {
    const next = [...keys, normKey(key)], rule = match(next);
    if (rule) value(obj, path, rule);
    else if (!skip(key)) walk(obj, path, next);
  }
  if (isObject(body)) for (const field of textFields(body, meta)) child(field, body[field], field, []);
  return hits;
}

// --- parser prompt -----------------------------------------------------------------------------------------------------
const NAME = /[A-Za-z0-9_-]+/y, NAME_FULL = /^[A-Za-z0-9_-]+$/, VALUE = /^[^\]|]{1,100}$/;
const MAX_SELECTOR_LEN = 300;
class Mismatch extends Error {}

// `messages[role=user].content[type=text|image]` -> các bước (parsers.parse_selector). Sai -> Error.
export function parseSelector(text) {
  if (typeof text !== 'string' || !text.trim() || text.length > MAX_SELECTOR_LEN) throw new Error(`selector phải là chuỗi không rỗng, tối đa ${MAX_SELECTOR_LEN} ký tự`);
  text = text.trim();
  const steps = [], n = text.length;
  let i = 0;
  for (;;) {
    if (text[i] === '*') { steps.push({ kind: 'any' }); i += 1; }
    else {
      NAME.lastIndex = i;
      const name = NAME.exec(text);
      if (!name) throw new Error(`selector "${text}": thiếu tên khoá ở ký tự ${i + 1}`);
      steps.push({ kind: 'key', key: name[0] });
      i = NAME.lastIndex;
    }
    const group = [];
    while (i < n && text[i] === '[') {
      const end = text.indexOf(']', i);
      if (end < 0) throw new Error(`selector "${text}": thiếu ]`);
      group.push(text.slice(i + 1, end));
      i = end + 1;
    }
    if (group.length === 1 && group[0] === '') steps.push({ kind: 'each', filters: [] });
    else if (group.length) {
      const filters = group.map(inner => {
        const eq = inner.indexOf('='), key = eq < 0 ? inner : inner.slice(0, eq), parts = eq < 0 ? [] : inner.slice(eq + 1).split('|');
        if (eq < 0 || !NAME_FULL.test(key) || !parts.every(v => VALUE.test(v))) throw new Error(`selector "${text}": [${inner}] phải là [] hoặc [khoá=giá trị|giá trị]`);
        return { key, values: new Set(parts.filter(v => v !== 'null')), allowNull: parts.includes('null') };
      });
      steps.push({ kind: 'each', filters });
    }
    if (i === n) return steps;
    if (text[i] !== '.' || i + 1 === n) throw new Error(`selector "${text}": ký tự lạ "${text[i]}" ở vị trí ${i + 1}`);
    i += 1;
  }
}

function passes(item, { key, values, allowNull }) {
  let value = item[key];
  if (value === undefined || value === null) return allowNull;
  if (typeof value === 'boolean') value = value ? 'true' : 'false';
  else if (typeof value === 'number' || typeof value === 'string') value = String(value);
  else throw new Mismatch();
  return values.has(value);
}

// [[đường dẫn, nút]] cuối của selector (parsers._walk). Lệch cấu trúc -> Mismatch.
function walkSteps(node, steps, path, out) {
  if (!steps.length) { out.push([path, node]); return out; }
  const [step, ...rest] = steps;
  if (node === null || node === undefined || ['string', 'number', 'boolean'].includes(typeof node)) return out;
  if (step.kind === 'each') {
    if (!Array.isArray(node)) throw new Mismatch();
    node.forEach((item, i) => {
      if (step.filters.length) {
        if (!isObject(item)) throw new Mismatch();
        if (!step.filters.every(rule => passes(item, rule))) return;
      }
      walkSteps(item, rest, `${path}[${i}]`, out);
    });
    return out;
  }
  if (!isObject(node)) throw new Mismatch();
  const join = (key) => path ? `${path}.${key}` : key;
  if (step.kind === 'key') { if (Object.hasOwn(node, step.key)) walkSteps(node[step.key], rest, join(step.key), out); return out; }
  for (const [key, value] of Object.entries(node)) walkSteps(value, rest, join(key), out);
  return out;
}

// Một parser trên body: { paths (null = không dùng được), reason, skipped (phần bị skip_prefixes loại) }.
export function findPrompts(parser, body) {
  const requires = (parser.requires || []).map(parseSelector), prompts = (parser.prompts || []).map(parseSelector);
  const prefixes = (parser.skip_prefixes || []).map(p => p.trim());
  const found = new Set(), skipped = [];
  try {
    for (const [i, steps] of requires.entries()) {
      if (!walkSteps(body, steps, '', []).some(([, node]) => node !== null && node !== undefined)) return { paths: null, reason: `thiếu khoá bắt buộc ${parser.requires[i]}`, skipped };
    }
    for (const steps of prompts) {
      for (const [path, node] of walkSteps(body, steps, '', [])) {
        const text = typeof node === 'string' ? node : isObject(node) ? node.text : undefined;
        if (typeof node !== 'string' && !isObject(node)) continue;
        if (typeof text === 'string' && prefixes.some(p => text.trimStart().startsWith(p))) { skipped.push(path); continue; }
        found.add(path);
      }
    }
  } catch (error) {
    if (error instanceof Mismatch) return { paths: null, reason: 'body lệch cấu trúc parser mong đợi', skipped };
    throw error;
  }
  if (!found.size) return { paths: null, reason: 'không tìm được phần prompt nào', skipped };
  return { paths: [...found].sort(), reason: '', skipped };
}

// Gộp phần prompt của mọi parser dùng được (parsers.select_prompts): { prompts (null = NER / OCR toàn bộ), used, each }.
export function selectPrompts(parsers, body) {
  const found = new Set(), used = [], each = [];
  for (const parser of parsers) {
    const result = findPrompts(parser, body);
    each.push({ id: parser.id, ...result });
    if (result.paths) { result.paths.forEach(p => found.add(p)); used.push(parser.id); }
  }
  return { prompts: used.length ? [...found].sort() : null, used, each };
}

// `path` nằm trong một phần prompt (parsers.in_prompt).
export const inPrompt = (path, prompts) => prompts === null || prompts.some(p => path === p || path.startsWith(`${p}[`) || path.startsWith(`${p}.`));
