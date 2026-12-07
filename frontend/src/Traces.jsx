// Trang Trace request (chỉ admin), chia thành các trang con: Tổng quan, Request, Dữ liệu nhạy cảm, Token.
// Trang Request có hai cách xem: gom theo phiên (mặc định), hoặc từng request (?view=list).
// Bộ lọc ở đầu trang dùng chung cho mọi trang con (lọc trước, rồi mới tính biểu đồ / gom phiên).
// Bấm một request mở ngăn chi tiết (TraceDetail.jsx); phím j / k chuyển request trong danh sách đang xem.
import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { Alert, Box, Button, Chip, CircularProgress, Drawer, IconButton, InputAdornment, MenuItem,
  Paper, Popover, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField,
  ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import { ChevronRightRounded, DownloadRounded, ExpandMoreRounded, ManageSearchRounded, RefreshRounded,
  SearchRounded } from '@mui/icons-material';
import { api } from './api.js';
import FixedLabel from './FixedLabel.jsx';
import { ChartCard, DataTable, Legend, StackedBars, StackedColumns } from './charts.jsx';
import TraceDetail from './TraceDetail.jsx';
import { bucketLabel, bucketRange, download, formatDuration, METHODS } from './traces.js';
import { formatTime, Kpi, locale, MethodChip, numbers, StatusChip, TokenPair, typing } from './traceUi.jsx';

export const TRACE_SECTIONS = [
  ['overview', '/traces'], ['requests', '/traces/requests'], ['sensitive', '/traces/sensitive'], ['tokens', '/traces/tokens'],
];
const FILTERS = ['range', 'action', 'outcome', 'method', 'label', 'department', 'source', 'model'];
// range = 'custom': from / to (ISO UTC, được bỏ trống một đầu) chọn trên lịch.
const EMPTY_FILTERS = { q: '', deep: '', from: '', to: '', ...Object.fromEntries(FILTERS.map(key => [key, ''])) };
const RANGE_CUSTOM = 'custom';
const REFRESH_MS = 5000; // trang luôn tự tải lại để bắt request mới
// Màu mỗi series là biến CSS --c-* (styles.css); thứ tự chồng cột từ dưới lên.
const OUTCOME_SERIES = [['clean', '--c-clean'], ['detected', '--c-detected'], ['rejected', '--c-rejected'], ['blocked', '--c-blocked']];
const METHOD_SERIES = METHODS.map(method => [method, `--c-${method}`]);
const TOKEN_SERIES = [['input_tokens', '--c-input'], ['output_tokens', '--c-output']];
const INPUT_SERIES = [['uncached', '--c-input'], ['cache_read_tokens', '--c-cache-read'], ['cache_write_tokens', '--c-cache-write']];
const GROUPS = ['model', 'department', 'user'];

// Các hàm định dạng / series dùng chung của phần biểu đồ.
function chartKit(t, timeline) {
  const { full, compact } = numbers();
  const buckets = timeline?.buckets || [];
  const seconds = timeline?.bucket_seconds || 3600;
  const spansDays = buckets.length > 1 && buckets[buckets.length - 1].t - buckets[0].t >= 86400 * 1000;
  const tooltipTitle = item => bucketRange(item.t, seconds, locale());
  return {
    buckets,
    format: value => full.format(value),
    short: value => compact.format(value),
    xLabel: item => bucketLabel(item.t, seconds, spansDays, locale()),
    tooltipTitle,
    timeColumn: { key: 't', label: t('colTime'), render: tooltipTitle },
    series: (pairs, label) => pairs.map(([key, color]) => ({ key, color, label: t(label(key)) })),
    numeric: items => items.map(item => ({ key: item.key, label: item.label, numeric: true, render: row => full.format(row[item.key] || 0) })),
    sum: key => buckets.reduce((total, item) => total + (item[key] || 0), 0),
  };
}

function TimeChart({ t, kit, title, subtitle, series, data, totals, wide }) {
  return <ChartCard t={t} title={title} subtitle={subtitle} wide={wide}
    legend={<Legend series={series} totals={totals} format={kit.format} />}
    table={<DataTable columns={[kit.timeColumn, ...kit.numeric(series)]} rows={data || kit.buckets} />}>
    <StackedColumns data={data || kit.buckets} series={series} title={title} xLabel={kit.xLabel} tooltipTitle={kit.tooltipTitle}
      format={kit.format} compact={kit.short} totalLabel={t('totalLabel')} emptyText={t('emptyChart')} />
  </ChartCard>;
}

function DetectionsByLabel({ t, kit, detections }) {
  const methods = kit.series(METHOD_SERIES, key => `method_${key}`);
  return <ChartCard t={t} title={t('chartDetections')} subtitle={t('chartDetectionsHint')}
    legend={<Legend series={methods} totals={detections.by_method} format={kit.format} />}
    table={<DataTable columns={[{ key: 'label', label: t('colLabel') }, ...kit.numeric(methods),
      { key: 'total', label: t('totalLabel'), numeric: true, render: row => kit.format(row.total) }]} rows={detections.by_label} />}>
    <StackedBars rows={detections.by_label} series={methods} title={t('chartDetections')} rowLabel={row => row.label}
      format={kit.format} totalLabel={t('totalLabel')} emptyText={t('noDetectionsYet')} />
  </ChartCard>;
}

function TokensByGroup({ t, kit, tokensBy, wide }) {
  const [group, setGroup] = useState('model');
  const tokens = kit.series([['input', '--c-input'], ['output', '--c-output']], key => key === 'input' ? 'tokensIn' : 'tokensOut');
  const cache = kit.series([['cache_read', '--c-cache-read'], ['cache_write', '--c-cache-write']], key => key === 'cache_read' ? 'cacheRead' : 'cacheWrite');
  const groupName = row => row.key === '__other__' ? t('otherGroup') : row.key;
  return <ChartCard t={t} title={t('chartTokensBy')} subtitle={t('chartTokensByHint')} wide={wide}
    actions={<ToggleButtonGroup size="small" exclusive value={group} aria-label={t('groupBy')}
      onChange={(event, value) => value && setGroup(value)}>
      {GROUPS.map(key => <ToggleButton key={key} value={key}>
        <FixedLabel keys={[`groupBy_${key}`]}>{t(`groupBy_${key}`)}</FixedLabel></ToggleButton>)}
    </ToggleButtonGroup>}
    legend={<Legend series={tokens} />}
    table={<DataTable columns={[{ key: 'key', label: t(`groupBy_${group}`), render: groupName }, ...kit.numeric(tokens),
      ...kit.numeric(cache), { key: 'requests', label: t('statTotal'), numeric: true, render: row => kit.format(row.requests) }]}
    rows={tokensBy[group]} />}>
    <StackedBars rows={tokensBy[group]} series={tokens} title={t('chartTokensBy')} rowLabel={groupName}
      format={kit.format} totalLabel={t('totalLabel')} emptyText={t('emptyChart')} />
  </ChartCard>;
}

function requestTrend(buckets) {
  return buckets.map(item => OUTCOME_SERIES.reduce((sum, [key]) => sum + item[key], 0));
}

function Overview({ t, analytics }) {
  const kit = chartKit(t, analytics.timeline);
  const { totals } = analytics;
  const outcomes = kit.series(OUTCOME_SERIES, key => `series_${key}`);
  const tokens = kit.series(TOKEN_SERIES, key => key === 'input_tokens' ? 'tokensIn' : 'tokensOut');
  return <Box className="trace-analytics">
    <Box className="trace-stats">
      <Kpi label={t('statTotal')} value={totals.requests} trend={requestTrend(kit.buckets)} />
      <Kpi label={t('statMasked')} value={totals.detected_requests} trend={kit.buckets.map(item => item.detected)} />
      <Kpi label={t('statBlocked')} value={totals.blocked_requests} trend={kit.buckets.map(item => item.blocked)} />
      <Kpi label={t('tokensIn')} value={totals.input_tokens} trend={kit.buckets.map(item => item.input_tokens)} />
      <Kpi label={t('tokensOut')} value={totals.output_tokens} trend={kit.buckets.map(item => item.output_tokens)} />
    </Box>
    <Box className="trace-charts">
      <TimeChart t={t} kit={kit} title={t('chartRequests')} subtitle={t('chartRequestsHint')} series={outcomes}
        totals={Object.fromEntries(OUTCOME_SERIES.map(([key]) => [key, kit.sum(key)]))} />
      <TimeChart t={t} kit={kit} title={t('chartTokens')} series={tokens}
        subtitle={t('chartTokensHint', { count: kit.format(totals.requests_with_usage), total: kit.format(totals.requests) })}
        totals={{ input_tokens: totals.input_tokens, output_tokens: totals.output_tokens }} />
      <DetectionsByLabel t={t} kit={kit} detections={analytics.detections} />
      <TokensByGroup t={t} kit={kit} tokensBy={analytics.tokens_by} />
    </Box>
  </Box>;
}

function Sensitive({ t, analytics, onShowRequests }) {
  const kit = chartKit(t, analytics.timeline);
  const { totals, detections } = analytics;
  const methods = kit.series(METHOD_SERIES, key => `method_${key}`);
  return <Box className="trace-analytics">
    <Box className="trace-stats trace-stats--4">
      <Kpi label={t('statMasked')} value={totals.detected_requests} trend={kit.buckets.map(item => item.detected)} />
      <Kpi label={t('statMaskedValues')} value={totals.masked_values} />
      <Kpi label={t('statAllowedValues')} value={totals.allowed_values} />
      <Kpi label={t('statBlocked')} value={totals.blocked_requests} trend={kit.buckets.map(item => item.blocked)} />
    </Box>
    <Box className="trace-charts">
      <DetectionsByLabel t={t} kit={kit} detections={detections} />
      <ChartCard t={t} title={t('chartByDepartment')} subtitle={t('chartDetectionsHint')}
        legend={<Legend series={methods} totals={detections.by_method} format={kit.format} />}
        table={<DataTable columns={[{ key: 'key', label: t('department') }, ...kit.numeric(methods),
          { key: 'total', label: t('totalLabel'), numeric: true, render: row => kit.format(row.total) }]} rows={detections.by_department} />}>
        <StackedBars rows={detections.by_department} series={methods} title={t('chartByDepartment')} rowLabel={row => row.key}
          format={kit.format} totalLabel={t('totalLabel')} emptyText={t('noDetectionsYet')} />
      </ChartCard>
    </Box>
    <Paper variant="outlined" className="directory trace-rules">
      <Box className="trace-panel-head">
        <Typography className="chart-title">{t('byRuleTitle')}</Typography>
        <Typography variant="body2" color="text.secondary">{t('byRuleHint')}</Typography>
      </Box>
      {detections.by_rule.length ? <TableContainer><Table size="small" aria-label={t('byRuleTitle')}>
        <TableHead><TableRow>
          <TableCell>{t('rule')}</TableCell><TableCell>{t('colLabel')}</TableCell><TableCell>{t('colMethod')}</TableCell>
          <TableCell align="right">{t('colValues')}</TableCell><TableCell align="right">{t('statTotal')}</TableCell><TableCell />
        </TableRow></TableHead>
        <TableBody>{detections.by_rule.map(rule => <TableRow key={`${rule.method}:${rule.label}:${rule.rule}`} hover>
          <TableCell>{rule.rule ? <code>{rule.rule}</code> : <Typography variant="body2" color="text.secondary">—</Typography>}</TableCell>
          <TableCell><code>{rule.label}</code></TableCell>
          <TableCell><MethodChip t={t} method={rule.method} /></TableCell>
          <TableCell align="right" className="num">{kit.format(rule.count)}</TableCell>
          <TableCell align="right" className="num">{kit.format(rule.requests)}</TableCell>
          <TableCell align="right"><Button size="small" endIcon={<ChevronRightRounded />}
            onClick={() => onShowRequests({ label: rule.label, method: rule.method })}>
              <FixedLabel keys={['viewRequests']}>{t('viewRequests')}</FixedLabel></Button></TableCell>
        </TableRow>)}</TableBody>
      </Table></TableContainer> : <Typography color="text.secondary" sx={{ p: 3 }}>{t('noDetectionsYet')}</Typography>}
    </Paper>
    <Alert severity="info" variant="outlined" sx={{ mt: 2 }}>{t('nerPending')}</Alert>
  </Box>;
}

function Tokens({ t, analytics }) {
  const kit = chartKit(t, analytics.timeline);
  const { totals } = analytics;
  const input = kit.series(INPUT_SERIES, key => ({ uncached: 'uncachedInput', cache_read_tokens: 'cacheRead', cache_write_tokens: 'cacheWrite' }[key]));
  const output = kit.series([['output_tokens', '--c-output']], () => 'tokensOut');
  const inputBuckets = kit.buckets.map(item => ({ ...item,
    uncached: Math.max(item.input_tokens - item.cache_read_tokens - item.cache_write_tokens, 0) }));
  const average = totals.requests_with_usage ? (totals.input_tokens + totals.output_tokens) / totals.requests_with_usage : 0;
  return <Box className="trace-analytics">
    <Box className="trace-stats">
      <Kpi label={t('tokensIn')} value={totals.input_tokens} trend={kit.buckets.map(item => item.input_tokens)} />
      <Kpi label={t('tokensOut')} value={totals.output_tokens} trend={kit.buckets.map(item => item.output_tokens)} />
      <Kpi label={t('cacheRead')} value={totals.cache_read_tokens} trend={kit.buckets.map(item => item.cache_read_tokens)} />
      <Kpi label={t('cacheWrite')} value={totals.cache_write_tokens} trend={kit.buckets.map(item => item.cache_write_tokens)} />
      <Kpi label={t('avgTokens')} value={Math.round(average)} />
    </Box>
    <Box className="trace-charts">
      <TimeChart t={t} kit={kit} title={t('chartInputTokens')} subtitle={t('chartInputHint')} series={input} data={inputBuckets}
        totals={{ uncached: Math.max(totals.input_tokens - totals.cache_read_tokens - totals.cache_write_tokens, 0),
          cache_read_tokens: totals.cache_read_tokens, cache_write_tokens: totals.cache_write_tokens }} />
      <TimeChart t={t} kit={kit} title={t('chartOutputTokens')} series={output}
        subtitle={t('chartTokensHint', { count: kit.format(totals.requests_with_usage), total: kit.format(totals.requests) })}
        totals={{ output_tokens: totals.output_tokens }} />
      <TokensByGroup t={t} kit={kit} tokensBy={analytics.tokens_by} wide />
    </Box>
  </Box>;
}

// inSession: dòng trong một phiên đã mở (bỏ cột người gửi, thời gian ghi đủ ngày giờ).
// Cột chung của chế độ Từng request và Theo phiên: phiên và request con nằm trong cùng một bảng nên luôn thẳng cột.
// Kéo mép phải tiêu đề để đổi độ rộng (nhấp đúp: về mặc định; phím ← → khi đang chọn tay kéo), lưu trong localStorage.
// Cột Request co giãn lấy phần còn lại (width là độ rộng tối thiểu), không kéo.
const COLUMNS = [
  { key: 'time', label: 'colTime', width: 250 },
  { key: 'model', label: 'model', width: 240 },
  { key: 'user', label: 'fullName', width: 170 },
  { key: 'username', label: 'username', width: 140, align: 'center' },
  { key: 'status', label: 'colStatus', width: 170, align: 'center' },
  { key: 'masking', label: 'colMasking', width: 200, align: 'center' },
  { key: 'tokens', label: 'colTokens', width: 140, align: 'right' },
  { key: 'duration', label: 'colDuration', width: 110, align: 'right' },
];
const FLEX_COLUMN = 'model';
const MIN_COLUMN = 72;
const WIDTHS_KEY = 'dept-trace-columns';

function savedWidths() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(WIDTHS_KEY)) || {}; } catch { /* giá trị hỏng: dùng mặc định */ }
  return Object.fromEntries(COLUMNS.map(({ key, width }) => [key,
    key !== FLEX_COLUMN && Number.isFinite(saved[key]) ? Math.max(MIN_COLUMN, saved[key]) : width]));
}

