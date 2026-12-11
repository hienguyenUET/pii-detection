// Ngăn chi tiết một trace: các bước xử lý (danh sách hoặc graph có zoom: trước / sau / song song), hội thoại kèm lời gọi công cụ, công cụ khai báo,
// so sánh với request trước của cùng người gửi (diff có cấu trúc như claude-tap), phát hiện, header / body.
// Phím j / k: request sau / trước trong danh sách đang xem.
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Alert, Box, Button, Chip, CircularProgress, Dialog, DialogContent, DialogTitle, FormControlLabel, IconButton, Stack, Switch, Tab, Table, TableBody,
  TableCell, TableContainer, TableHead, TableRow, Tabs, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import { AddRounded, CloseRounded, DataObjectRounded, DownloadRounded, KeyboardArrowDownRounded, KeyboardArrowUpRounded,
  FitScreenRounded, OpenInFullRounded, RemoveRounded, TerminalRounded } from '@mui/icons-material';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { api } from './api.js';
import FixedLabel from './FixedLabel.jsx';
import { conversationOf, curlOf, download, formatDuration, methodByPlaceholder, parseJson, prettyBody, readResponse,
  rehypePlaceholders, splitPlaceholders, structuralDiff, toolsOf } from './traces.js';
import { CopyButton, formatTime, MethodChip, numbers, StatusChip, tokenText, typing } from './traceUi.jsx';

// Chữ có placeholder [NHÃN_n] được tô theo phương pháp đã phát hiện ra nó.
function Highlighted({ text, methods }) {
  return splitPlaceholders(text).map((part, index) => part.label
    ? <mark key={index} className={`ph ph--${methods[part.text] || 'other'}`} title={part.label}>{part.text}</mark>
    : part.text);
}

function CodeBlock({ t, text, methods, label }) {
  return <Box className="code-block">
    <Box className="code-block-actions"><CopyButton t={t} text={text} label={label} /></Box>
    <pre><Highlighted text={text} methods={methods} /></pre>
  </Box>;
}

function HeaderTable({ headers }) {
  if (!headers?.length) return <Typography variant="body2" color="text.secondary">—</Typography>;
  return <Box component="dl" className="header-table">
    {headers.map(([name, value], index) => <Box key={index} className="header-row">
      <dt>{name}</dt><dd>{value}</dd>
    </Box>)}
  </Box>;
}

function Section({ title, children, aside }) {
  return <Box component="section" className="trace-section">
    <Box className="trace-section-title"><Typography component="h3">{title}</Typography>{aside}</Box>
    {children}
  </Box>;
}

// Cây span: span có depth d + 1 đứng ngay sau span depth d (tới span kế tiếp có depth <= d) là bước con của nó.
function spanTree(spans) {
  const root = { children: [] };
  const stack = [];
  spans.forEach((span, index) => {
    while (stack.length && stack.at(-1).span.depth >= span.depth) stack.pop();
    const node = { span, index, children: [] };
    (stack.at(-1) || root).children.push(node);
    stack.push(node);
  });
  return root.children;
}

// Các bước cùng cấp xếp thành từng chặng theo thời gian thật: bước bắt đầu trước khi chặng hiện tại kết thúc là chạy
// song song với chặng đó, còn lại mở chặng kế tiếp (chạy sau). Dung sai cho phần làm tròn 0.1 ms của proxy.
const OVERLAP_MS = 0.5;
function stagesOf(nodes) {
  const stages = [];
  let end = -Infinity;
  for (const node of [...nodes].sort((a, b) => a.span.start_ms - b.span.start_ms || a.index - b.index)) {
    const { start_ms: start, duration_ms: duration } = node.span;
    if (stages.length && start < end - OVERLAP_MS) {
      stages.at(-1).push(node);
      end = Math.max(end, start + duration);
    } else {
      stages.push([node]);
      end = start + duration;
    }
  }
  return stages;
}

function SpanStages({ nodes, ...props }) {
  const { t } = props;
  return <ol className="span-stages">
    {stagesOf(nodes).map((stage, index) => <li key={stage[0].index} className="span-stage">
      {index > 0 && <svg className="span-arrow" viewBox="0 0 12 16" aria-hidden="true">
        <path d="M6 0v13M2 9.5 6 14l4-4.5" /></svg>}
      {stage.length > 1
        ? <Box className="span-parallel" role="group" aria-label={t('spanParallel', { count: stage.length })}>
          <span className="span-parallel-label">{t('spanParallel', { count: stage.length })}</span>
          <Box className="span-parallel-nodes">{stage.map(node => <SpanNode key={node.index} node={node} {...props} />)}</Box>
        </Box>
        : <SpanNode node={stage[0]} {...props} />}
    </li>)}
  </ol>;
}

function SpanNode({ node, ...props }) {
  const { t, total, selected, onSelect } = props;
  const { span, index, children } = node;
  const left = Math.min(span.start_ms / total, 1) * 100;
  const width = Math.min(Math.max(span.duration_ms / total * 100, 0.6), 100 - left);
  const aggregated = children.some(child => child.span.attributes?.aggregated);
  return <Box className={['span-node', children.length && 'span-node--group', span.status === 'error' && 'span-node--error'].filter(Boolean).join(' ')}>
    <button type="button" className="span-node-head" aria-pressed={selected === index} onClick={() => onSelect(index)}>
      <span className="span-node-name">{t(`span_${span.name}`)}</span>
      <span className="span-node-time">{formatDuration(span.duration_ms)}</span>
      <span className="span-node-track" aria-hidden="true"><span className="span-node-bar" style={{ left: `${left}%`, width: `${width}%` }} /></span>
    </button>
    {children.length > 0 && <Box className="span-node-children">
      <SpanStages nodes={children} {...props} />
      {aggregated && <Typography variant="caption" color="text.secondary" className="span-note">{t('spanAggregated')}</Typography>}
    </Box>}
  </Box>;
}

