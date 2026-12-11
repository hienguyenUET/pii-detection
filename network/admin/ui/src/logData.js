// Dữ liệu cho tab Logs: tên service, mức, khoảng thời gian và câu tóm tắt dựng từ các trường số của một dòng log.
// Log là dữ liệu không tin cậy: chỉ dựng chuỗi để React hiện dạng text, không bao giờ thành HTML.

const LOG_SERVICES = [['proxy', 'Proxy'], ['inspector', 'Inspector'], ['ner', 'NER'], ['ocr', 'OCR'], ['vlm', 'VLM'],
  ['vision', 'Vision']];
const LOG_SERVICE_NAME = Object.fromEntries(LOG_SERVICES);
const LOG_LEVELS = [['info', 'Info'], ['warn', 'Cảnh báo'], ['error', 'Lỗi']];
const LOG_RANGES = [['15m', '15 phút'], ['1h', '1 giờ'], ['24h', '24 giờ'], ['7d', '7 ngày'], ['all', 'Toàn bộ']];
const RANGE_MS = { '15m': 15 * 60e3, '1h': 3600e3, '24h': 86400e3, '7d': 7 * 86400e3 };
const LOG_REFRESH_MS = 5000;
// Trường đã có cột riêng, không lặp lại trong tóm tắt / chi tiết.
const SHOWN = new Set(['ts', 'service', 'level', 'event']);

function fromOf(range, now = Date.now()) {
  return RANGE_MS[range] ? new Date(now - RANGE_MS[range]).toISOString() : '';
}

const n = (value) => Number(value).toLocaleString('vi-VN');
const counts = (value) => Object.entries(value || {}).map(([k, v]) => `${k} ${n(v)}`).join(', ');

// Câu ngắn cho cột Tóm tắt, theo service. Chỉ dùng số / tên đã qua danh sách trường của server.
function logSummary(entry) {
  const parts = [];
  const add = (cond, text) => { if (cond) parts.push(text); };
  const size = entry.width != null && entry.height != null ? `${entry.width}×${entry.height}` : null;
  switch (entry.service) {
    case 'proxy':
      add(entry.method || entry.host || entry.path, [entry.method, `${entry.host || ''}${entry.path || ''}`].filter(Boolean).join(' '));
      add(entry.endpoint, `endpoint ${entry.endpoint}`);
      add(entry.masked && Object.keys(entry.masked).length, `che ${counts(entry.masked)}`);
      add(entry.blocked_by, `chặn bởi ${entry.blocked_by}`);
      add(entry.reason, entry.reason);
      break;
    case 'inspector':
      add(entry.action, `${entry.action}${entry.rule ? ` · ${entry.rule}` : ''}`);
      add(entry.endpoint, `endpoint ${entry.endpoint}`);
      add(entry.masked, `che ${n(entry.masked)}${entry.labels && Object.keys(entry.labels).length ? ` (${counts(entry.labels)})` : ''}`);
      add(entry.blocked_by, `chặn bởi ${entry.blocked_by}`);
      add(entry.policy_version != null, `policy v${entry.policy_version}`);
      break;
    case 'ner':
      add(entry.texts != null, `${n(entry.texts)} đoạn`);
      add(entry.chars != null, `${n(entry.chars)} ký tự`);
      add(entry.spans != null, `${n(entry.spans)} span${entry.labels && Object.keys(entry.labels).length ? ` (${counts(entry.labels)})` : ''}`);
      break;
    case 'ocr':
      add(size, size);
      add(entry.regions != null, `${n(entry.regions)} vùng`);
      add(entry.chars != null, `${n(entry.chars)} ký tự`);
      add(entry.empty_regions, `${n(entry.empty_regions)} vùng không đọc được`);
      break;
    case 'vlm':
      add(size, size);
      add(entry.chars != null, `${n(entry.chars)} ký tự`);
      add(entry.legible != null, entry.legible ? 'đọc hết' : 'chưa đọc hết');
      add(entry.sensitive, 'ảnh nhạy cảm');
      break;
    case 'vision':
      add(entry.endpoint, entry.endpoint);
      add(size, size);
      add(entry.out_width != null, `→ ${entry.out_width}×${entry.out_height}${entry.resized === false ? ' (giữ nguyên)' : ''}`);
      add(entry.boxes != null, `${n(entry.boxes)} ô che`);
      add(entry.device, `thiết bị ${entry.device}`);
      break;
    default:
  }
  add(entry.load_ms != null, `nạp ${(entry.load_ms / 1000).toFixed(1)} s`);
  add(entry.model && ['start', 'ready'].includes(entry.event), entry.model);
  add(entry.error, `lỗi ${entry.error}`);
  return parts.join(' · ');
}

// Mọi trường còn lại của một dòng (cho phần mở rộng), giá trị dạng chuỗi.
function logFields(entry) {
  return Object.entries(entry).filter(([key]) => !SHOWN.has(key)).map(([key, value]) => [key,
    value && typeof value === 'object' ? JSON.stringify(value) : String(value)]);
}

export { LOG_SERVICES, LOG_SERVICE_NAME, LOG_LEVELS, LOG_RANGES, LOG_REFRESH_MS, fromOf, logSummary, logFields };