// j / k (hoặc mũi tên) chuyển focus giữa các dòng (phiên và request) khi ngăn chi tiết đang đóng.
function moveFocus(event) {
  if (typing(event) && event.target.tagName !== 'TR') return;
  const delta = { j: 1, ArrowDown: 1, k: -1, ArrowUp: -1 }[event.key];
  if (!delta) return;
  const rows = [...event.currentTarget.querySelectorAll('.trace-row, .session-row')];
  const index = rows.indexOf(document.activeElement);
  const next = rows[index < 0 ? 0 : index + delta];
  if (next) { event.preventDefault(); next.focus(); }
}

function TraceTable({ t, label, children }) {
  const [widths, setWidths] = useState(savedWidths);
  const [resizing, setResizing] = useState(false);
  useEffect(() => { localStorage.setItem(WIDTHS_KEY, JSON.stringify(widths)); }, [widths]);
  const resize = (key, width) => setWidths(current => ({ ...current, [key]: Math.max(MIN_COLUMN, Math.round(width)) }));

  function startResize(event, key) {
    if (event.button !== 0) return;
    event.preventDefault();
    const handle = event.currentTarget;
    const startX = event.clientX;
    const startWidth = widths[key];
    handle.setPointerCapture(event.pointerId);
    setResizing(true);
    const move = moveEvent => resize(key, startWidth + moveEvent.clientX - startX);
    const end = () => {
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', end);
      handle.removeEventListener('pointercancel', end);
      setResizing(false);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', end);
    handle.addEventListener('pointercancel', end);
  }
  function resizeByKey(event, key) {
    const step = { ArrowLeft: -16, ArrowRight: 16 }[event.key];
    if (!step) return;
    event.preventDefault();
    resize(key, widths[key] + step);
  }

  const minWidth = COLUMNS.reduce((sum, { key }) => sum + widths[key], 0);
  return <TableContainer onKeyDown={moveFocus}>
    <Table aria-label={label} className={`trace-table${resizing ? ' is-resizing' : ''}`} style={{ minWidth }}>
      <colgroup>{COLUMNS.map(({ key }) => <col key={key} style={key === FLEX_COLUMN ? undefined : { width: widths[key] }} />)}</colgroup>
      <TableHead><TableRow>{COLUMNS.map(column => <TableCell key={column.key} align={column.align}>
        {t(column.label)}
        {column.key !== FLEX_COLUMN && <span className="col-resizer" role="separator" aria-orientation="vertical" tabIndex={0}
          aria-label={t('resizeColumn', { name: t(column.label) })} aria-valuenow={widths[column.key]} aria-valuemin={MIN_COLUMN}
          onPointerDown={event => startResize(event, column.key)} onDoubleClick={() => resize(column.key, column.width)}
          onKeyDown={event => resizeByKey(event, column.key)} />}
      </TableCell>)}</TableRow></TableHead>
      <TableBody>{children}</TableBody>
    </Table>
  </TableContainer>;
}

function EmptyRow({ t }) {
  return <TableRow><TableCell colSpan={COLUMNS.length} align="center" sx={{ py: 5 }}>{t('emptyTraces')}</TableCell></TableRow>;
}

function senderLine(t, item) {
  return [item.department, item.source === 'device' ? item.device_id : item.source && t(`source_${item.source}`)].filter(Boolean).join(' · ');
}

// child: request nằm trong một phiên đang mở (thụt vào; người gửi đã có ở dòng phiên nên để trống).
function RequestRow({ t, row, selected, onOpen, child = false }) {
  return <TableRow hover selected={selected} className={`trace-row${child ? ' trace-row--child' : ''}`} tabIndex={0} onClick={onOpen}
    onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onOpen(); } }}>
    <TableCell className="trace-time"><Typography variant="body2">{formatTime(row.ts, child)}</Typography>
      <Typography variant="caption" color="text.secondary"><code>{row.id}</code></Typography></TableCell>
    <TableCell className="trace-request">
      <Typography variant="body2" noWrap title={row.model || ''}>{row.model || '—'}</Typography>
    </TableCell>
    {child ? <><TableCell /><TableCell /></> : <>
      <TableCell><Typography variant="body2" noWrap title={row.user || ''}>{row.user || '—'}</Typography>
        <Typography variant="caption" color="text.secondary" noWrap component="div">{senderLine(t, row)}</Typography></TableCell>
      <TableCell align="center"><Typography variant="body2" noWrap className="trace-username" title={row.username || ''}>
        {row.username || '—'}</Typography></TableCell>
    </>}
    <TableCell align="center"><StatusChip t={t} row={row} /></TableCell>
    <TableCell align="center">
      {row.masked || row.allowed || row.blocked.length ? <Stack spacing={0.5} sx={{ alignItems: 'center' }}>
        {row.methods.length > 0 && <Box className="method-stack">
          {row.methods.map(method => <MethodChip key={method} t={t} method={method} />)}
        </Box>}
        <Typography variant="caption" color={row.blocked.length ? 'error' : 'text.secondary'}>
          {row.blocked.length ? `${t('finding_blocked')}: ${row.blocked.join(', ')}`
            : t('maskedCount', { masked: row.masked, allowed: row.allowed })}
        </Typography>
      </Stack> : <Typography variant="body2" color="text.secondary">—</Typography>}
    </TableCell>
    <TableCell align="right" className="num"><TokenPair input={row.input_tokens} output={row.output_tokens} /></TableCell>
    <TableCell align="right" className="num">{formatDuration(row.duration_ms)}</TableCell>
  </TableRow>;
}

