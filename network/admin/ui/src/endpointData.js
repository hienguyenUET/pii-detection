// Endpoint (host) và sub-endpoint (method + path) dùng chung ba hành động; sub-endpoint được ưu tiên hơn host.
export const ACTION_LABELS = { pass: 'Cho qua', block: 'Chặn', mask: 'Che PII' };
export const ACTION_OPTIONS = Object.entries(ACTION_LABELS);
// Nhóm sub-endpoint dưới host đầu tiên bao nó (giữ chỉ số gốc trong draft); sub-endpoint không thuộc host nào
// (chỉ có ở version cũ / bản nháp lỗi) gom vào nhóm host = null.
export function groupEndpoints(draft) {
  const taken = new Set();
  const groups = draft.hosts.map((host, index) => {
    const subs = draft.endpoints.map((rule, j) => [rule, j]).filter(([rule, j]) => !taken.has(j) && linkedTo(host.host, rule.host));
    subs.forEach(([, j]) => taken.add(j));
    return { host, index, subs };
  });
  const orphans = draft.endpoints.map((rule, j) => [rule, j]).filter(([, j]) => !taken.has(j));
  return orphans.length ? [...groups, { host: null, index: -1, subs: orphans }] : groups;
}
export function linkedTo(hostName, ruleHost) {
  if (!hostName || !ruleHost) return false;
  return hostName === ruleHost || (hostName.startsWith('*.') && ruleHost.replace(/^\*\./, '').endsWith(hostName.slice(1)));
}
// Sub-endpoint không còn bật / tắt. Dòng `enabled: false` của version cũ không có tác dụng ở proxy, nên bỏ khỏi bản
// nháp (lần lưu sau sẽ không còn); hành vi của proxy không đổi.
export function withoutDisabled(table) {
  const endpoints = table.endpoints.filter((rule) => rule.enabled !== false).map(({ enabled, ...rule }) => rule);
  return { table: { ...table, endpoints }, dropped: table.endpoints.length - endpoints.length };
}
// ID của sub-endpoint không nhập tay nữa (popup chỉ có các trường như cột của bảng): sinh từ host + method + path,
// không trùng ID khác, khớp mẫu ID của server ([A-Za-z0-9_.-], tối đa 60 ký tự).
export function makeId(rule, taken) {
  const slug = (text) => text.toLowerCase().replace(/[^a-z0-9_.-]+/g, '-').replace(/-{2,}/g, '-').replace(/^-+|-+$/g, '');
  const host = (rule.host || '').replace(/^\*\./, '');
  const method = !rule.method || rule.method === '*' ? 'all' : rule.method;
  const base = slug(`${host.split('.').slice(-2, -1)[0] || host}-${method}-${rule.path || ''}`).slice(0, 56).replace(/-+$/, '') || 'sub-endpoint';
  let id = base;
  for (let n = 2; taken.has(id); n++) id = `${base}-${n}`;
  return id;
}
export function cleanDraft(draft) {
  const strip = (obj) => Object.fromEntries(Object.entries(obj).filter(([, v]) => v !== '' && v !== undefined));
  // Parser chỉ có tác dụng với Che PII: dòng khác (hoặc danh sách rỗng) không ghi khoá `parsers`.
  const row = (obj) => {
    const out = strip(obj);
    if (out.action !== 'mask' || !out.parsers?.length) delete out.parsers;
    if (out.action !== 'mask' || out.restore !== true) delete out.restore;  // trả lại giá trị gốc: chỉ Che PII
    return out;
  };
  const parser = ({ requires, skip_prefixes, ...rest }) => strip({ ...rest,
    requires: requires?.length ? requires : undefined, skip_prefixes: skip_prefixes?.length ? skip_prefixes : undefined });
  // Khoá `unknown` của host đã bỏ (thay bằng action của host): không ghi lại vào version mới.
  return { hosts: draft.hosts.map(({ unknown, ...host }) => row(host)), endpoints: draft.endpoints.map(row),
    ...(draft.parsers ? { parsers: draft.parsers.map(parser) } : {}) };
}
// Các dòng endpoint đang gán parser `id` (tên hiển thị: host, hoặc method + path của sub-endpoint).
export function parserUsers(table, id) {
  const uses = (row) => row.action === 'mask' && (row.parsers || []).includes(id);
  return [...table.hosts.filter(uses).map((h) => h.host),
    ...table.endpoints.filter(uses).map((r) => `${!r.method || r.method === '*' ? 'ALL' : r.method} ${r.path}`)];
}
// Ô nhiều dòng của popup parser <-> danh sách: bỏ khoảng trắng hai đầu và dòng trống.
export const toLines = (text) => (text || '').split('\n').map((line) => line.trim()).filter(Boolean);
export function suggestId(row) {
  const parts = row.path.split('/').filter((p) => p && p !== '{id}').slice(-2);
  return `${row.host.split('.').slice(-2, -1)[0] || row.host}-${parts.join('-')}`.toLowerCase().replace(/[^a-z0-9_.-]+/g, '-').slice(0, 60);
}