// Dạng danh sách: chạy trước ở trên, mũi tên = chạy sau, khung "song song" = chồng thời gian,
// bước con nằm trong bước cha. Vạch nhỏ dưới mỗi bước là vị trí của nó trên toàn bộ thời gian request.
function SpanList({ t, tree, total, selected, onSelect }) {
  return <Box className="span-graph" role="group" aria-label={t('spans')}>
    <SpanStages nodes={tree} t={t} total={total} selected={selected} onSelect={onSelect} />
  </Box>;
}

// Dạng graph: cùng cây và cùng cách chia chặng như danh sách nhưng xếp từ trái sang phải, bước con nằm trong khung
// của bước cha. Toạ độ tính theo px của canvas (zoom = 1).
const FLOW = { nodeW: 176, nodeH: 50, pad: 12, gapX: 40, gapY: 10, parallelPad: 8, parallelLabel: 18, margin: 16 };

function flowSize(node) {
  if (!node.children.length) return { node, w: FLOW.nodeW, h: FLOW.nodeH };
  const inner = flowStages(node.children);
  return { node, inner, w: Math.max(FLOW.nodeW, inner.w + 2 * FLOW.pad), h: FLOW.nodeH + inner.h + FLOW.pad };
}

function flowStages(nodes) {
  const stages = stagesOf(nodes).map(stage => {
    const items = stage.map(flowSize);
    if (items.length === 1) return { items, w: items[0].w, h: items[0].h };
    const h = items.reduce((sum, item) => sum + item.h, 0) + FLOW.gapY * (items.length - 1);
    return { items, parallel: true, w: Math.max(...items.map(item => item.w)) + 2 * FLOW.parallelPad,
      h: h + FLOW.parallelLabel + 2 * FLOW.parallelPad };
  });
  return { stages, w: stages.reduce((sum, stage) => sum + stage.w, 0) + FLOW.gapX * Math.max(stages.length - 1, 0),
    h: Math.max(0, ...stages.map(stage => stage.h)) };
}

function flowPlace(sized, x, y, out) {
  out.nodes.push({ ...sized, x, y });
  if (sized.inner) flowPlaceStages(sized.inner, x + (sized.w - sized.inner.w) / 2, y + FLOW.nodeH, out);
}

// Các chặng cùng cấp căn giữa theo một đường ngang, mũi tên nối chặng trước với chặng sau trên đường đó.
function flowPlaceStages(inner, x, y, out) {
  const mid = y + inner.h / 2;
  inner.stages.forEach((stage, index) => {
    if (index > 0) out.edges.push({ x1: x - FLOW.gapX, x2: x, y: mid });
    const top = mid - stage.h / 2;
    if (!stage.parallel) flowPlace(stage.items[0], x, top, out);
    else {
      out.boxes.push({ x, y: top, w: stage.w, h: stage.h, count: stage.items.length });
      let itemY = top + FLOW.parallelLabel + FLOW.parallelPad;
      for (const item of stage.items) {
        flowPlace(item, x + (stage.w - item.w) / 2, itemY, out);
        itemY += item.h + FLOW.gapY;
      }
    }
    x += stage.w + FLOW.gapX;
  });
}

function flowLayout(tree) {
  const out = { nodes: [], edges: [], boxes: [] };
  const inner = flowStages(tree);
  flowPlaceStages(inner, FLOW.margin, FLOW.margin, out);
  return { ...out, w: inner.w + 2 * FLOW.margin, h: inner.h + 2 * FLOW.margin };
}

const ZOOM_MIN = 0.1;
const ZOOM_MAX = 3;
const ZOOM_STEP = 1.25;
const clampZoom = k => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, k));

