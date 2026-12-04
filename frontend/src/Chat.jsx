import { memo, useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Box, Button, IconButton, MenuItem, Select,
  Stack, Tooltip, Typography, useTheme } from '@mui/material';
import { ArrowUpwardRounded, AutoAwesomeRounded, CheckRounded, ContentCopyRounded,
  PsychologyOutlined, StopRounded, TuneRounded } from '@mui/icons-material';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { api } from './api.js';
import { ScrollJump, TurnNav } from './ChatNav.jsx';
import { chatDeltas, paceReply } from './chatStream.js';
import PromptEditor from './PromptEditor.jsx';
import { composerSelectMenu } from './theme.js';

function Markdown({ children }) {
  return <Box className="markdown"><ReactMarkdown skipHtml remarkPlugins={[remarkGfm]} components={{
    a: ({ node, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" />,
    img: ({ alt }) => alt ? <span>{alt}</span> : null,
  }}>{children}</ReactMarkdown></Box>;
}

function Choice({ label, value, onChange, icon, children, renderValue, disabled, className = '' }) {
  const { transitions } = useTheme();
  return <Select size="small" value={value} onChange={onChange} disabled={disabled} displayEmpty
    renderValue={selected => <span className="composer-choice-label">{icon}{renderValue(selected)}</span>}
    inputProps={{ 'aria-label': label }}
    MenuProps={{ ...composerSelectMenu, transitionDuration: transitions.duration.short }}
    className={`composer-select ${className}`}>{children}</Select>;
}

// Chỉ hiện khi model đang nghĩ: khối suy nghĩ mới thay khối cũ, có câu trả lời thì biến mất.
function Thinking({ text, t }) {
  const box = useRef(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [text]);

  return <Box className="thinking">
    <Box className="thinking-label">
      <PsychologyOutlined fontSize="small" /><span className="thinking-shimmer" role="status">{t('thinking')}</span>
    </Box>
    {text && <Box ref={box} className="thinking-text"><Markdown>{text}</Markdown></Box>}
  </Box>;
}

const Message = memo(function Message({ index, role, content, timestamp, thinking, waiting, t }) {
  const assistant = role === 'assistant';
  const [copyStatus, setCopyStatus] = useState('');
  // Dấu check (hoặc báo lỗi) giữ 2 giây rồi trở lại biểu tượng copy.
  useEffect(() => {
    if (!copyStatus) return;
    const timer = setTimeout(() => setCopyStatus(''), 2000);
    return () => clearTimeout(timer);
  }, [copyStatus]);
  const copyLabel = assistant ? 'copyAnswer' : 'copyQuestion';
  const time = timestamp == null ? null : new Date(timestamp);

  async function copy() {
    try {
      await navigator.clipboard.writeText(content);
      setCopyStatus('copied');
    } catch {
      setCopyStatus('copyFailed');
    }
  }

  // Câu trả lời bị dừng trước khi có chữ nào thì không còn gì để hiện.
  if (!waiting && !content) return null;
  return <Box component="article" className={`message ${assistant ? 'assistant-message' : 'user-message'} enter-message`}
    data-index={index} aria-label={t(assistant ? 'assistant' : 'you')}>
    <Box className="message-body">
      {waiting ? <Thinking text={thinking} t={t} /> : <Markdown>{content}</Markdown>}
    </Box>
    {(time || content) && <Box className="message-meta">
      {content && <Tooltip title={t(copyStatus || copyLabel)}>
        <IconButton type="button" size="small" className="message-copy" aria-label={t(copyLabel)}
          onClick={copy}>
          {copyStatus === 'copied' ? <CheckRounded fontSize="small" /> : <ContentCopyRounded fontSize="small" />}
        </IconButton>
      </Tooltip>}
      {time && <time dateTime={time.toISOString()} title={time.toLocaleString([], { hourCycle: 'h23' })}>
        {time.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' })}
      </time>}
    </Box>}
  </Box>;
});

export default function Chat({ t, hidden, onExpired, conversation, updateConversation }) {
  const { id, title, messages, draft, pending, error } = conversation;
  const [models, setModels] = useState([]);
  const [modelId, setModelId] = useState('');
  const [effort, setEffort] = useState('');
  const [modelReload, setModelReload] = useState(0);
  const [modelError, setModelError] = useState('');
  const bottom = useRef(null);
  const scroll = useRef(null);
  const requests = useRef(new Map());
  const model = models.find(item => item.id === modelId);
  const canSend = Boolean(model?.available && draft.trim() && !pending);
  const visibleMessages = pending ? [...messages, pending.question, pending.reply] : messages;
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;
  const [position, setPosition] = useState({ top: false, bottom: false, visible: '' });
  const turns = visibleMessages.flatMap((message, index) => message.role === 'user' ? [{
    index, question: message.content, answer: visibleMessages[index + 1]?.content ?? '', bookmarked: message.bookmarked,
  }] : []);

  // Tính các câu hỏi đang hiện trên màn hình và có cần nút lên đầu / xuống cuối hay không.
  // Một lượt gồm câu hỏi và câu trả lời, kéo dài tới câu hỏi kế tiếp.
  const measure = useCallback(() => {
    const element = scroll.current;
    if (!element) return;
    const top = element.scrollTop > 160;
    const bottom = element.scrollHeight - element.scrollTop - element.clientHeight > 160;
    const questions = [...element.querySelectorAll('.user-message[data-index]')];
    const visible = questions.filter((node, i) => {
      const end = questions[i + 1]?.offsetTop ?? element.scrollHeight;
      return node.offsetTop < element.scrollTop + element.clientHeight && end > element.scrollTop;
    }).map(node => node.dataset.index).join(',');
    setPosition(previous => previous.top === top && previous.bottom === bottom && previous.visible === visible
      ? previous : { top, bottom, visible });
  }, []);

  // Chỉ tự cuộn theo câu trả lời khi đang ở cuối: kéo lên thì dừng theo, kéo xuống tới cuối thì theo tiếp.
  const follow = useRef({ id, on: true, last: 0 });
  function onScroll() {
    const element = scroll.current;
    const state = follow.current;
    if (element.scrollHeight - element.scrollTop - element.clientHeight < 4) state.on = true;
    else if (element.scrollTop < state.last) state.on = false;
    state.last = element.scrollTop;
    measure();
  }

  function scrollBehavior() {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
  }
  function jumpTo(index) {
    scroll.current?.querySelector(`[data-index="${index}"]`)?.scrollIntoView({ block: 'start', behavior: scrollBehavior() });
  }
  function toggleBookmark(index) {
    updateConversation(id, { messages: messages.map((message, i) => i === index ? { ...message, bookmarked: !message.bookmarked } : message) });
  }

  useEffect(() => {
    const request = new AbortController();
    api('/models', { signal: request.signal }).then(({ models: items }) => {
      const first = items.find(item => item.available);
      setModels(items);
      setModelId(first?.id ?? '');
      setEffort(first?.defaultEffort ?? '');
    }).catch(error => {
      if (error.name === 'AbortError') return;
      if (error.message === 'signInRequired') onExpiredRef.current();
      else setModelError(error.message);
    });
    return () => request.abort();
  }, [modelReload]);
  useEffect(() => {
    const inFlight = requests.current;
    return () => {
      const active = [...inFlight.values()];
      inFlight.clear();
      for (const request of active) request.abort();
    };
  }, []);
  useEffect(() => {
    if (follow.current.id !== id) follow.current = { id, on: true, last: 0 };
    if (!hidden && follow.current.on && (messages.length || pending) && scroll.current) {
      scroll.current.scrollTop = bottom.current.offsetTop;
    }
    measure();
  }, [id, messages, pending, hidden, error, measure]);
  async function send(event) {
    event.preventDefault();
    if (!canSend || requests.current.has(id)) return;
    const prompt = draft;
    const request = new AbortController();
    requests.current.set(id, request);
    follow.current.on = true;
    const question = { role: 'user', content: prompt, timestamp: Date.now() };
    const reply = { role: 'assistant', content: '', thinking: '' };
    const publish = () => updateConversation(id, { pending: { question, reply: { ...reply } } });
    const showText = text => {
      reply.content += text;
      if (reply.timestamp == null && reply.content.trim()) {
        reply.timestamp = Date.now();
        reply.thinking = '';
      }
      publish();
    };
    const pacer = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? null : paceReply(request.signal, showText);
    const stop = () => finish();
    request.signal.addEventListener('abort', stop, { once: true });

    function finish(failure = '') {
      if (requests.current.get(id) !== request) return;
      requests.current.delete(id);
      request.signal.removeEventListener('abort', stop);
      if (failure === 'signInRequired') return onExpired();
      const wasStopped = request.signal.aborted;
      const hasAnswer = Boolean(reply.content.trim());
      updateConversation(id, {
        pending: null, error: failure || (!wasStopped && !hasAnswer ? 'providerError' : ''),
        ...(wasStopped || hasAnswer ? { messages: [...messages, question, { role: reply.role, content: reply.content, timestamp: reply.timestamp }] } : {}),
        ...(!hasAnswer ? { draft: prompt } : {}),
      });
    }

    let failure = '';
    updateConversation(id, {
      title: title || prompt.trim().replace(/\s+/g, ' '), lastSentAt: question.timestamp, error: '',
      pending: { question, reply: { ...reply } }, draft: '',
    });
    try {
      // Backend yêu cầu lịch sử theo cặp, nên bỏ qua các lượt dừng trước khi có câu trả lời.
      const history = messages.filter((message, index) =>
        (message.role === 'assistant' ? message : messages[index + 1])?.content.trim());
      const body = await api('/chat', { method: 'POST', signal: request.signal, stream: true,
        body: { model: model.id, effort, messages: [...history, question].map(({ role, content }) => ({ role, content })) } });
      for await (const { field, text, replace } of chatDeltas(body)) {
        if (request.signal.aborted) break;
        if (field === 'content') {
          if (pacer) pacer.append(text);
          else showText(text);
        } else if (reply.timestamp == null) {
          reply.thinking = replace ? text : reply.thinking + text;
          publish();
        }
      }
    } catch (error) {
      if (!request.signal.aborted) failure = error.message;
    }
    await pacer?.finish();
    finish(failure);
  }

  return <Box component="main" hidden={hidden} className="chat-page animate-page">
    <Box className="chat-view">
      <Box ref={scroll} className="chat-scroll" onScroll={onScroll}>
        {visibleMessages.length ? <Box className="messages" role="log" aria-label={t('chat')}>
          {visibleMessages.map((message, index) => <Message key={`${id}:${index}`} {...message} index={index} t={t}
            waiting={message === pending?.reply && !message.timestamp} />)}
          <div ref={bottom} />
        </Box> : <Box className="chat-empty">
          <Box className="welcome-mark" aria-hidden="true"><AutoAwesomeRounded /></Box>
          <Typography component="h1" className="display-title">{t('chatHeadline')}</Typography>
          <Typography color="text.secondary">{t('chatIntro')}</Typography>
        </Box>}
      </Box>
      <TurnNav turns={turns} visible={position.visible.split(',').map(Number)} onJump={jumpTo} onBookmark={toggleBookmark}
        bookmarkDisabled={Boolean(pending)} t={t} />
      <ScrollJump showTop={position.top} showBottom={position.bottom} t={t}
        onTop={() => scroll.current.scrollTo({ top: 0, behavior: scrollBehavior() })}
        onBottom={() => {
          follow.current.on = true;
          scroll.current.scrollTo({ top: scroll.current.scrollHeight, behavior: scrollBehavior() });
        }} />
    </Box>
    <Box className="composer-wrap">
      {(modelError || (models.length > 0 && !model)) && <Alert severity={modelError ? 'error' : 'warning'}
        action={<Button color="inherit" onClick={() => {
        setModelError(''); setModelReload(value => value + 1);
      }}>{t('retry')}</Button>}>{t(modelError || 'noAvailableModels')}</Alert>}
      {error && <Alert severity="error" onClose={() => updateConversation(id, { error: '' })}>{t(error)}</Alert>}
      <Box component="form" className="composer" onSubmit={send}>
        <PromptEditor key={`${id}:${Boolean(pending)}`} draft={draft} onChange={value => updateConversation(id, { draft: value })}
          label={t('prompt')} autoFocus={!hidden && !title} disabled={Boolean(pending)}
          questions={messages.filter(message => message.role === 'user').map(message => message.content)} />
        <Box className="composer-controls">
          <Choice label={t('model')} value={modelId} disabled={!models.length || Boolean(pending)}
            icon={<TuneRounded fontSize="small" />} renderValue={() => model?.label || t(models.length || modelError ? 'model' : 'load')}
            onChange={event => {
              const next = models.find(item => item.id === event.target.value);
              if (!next?.available) return;
              setModelId(next.id);
              setEffort(next.defaultEffort);
            }}>
            {models.map(item => <MenuItem key={item.id} value={item.id} disabled={!item.available}>{item.label} <Typography variant="body2"
              color="text.secondary" sx={{ ml: 'auto', pl: 2 }}>{item.provider === 'openai' ? 'OpenAI' : 'Anthropic'}</Typography></MenuItem>)}
          </Choice>
          <Stack direction="row" className="composer-effort-controls">
            <Choice label={t('effort')} value={effort} icon={<PsychologyOutlined fontSize="small" />}
              className="composer-select--effort"
              disabled={!model || Boolean(pending)} onChange={event => setEffort(event.target.value)}
              renderValue={value => value ? t(`effort_${value}`) : '—'}>
              {model?.efforts.map(value => <MenuItem value={value} key={value}>{t(`effort_${value}`)}
                <Typography variant="body2" component="code" color="text.secondary" sx={{ ml: 'auto', pl: 2 }}>{value}</Typography>
              </MenuItem>)}
            </Choice>
            {pending ? <Tooltip title={t('stopGeneration')}><IconButton type="button" className="send-button"
              aria-label={t('stopGeneration')} onClick={() => requests.current.get(id)?.abort()}>
              <StopRounded />
            </IconButton></Tooltip> : <Tooltip title={t('send')}><span><IconButton type="submit" className="send-button" aria-label={t('send')}
              aria-keyshortcuts="Enter Control+Enter Meta+Enter" disabled={!canSend}>
              <ArrowUpwardRounded />
            </IconButton></span></Tooltip>}
          </Stack>
        </Box>
      </Box>
      <Typography component="p" className="composer-shortcut" variant="body2" color="text.secondary">
        <kbd>Enter</kbd> {t('sendShortcut')} · <kbd>Shift</kbd> + <kbd>Enter</kbd> {t('newlineShortcut')}
      </Typography>
    </Box>
  </Box>;
}