function Requests({ t, data, open, onOpen, loadMore, more }) {
  return <Paper variant="outlined" className="directory">
    <TraceTable t={t} label={t('traces')}>
      {data.traces.map(row => <RequestRow key={row.id} t={t} row={row} selected={open === row.id}
        onOpen={() => onOpen(row.id, data.traces.map(item => item.id))} />)}
      {!data.traces.length && <EmptyRow t={t} />}
    </TraceTable>
    {data.next && <Box className="trace-more"><Button onClick={loadMore} loading={more}>
      <FixedLabel keys={['loadMore']}>{t('loadMore')}</FixedLabel></Button></Box>}
  </Paper>;
}

// Phiên: một hội thoại web, hoặc request liên tiếp của cùng người gửi (cách nhau không quá 30 phút).
// Dạng cây trong cùng bảng với chế độ Từng request: mở một phiên, các request của nó hiện ngay bên dưới theo thứ tự.
function Sessions({ t, data, open, onOpen }) {
  const [expanded, setExpanded] = useState(() => new Set());
  const { full } = numbers();
  const toggle = id => setExpanded(current => {
    const next = new Set(current);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  return <Paper variant="outlined" className="directory">
    <Box className="trace-panel-head">
      <Typography variant="body2" color="text.secondary">
        {t(data.total > data.sessions.length ? 'sessionsTruncated' : 'sessionsCount', { count: full.format(data.total), shown: data.sessions.length })}
      </Typography>
    </Box>
    <TraceTable t={t} label={t('traceView_sessions')}>
      {data.sessions.map(session => {
        const isOpen = expanded.has(session.id);
        const ids = session.traces.map(item => item.id);
        return <Fragment key={session.id}>
          <TableRow hover className="session-row" tabIndex={0} aria-expanded={isOpen} onClick={() => toggle(session.id)}
            onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); toggle(session.id); } }}>
            <TableCell className="trace-time"><Box className="tree-cell">
              <ExpandMoreRounded fontSize="small" className={`session-chevron${isOpen ? ' is-open' : ''}`} />
              <Box className="tree-text"><Typography variant="body2">{formatTime(session.start, true)}</Typography>
                <Typography variant="caption" color="text.secondary">{t('sessionRequests', { count: session.requests })}</Typography></Box>
            </Box></TableCell>
            <TableCell><Typography variant="body2" noWrap title={session.models.join(', ')}>{session.models.join(', ') || '—'}</Typography></TableCell>
            <TableCell><Typography variant="body2" noWrap>{session.user || t('unknownSender')}</Typography>
              <Typography variant="caption" color="text.secondary" noWrap component="div">{senderLine(t, session)}</Typography></TableCell>
            <TableCell align="center"><Typography variant="body2" noWrap className="trace-username">{session.username || '—'}</Typography></TableCell>
            <TableCell align="center"><Typography variant="body2" color="text.secondary">—</Typography></TableCell>
            <TableCell align="center"><Typography variant="body2" color="text.secondary">—</Typography></TableCell>
            <TableCell align="right" className="num">{session.requests_with_usage ? <TokenPair input={session.input_tokens} output={session.output_tokens} /> : '—'}</TableCell>
            <TableCell align="right" className="num">{formatDuration(session.duration_ms)}</TableCell>
          </TableRow>
          {isOpen && session.traces.map(row => <RequestRow key={row.id} t={t} row={row} child selected={open === row.id}
            onOpen={() => onOpen(row.id, ids)} />)}
        </Fragment>;
      })}
      {!data.sessions.length && <EmptyRow t={t} />}
    </TraceTable>
  </Paper>;
}

