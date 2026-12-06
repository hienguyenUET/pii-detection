// Mảnh giao diện dùng chung cho các trang con của Trace request và ngăn chi tiết trace.
import { useEffect, useState } from 'react';
import { Chip, IconButton, Paper, Tooltip, Typography } from '@mui/material';
import { CheckRounded, ContentCopyRounded } from '@mui/icons-material';
import { Sparkline } from './charts.jsx';

export const ACTION_COLORS = { forwarded: 'success', dry_run: 'info', rejected: 'error', cancelled: 'warning' };

export function locale() {
  return document.documentElement.lang || 'vi';
}

export function numbers() {
  return {
    full: new Intl.NumberFormat(locale()),
    compact: new Intl.NumberFormat(locale(), { notation: 'compact', maximumFractionDigits: 1 }),
  };
}

export function formatTime(ts, withDate = false) {
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return ts || '';
  const sameDay = date.toDateString() === new Date().toDateString();
  return date.toLocaleString(locale(), {
    ...(withDate || !sameDay ? { year: 'numeric', month: '2-digit', day: '2-digit' } : {}),
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  });
}

export function MethodChip({ t, method, count }) {
  return <span className={`method-chip method-chip--${method}`}>
    {t(`method_${method}`)}{count !== undefined && <b>{count}</b>}
  </span>;
}

export function StatusChip({ t, row, separator = ' ' }) {
  return <Chip size="small" color={ACTION_COLORS[row.action] || 'default'}
    label={`${row.status ?? ''}${separator}${t(`action_${row.action}`)}`.trim()} />;
}

// text có thể là hàm: chỉ dựng chuỗi (cURL, JSON) khi bấm.
export function CopyButton({ t, text, label, icon }) {
  const [done, setDone] = useState(false);
  useEffect(() => {
    if (!done) return undefined;
    const timer = setTimeout(() => setDone(false), 2000);
    return () => clearTimeout(timer);
  }, [done]);
  const title = done ? t('copied') : label || t('copy');
  return <Tooltip title={title}><IconButton size="small" aria-label={title}
    onClick={() => navigator.clipboard?.writeText(typeof text === 'function' ? text() : text).then(() => setDone(true), () => {})}>
    {done ? <CheckRounded fontSize="inherit" /> : icon || <ContentCopyRounded fontSize="inherit" />}
  </IconButton></Tooltip>;
}

export function tokenText(t, input, output) {
  if (input == null && output == null) return null;
  const { full } = numbers();
  return t('tokensValue', { input: input == null ? '—' : full.format(input), output: output == null ? '—' : full.format(output) });
}

// "1.234 / 56": token vào / ra của một request (hoặc một phiên).
export function TokenPair({ input, output }) {
  if (input == null && output == null) return '—';
  const { full } = numbers();
  return <>{full.format(input ?? 0)}<Typography component="span" variant="body2" color="text.secondary"> / {full.format(output ?? 0)}</Typography></>;
}

// Ô số liệu: con số rút gọn (12,9K), số đầy đủ khi rê chuột, sparkline theo cùng các khoảng thời gian với biểu đồ.
export function Kpi({ label, value, trend, format }) {
  const { full, compact } = numbers();
  return <Paper variant="outlined" className="trace-stat">
    <Typography variant="body2" color="text.secondary">{label}</Typography>
    <Typography className="trace-stat-value" title={full.format(value)}>{format ? format(value) : compact.format(value)}</Typography>
    {trend && <Sparkline values={trend} label={label} />}
  </Paper>;
}

// Phím tắt chỉ áp khi không gõ trong ô nhập.
export function typing(event) {
  const target = event.target;
  return event.metaKey || event.ctrlKey || event.altKey
    || target?.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target?.tagName);
}
