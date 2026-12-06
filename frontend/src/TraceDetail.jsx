// Ngăn chi tiết một trace: các bước xử lý (graph: trước / sau / song song), hội thoại kèm lời gọi công cụ, công cụ khai báo,
// so sánh với request trước của cùng người gửi (diff có cấu trúc như claude-tap), phát hiện, header / body.
// Phím j / k: request sau / trước trong danh sách đang xem.
import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Box, Button, Chip, CircularProgress, FormControlLabel, IconButton, Stack, Switch, Tab, Table, TableBody,
  TableCell, TableContainer, TableHead, TableRow, Tabs, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import { CloseRounded, DataObjectRounded, DownloadRounded, KeyboardArrowDownRounded, KeyboardArrowUpRounded,
  TerminalRounded } from '@mui/icons-material';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { api } from './api.js';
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

// Các bước xử lý dạng graph: chạy trước ở trên, mũi tên = chạy sau, khung "song song" = chồng thời gian,
// bước con nằm trong bước cha. Vạch nhỏ dưới mỗi bước là vị trí của nó trên toàn bộ thời gian request.
function SpanGraph({ t, spans, selected, onSelect }) {
  const tree = useMemo(() => spanTree(spans), [spans]);
  const total = Math.max(spans[0]?.duration_ms || 0, 0.1);
  return <Box className="span-graph" role="group" aria-label={t('spans')}>
    <SpanStages nodes={tree} t={t} total={total} selected={selected} onSelect={onSelect} />
  </Box>;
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
        {VIEWS.map(option => <ToggleButton key={option} value={option}>{t(`view_${option}`)}</ToggleButton>)}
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
      {t('openPrevious')}</Button>}>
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
    {policy && <Section title={`${t('policyApplied')} · ${trace.department || '—'}`}>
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
        <Section title={t('spans')}>
          <SpanGraph t={t} spans={trace.spans || []} selected={span} onSelect={setSpan} />
        </Section>
        {selectedSpan && <Section title={`${t('attributes')} · ${t(`span_${selectedSpan.name}`)}`}>
          {selectedSpan.error && <Alert severity="error" sx={{ mb: 1 }}>{selectedSpan.error}</Alert>}
          <pre className="span-attributes">{JSON.stringify({ start_ms: selectedSpan.start_ms, duration_ms: selectedSpan.duration_ms,
            ...selectedSpan.attributes }, null, 2)}</pre>
        </Section>}
        <Typography variant="caption" color="text.secondary" className="kbd-hint">{t('keyboardHint')}</Typography>
      </Box>
      <Box className="trace-main">
        <Tabs value={tab} onChange={(event, value) => setTab(value)} variant="scrollable" allowScrollButtonsMobile
          aria-label={t('traceDetail')} className="trace-tabs">
          <Tab value="conversation" label={t('tabConversation')} />
          <Tab value="diff" label={t('tabDiff')} />
          <Tab value="tools" label={<span>{t('tabTools')}{tools.length ? <b className="tab-count">{tools.length}</b> : null}</span>} />
          <Tab value="detections" label={<span>{t('tabDetections')}{trace.findings?.length
            ? <b className="tab-count">{trace.findings.length}</b> : null}</span>} />
          <Tab value="request" label={t('tabRequest')} />
          <Tab value="response" label={t('tabResponse')} />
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
