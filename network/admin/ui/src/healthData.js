// Monitoring › Service: phần tính toán thuần (không React) để test bằng node --test.
// Dữ liệu từ GET /api/services/health (admin/services.py, control/health.py).

export const HEALTH_SERVICES = [
  ['proxy', 'Proxy'],
  ['inspector', 'Inspector'],
  ['ner', 'NER'],
  ['ocr', 'OCR'],
  ['vlm', 'VLM'],
];
export const HEALTH_NAME = Object.fromEntries(HEALTH_SERVICES);
export const TARGET_NAME = { proxy: 'proxy', inspector: 'inspector', ner: 'NER', vision: 'vision (OCR + VLM)' };
export const HEALTH_RANGES = [['24h', '24 giờ'], ['7d', '7 ngày'], ['30d', '30 ngày'], ['90d', '90 ngày'], ['custom', 'Tuỳ chọn']];
export const DEFAULT_RANGE = '7d';
export const MAX_DAYS = 90;

// Trạng thái hiện tại: chữ + class của badge (màu luôn đi kèm chữ).
export const CURRENT = {
  up: ['Đang chạy', 'active'],
  down: ['Down', 'block'],
  disabled: ['Đã tắt', 'off'],
  unknown: ['Không rõ', 'tunnel'],
};

// Ảnh hưởng của restart, hiện trong hộp xác nhận.
export const RESTART_IMPACT = {
  proxy: 'Mọi kết nối đang mở qua proxy bị cắt; client phải gửi lại request.',
  inspector: 'Trong lúc inspector khởi động lại, mọi request tới host AI bị chặn (fail closed).',
  ner: 'Trong lúc NER khởi động lại, chữ chỉ được che bằng rule (từ điển, regex, rule tên).',
  vision: 'OCR và VLM cùng dừng. Nạp lại model có thể mất tới 5 phút; trong lúc đó request có ảnh bị chặn, chữ vẫn qua.',
};

const RESULT_TEXT = { requested: 'yêu cầu restart', ok: 'restart xong', failed: 'restart lỗi' };
export const resultText = (result) => RESULT_TEXT[result] || result;

// Một ô của thanh uptime -> class: up / partial (có down) / down (down quá nửa thời gian có dữ liệu) / disabled /
// none (không có dữ liệu) / future (chưa tới).
export function cellState(cell) {
  if (!cell || cell.future) return 'future';
  const known = cell.up + cell.down;
  if (!known) return cell.disabled ? 'disabled' : 'none';
  if (!cell.down) return 'up';
  return cell.down * 2 > known + cell.disabled ? 'down' : 'partial';
}

// Số giây -> "2 ngày 3 giờ", "18 phút", "45 giây" (2 đơn vị lớn nhất).
export function span(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return `${s} giây`;
  const parts = [[Math.floor(s / 86400), 'ngày'], [Math.floor(s % 86400 / 3600), 'giờ'], [Math.floor(s % 3600 / 60), 'phút']];
  const first = parts.findIndex(([n]) => n > 0);
  return parts.slice(first, first + 2).filter(([n]) => n > 0).map(([n, unit]) => `${n} ${unit}`).join(' ');
}

export function uptimeText(value) {
  if (value == null) return '—';
  if (value >= 100) return '100 %';
  return `${(Math.floor(value * 100) / 100).toLocaleString('vi-VN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} %`;
}

// Vì sao nút Restart bị khoá (null = bấm được). OCR / VLM restart cả vision.
export function restartBlocked(control, target) {
  if (!control || !control.available) return `Không kết nối được bên giám sát: ${control?.reason || 'không rõ'}`;
  const item = control.services?.[target];
  if (!item?.managed) {
    return control.mode === 'stack'
      ? 'Service này không do uv run proxy mở (dùng lại service đang chạy sẵn): restart bằng tay'
      : 'Không tìm thấy container của service này';
  }
  if (item.restarting) return 'Đang restart';
  return null;
}

// Tham số GET /api/services/health. custom: from / to là giá trị của ô datetime-local (giờ máy) -> ISO UTC.
export function rangeQuery(range, from, to) {
  if (range !== 'custom') return { range: range || DEFAULT_RANGE };
  const start = new Date(from), end = to ? new Date(to) : null;
  if (!from || Number.isNaN(start.getTime())) throw new Error('Chọn thời điểm bắt đầu');
  if (end && Number.isNaN(end.getTime())) throw new Error('Thời điểm kết thúc không hợp lệ');
  if (end && end <= start) throw new Error('Thời điểm bắt đầu phải trước thời điểm kết thúc');
  if (((end || new Date()) - start) > (MAX_DAYS * 86400 + 60) * 1000) throw new Error(`Khoảng thời gian tối đa ${MAX_DAYS} ngày`);
  return { from: start.toISOString(), ...(end ? { to: end.toISOString() } : {}) };
}

// Sự kiện restart của một panel (OCR / VLM theo vision), mới trước.
export function eventsFor(events, target) {
  return (events || []).filter(e => e.service === target);
}

// Vị trí (0–100 %) của một thời điểm trên thanh; ngoài khoảng -> null.
export function position(at, window) {
  const start = Date.parse(window.start), end = Date.parse(window.end), t = Date.parse(at);
  if (!(end > start) || Number.isNaN(t) || t < start || t > end) return null;
  return 100 * (t - start) / (end - start);
}

// Giá trị cho ô datetime-local (giờ máy, đến phút).
export function localInput(date) {
  const d = new Date(date);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
