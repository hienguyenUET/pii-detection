import { memo, useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Box, Button, CircularProgress, IconButton, MenuItem, Select,
  Stack, Tooltip, Typography, useTheme } from '@mui/material';
import { ArrowUpwardRounded, AttachFileRounded, AutoAwesomeRounded, CheckRounded, CloseRounded, ContentCopyRounded,
  DescriptionOutlined, PictureAsPdfOutlined, PsychologyOutlined, StopRounded, TuneRounded } from '@mui/icons-material';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { api } from './api.js';
import { addAttachments, formatSize, MAX_FILES } from './attachments.js';
import { ScrollJump, TurnNav } from './ChatNav.jsx';
import { chatDeltas, paceReply } from './chatStream.js';
import FixedLabel from './FixedLabel.jsx';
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
    renderValue={selected => <span className="composer-choice-label">{icon}
      <span className="composer-choice-text">{renderValue(selected)}</span></span>}
    inputProps={{ 'aria-label': label }}
    MenuProps={{ ...composerSelectMenu, transitionDuration: transitions.duration.short }}
    className={`composer-select ${className}`}>{children}</Select>;
}

// Tệp của câu hỏi. Đã gửi thì có id: tệp chữ tải về bản đã che, ảnh / PDF là tệp gốc (đúng thứ đã gửi lên AI).
// Trong ô soạn thì có nút bỏ tệp.
function Attachments({ items, onRemove, t }) {
  if (!items?.length) return null;
  return <Box component="ul" className="attachments" aria-label={t('attachments')}>
    {items.map((item, index) => {
      const url = item.id ? `/api/attachments/${item.id}` : null;
      const content = <>
        <span className="attachment-icon">{item.kind === 'image' ? <img src={item.preview ?? url} alt="" />
          : item.kind === 'pdf' ? <PictureAsPdfOutlined fontSize="small" /> : <DescriptionOutlined fontSize="small" />}</span>
        <span className="attachment-name">{item.name}</span>
        <span className="attachment-size">{formatSize(item.size)}</span>
      </>;
      return <li key={item.id ?? `${index}:${item.name}`} className="attachment" title={item.name}>
        {url ? <a className="attachment-body" href={url} target="_blank" rel="noopener noreferrer"
          {...(item.kind !== 'image' && { download: item.name })}>{content}</a>
          : <span className="attachment-body">{content}</span>}
        {onRemove && <IconButton size="small" className="attachment-remove" aria-label={`${t('removeFile')}: ${item.name}`}
          onClick={() => onRemove(index)}><CloseRounded fontSize="inherit" /></IconButton>}
      </li>;
    })}
  </Box>;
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

const Message = memo(function Message({ index, role, content, attachments, timestamp, thinking, waiting, t }) {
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
  if (!waiting && !content && !attachments?.length) return null;
  return <Box component="article" className={`message ${assistant ? 'assistant-message' : 'user-message'} enter-message`}
    data-index={index} aria-label={t(assistant ? 'assistant' : 'you')}>
    <Attachments items={attachments} t={t} />
    {(waiting || content) && <Box className="message-body">
      {waiting ? <Thinking text={thinking} t={t} /> : <Markdown>{content}</Markdown>}
    </Box>}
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
  const { id, serverId, title, draft, attachments, pending, error } = conversation;
  // Hội thoại lấy từ server chỉ tải tin nhắn khi được mở (messages === null).
  const loading = conversation.messages === null;
  const messages = conversation.messages ?? [];
  const [models, setModels] = useState([]);
  const [modelId, setModelId] = useState('');
  const [effort, setEffort] = useState('');
  const [modelReload, setModelReload] = useState(0);
  const [modelError, setModelError] = useState('');
  const bottom = useRef(null);
  const fileInput = useRef(null);
  const scroll = useRef(null);
  const requests = useRef(new Map());
  const model = models.find(item => item.id === modelId);
  const canSend = Boolean(model?.available && (draft.trim() || attachments.length) && !pending && !loading);
  const unscanned = attachments.some(item => item.kind !== 'text');
  const visibleMessages = pending ? [...messages, pending.question, pending.reply] : messages;
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;
  const [position, setPosition] = useState({ top: false, bottom: false, visible: '' });
  const turns = visibleMessages.flatMap((message, index) => message.role === 'user' ? [{
    index, question: message.content || (message.attachments ?? []).map(item => item.name).join(', '), answer: visibleMessages[index + 1]?.content ?? '', bookmarked: message.bookmarked,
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

  async function attach(files) {
    if (!files?.length || pending) return;
    const result = await addAttachments(attachments, [...files]);
    updateConversation(id, { attachments: result.attachments, ...(result.error && { error: result.error }) });
  }
  // Kéo thả hoặc dán tệp vào ô soạn. Chạy ở pha capture để editor không chèn tệp thành chữ.
  const fileEvents = {
    onDragOverCapture: event => {
      if (event.dataTransfer.types.includes('Files')) event.preventDefault();
    },
    onDropCapture: event => {
      if (!event.dataTransfer.files.length) return;
      event.preventDefault();
      event.stopPropagation();
      attach(event.dataTransfer.files);
    },
    onPasteCapture: event => {
      if (!event.clipboardData.files.length) return;
      event.preventDefault();
      event.stopPropagation();
      attach(event.clipboardData.files);
    },
  };

  function scrollBehavior() {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
  }
  function jumpTo(index) {
    scroll.current?.querySelector(`[data-index="${index}"]`)?.scrollIntoView({ block: 'start', behavior: scrollBehavior() });
  }
  async function toggleBookmark(index) {
    const message = messages[index];
    if (!message?.id) return;
    const mark = bookmarked => updateConversation(id, {
      messages: messages.map((item, i) => i === index ? { ...item, bookmarked } : item) });
    mark(!message.bookmarked);
    try {
      await api(`/messages/${message.id}/bookmark`, { method: 'PUT', body: { bookmarked: !message.bookmarked } });
    } catch (failure) {
      mark(message.bookmarked);
      if (failure.message === 'signInRequired') onExpired();
      else updateConversation(id, { error: failure.message });
    }
  }

  useEffect(() => {
    if (!loading || error) return;
    const request = new AbortController();
    api(`/conversations/${serverId}`, { signal: request.signal }).then(({ messages: items }) => {
      updateConversation(id, { messages: items.map(item => ({ id: item.id, role: item.role, content: item.content,
        attachments: item.attachments, timestamp: item.created_at, bookmarked: item.bookmarked })) });
    }).catch(failure => {
      if (failure.name === 'AbortError') return;
      if (failure.message === 'signInRequired') onExpiredRef.current();
      else updateConversation(id, { error: failure.message });  // đóng thông báo lỗi là tải lại
    });
    return () => request.abort();
  }, [id, serverId, loading, error, updateConversation]);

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
    const files = attachments;
    const request = new AbortController();
    requests.current.set(id, request);
    follow.current.on = true;
    // Nội dung và tên tệp đổi sang bản đã che khi backend báo lượt đã lưu.
    const question = { role: 'user', content: prompt, attachments: files.map(({ data, ...item }) => item), timestamp: Date.now() };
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
      const kept = wasStopped || hasAnswer;
      updateConversation(id, {
        pending: null, error: failure || (!wasStopped && !hasAnswer ? 'providerError' : ''),
        ...(kept ? { messages: [...messages, question, { role: reply.role, content: reply.content, timestamp: reply.timestamp }] } : {}),
        ...(!hasAnswer ? { draft: prompt, attachments: files } : {}),
        // Backend bỏ lượt lỗi chưa có câu trả lời; hội thoại mới chưa có gì khác thì cũng không còn trên server.
        ...(!kept && !messages.length ? { serverId: null, title: '' } : {}),
      });
    }

    let failure = '';
    updateConversation(id, {
      lastSentAt: question.timestamp, error: '', pending: { question, reply: { ...reply } }, draft: '', attachments: [],
    });
    try {
      // Backend lấy lịch sử của hội thoại từ database; chỉ gửi câu hỏi mới.
      const body = await api('/chat', { method: 'POST', signal: request.signal, stream: true,
        body: { model: model.id, effort, content: prompt, attachments: files.map(({ name, data }) => ({ name, data })),
          ...(serverId && { conversation_id: serverId }) } });
      for await (const { field, text, replace, turn } of chatDeltas(body)) {
        if (request.signal.aborted) break;
        if (field === 'turn') {
          Object.assign(question, { id: turn.question.id, content: turn.question.content,
            attachments: turn.question.attachments.map((item, i) => ({ ...item, preview: question.attachments[i]?.preview })) });
          updateConversation(id, { serverId: turn.conversation.id, title: turn.conversation.title,
            lastSentAt: turn.conversation.updated_at });
          publish();
        } else if (field === 'content') {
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
        {loading && !error ? <Box className="page-loading"><CircularProgress aria-label={t('load')} /></Box>
        : visibleMessages.length ? <Box className="messages" role="log" aria-label={t('chat')}>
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
      }}><FixedLabel keys={['retry']}>{t('retry')}</FixedLabel></Button>}>{t(modelError || 'noAvailableModels')}</Alert>}
      {error && <Alert severity="error" onClose={() => updateConversation(id, { error: '' })}>{t(error)}</Alert>}
      <Box component="form" className="composer" onSubmit={send} {...fileEvents}>
        <Attachments items={attachments} t={t}
          onRemove={pending ? null : index => updateConversation(id, { attachments: attachments.filter((_, i) => i !== index) })} />
        {unscanned && <Typography component="p" variant="body2" className="attachments-warning">{t('unscannedFiles')}</Typography>}
        <PromptEditor key={`${id}:${Boolean(pending)}`} draft={draft} onChange={value => updateConversation(id, { draft: value })}
          label={t('prompt')} autoFocus={!hidden && !title} disabled={Boolean(pending)}
          questions={messages.filter(message => message.role === 'user' && message.content).map(message => message.content)} />
        <Box className="composer-controls">
          <input ref={fileInput} type="file" multiple hidden tabIndex={-1} onChange={event => {
            attach(event.target.files);
            event.target.value = '';  // chọn lại đúng tệp đó vẫn có sự kiện change
          }} />
          <Tooltip title={t('attachFile')}><span className="attach-button">
            <IconButton aria-label={t('attachFile')} disabled={Boolean(pending) || attachments.length >= MAX_FILES}
              onClick={() => fileInput.current.click()}><AttachFileRounded fontSize="small" /></IconButton>
          </span></Tooltip>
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
              {model?.efforts.map(value => <MenuItem value={value} key={value}>{t(`effort_${value}`)}</MenuItem>)}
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