// Ô datetime-local dùng giờ máy, dạng YYYY-MM-DDTHH:mm; server nhận ISO UTC.
function toInput(value) {
  if (!value) return '';
  const date = new Date(value);
  const pad = number => String(number).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}
const fromInput = value => value ? new Date(value).toISOString().replace(/\.\d{3}Z$/, 'Z') : '';

function shortTime(value) {
  const date = new Date(value);
  return date.toLocaleString(locale(), { ...(date.getFullYear() !== new Date().getFullYear() ? { year: 'numeric' } : {}),
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

// Bộ lọc thời gian: các khoảng có sẵn, hoặc "Tuỳ chọn…" mở lịch chọn từ / đến (bỏ trống "đến" = tới hiện tại).
function RangeFilter({ t, filters, options, label, allLabel, onChange }) {
  const anchor = useRef(null);
  const [draft, setDraft] = useState(null); // { from, to } dạng datetime-local khi đang mở lịch
  const custom = filters.range === RANGE_CUSTOM;
  const openPicker = () => setDraft({
    from: toInput(custom ? filters.from : Date.now() - 86400000),
    to: custom ? toInput(filters.to) : '',
  });
  const invalid = Boolean(draft?.from && draft?.to && draft.from > draft.to);
  const apply = event => {
    event.preventDefault();
    if (invalid || (!draft.from && !draft.to)) return;
    onChange({ range: RANGE_CUSTOM, from: fromInput(draft.from), to: fromInput(draft.to) });
    setDraft(null);
  };
  const customLabel = `${filters.from ? shortTime(filters.from) : '…'} – ${filters.to ? shortTime(filters.to) : t('rangeNow')}`;
  // Bấm vào ô là mở lịch luôn (Chrome / Edge / Safari mới); trình duyệt không cho thì vẫn gõ hoặc bấm biểu tượng lịch.
  const showPicker = event => { try { event.currentTarget.showPicker?.(); } catch { /* không phải thao tác người dùng */ } };
  const field = key => <TextField type="datetime-local" size="small" label={t(key === 'from' ? 'rangeFrom' : 'rangeTo')}
    value={draft[key]} onChange={event => setDraft(current => ({ ...current, [key]: event.target.value }))}
    helperText={key === 'to' ? t('rangeToHint') : undefined} error={invalid}
    slotProps={{ inputLabel: { shrink: true }, htmlInput: { onClick: showPicker,
      ...(key === 'from' ? { max: draft.to || undefined } : { min: draft.from || undefined }) } }} />;
  return <>
    <TextField ref={anchor} select size="small" label={label} value={filters.range} className="trace-filter"
      onChange={event => event.target.value !== RANGE_CUSTOM && onChange({ range: event.target.value, from: '', to: '' })}
      slotProps={{ select: { renderValue: value => value === RANGE_CUSTOM ? customLabel
        : options.find(([option]) => option === value)?.[1] ?? value } }}>
      <MenuItem value="">{allLabel}</MenuItem>
      {options.map(([value, text]) => <MenuItem key={value} value={value}>{text}</MenuItem>)}
      <MenuItem value={RANGE_CUSTOM} onClick={openPicker}>{t('range_custom')}</MenuItem>
    </TextField>
    <Popover open={Boolean(draft)} anchorEl={anchor.current} onClose={() => setDraft(null)}
      anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }} transformOrigin={{ vertical: 'top', horizontal: 'left' }}>
      {draft && <Box component="form" className="range-picker" onSubmit={apply}>
        <Typography className="range-picker-title">{t('range_custom')}</Typography>
        {field('from')}
        {field('to')}
        {invalid && <Typography variant="caption" color="error">{t('rangeInvalid')}</Typography>}
        <Stack direction="row" spacing={1} sx={{ justifyContent: 'flex-end' }}>
          <Button color="inherit" onClick={() => setDraft(null)}><FixedLabel keys={['cancel']}>{t('cancel')}</FixedLabel></Button>
          <Button type="submit" variant="contained" disabled={invalid || (!draft.from && !draft.to)}>
            <FixedLabel keys={['applyRange']}>{t('applyRange')}</FixedLabel></Button>
        </Stack>
      </Box>}
    </Popover>
  </>;
}

export default function Traces({ t, onExpired }) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const section = TRACE_SECTIONS.find(([, path]) => path === pathname.replace(/\/+$/, ''))?.[0];
  const sessionView = section === 'requests' && params.get('view') !== 'list';
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [search, setSearch] = useState('');
  const [results, setResults] = useState({});
  const [loading, setLoading] = useState(false);
  const [more, setMore] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [version, setVersion] = useState(0);
  const polling = useRef(false); // lần tải do hẹn giờ: không làm mờ kết quả đang xem
  const [open, setOpen] = useState(null); // { id, ids }: request đang mở và danh sách để đi j / k
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;
  const query = useMemo(() => new URLSearchParams(Object.entries(filters).filter(([, value]) => value)).toString(), [filters]);
  const endpoint = sessionView ? '/traces/sessions' : '/traces';
  const data = results[endpoint]?.data; // kết quả của bộ lọc trước vẫn hiện (mờ đi) trong lúc tải bộ lọc mới

  useEffect(() => {
    const timer = setTimeout(() => setFilters(current => current.q === search.trim() ? current : { ...current, q: search.trim() }), 300);
    return () => clearTimeout(timer);
  }, [search]);
  useEffect(() => {
    if (!section) return undefined;
    const request = new AbortController();
    const quiet = polling.current;
    polling.current = false;
    if (!quiet) {
      setError('');
      setLoading(true); // giữ kết quả cũ (mờ đi) cho tới khi có kết quả mới
    }
    api(`${endpoint}${query ? `?${query}` : ''}`, { signal: request.signal })
      .then(found => {
        setError('');
        setResults(current => ({ ...current, [endpoint]: { query, data: found } }));
      }).catch(failure => {
        if (failure.name === 'AbortError') return;
        if (failure.message === 'signInRequired') onExpiredRef.current();
        else setError(failure.message);
      }).finally(() => { if (!request.signal.aborted) setLoading(false); });
    return () => request.abort();
  }, [endpoint, query, version, section]);
  // Bỏ qua khi tab ẩn, đang tải, hoặc đã bấm "Tải thêm" (tải lại sẽ mất các trang đã nạp; nút Làm mới vẫn dùng được).
  const pollState = useRef({});
  pollState.current = { loading, extended: results[endpoint]?.extended };
  useEffect(() => {
    if (!section) return undefined;
    const timer = setInterval(() => {
      if (document.hidden || pollState.current.loading || pollState.current.extended) return;
      polling.current = true;
      setVersion(value => value + 1);
    }, REFRESH_MS);
    return () => clearInterval(timer);
  }, [section]);

  // Trang Phiên cũ nay là một cách xem của trang Request.
  if (pathname.replace(/\/+$/, '') === '/traces/sessions') return <Navigate to="/traces/requests" replace />;
  if (!section) return <Navigate to="/traces" replace />;

  async function loadMore() {
    setMore(true);
    try {
      const params = new URLSearchParams(query);
      params.set('cursor', data.next);
      const page = await api(`/traces?${params}`);
      setResults(current => ({ ...current, '/traces': { query, extended: true,
        data: { ...data, traces: [...data.traces, ...page.traces], next: page.next } } }));
    } catch (failure) {
      if (failure.message === 'signInRequired') onExpired();
      else setError(failure.message);
    } finally {
      setMore(false);
    }
  }

  async function exportTraces() {
    setExporting(true);
    setNotice('');
    try {
      const found = await api(`/traces/export${query ? `?${query}` : ''}`);
      const stamp = new Date().toISOString().slice(0, 16).replace(/[-:T]/g, '');
      download(`traces-${stamp}.jsonl`, found.traces.map(item => JSON.stringify(item)).join('\n') + '\n', 'application/x-ndjson');
      setNotice(found.truncated ? t('exportTruncated', { count: found.limit }) : t('exported', { count: found.traces.length }));
    } catch (failure) {
      if (failure.message === 'signInRequired') onExpired();
      else setError(failure.message);
    } finally {
      setExporting(false);
    }
  }

  const facets = data?.facets || { actions: [], methods: METHODS, labels: [], departments: [], ranges: [], models: [] };
  const options = {
    range: facets.ranges.map(value => [value, t(`range_${value}`)]),
    action: facets.actions.map(value => [value, t(`action_${value}`)]),
    outcome: ['masked', 'blocked', 'clean'].map(value => [value, t(`outcome_${value}`)]),
    method: facets.methods.map(value => [value, t(`method_${value}`)]),
    label: facets.labels.map(value => [value, value]),
    department: facets.departments.map(value => [value, value]),
    source: ['web', 'device'].map(value => [value, t(`source_${value}`)]),
    model: (facets.models || []).map(value => [value, value]),
  };
  // Giá trị đang chọn mà không còn trong danh sách (vd. vừa chọn từ trang khác) vẫn phải hiện được.
  for (const key of FILTERS) {
    if (key === 'range' && filters.range === RANGE_CUSTOM) continue;
    if (filters[key] && !options[key].some(([value]) => value === filters[key])) options[key].push([filters[key], filters[key]]);
  }
  const filterLabels = { range: 'filterRange', action: 'filterAction', outcome: 'filterOutcome', method: 'filterMethod', label: 'filterLabel',
    department: 'department', source: 'filterSource', model: 'model' };
  const allLabels = { range: 'allTime', action: 'allResults', outcome: 'allOutcomes', method: 'allMethods', label: 'allLabels',
    department: 'allDepartments', source: 'allSources', model: 'allModels' };
  const active = FILTERS.filter(key => filters[key]).length + (filters.q ? 1 : 0);
  const openTrace = (id, ids) => setOpen({ id, ids });
  const position = open && open.ids.includes(open.id) ? { index: open.ids.indexOf(open.id), total: open.ids.length } : null;
  const step = delta => setOpen(current => {
    const index = current?.ids.indexOf(current.id) ?? -1;
    const next = index < 0 ? undefined : current.ids[index + delta];
    return next ? { ...current, id: next } : current;
  });
  const analytics = data?.analytics;

  return <Box component="main" className="users-page traces-page animate-page">
    <Box className="traces-content">
      <Box className="users-heading">
        <Box><Typography component="h1" className="section-title">{t('traces')}</Typography>
          <Typography color="text.secondary">{t(`tracesIntro_${sessionView ? 'sessions' : section}`)}</Typography></Box>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
          {section === 'requests' && <ToggleButtonGroup size="small" exclusive value={sessionView ? 'sessions' : 'list'}
            aria-label={t('traceView')} onChange={(event, value) => value && setParams(value === 'list' ? { view: 'list' } : {})}>
            <ToggleButton value="sessions"><FixedLabel keys={['traceView_sessions']}>{t('traceView_sessions')}</FixedLabel></ToggleButton>
            <ToggleButton value="list"><FixedLabel keys={['traceView_list']}>{t('traceView_list')}</FixedLabel></ToggleButton>
          </ToggleButtonGroup>}
          {section === 'requests' && <Button color="inherit" startIcon={<DownloadRounded />} onClick={exportTraces}
            loading={exporting} loadingPosition="start"><FixedLabel keys={['exportTraces']}>{t('exportTraces')}</FixedLabel></Button>}
          <Button variant="outlined" color="inherit" startIcon={<RefreshRounded />}
            onClick={() => setVersion(value => value + 1)}><FixedLabel keys={['refresh']}>{t('refresh')}</FixedLabel></Button>
        </Stack>
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }} action={<Button color="inherit"
        onClick={() => setVersion(value => value + 1)}><FixedLabel keys={['retry']}>{t('retry')}</FixedLabel></Button>}>{t(error)}</Alert>}
      {notice && <Alert severity="info" sx={{ mb: 2 }} onClose={() => setNotice('')}>{notice}</Alert>}
      <Paper variant="outlined" className="directory trace-filters">
        <Box className="directory-toolbar trace-toolbar">
          <TextField size="small" value={search} onChange={event => setSearch(event.target.value)}
            placeholder={t(filters.deep ? 'searchTracesDeep' : 'searchTraces')} aria-label={t('searchTraces')} className="trace-search"
            slotProps={{ input: {
              startAdornment: <InputAdornment position="start"><SearchRounded fontSize="small" /></InputAdornment>,
              endAdornment: <InputAdornment position="end"><Tooltip title={t(filters.deep ? 'deepSearchOn' : 'deepSearchOff')}>
                <IconButton size="small" edge="end" aria-label={t('deepSearch')} aria-pressed={Boolean(filters.deep)}
                  color={filters.deep ? 'primary' : 'default'}
                  onClick={() => setFilters(current => ({ ...current, deep: current.deep ? '' : '1' }))}>
                  <ManageSearchRounded fontSize="small" /></IconButton></Tooltip></InputAdornment>,
            }, htmlInput: { maxLength: 200 } }} />
          {FILTERS.map(key => key === 'range' ? <RangeFilter key={key} t={t} filters={filters} options={options.range}
            label={t(filterLabels.range)} allLabel={t(allLabels.range)}
            onChange={values => setFilters(current => ({ ...current, ...values }))} /> : <TextField key={key} select size="small" label={t(filterLabels[key])} value={filters[key]}
            onChange={event => setFilters(current => ({ ...current, [key]: event.target.value }))} className="trace-filter">
            <MenuItem value="">{t(allLabels[key])}</MenuItem>
            {options[key].map(([value, label]) => <MenuItem key={value} value={value}>{label}</MenuItem>)}
          </TextField>)}
          {active > 0 && <Button color="inherit" size="small" onClick={() => { setSearch(''); setFilters(EMPTY_FILTERS); }}>
            <FixedLabel keys={['clearFilters']} values={{ count: 88 }}>{t('clearFilters', { count: active })}</FixedLabel></Button>}
        </Box>
      </Paper>
      {!data ? !error && <Box className="directory-loading"><CircularProgress size={24} aria-label={t('load')} /></Box>
        : <Box className={loading ? 'is-refetching' : undefined}>
          {section === 'overview' && analytics && <Overview t={t} analytics={analytics} />}
          {section === 'sensitive' && analytics && <Sensitive t={t} analytics={analytics} onShowRequests={values => {
            setFilters(current => ({ ...current, ...values }));
            navigate('/traces/requests');
          }} />}
          {section === 'tokens' && analytics && <Tokens t={t} analytics={analytics} />}
          {section === 'requests' && !sessionView && data.traces && <Requests t={t} data={data} open={open?.id} onOpen={openTrace}
            loadMore={loadMore} more={more} />}
          {sessionView && data.sessions && <Sessions t={t} data={data} open={open?.id} onOpen={openTrace} />}
        </Box>}
    </Box>
    <Drawer anchor="right" open={Boolean(open)} onClose={() => setOpen(null)} className="trace-drawer">
      {open && <TraceDetail t={t} id={open.id} position={position} onStep={step} onClose={() => setOpen(null)}
        onNavigate={id => setOpen(current => ({ ...current, id }))} onExpired={onExpired} />}
    </Drawer>
  </Box>;
}
