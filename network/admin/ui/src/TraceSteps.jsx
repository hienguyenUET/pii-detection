import { useState } from 'react';
import { FixedButton } from './ui.jsx';
import { duration, pretty } from './traceData.js';

const statusText = span => span.status === 'error' ? '⛔ Lỗi / bị chặn' : span.status === 'ok' ? '✓ Thành công' : span.status || 'Không rõ';

export default function TraceSteps({ spans = [], total }) {
  const [view, setView] = useState('step');
  const [selected, setSelected] = useState(0);
  const parents = [];
  const steps = spans.map((span, index) => {
    while (parents.length && (spans[parents.at(-1)].depth || 0) >= (span.depth || 0)) parents.pop();
    const step = { span, parent: parents.at(-1), depth: parents.length };
    parents.push(index);
    return step;
  });
  const end = Math.max(total || 0, ...spans.map(s => (s.start_ms || 0) + (s.duration_ms || 0)), 0.1);
  const current = spans[selected];
  const graphWidth = (Math.max(0, ...steps.map(s => s.depth)) + 1) * 204;
  return <section className="trace-steps panel" aria-label="Các bước xử lý">
    <div className="panel-head"><h3>Các bước xử lý</h3><span className="muted small">{spans.length} span · {duration(total)}</span><span className="spacer" />
      <div className="row" role="group" aria-label="Cách xem các bước">
        {['graph', 'step'].map(mode => <FixedButton key={mode} aria-pressed={view === mode} onClick={() => setView(mode)}>{mode === 'graph' ? 'Graph' : 'Step'}</FixedButton>)}
      </div>
    </div>
    <div className="panel-body">
      {!spans.length ? <p className="muted">Trace này chưa lưu các bước xử lý.</p> : <>
        <p className="muted small">{view === 'graph' ? 'Đường nối thể hiện bước cha → bước con; số thứ tự theo trace đã ghi.' : 'Các bước theo thứ tự trace đã ghi; thanh thời gian tính từ lúc bắt đầu request.'} Bấm một bước để xem chi tiết.</p>
        <div className="trace-steps-scroll">
          <div className={view === 'graph' ? 'span-graph' : 'spans'} style={view === 'graph' ? { width: graphWidth, height: steps.length * 82 } : undefined}>
            {view === 'graph' && <svg width={graphWidth} height={steps.length * 82} aria-hidden="true">
              {steps.map((step, index) => step.parent === undefined ? null : <path key={index} d={`M${steps[step.parent].depth * 204 + 188} ${step.parent * 82 + 36} H${step.depth * 204 - 8} V${index * 82 + 36} H${step.depth * 204 + 8}`} />)}
            </svg>}
            {steps.map(({ span, depth }, index) => {
              const left = Math.max(0, (span.start_ms || 0) / end * 100);
              return <button key={index} type="button" className={`${view === 'graph' ? 'span-node' : 'span-row'} ${span.status === 'error' ? 'error' : ''}`}
                style={view === 'graph' ? { left: depth * 204 + 8, top: index * 82 + 4 } : undefined}
                aria-pressed={selected === index} aria-controls="trace-step-detail" title={`${span.name} · ${statusText(span)}`} onClick={() => setSelected(index)}>
                <span className="span-name" style={view === 'step' ? { paddingLeft: depth * 14 } : undefined}>{index + 1}. {span.name}</span>
                {view === 'step' && <span className="span-track" aria-hidden="true"><i style={{ left: `${left}%`, width: `${Math.max(0, Math.min(Math.max((span.duration_ms || 0) / end * 100, 0.6), 100 - left))}%` }} /></span>}
                <span className="span-ms">{duration(span.duration_ms)}</span>
                <span className="span-status">{statusText(span)}</span>
              </button>;
            })}
          </div>
        </div>
        {current && <section id="trace-step-detail" className="span-info box" aria-label="Chi tiết bước">
          <h4>{selected + 1}. {current.name}</h4>
          <dl className="kv"><dt>Trạng thái</dt><dd>{statusText(current)}</dd><dt>Bắt đầu</dt><dd>+{duration(current.start_ms || 0)}</dd><dt>Thời gian</dt><dd>{duration(current.duration_ms)}</dd></dl>
          {current.error && <p className="error">{current.error}</p>}
          <h4>Thuộc tính</h4><pre className="code">{pretty(current.attributes || {})}</pre>
        </section>}
      </>}
    </div>
  </section>;
}
