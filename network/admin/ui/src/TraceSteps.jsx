import { useLayoutEffect, useRef, useState } from 'react';
import { Icon } from './icons.jsx';
import { duration, num } from './traceData.js';
import { statusText, ViewSwitch } from './TraceViews.jsx';

// Icon theo loại span; span detector (từ điển, regex, rule tên, NER, khoá JSON, OCR, VLM) giữ màu service.
const SPAN_ICON = { proxy: 'link', inspect: 'link', mask: 'shield', upstream: 'upstream', provider: 'upstream',
  dictionary: 'lens', regex: 'lens', names: 'lens', ner: 'lens', key: 'lens', ocr: 'image', vlm: 'image' };
const DETECTORS = new Set(['dictionary', 'regex', 'names', 'ner', 'key', 'ocr', 'vlm']);

// Proxy ghi cha trước con. Dựng nhánh trước khi lọc để không nối nhầm các bước.
function stepsOf(spans) {
  const roots = [], stack = [];
  spans.forEach((span, i) => {
    const step = { span, i, children: [] };
    while (stack.length && (stack.at(-1).span.depth || 0) >= (span.depth || 0)) stack.pop();
    (stack.at(-1)?.children ?? roots).push(step);
    stack.push(step);
  });
  return roots;
}

function filterSteps(steps, needle) {
  if (!needle) return steps;
  return steps.flatMap(step => {
    const children = filterSteps(step.children, needle);
    return children.length || String(step.span.name || '').toLowerCase().includes(needle) ? [{ ...step, children }] : [];
  });
}

function StepIcon({ name }) {
  return <span className={`span-kind${DETECTORS.has(name) ? ` s-${name}` : ''}`} aria-hidden="true">
    <Icon name={SPAN_ICON[name] || 'trace'} size={15} />
  </span>;
}

export default function TraceSteps({ spans = [], selected, onSelect, findings = [], search }) {
  const [view, setView] = useState('Flow');
  const current = useRef(null);
  useLayoutEffect(() => {
    current.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [view, selected, search]);
  const counts = {};
  for (const f of findings) {
    const key = f.service || f.method;
    counts[key] = (counts[key] || 0) + (f.count || 0);
  }
  const steps = filterSteps(stepsOf(spans), search.trim().toLowerCase());
  function renderSteps(nodes) {
    return nodes.map(({ span, i, children }) => <li key={i}>
      <button type="button" ref={selected === i ? current : null} className={`span-row${span.status === 'error' ? ' error' : ''}${span.depth ? '' : ' root'}`}
        aria-pressed={selected === i} title={`${span.name} · ${statusText(span)}`} onClick={() => onSelect(i)}>
        <StepIcon name={span.name} />
        <span className="span-name">{span.name}</span>
        {counts[span.name] ? <span className="span-count" title="Số giá trị phát hiện của span này">{num(counts[span.name])}</span> : null}
        <span className="span-ms">{duration(span.duration_ms)}</span>
      </button>
      {children.length > 0 && <ol>{renderSteps(children)}</ol>}
    </li>);
  }
  return <section className="td-spans" aria-label="Spans">
    <div className="span-heading">
      <h3>Bước xử lý</h3>
      {spans.length > 0 && <ViewSwitch label="Cách xem bước xử lý" options={['Flow', 'Graph']} value={view} onChange={setView} />}
    </div>
    {!spans.length ? <p className="muted">Trace này chưa lưu các bước xử lý.</p>
      : !steps.length ? <p className="muted">Không có bước phù hợp.</p>
        : view === 'Graph' ? <SpanGraph steps={steps} selected={selected} onSelect={onSelect} />
          : <ol className="span-list" aria-label="Flow">{renderSteps(steps)}</ol>}
  </section>;
}

// Mỗi lá chiếm một cột. Bước cha nằm giữa các nhánh con.
function SpanGraph({ steps, selected, onSelect }) {
  const [zoom, setZoom] = useState(1);
  const current = useRef(null);
  const nodes = [], edges = [];
  let columns = 0, levels = 0;
  function place(step, level) {
    const node = { ...step, y: level * 92 + 12 };
    nodes.push(node);
    levels = Math.max(levels, level + 1);
    const children = step.children.map(child => place(child, level + 1));
    node.x = children.length ? (children[0].x + children.at(-1).x) / 2 : columns++ * 134 + 67;
    for (const child of children) edges.push({ node, child });
    node.active = selected === step.i || children.some(child => child.active);
    return node;
  }
  steps.forEach(step => place(step, 0));
  useLayoutEffect(() => {
    current.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [selected, zoom, steps]);

  return <section className="span-graph" aria-label="Sơ đồ bước xử lý">
    <div className="graph-canvas">
      <svg viewBox={`0 0 ${columns * 134} ${levels * 92 - 30}`} width={`${zoom * 100}%`} height={`${zoom * 100}%`}
        style={{ maxWidth: columns * 160 * zoom }}>
        {edges.map(({ node, child }) => <g key={child.i} className={child.active ? 'active' : ''} aria-hidden="true">
          <path fill="none" stroke="currentColor" strokeWidth="1.5"
            d={`M${node.x} ${node.y + 38} C${node.x} ${node.y + 65} ${child.x} ${node.y + 65} ${child.x} ${child.y - 6}`} />
          <path fill="currentColor" d={`M${child.x} ${child.y} l-4 -8 h8 Z`} />
        </g>)}
        {nodes.map(({ span, i, x, y, active }) => <foreignObject key={i} x={x - 59} y={y} width="118" height="38">
          <button type="button" ref={selected === i ? current : null} aria-pressed={selected === i} onClick={() => onSelect(i)}
            className={`graph-node${active ? ' active' : ''}${span.status === 'error' ? ' error' : ''}`}
            title={`${span.name} · ${duration(span.duration_ms)} · ${statusText(span)}`}>
            <StepIcon name={span.name} /><span className="span-name">{span.name}</span>
          </button>
        </foreignObject>)}
      </svg>
    </div>
    <div className="graph-controls">
      <button type="button" aria-label="Vừa khung" title="Vừa khung" onClick={() => setZoom(1)}><Icon name="fit" size={16} /></button>
      <button type="button" aria-label="Phóng to" title="Phóng to" disabled={zoom >= 3} onClick={() => setZoom(zoom + 0.5)}><Icon name="add" size={16} /></button>
      <button type="button" aria-label="Thu nhỏ" title="Thu nhỏ" disabled={zoom <= 1} onClick={() => setZoom(zoom - 0.5)}><Icon name="minus" size={16} /></button>
    </div>
  </section>;
}