// Graph có zoom: nút +/−, Ctrl/⌘ + cuộn (hoặc chụm 2 ngón trên trackpad), phím + − 0 và mũi tên; kéo để di chuyển.
// Luôn mở ở 100% (chữ cỡ thật) và căn giữa khung; "Vừa khung" mới thu cả graph vào khung.
// Trong cửa sổ phóng to (expanded) cuộn chuột thường cũng zoom; ở cột bên, cuộn thường vẫn cuộn trang.
function SpanFlow({ t, tree, total, selected, onSelect, expanded, onExpand }) {
  const layout = useMemo(() => flowLayout(tree), [tree]);
  const viewport = useRef(null);
  const [view, setView] = useState({ k: 1, x: 0, y: 0 });
  const touched = useRef(false);
  const drag = useRef(null);
  const [dragging, setDragging] = useState(false);
  const arrow = `span-flow-arrow-${useId().replace(/:/g, '')}`;

  // Đặt graph ở mức zoom k, tâm graph trùng tâm khung (graph to hơn khung thì tràn đều hai bên).
  const place = k => {
    const box = viewport.current;
    if (!box) return;
    setView({ k, x: (box.clientWidth - layout.w * k) / 2, y: (box.clientHeight - layout.h * k) / 2 });
  };
  const home = () => { touched.current = false; place(1); };
  const fit = () => {
    const box = viewport.current;
    if (!box) return;
    touched.current = true;
    place(clampZoom(Math.min(box.clientWidth / layout.w, box.clientHeight / layout.h, 1)));
  };
  const homeRef = useRef(home);
  homeRef.current = home;

  useLayoutEffect(() => { homeRef.current(); }, [layout]);

  useEffect(() => {
    const box = viewport.current;
    const observer = new ResizeObserver(() => { if (!touched.current) homeRef.current(); });
    observer.observe(box);
    const onWheel = event => {
      if (!expanded && !event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      const rect = box.getBoundingClientRect();
      // Chụm trackpad = ctrlKey với delta nhỏ; con lăn chuột cho delta ~100 mỗi nấc (Firefox tính theo dòng).
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : 1);
      const step = event.ctrlKey ? Math.max(-25, Math.min(25, delta)) * 0.01 : Math.max(-100, Math.min(100, delta)) * 0.002;
      zoomAt(Math.exp(-step), event.clientX - rect.left, event.clientY - rect.top);
    };
    box.addEventListener('wheel', onWheel, { passive: false });
    return () => { observer.disconnect(); box.removeEventListener('wheel', onWheel); };
  }, [expanded]);

  function zoomAt(factor, px, py) {
    touched.current = true;
    setView(({ k, x, y }) => {
      const next = clampZoom(k * factor);
      return { k: next, x: px - (px - x) * next / k, y: py - (py - y) * next / k };
    });
  }
  const zoomCenter = factor => {
    const box = viewport.current;
    zoomAt(factor, box.clientWidth / 2, box.clientHeight / 2);
  };
  const pan = (dx, dy) => {
    touched.current = true;
    setView(({ k, x, y }) => ({ k, x: x + dx, y: y + dy }));
  };

  const onPointerDown = event => {
    if (event.button !== 0 || event.target.closest('button')) return;
    drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY };
    event.currentTarget.setPointerCapture(event.pointerId);
    setDragging(true);
  };
  const onPointerMove = event => {
    const start = drag.current;
    if (!start || start.id !== event.pointerId) return;
    pan(event.clientX - start.x, event.clientY - start.y);
    drag.current = { ...start, x: event.clientX, y: event.clientY };
  };
  const onPointerUp = event => {
    if (drag.current?.id !== event.pointerId) return;
    drag.current = null;
    setDragging(false);
  };
  const onKeyDown = event => {
    if (event.target !== event.currentTarget || event.ctrlKey || event.metaKey || event.altKey) return;
    const actions = {
      '+': () => zoomCenter(ZOOM_STEP), '=': () => zoomCenter(ZOOM_STEP), '-': () => zoomCenter(1 / ZOOM_STEP),
      '0': home,
      ArrowLeft: () => pan(40, 0), ArrowRight: () => pan(-40, 0), ArrowUp: () => pan(0, 40), ArrowDown: () => pan(0, -40),
    };
    if (!actions[event.key]) return;
    event.preventDefault();
    actions[event.key]();
  };

  const aggregated = layout.nodes.some(({ node }) => node.span.attributes?.aggregated);
  return <Box className={`span-flow${expanded ? ' span-flow--expanded' : ''}`}>
    <Box ref={viewport} className={`span-flow-viewport${dragging ? ' is-dragging' : ''}`} tabIndex={0} role="group"
      aria-label={`${t('spans')} · ${t('spanFlowHint')}`} onPointerDown={onPointerDown} onPointerMove={onPointerMove}
      onPointerUp={onPointerUp} onPointerCancel={onPointerUp} onKeyDown={onKeyDown}>
      <Box className="span-flow-canvas" style={{ width: layout.w, height: layout.h,
        transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` }}>
        <svg className="span-flow-edges" width={layout.w} height={layout.h} aria-hidden="true">
          <defs><marker id={arrow} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M1 1 9 5 1 9" /></marker></defs>
          {layout.boxes.map((box, index) => <rect key={index} className="span-flow-parallel" x={box.x} y={box.y}
            width={box.w} height={box.h} rx="12" />)}
          {layout.edges.map((edge, index) => <path key={index} d={`M${edge.x1 + 3} ${edge.y}H${edge.x2 - 3}`}
            markerEnd={`url(#${arrow})`} />)}
        </svg>
        {layout.boxes.map((box, index) => <span key={index} className="span-parallel-label span-flow-parallel-label"
          style={{ left: box.x + FLOW.parallelPad, top: box.y + 4 }}>{t('spanParallel', { count: box.count })}</span>)}
        {layout.nodes.map(({ node, x, y, w, h }) => {
          const { span, index, children } = node;
          const left = Math.min(span.start_ms / total, 1) * 100;
          const width = Math.min(Math.max(span.duration_ms / total * 100, 0.6), 100 - left);
          return <Box key={index} className={['span-node', 'span-flow-node', children.length && 'span-node--group',
            span.status === 'error' && 'span-node--error'].filter(Boolean).join(' ')} style={{ left: x, top: y, width: w, height: h }}>
            <button type="button" className="span-node-head" aria-pressed={selected === index} onClick={() => onSelect(index)}
              title={`${t(`span_${span.name}`)} · ${formatDuration(span.duration_ms)}`}>
              <span className="span-node-name">{t(`span_${span.name}`)}</span>
              <span className="span-node-time">{formatDuration(span.duration_ms)}</span>
              <span className="span-node-track" aria-hidden="true"><span className="span-node-bar" style={{ left: `${left}%`, width: `${width}%` }} /></span>
            </button>
          </Box>;
        })}
      </Box>
      <Box className="span-flow-toolbar" onPointerDown={event => event.stopPropagation()}>
        <Tooltip title={t('zoomOut')}><IconButton size="small" aria-label={t('zoomOut')} onClick={() => zoomCenter(1 / ZOOM_STEP)}
          disabled={view.k <= ZOOM_MIN}><RemoveRounded fontSize="small" /></IconButton></Tooltip>
        <Tooltip title={t('zoomReset')}><Button size="small" className="span-flow-zoom" onClick={home}>
          <FixedLabel texts={[`${ZOOM_MAX * 100}%`]}>{Math.round(view.k * 100)}%</FixedLabel></Button></Tooltip>
        <Tooltip title={t('zoomIn')}><IconButton size="small" aria-label={t('zoomIn')} onClick={() => zoomCenter(ZOOM_STEP)}
          disabled={view.k >= ZOOM_MAX}><AddRounded fontSize="small" /></IconButton></Tooltip>
        <Tooltip title={t('zoomFit')}><IconButton size="small" aria-label={t('zoomFit')}
          onClick={fit}><FitScreenRounded fontSize="small" /></IconButton></Tooltip>
        {onExpand && <Tooltip title={t('spanExpand')}><IconButton size="small" aria-label={t('spanExpand')} onClick={onExpand}>
          <OpenInFullRounded fontSize="small" /></IconButton></Tooltip>}
      </Box>
    </Box>
    <Typography variant="caption" color="text.secondary" className="span-note">
      {expanded ? t('spanFlowHintExpanded') : t('spanFlowHint')}{aggregated && ` ${t('spanAggregated')}`}
    </Typography>
  </Box>;
}

function SpanAttributes({ span }) {
  return <>
    {span.error && <Alert severity="error" sx={{ mb: 1 }}>{span.error}</Alert>}
    <pre className="span-attributes">{JSON.stringify({ start_ms: span.start_ms, duration_ms: span.duration_ms,
      ...span.attributes }, null, 2)}</pre>
  </>;
}

const SPAN_VIEWS = ['list', 'graph'];
const SPAN_VIEW_KEY = 'traceSpanView';

function savedSpanView() {
  try {
    const view = localStorage.getItem(SPAN_VIEW_KEY);
    return SPAN_VIEWS.includes(view) ? view : 'list';
  } catch {
    return 'list';
  }
}

// Các bước xử lý của request: chọn xem dạng danh sách hoặc graph (có zoom và cửa sổ phóng to).
function SpanBreakdown({ t, spans, selected, onSelect }) {
  const [view, setView] = useState(savedSpanView);
  const [expanded, setExpanded] = useState(false);
  const tree = useMemo(() => spanTree(spans), [spans]);
  const total = Math.max(spans[0]?.duration_ms || 0, 0.1);
  const choose = (event, next) => {
    if (!next) return;
    setView(next);
    try { localStorage.setItem(SPAN_VIEW_KEY, next); } catch { /* trình duyệt chặn lưu: chỉ đổi trong phiên này */ }
  };
  const props = { t, tree, total, selected, onSelect };
  const span = spans[selected];
  return <Section title={t('spans')} aside={<ToggleButtonGroup size="small" exclusive value={view} onChange={choose}
    aria-label={t('spanView')}>
    {SPAN_VIEWS.map(option => <ToggleButton key={option} value={option}>
      <FixedLabel keys={[`spanView_${option}`]}>{t(`spanView_${option}`)}</FixedLabel></ToggleButton>)}
  </ToggleButtonGroup>}>
    {view === 'list' ? <SpanList {...props} /> : <SpanFlow {...props} onExpand={() => setExpanded(true)} />}
    <Dialog open={expanded && view === 'graph'} onClose={() => setExpanded(false)} fullWidth maxWidth="xl"
      slotProps={{ paper: { className: 'span-flow-dialog' } }}>
      <DialogTitle className="span-flow-dialog-title">{t('spans')}
        <IconButton aria-label={t('closeTrace')} onClick={() => setExpanded(false)}><CloseRounded /></IconButton>
      </DialogTitle>
      <DialogContent className="span-flow-dialog-body">
        <SpanFlow {...props} expanded />
        {span && <Box className="span-flow-dialog-attributes">
          <Typography className="span-flow-dialog-attributes-title">{`${t('attributes')} · ${t(`span_${span.name}`)}`}</Typography>
          <SpanAttributes span={span} />
        </Box>}
      </DialogContent>
    </Dialog>
  </Section>;
}

function ToolBlock({ t, kind, name, text, error, methods }) {
  return <Box className={`tool-block tool-block--${kind}${error ? ' tool-block--error' : ''}`}>
    <Typography className="tool-block-title">
      {t(kind === 'tool_call' ? 'toolCallLabel' : 'toolResultLabel')}{name && <> · <code>{name}</code></>}
      {error && <Chip size="small" color="error" label={t('toolError')} sx={{ ml: 1 }} />}
    </Typography>
    {text && <pre><Highlighted text={text} methods={methods} /></pre>}
  </Box>;
}

// Markdown của model: không chạy HTML, không tải ảnh từ ngoài (chỉ hiện chữ alt), link mở tab mới; placeholder vẫn được tô.
function TraceMarkdown({ text, methods }) {
  return <Box className="markdown turn-markdown"><ReactMarkdown skipHtml remarkPlugins={[remarkGfm]}
    rehypePlugins={[[rehypePlaceholders, { methods }]]} components={{
      a: ({ node, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" />,
      img: ({ alt }) => alt ? <span>{alt}</span> : null,
    }}>{text}</ReactMarkdown></Box>;
}

const VIEWS = ['plain', 'markdown', 'json'];
const VIEW_KEY = 'traceConversationView';

function savedView() {
  try {
    const view = localStorage.getItem(VIEW_KEY);
    return VIEWS.includes(view) ? view : 'plain';
  } catch {
    return 'plain';
  }
}

// Câu trả lời ở dạng JSON: body JSON của provider, hoặc phần ghép lại từ luồng SSE.
function responseJson(response) {
  if (response.kind === 'json') return response.json;
  const result = { content: response.answer };
  if (response.thinking) result.thinking = response.thinking;
  if (response.toolCalls.length) result.tool_calls = response.toolCalls.map(call => ({ name: call.name, arguments: parseJson(call.arguments) ?? call.arguments }));
  if (response.usage) result.usage = response.usage;
  if (response.error) result.error = response.error;
  return result;
}

function Conversation({ t, trace, response, methods }) {
  const [view, setView] = useState(savedView);
  const turns = conversationOf(parseJson(trace.request?.body));
  if (!turns.length && !response.answer && !response.toolCalls.length) {
    return <Alert severity="info">{t(trace.request?.body_truncated ? 'truncated' : 'noConversation')}</Alert>;
  }
  const choose = (event, next) => {
    if (!next) return;
    setView(next);
    try { localStorage.setItem(VIEW_KEY, next); } catch { /* trình duyệt chặn lưu: chỉ đổi trong phiên này */ }
  };
  const roleName = role => ({ user: t('you'), assistant: t('assistant'), system: t('system'), tool: t('toolRole') }[role] || role);
  const text = (value, key) => view === 'markdown' ? <TraceMarkdown key={key} text={value} methods={methods} />
    : <Box key={key} className="turn-text"><Highlighted text={value} methods={methods} /></Box>;
  const json = value => <CodeBlock t={t} text={JSON.stringify(value, null, 2)} methods={methods} />;
  return <Stack spacing={1.5}>
    <Box className="conversation-head">
      <ToggleButtonGroup size="small" exclusive value={view} onChange={choose} aria-label={t('conversationView')}>
        {VIEWS.map(option => <ToggleButton key={option} value={option}>
          <FixedLabel keys={[`view_${option}`]}>{t(`view_${option}`)}</FixedLabel></ToggleButton>)}
      </ToggleButtonGroup>
    </Box>
    {turns.map((turn, index) => <Box key={index} className={`turn turn--${turn.role}`}>
      <Typography className="turn-role">{roleName(turn.role)}</Typography>
      {view === 'json' ? json(turn.raw) : turn.parts.map((part, partIndex) => part.kind === 'text'
        ? text(part.text, partIndex)
        : part.kind === 'file' ? <Chip key={partIndex} size="small" variant="outlined" label={`${t('fileBlock')} · ${part.text}`} />
          : part.kind === 'thinking' ? <Chip key={partIndex} size="small" variant="outlined" label={t('thinkingBlock')} />
            : part.kind === 'tool_call' || part.kind === 'tool_result'
              ? <ToolBlock key={partIndex} t={t} {...part} kind={part.kind} methods={methods} />
              : <pre key={partIndex} className="turn-other">{part.text}</pre>)}
    </Box>)}
    {(response.answer || response.error || response.toolCalls.length > 0) && <Box className="turn turn--assistant turn--response">
      <Typography className="turn-role">{t('assistant')} · {t('tabResponse')}</Typography>
      {view === 'json' ? json(responseJson(response)) : <>
        {response.thinking && <details className="turn-thinking"><summary>{t('thinkingBlock')}</summary>
          {view === 'markdown' ? <TraceMarkdown text={response.thinking} methods={methods} /> : response.thinking}</details>}
        {response.answer && text(response.answer)}
        {response.toolCalls.map((call, index) => <ToolBlock key={index} t={t} kind="tool_call" name={call.name}
          text={call.arguments} methods={methods} />)}
        {response.error && <Alert severity="error">{response.error}</Alert>}
      </>}
    </Box>}
  </Stack>;
}

function ToolsTab({ t, tools, methods }) {
  if (!tools.length) return <Alert severity="info">{t('noTools')}</Alert>;
  return <Stack spacing={1}>
    <Typography variant="body2" color="text.secondary">{t('toolsIntro', { count: tools.length })}</Typography>
    {tools.map((tool, index) => <details key={`${tool.name}-${index}`} className="tool-card">
      <summary>
        <code className="tool-name">{tool.name}</code>
        {tool.type && <Chip size="small" variant="outlined" label={t('toolBuiltin')} />}
        <span className="tool-summary">{tool.description.split('\n')[0]}</span>
      </summary>
      <Stack spacing={1.5} className="tool-card-body">
        {tool.description && <Typography variant="body2" className="tool-description">{tool.description}</Typography>}
        {tool.schema ? <Section title={t('toolSchema')}><CodeBlock t={t} text={JSON.stringify(tool.schema, null, 2)} methods={methods} /></Section>
          : <Typography variant="body2" color="text.secondary">{t('toolNoSchema')}</Typography>}
      </Stack>
    </details>)}
  </Stack>;
}

function DiffText({ parts, methods }) {
  return <pre className="diff-text">{parts.map((part, index) => part.type === 'same'
    ? <Highlighted key={index} text={part.text} methods={methods} />
    : <span key={index} className={`diff-${part.type}`}><Highlighted text={part.text} methods={methods} /></span>)}</pre>;
}

const shortJson = value => value === undefined ? '—' : JSON.stringify(value);

// So sánh với request trước của cùng người gửi tới cùng path: tham số, system prompt, tin nhắn, công cụ.
function DiffTab({ t, trace, methods, onNavigate, onExpired }) {
  const [previous, setPrevious] = useState(null);
  const [error, setError] = useState('');
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;
  useEffect(() => {
    setPrevious(null);
    setError('');
    if (!trace.previous_id) return undefined;
    const request = new AbortController();
    api(`/traces/${trace.previous_id}`, { signal: request.signal }).then(data => setPrevious(data.trace)).catch(failure => {
      if (failure.name === 'AbortError') return;
      if (failure.message === 'signInRequired') onExpiredRef.current();
      else setError(failure.message);
    });
    return () => request.abort();
  }, [trace.previous_id]);
  const diff = useMemo(() => {
    const before = parseJson(previous?.request?.body);
    const after = parseJson(trace.request?.body);
    return before && after ? structuralDiff(before, after) : null;
  }, [previous, trace]);
  if (!trace.previous_id) return <Alert severity="info">{t('noPrevious')}</Alert>;
  if (error) return <Alert severity="error">{t(error)}</Alert>;
  if (!previous) return <Box className="directory-loading"><CircularProgress size={24} aria-label={t('load')} /></Box>;
  const roleName = role => ({ user: t('you'), assistant: t('assistant'), tool: t('toolRole') }[role] || role);
  const { full } = numbers();
  return <Stack spacing={2.5}>
    <Alert severity="info" variant="outlined" action={<Button color="inherit" size="small" onClick={() => onNavigate(previous.id)}>
      <FixedLabel keys={['openPrevious']}>{t('openPrevious')}</FixedLabel></Button>}>
      {t('diffAgainst', { id: previous.id, time: formatTime(previous.ts, true) })}
    </Alert>
    {!diff ? <Alert severity="warning">{t('diffUnavailable')}</Alert> : <>
      <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
        <Chip size="small" label={t('diffMessageCount', { before: diff.messages.before, after: diff.messages.after })} />
        <Chip size="small" label={t('diffParamCount', { count: diff.params.length })} />
        <Chip size="small" color={diff.system.changed ? 'warning' : 'default'} label={t(diff.system.changed ? 'diffSystemChanged' : 'diffSystemSame')} />
        <Chip size="small" label={t('diffToolCount', { count: diff.tools.total })} />
        {[previous, trace].every(item => item.input_tokens != null) && <Chip size="small"
          label={t('diffInputTokens', { before: full.format(previous.input_tokens), after: full.format(trace.input_tokens) })} />}
      </Stack>
      {diff.params.length > 0 && <Section title={t('diffParams')}>
        <TableContainer className="findings"><Table size="small">
          <TableHead><TableRow><TableCell>{t('diffKey')}</TableCell><TableCell>{t('diffBefore')}</TableCell>
            <TableCell>{t('diffAfter')}</TableCell></TableRow></TableHead>
          <TableBody>{diff.params.map(param => <TableRow key={param.key}>
            <TableCell><code>{param.key}</code></TableCell>
            <TableCell><code className="diff-del">{shortJson(param.before)}</code></TableCell>
            <TableCell><code className="diff-add">{shortJson(param.after)}</code></TableCell>
          </TableRow>)}</TableBody>
        </Table></TableContainer>
      </Section>}
      {diff.system.changed && <Section title={t('system')}><DiffText parts={diff.system.parts} methods={methods} /></Section>}
      <Section title={t('diffMessages')}>
        <Stack spacing={1}>
          {diff.messages.prefix > 0 && <Typography variant="body2" className="diff-common">{t('diffCommon', { count: diff.messages.prefix })}</Typography>}
          {diff.messages.changes.map((change, index) => <Box key={index} className={`diff-card diff-card--${change.type}`}>
            <Typography className="diff-card-title">
              <span className={`diff-badge diff-badge--${change.type}`}>{t(`diff_${change.type}`)}</span>
              #{change.index + 1} · {roleName(change.role)}
            </Typography>
            {change.type === 'changed' ? <DiffText parts={change.parts} methods={methods} />
              : <pre className="diff-text"><Highlighted text={change.text} methods={methods} /></pre>}
          </Box>)}
          {!diff.messages.changes.length && <Typography variant="body2" color="text.secondary">{t('diffNoMessages')}</Typography>}
          {diff.messages.suffix > 0 && <Typography variant="body2" className="diff-common">{t('diffCommonEnd', { count: diff.messages.suffix })}</Typography>}
        </Stack>
      </Section>
      <Section title={t('tabTools')}>
        {['added', 'removed', 'changed'].some(key => diff.tools[key].length) ? <Stack spacing={0.75}>
          {['added', 'removed', 'changed'].filter(key => diff.tools[key].length).map(key => <Box key={key} className="diff-tools">
            <span className={`diff-badge diff-badge--${key}`}>{t(`diff_${key}`)}</span>
            {diff.tools[key].map(name => <code key={name}>{name}</code>)}
          </Box>)}
        </Stack> : <Typography variant="body2" color="text.secondary">{t('diffToolsSame', { count: diff.tools.total })}</Typography>}
      </Section>
    </>}
  </Stack>;
}

function Detections({ t, trace }) {
  const findings = trace.findings || [];
  const policy = trace.policy;
  const labels = list => list?.length ? list.join(', ') : t('none');
  return <Stack spacing={2}>
    {findings.length ? <TableContainer className="findings">
      <Table size="small" aria-label={t('tabDetections')}>
        <TableHead><TableRow>
          <TableCell>{t('placeholder')}</TableCell><TableCell>{t('colLabel')}</TableCell>
          <TableCell>{t('colMethod')}</TableCell><TableCell>{t('rule')}</TableCell>
          <TableCell>{t('findingAction')}</TableCell><TableCell align="right">{t('count')}</TableCell>
          <TableCell>{t('location')}</TableCell>
        </TableRow></TableHead>
        <TableBody>{findings.map((finding, index) => {
          const action = finding.blocked ? 'blocked' : finding.action;
          return <TableRow key={index}>
            <TableCell>{finding.placeholder
              ? <mark className={`ph ph--${finding.method}`}>{finding.placeholder}</mark>
              : <Typography variant="body2" color="text.secondary">{t('sentAsIs')}</Typography>}</TableCell>
            <TableCell><code>{finding.label}</code></TableCell>
            <TableCell><MethodChip t={t} method={finding.method} /></TableCell>
            <TableCell><code>{finding.rule}</code>{finding.record &&
              <Typography variant="caption" color="text.secondary" component="div">{t('record')}: {finding.record}</Typography>}</TableCell>
            <TableCell><Chip size="small" label={t(`finding_${action}`)}
              color={action === 'blocked' ? 'error' : action === 'allowed' ? 'warning' : 'default'} /></TableCell>
            <TableCell align="right">{finding.count}</TableCell>
            <TableCell className="finding-fields">{finding.fields.map(field => <code key={field}>{field}</code>)}</TableCell>
          </TableRow>;
        })}</TableBody>
      </Table>
    </TableContainer> : <Alert severity="success">{t('noFindings')}</Alert>}
    <Alert severity="info" variant="outlined">{t('nerPending')}</Alert>
    {policy && <Section title={`${t('policyApplied')} · ${trace.department || '—'}${policy.version ? ` · v${policy.version}` : ''}`}>
      <Box component="dl" className="header-table header-table--plain">
        <Box className="header-row"><dt>{t('allowLabels')}</dt><dd>{labels(policy.allow_labels)}</dd></Box>
        <Box className="header-row"><dt>{t('blockLabels')}</dt><dd>{labels(policy.block_labels)}</dd></Box>
        <Box className="header-row"><dt>{t('unscannedPolicy')}</dt>
          <dd>{t(policy.allow_unscanned_files ? 'filesAllowed' : 'filesBlocked')} · {t('unscannedCount', { count: trace.unscanned_files || 0 })}</dd></Box>
      </Box>
    </Section>}
  </Stack>;
}

function RequestTab({ t, trace, methods }) {
  const request = trace.request || {};
  const body = request.body == null ? null : prettyBody(request.body);
  return <Stack spacing={2.5}>
    <Section title={t('clientHeaders')} aside={<code className="trace-url">{request.method} {request.url}</code>}>
      <HeaderTable headers={request.headers} />
    </Section>
    <Section title={t('upstreamHeaders')} aside={request.upstream_url && <code className="trace-url">{request.upstream_url}</code>}>
      {request.upstream_url ? <HeaderTable headers={request.upstream_headers} />
        : <Typography variant="body2" color="text.secondary">{t('noUpstream')}</Typography>}
    </Section>
    <Section title={t('requestBody')}>
      {request.body_note === 'unsent' && <Alert severity="warning" sx={{ mb: 1 }}>{t('bodyUnsent')}</Alert>}
      {request.body_truncated && <Alert severity="info" sx={{ mb: 1 }}>{t('truncated')}</Alert>}
      {body == null ? <Typography variant="body2" color="text.secondary">{t('bodyNone')}</Typography>
        : <CodeBlock t={t} text={body} methods={methods} />}
    </Section>
  </Stack>;
}

function ResponseTab({ t, trace, response, methods }) {
  const [raw, setRaw] = useState(false);
  const data = trace.response;
  if (!data) return <Alert severity="info">{t('bodyNone')}</Alert>;
  return <Stack spacing={2.5}>
    <Section title={t('responseHeaders')} aside={<code className="trace-url">{data.status_line}</code>}>
      <HeaderTable headers={data.headers} />
    </Section>
    <Section title={response.kind === 'sse' ? t('events', { count: response.events.length }) : t('responseBody')}
      aside={response.kind === 'sse' && <FormControlLabel control={<Switch size="small" checked={raw}
        onChange={event => setRaw(event.target.checked)} />} label={t('rawView')} />}>
      {data.truncated && <Alert severity="info" sx={{ mb: 1 }}>{t('truncated')}</Alert>}
      {response.kind === 'sse' && !raw ? <Box className="sse-events">
        {response.events.map((event, index) => <details key={index} className="sse-event">
          <summary><code>{event.event}</code><span>#{index}</span></summary>
          <pre><Highlighted text={typeof event.data === 'string' ? event.data : JSON.stringify(event.data, null, 2)} methods={methods} /></pre>
        </details>)}
      </Box> : <CodeBlock t={t} text={response.kind === 'json' ? JSON.stringify(response.json, null, 2) : data.body || ''} methods={methods} />}
    </Section>
  </Stack>;
}

// position: { index, total } trong danh sách đang xem (null nếu request này không nằm trong danh sách).
export default function TraceDetail({ t, id, position, onStep, onNavigate, onClose, onExpired }) {
  const [trace, setTrace] = useState(null);
  const [error, setError] = useState('');
  const [tab, setTab] = useState('conversation');
  const [span, setSpan] = useState(0);
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;
  const onStepRef = useRef(onStep);
  onStepRef.current = onStep;
  useEffect(() => {
    const request = new AbortController();
    setTrace(null);
    setError('');
    setSpan(0);
    api(`/traces/${id}`, { signal: request.signal }).then(data => setTrace(data.trace)).catch(failure => {
      if (failure.name === 'AbortError') return;
      if (failure.message === 'signInRequired') onExpiredRef.current();
      else setError(failure.message);
    });
    return () => request.abort();
  }, [id]);
  useEffect(() => {
    function onKey(event) {
      if (typing(event)) return;
      if (event.key === 'j') { event.preventDefault(); onStepRef.current(1); }
      if (event.key === 'k') { event.preventDefault(); onStepRef.current(-1); }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  const response = useMemo(() => readResponse(trace?.response), [trace]);
  const methods = useMemo(() => methodByPlaceholder(trace?.findings), [trace]);
  const tools = useMemo(() => toolsOf(parseJson(trace?.request?.body)), [trace]);
  const selectedSpan = trace?.spans?.[span];
  const tabLabel = (key, count) => <span><FixedLabel keys={[key]}>{t(key)}</FixedLabel>
    {count ? <b className="tab-count">{count}</b> : null}</span>;
  const { full } = numbers();
  const cache = trace && (trace.cache_read_tokens || trace.cache_write_tokens)
    ? t('cacheValue', { read: full.format(trace.cache_read_tokens || 0), write: full.format(trace.cache_write_tokens || 0) }) : null;
  const meta = trace && [
    [t('colTime'), formatTime(trace.ts, true)],
    [t('colDuration'), formatDuration(trace.duration_ms)],
    [t('filterSource'), trace.source && t(`source_${trace.source}`)],
    [t('fullName'), trace.user],
    [t('username'), trace.username],
    [t('department'), trace.department],
    [t('device'), trace.device_id],
    [t('provider'), trace.provider],
    [t('model'), trace.model],
    [t('tokens'), tokenText(t, trace.input_tokens ?? response.usage?.input, trace.output_tokens ?? response.usage?.output)],
    [t('cache'), cache],
  ].filter(([, value]) => value);
  const step = (delta, label, key, Icon) => {
    const disabled = !position || position.index + delta < 0 || position.index + delta >= position.total;
    const title = `${t(label)} (${key})`;
    return <Tooltip title={title}><span><IconButton size="small" aria-label={title} disabled={disabled}
      onClick={() => onStep(delta)}><Icon fontSize="small" /></IconButton></span></Tooltip>;
  };
  return <Box className="trace-detail">
    <Box className="trace-detail-header">
      <Box sx={{ minWidth: 0 }}>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 0.75 }}>
          {trace && <StatusChip t={t} row={trace} separator=" · " />}
          <Typography component="h2" className="trace-detail-title" noWrap>
            {trace ? `${trace.method} ${trace.path}` : t('traceDetail')}
          </Typography>
        </Stack>
        <Stack direction="row" spacing={0.5} sx={{ alignItems: 'center', mt: 0.5 }}>
          <Typography variant="body2" color="text.secondary"><code>{id}</code></Typography>
          <CopyButton t={t} text={id} label={t('copyId')} />
        </Stack>
      </Box>
      <Stack direction="row" spacing={0.25} sx={{ alignItems: 'center', flexShrink: 0 }}>
        {position && <Typography variant="body2" color="text.secondary" className="num" sx={{ mr: 0.5 }}>
          {position.index + 1} / {position.total}</Typography>}
        {step(-1, 'prevTrace', 'k', KeyboardArrowUpRounded)}
        {step(1, 'nextTrace', 'j', KeyboardArrowDownRounded)}
        {trace && <>
          <CopyButton t={t} text={() => curlOf(trace)} label={t('copyCurl')} icon={<TerminalRounded fontSize="inherit" />} />
          {trace.request?.body != null && <CopyButton t={t} text={() => prettyBody(trace.request.body)} label={t('copyBody')}
            icon={<DataObjectRounded fontSize="inherit" />} />}
          <Tooltip title={t('downloadTrace')}><IconButton size="small" aria-label={t('downloadTrace')}
            onClick={() => download(`trace-${trace.id}.json`, JSON.stringify(trace, null, 2))}><DownloadRounded fontSize="inherit" /></IconButton></Tooltip>
        </>}
        <Tooltip title={t('closeTrace')}><IconButton aria-label={t('closeTrace')} onClick={onClose}><CloseRounded /></IconButton></Tooltip>
      </Stack>
    </Box>
    {error && <Alert severity="error" sx={{ m: 2 }}>{t(error)}</Alert>}
    {!trace && !error && <Box className="directory-loading"><CircularProgress size={24} aria-label={t('load')} /></Box>}
    {trace && <Box className="trace-detail-body">
      <Box component="aside" className="trace-aside">
        <Box component="dl" className="trace-meta">
          {meta.map(([name, value]) => <Box key={name}><dt>{name}</dt><dd>{value}</dd></Box>)}
        </Box>
        {trace.reason && <Alert severity={trace.action === 'rejected' ? 'error' : 'warning'}>{trace.reason}</Alert>}
        <SpanBreakdown t={t} spans={trace.spans || []} selected={span} onSelect={setSpan} />
        {selectedSpan && <Section title={`${t('attributes')} · ${t(`span_${selectedSpan.name}`)}`}>
          <SpanAttributes span={selectedSpan} />
        </Section>}
        <Typography variant="caption" color="text.secondary" className="kbd-hint">{t('keyboardHint')}</Typography>
      </Box>
      <Box className="trace-main">
        <Tabs value={tab} onChange={(event, value) => setTab(value)} variant="scrollable" allowScrollButtonsMobile
          aria-label={t('traceDetail')} className="trace-tabs">
          <Tab value="conversation" label={tabLabel('tabConversation')} />
          <Tab value="diff" label={tabLabel('tabDiff')} />
          <Tab value="tools" label={tabLabel('tabTools', tools.length)} />
          <Tab value="detections" label={tabLabel('tabDetections', trace.findings?.length)} />
          <Tab value="request" label={tabLabel('tabRequest')} />
          <Tab value="response" label={tabLabel('tabResponse')} />
        </Tabs>
        <Box className="trace-tab-panel" role="tabpanel">
          {tab === 'conversation' && <Conversation {...{ t, trace, response, methods }} />}
          {tab === 'diff' && <DiffTab {...{ t, trace, methods, onNavigate, onExpired }} />}
          {tab === 'tools' && <ToolsTab t={t} tools={tools} methods={methods} />}
          {tab === 'detections' && <Detections t={t} trace={trace} />}
          {tab === 'request' && <RequestTab {...{ t, trace, methods }} />}
          {tab === 'response' && <ResponseTab key={trace.id} {...{ t, trace, response, methods }} />}
        </Box>
      </Box>
    </Box>}
  </Box>;
}
