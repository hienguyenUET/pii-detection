import { useEffect, useRef, useState } from 'react';
import { Alert, Box, Button, CircularProgress, IconButton, MenuItem, Select,
  Stack, TextField, Tooltip, Typography, useTheme } from '@mui/material';
import { ArrowUpwardRounded, AutoAwesomeRounded, PsychologyOutlined, TuneRounded } from '@mui/icons-material';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { api } from './api.js';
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

function Message({ role, content, label }) {
  const assistant = role === 'assistant';
  return <Box component="article" className={`message ${assistant ? 'assistant-message' : 'user-message'} enter-message`}>
    <Box className="message-meta">
      {assistant && <span className="reply-icon"><AutoAwesomeRounded /></span>}
      {label}
    </Box>
    <Box className="message-body"><Markdown>{content}</Markdown></Box>
  </Box>;
}

export default function Chat({ t, hidden, onExpired, conversation, updateConversation }) {
  const { id, title, messages, draft, pending, error } = conversation;
  const [models, setModels] = useState([]);
  const [modelId, setModelId] = useState('');
  const [effort, setEffort] = useState('');
  const [modelReload, setModelReload] = useState(0);
  const [modelError, setModelError] = useState('');
  const input = useRef(null);
  const bottom = useRef(null);
  const scroll = useRef(null);
  const requests = useRef(new Map());
  const model = models.find(item => item.id === modelId);
  const canSend = Boolean(model?.available && draft.trim() && !pending);
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;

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
      for (const request of inFlight.values()) request.abort();
      inFlight.clear();
    };
  }, []);
  useEffect(() => {
    if (!hidden && (messages.length || pending) && scroll.current) scroll.current.scrollTop = bottom.current.offsetTop;
  }, [id, messages, pending, hidden, error]);
  useEffect(() => {
    if (!hidden && !title) input.current?.focus();
  }, [id, hidden, title]);

  async function send(event) {
    event.preventDefault();
    if (!canSend || requests.current.has(id)) return;
    const prompt = draft;
    const request = new AbortController();
    requests.current.set(id, request);
    const next = [...messages, { role: 'user', content: prompt }];
    updateConversation(id, {
      title: title || prompt.trim().replace(/\s+/g, ' '), lastSentAt: Date.now(), error: '', pending: prompt, draft: '',
    });
    try {
      const answer = await api('/chat', { method: 'POST', signal: request.signal,
        body: { model: model.id, effort, messages: next.map(({ role, content }) => ({ role, content })) } });
      const content = model.provider === 'openai'
        ? answer.output?.filter(item => item.type === 'message').flatMap(item => item.content ?? [])
          .map(part => part.type === 'output_text' ? part.text : part.type === 'refusal' ? part.refusal : '').join('\n\n')
        : answer.content?.filter(part => part.type === 'text').map(part => part.text).join('\n\n');
      if (!content?.trim()) throw new Error('providerError');
      if (!request.signal.aborted) updateConversation(id, { messages: [...next, { role: 'assistant', content, model: model.label }] });
    } catch (error) {
      if (request.signal.aborted || error.name === 'AbortError') return;
      if (error.message === 'signInRequired') onExpired();
      else updateConversation(id, { draft: prompt, error: error.message });
    } finally {
      requests.current.delete(id);
      if (!request.signal.aborted) updateConversation(id, { pending: '' });
    }
  }

  return <Box component="main" hidden={hidden} className="chat-page animate-page">
    <Box ref={scroll} className="chat-scroll">
      {messages.length || pending ? <Box className="messages" role="log" aria-label={t('chat')}>
        {messages.map(({ role, content, model }, index) => <Message key={index} role={role} content={content}
          label={role === 'user' ? t('you') : model || t('assistant')} />)}
        {pending && <><Message role="user" content={pending} label={t('you')} />
          <Stack className="pending" direction="row" alignItems="center" spacing={1.25} role="status">
            <CircularProgress size={16} /><Typography variant="body2" color="text.secondary">{t('thinking')}</Typography>
          </Stack></>}
        <div ref={bottom} />
      </Box> : <Box className="chat-empty">
        <Box className="welcome-mark" aria-hidden="true"><AutoAwesomeRounded /></Box>
        <Typography component="h1" className="display-title">{t('chatHeadline')}</Typography>
        <Typography color="text.secondary">{t('chatIntro')}</Typography>
      </Box>}
    </Box>
    <Box className="composer-wrap">
      {(modelError || (models.length > 0 && !model)) && <Alert severity={modelError ? 'error' : 'warning'}
        action={<Button color="inherit" onClick={() => {
        setModelError(''); setModelReload(value => value + 1);
      }}>{t('retry')}</Button>}>{t(modelError || 'noAvailableModels')}</Alert>}
      {error && <Alert severity="error" onClose={() => updateConversation(id, { error: '' })}>{t(error)}</Alert>}
      <Box component="form" className="composer" onSubmit={send}>
        <TextField inputRef={input} value={draft} onChange={event => updateConversation(id, { draft: event.target.value })}
          placeholder={t('prompt')} fullWidth multiline minRows={1} maxRows={5} variant="standard" disabled={Boolean(pending)}
          onKeyDown={event => {
            if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && !event.nativeEvent.isComposing) {
              event.preventDefault();
              if (canSend) event.currentTarget.closest('form').requestSubmit();
            }
          }}
          slotProps={{ input: { disableUnderline: true }, htmlInput: { 'aria-label': t('prompt') } }} className="prompt-input" />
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
            <Tooltip title={t('send')}><span><IconButton type="submit" className="send-button" aria-label={t('send')}
              aria-keyshortcuts="Control+Enter Meta+Enter" disabled={!canSend}>
              <ArrowUpwardRounded />
            </IconButton></span></Tooltip>
          </Stack>
        </Box>
      </Box>
      <Typography component="p" className="composer-shortcut" variant="body2" color="text.secondary">
        <kbd>Ctrl</kbd> / <kbd>⌘</kbd> + <kbd>Enter</kbd>
      </Typography>
    </Box>
  </Box>;
}
