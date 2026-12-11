// Biểu đồ của trang Traces, vẽ bằng SVG / HTML (không thêm thư viện): cột chồng theo thời gian, thanh ngang
// chồng xếp hạng, sparkline. Màu lấy từ biến CSS --c-* trong styles.css (bộ màu đã kiểm tra CVD cho cả
// giao diện sáng và tối). Mỗi biểu đồ có chú giải, tooltip khi rê chuột / focus bàn phím và chế độ xem bảng.
import { useLayoutEffect, useRef, useState } from 'react';
import { IconButton, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, Tooltip, Typography } from '@mui/material';
import { BarChartRounded, TableRowsOutlined } from '@mui/icons-material';
import { niceTicks } from './traces.js';

function useWidth() {
  const ref = useRef(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return undefined;
    setWidth(element.getBoundingClientRect().width);
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

const sumOf = (item, series) => series.reduce((total, { key }) => total + (item[key] || 0), 0);

export function Legend({ series, totals, format }) {
  return <ul className="chart-legend">
    {series.map(item => <li key={item.key}>
      <span className="legend-swatch" style={{ background: `var(${item.color})` }} aria-hidden="true" />
      <span>{item.label}</span>
      {totals && <b>{format(totals[item.key] || 0)}</b>}
    </li>)}
  </ul>;
}

// Tooltip: giá trị đậm đứng trước, tên series sau; khoá màu là một vạch ngắn.
function TooltipBody({ title, series, item, format, totalLabel }) {
  const rows = [...series].reverse();
  return <>
    <div className="chart-tooltip-title">{title}</div>
    {rows.map(entry => <div key={entry.key} className="chart-tooltip-row">
      <span className="chart-tooltip-key" style={{ background: `var(${entry.color})` }} />
      <b>{format(item[entry.key] || 0)}</b><span>{entry.label}</span>
    </div>)}
    {series.length > 1 && <div className="chart-tooltip-row chart-tooltip-total">
      <span className="chart-tooltip-key chart-tooltip-key--none" /><b>{format(sumOf(item, series))}</b><span>{totalLabel}</span>
    </div>}
  </>;
}

function columnPath(x, top, width, height, rounded) {
  const r = rounded ? Math.min(4, width / 2, height) : 0;
  const bottom = top + height;
  return `M${x},${bottom}V${top + r}Q${x},${top} ${x + r},${top}H${x + width - r}Q${x + width},${top} ${x + width},${top + r}V${bottom}Z`;
}

// Cột chồng theo thời gian: mỗi cột một khoảng (bucket), các series chồng từ đường gốc, khe 2px giữa các đoạn,
// đầu cột bo 4px. Rê chuột / Tab tới cột nào thì tooltip liệt kê mọi series của cột đó.
export function StackedColumns({ data, series, title, xLabel, tooltipTitle, format, compact, totalLabel, emptyText }) {
  const [ref, width] = useWidth();
  const [active, setActive] = useState(null);
  const height = 196;
  const margin = { top: 10, right: 6, bottom: 24, left: 46 };
  const plotWidth = Math.max(width - margin.left - margin.right, 0);
  const plotHeight = height - margin.top - margin.bottom;
  const totals = data.map(item => sumOf(item, series));
  const ticks = niceTicks(Math.max(0, ...totals));
  const top = ticks[ticks.length - 1];
  const y = value => margin.top + plotHeight - value / top * plotHeight;
  const band = data.length ? plotWidth / data.length : 0;
  const barWidth = Math.max(Math.min(24, band * 0.62), 2);
  const labelEvery = Math.max(1, Math.ceil(data.length / Math.max(1, Math.floor(plotWidth / 76))));
  const empty = !totals.some(Boolean);
  const activeItem = active === null ? null : data[active];
  const activeX = active === null ? 0 : margin.left + band * active + band / 2;
  return <div className="chart-plot" ref={ref} onPointerLeave={() => setActive(null)}>
    {width > 0 && <svg width={width} height={height} role="img" aria-label={title}>
      {ticks.map(tick => <g key={tick}>
        <line className={tick ? 'chart-grid' : 'chart-axis'} x1={margin.left} x2={width - margin.right} y1={y(tick)} y2={y(tick)} />
        <text className="chart-tick" x={margin.left - 8} y={y(tick)} dy="0.32em" textAnchor="end">{compact(tick)}</text>
      </g>)}
      {data.map((item, index) => {
        const x = margin.left + band * index + (band - barWidth) / 2;
        const parts = series.filter(entry => item[entry.key] > 0);
        let stacked = 0;
        return <g key={item.t}>
          {active === index && <rect className="chart-hover-band" x={margin.left + band * index} y={margin.top} width={band} height={plotHeight} />}
          {parts.map((entry, part) => {
            const bottom = y(stacked);
            stacked += item[entry.key];
            const segmentTop = y(stacked);
            const gap = part > 0 && bottom - segmentTop > 3 ? 2 : 0; // khe 2px với đoạn bên dưới
            return <path key={entry.key} d={columnPath(x, segmentTop, barWidth, bottom - segmentTop - gap, part === parts.length - 1)}
              fill={`var(${entry.color})`} />;
          })}
          {index % labelEvery === 0 && <text className="chart-tick" x={margin.left + band * index + band / 2} y={height - 6}
            textAnchor="middle">{xLabel(item)}</text>}
          <rect className="chart-hit" x={margin.left + band * index} y={margin.top} width={band} height={plotHeight}
            tabIndex={0} aria-label={`${tooltipTitle(item)}: ${series.map(entry => `${entry.label} ${format(item[entry.key] || 0)}`).join(', ')}`}
            onPointerEnter={() => setActive(index)} onFocus={() => setActive(index)} onBlur={() => setActive(null)} />
        </g>;
      })}
    </svg>}
    {empty && width > 0 && <div className="chart-empty">{emptyText}</div>}
    {activeItem && <div className={`chart-tooltip${activeX > width * 0.6 ? ' chart-tooltip--left' : ''}`}
      style={{ left: activeX, top: margin.top }} role="status">
      <TooltipBody title={tooltipTitle(activeItem)} series={series} item={activeItem} format={format} totalLabel={totalLabel} />
    </div>}
  </div>;
}

// Thanh ngang chồng, xếp nhiều nhất trước: một dòng một nhóm, tổng ghi ở đầu thanh.
export function StackedBars({ rows, series, title, rowLabel, format, totalLabel, emptyText }) {
  const [active, setActive] = useState(null);
  const max = Math.max(1, ...rows.map(row => sumOf(row, series)));
  if (!rows.length) return <div className="chart-empty chart-empty--static">{emptyText}</div>;
  return <div className="hbars" role="list" aria-label={title} onPointerLeave={() => setActive(null)}>
    {rows.map((row, index) => {
      const total = sumOf(row, series);
      const label = rowLabel(row);
      return <div key={index} role="listitem" tabIndex={0} className={`hbar-row${active === index ? ' hbar-row--active' : ''}`}
        aria-label={`${label}: ${series.map(entry => `${entry.label} ${format(row[entry.key] || 0)}`).join(', ')}`}
        onPointerEnter={() => setActive(index)} onFocus={() => setActive(index)} onBlur={() => setActive(null)}>
        <span className="hbar-label" title={label}>{label}</span>
        <span className="hbar-track">
          <span className="hbar-fill" style={{ width: `${total / max * 100}%` }}>
            {series.filter(entry => row[entry.key] > 0).map(entry => <span key={entry.key} className="hbar-part"
              style={{ flexGrow: row[entry.key], background: `var(${entry.color})` }} />)}
          </span>
        </span>
        <span className="hbar-value">{format(total)}</span>
        {active === index && <div className="chart-tooltip chart-tooltip--row" role="status">
          <TooltipBody title={label} series={series} item={row} format={format} totalLabel={totalLabel} />
        </div>}
      </div>;
    })}
  </div>;
}

export function Sparkline({ values, label }) {
  const [ref, width] = useWidth();
  const height = 30;
  const max = Math.max(1, ...values);
  const step = values.length > 1 ? (width - 8) / (values.length - 1) : 0;
  const points = values.map((value, index) => [4 + index * step, height - 4 - value / max * (height - 8)]);
  const last = points[points.length - 1];
  return <div className="sparkline" ref={ref}>
    {width > 0 && values.length > 1 && <svg width={width} height={height} role="img" aria-label={label}>
      <polyline points={points.map(point => point.join(',')).join(' ')} />
      <circle cx={last[0]} cy={last[1]} r={4} />
    </svg>}
  </div>;
}

export function DataTable({ columns, rows }) {
  return <Table size="small" className="chart-data-table">
    <TableHead><TableRow>{columns.map(column => <TableCell key={column.key} align={column.numeric ? 'right' : 'left'}>
      {column.label}</TableCell>)}</TableRow></TableHead>
    <TableBody>{rows.map((row, index) => <TableRow key={index}>
      {columns.map(column => <TableCell key={column.key} align={column.numeric ? 'right' : 'left'}
        className={column.numeric ? 'num' : undefined}>{column.render ? column.render(row) : row[column.key]}</TableCell>)}
    </TableRow>)}</TableBody>
  </Table>;
}

// Khung của một biểu đồ: tiêu đề, chú giải, nút đổi qua lại giữa biểu đồ và bảng (bản tương đương cho trình đọc màn hình).
export function ChartCard({ t, title, subtitle, legend, actions, table, children, wide }) {
  const [asTable, setAsTable] = useState(false);
  const label = t(asTable ? 'showChart' : 'showTable');
  return <Paper variant="outlined" component="figure" className={`chart-card${wide ? ' chart-card--wide' : ''}`}>
    <div className="chart-card-head">
      <div>
        <Typography component="figcaption" className="chart-title">{title}</Typography>
        {subtitle && <Typography variant="body2" color="text.secondary">{subtitle}</Typography>}
      </div>
      <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center' }}>
        {actions}
        <Tooltip title={label}><IconButton size="small" aria-label={label} aria-pressed={asTable}
          onClick={() => setAsTable(value => !value)}>
          {asTable ? <BarChartRounded fontSize="small" /> : <TableRowsOutlined fontSize="small" />}
        </IconButton></Tooltip>
      </Stack>
    </div>
    {legend}
    {asTable ? <div className="chart-table">{table}</div> : children}
  </Paper>;
}
