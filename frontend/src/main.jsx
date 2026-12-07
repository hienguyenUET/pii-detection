import { Fragment, lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter, Link, Navigate, useLocation } from 'react-router-dom';
import { Alert, Avatar, Box, Button, CircularProgress, CssBaseline, Drawer, IconButton,
  InputAdornment, List, ListItem, ListItemButton, ListItemIcon, ListItemText, Menu, MenuItem, Stack,
  TextField, Tooltip, Typography, useMediaQuery } from '@mui/material';
import { AddRounded, AutoAwesomeRounded, CheckRounded, CloseRounded, DarkModeOutlined, DeleteOutlineRounded,
  GroupsOutlined, LightModeOutlined, LockOutlined, LogoutRounded, MenuOpenRounded, MenuRounded, PersonOutlineRounded,
  TimelineOutlined, TranslateRounded, ViewSidebarOutlined, VisibilityOffOutlined, VisibilityOutlined,
  ChatBubbleOutlineRounded, ExpandLessRounded, ExpandMoreRounded } from '@mui/icons-material';
import { ThemeProvider } from '@mui/material/styles';
import { api } from './api.js';
import { languages, translator } from './i18n.js';
import FixedLabel from './FixedLabel.jsx';
import { workspaceTheme } from './theme.js';
import './styles.css';

const Chat = lazy(() => import('./Chat.jsx'));
const Users = lazy(() => import('./Users.jsx'));
const Traces = lazy(() => import('./Traces.jsx'));
const Policy = lazy(() => import('./Policy.jsx'));

// Trang quản trị (chỉ admin): đường dẫn -> tiêu đề, biểu tượng và trang con (submenu) trong điều hướng.
// Trace request có các trang con /traces/<mục>; danh sách phải khớp TRACE_SECTIONS trong Traces.jsx
// (riêng /traces/policy là trang Policy.jsx, không dùng bộ lọc trace).
const ADMIN_PAGES = {
  '/users': { label: 'users', icon: GroupsOutlined },
  '/traces': { label: 'traces', icon: TimelineOutlined, children: [
    ['/traces', 'tracesNav_overview'], ['/traces/requests', 'tracesNav_requests'], ['/traces/sensitive', 'tracesNav_sensitive'],
    ['/traces/tokens', 'tracesNav_tokens'], ['/traces/policy', 'tracesNav_policy'],
  ] },
};

// '/traces/requests' -> '/traces'; trang không phải trang quản trị -> null.
function adminPageOf(pathname) {
  return Object.keys(ADMIN_PAGES).find(page => pathname === page || pathname.startsWith(`${page}/`)) || null;
}

function Brand({ t }) {
  return <Box className="brand"><Box className="brand-mark"><AutoAwesomeRounded /></Box>
    <Box><Typography className="brand-title">Deptspace</Typography>
      <Typography className="brand-caption">{t('internalAssistant')}</Typography></Box>
  </Box>;
}

const LANGUAGE_SHORT = { en: 'EN', vi: 'VI', ja: '日本語' };

function Preferences({ t, language, setLanguage, mode, setMode }) {
  const [anchor, setAnchor] = useState(null);
  const modeLabel = t(mode === 'dark' ? 'themeLight' : 'themeDark');
  return <Stack direction="row" spacing={0.75} sx={{ alignItems: 'center' }}>
    <Button color="inherit" aria-label={t('language')} aria-haspopup="menu" aria-expanded={Boolean(anchor)}
      startIcon={<TranslateRounded fontSize="small" />} onClick={event => setAnchor(event.currentTarget)}>
      <FixedLabel texts={Object.values(LANGUAGE_SHORT)}>{LANGUAGE_SHORT[language]}</FixedLabel>
    </Button>
    <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}
      anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }} transformOrigin={{ vertical: 'top', horizontal: 'right' }}
      slotProps={{ list: { 'aria-label': t('language'), sx: { minWidth: 146 } } }}>
      {Object.entries(languages).map(([id, label]) => <MenuItem key={id} selected={id === language}
        onClick={() => { setLanguage(id); setAnchor(null); }}>
        <ListItemText>{label}</ListItemText>{id === language && <CheckRounded fontSize="small" sx={{ ml: 1 }} />}
      </MenuItem>)}
    </Menu>
    <Tooltip title={modeLabel}><IconButton aria-label={modeLabel}
      onClick={() => setMode(mode === 'dark' ? 'light' : 'dark')}>
      {mode === 'dark' ? <LightModeOutlined fontSize="small" /> : <DarkModeOutlined fontSize="small" />}
    </IconButton></Tooltip>
  </Stack>;
}

function Login({ t, preferences, onLogin }) {
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function signIn(event) {
    event.preventDefault();
    setError('');
    setBusy(true);
    const fields = new FormData(event.currentTarget);
    try {
      const { user } = await api('/login', { method: 'POST', body: Object.fromEntries(fields) });
      onLogin(user);
    } catch (error) {
      setError(error.message);
    } finally {
      setBusy(false);
    }
  }
  return <Box className="login-page">
    <Box className="login-intro"><Brand t={t} />
      <Box className="login-orbit" aria-hidden="true"><AutoAwesomeRounded /></Box>
      <Box className="login-editorial">
        <Typography component="h2" className="display-title">{t('loginHeadline')}</Typography>
        <Typography color="text.secondary">{t('loginIntro')}</Typography>
      </Box>
    </Box>
    <Box className="login-side">
      <Box className="login-toolbar"><Box className="mobile-brand"><Brand t={t} /></Box>{preferences}</Box>
      <Box component="form" onSubmit={signIn} className="login-form animate-page">
        <Box className="section-icon"><LockOutlined /></Box>
        <Typography component="h1" className="section-title">{t('signIn')}</Typography>
        <Typography color="text.secondary" sx={{ mb: 3 }}>{t('loginHelp')}</Typography>
        <Stack spacing={2}>
          {error && <Alert severity="error">{t(error)}</Alert>}
          <TextField required name="username" label={t('username')} autoComplete="username" disabled={busy}
            slotProps={{ input: { startAdornment: <InputAdornment position="start"><PersonOutlineRounded fontSize="small" /></InputAdornment> },
              htmlInput: { maxLength: 64, autoCapitalize: 'none' } }} />
          <TextField required name="password" label={t('password')} autoComplete="current-password"
            type={visible ? 'text' : 'password'} disabled={busy}
            slotProps={{ input: { startAdornment: <InputAdornment position="start"><LockOutlined fontSize="small" /></InputAdornment>,
              endAdornment: <InputAdornment position="end"><IconButton edge="end" size="small"
                aria-label={t(visible ? 'hidePassword' : 'showPassword')} onClick={() => setVisible(!visible)}>
                {visible ? <VisibilityOffOutlined fontSize="small" /> : <VisibilityOutlined fontSize="small" />}
              </IconButton></InputAdornment> }, htmlInput: { maxLength: 128 } }} />
          <Button type="submit" variant="contained" size="large" disabled={busy} sx={{ minHeight: 48 }}>
            {busy ? t('load') : t('signIn')}
          </Button>
        </Stack>
      </Box>
    </Box>
  </Box>;
}

// serverId: id hội thoại trong lịch sử ở backend (null khi chưa gửi câu nào).
// messages: null = hội thoại có trên server nhưng chưa tải tin nhắn.
function blankConversation(id) {
  return { id, serverId: null, title: '', lastSentAt: 0, messages: [], draft: '', attachments: [], pending: null, error: '' };
}

function savedConversation({ id, title, updated_at: lastSentAt }) {
  return { ...blankConversation(id), serverId: id, title, lastSentAt, messages: null };
}

// Độ rộng khung "Hội thoại gần đây". Hẹp nhất là vừa đủ cho nút "Cuộc trò chuyện mới", tiêu đề và dòng "Chưa có hội thoại" trên một dòng
// (đo theo ngôn ngữ đang dùng); kéo hẹp hơn mức đó thì khung đóng luôn thay vì để chữ xuống dòng.
const HISTORY = { max: 420, initial: 220 };
const historyWidthOf = value => Math.min(HISTORY.max, Math.round(value));

function historyMinWidth(pane) {
  const content = pane.firstElementChild;
  const style = getComputedStyle(content);
  let widest = 0;
  for (const element of content.querySelectorAll('.new-chat, h2, .history-empty')) {
    const probe = element.cloneNode(true);
    probe.style.cssText = 'position: absolute; visibility: hidden; width: max-content; white-space: nowrap';
    content.append(probe);
    widest = Math.max(widest, probe.getBoundingClientRect().width);
    probe.remove();
  }
  return Math.ceil(widest + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight));
}

function Workspace({ t, preferences, user, onUser, onExpired }) {
  const { pathname } = useLocation();
  // Trang quản trị đang mở (null = trang chat). Chat vẫn được giữ trong DOM để không mất hội thoại đang chạy.
  const adminPage = user.role === 'admin' ? adminPageOf(pathname) : null;
  const desktop = useMediaQuery('(min-width: 840px)');
  const [collapsed, setCollapsed] = useState(true);
  const [drawer, setDrawer] = useState(false);
  // Mục điều hướng đang mở tooltip / submenu (đường dẫn). Tự giữ trạng thái để submenu không đóng khi bấm trang con, xem onClose bên dưới.
  const [navTip, setNavTip] = useState(null);
  // Submenu mở / đóng của từng mục khi sidebar mở rộng (mặc định mở). Không phụ thuộc trang đang xem: bấm sang menu khác
  // (Trò chuyện, Người dùng) thì submenu giữ nguyên. Trình duyệt nhớ lựa chọn.
  const [navOpen, setNavOpen] = useState(() => {
    try { return JSON.parse(localStorage.getItem('dept-nav-open')) || {}; } catch { return {}; }
  });
  useEffect(() => { localStorage.setItem('dept-nav-open', JSON.stringify(navOpen)); }, [navOpen]);
  const [conversations, setConversations] = useState(() => [blankConversation(0)]);
  const [conversationId, setConversationId] = useState(0);
  const [error, setError] = useState('');
  const [signingOut, setSigningOut] = useState(false);
  const nextChatId = useRef(1);
  // Trang con xem gần nhất của mỗi trang quản trị: bấm mục cha (vd. Trace request) thì ở lại / quay về trang con đó,
  // không nhảy về trang con đầu tiên.
  const lastSubpage = useRef({});
  if (adminPage && ADMIN_PAGES[adminPage].children?.some(([to]) => to === pathname)) lastSubpage.current[adminPage] = pathname;
  const [historyWidth, setHistoryWidth] = useState(() =>
    historyWidthOf(Number(localStorage.getItem('dept-history-width')) || HISTORY.initial));
  const [historyOpen, setHistoryOpen] = useState(() => localStorage.getItem('dept-history-open') !== 'false');
  const [resizing, setResizing] = useState(false);
  const historyPane = useRef(null);
  // Mở khung (hoặc đổi ngôn ngữ) mà độ rộng đã lưu hẹp hơn mức tối thiểu thì nới ra cho chữ không xuống dòng.
  useLayoutEffect(() => {
    if (!historyOpen || !historyPane.current) return;
    const min = historyMinWidth(historyPane.current);
    setHistoryWidth(width => Math.max(width, min));
  }, [historyOpen, t, desktop, adminPage]);
  useEffect(() => { localStorage.setItem('dept-history-width', historyWidth); }, [historyWidth]);
  useEffect(() => { localStorage.setItem('dept-history-open', historyOpen); }, [historyOpen]);
  useEffect(() => {
    document.body.classList.toggle('resizing-history', resizing);
  }, [resizing]);

  function startHistoryResize(event) {
    if (event.button !== 0) return;
    event.preventDefault();
    const handle = event.currentTarget;
    const startX = event.clientX;
    const startWidth = historyOpen ? historyWidth : 0;
    const min = historyMinWidth(historyPane.current);
    let open = historyOpen;
    handle.setPointerCapture(event.pointerId);
    setResizing(true);
    const move = moveEvent => {
      const width = startWidth + moveEvent.clientX - startX;
      open = width >= min;
      setHistoryOpen(open);
      if (open) setHistoryWidth(historyWidthOf(width));
    };
    const end = () => {
      // Kéo đóng thì giữ lại độ rộng trước khi kéo, để lần mở sau không bị hẹp nhất.
      if (!open && startWidth) setHistoryWidth(startWidth);
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', end);
      handle.removeEventListener('pointercancel', end);
      setResizing(false);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', end);
    handle.addEventListener('pointercancel', end);
  }
  function resizeHistoryByKey(event) {
    const step = { ArrowLeft: -16, ArrowRight: 16 }[event.key];
    if (!step) return;
    event.preventDefault();
    if (!historyOpen) setHistoryOpen(step > 0);
    else if (historyWidth + step < historyMinWidth(historyPane.current)) setHistoryOpen(false);
    else setHistoryWidth(historyWidthOf(historyWidth + step));
  }
  const conversation = conversations.find(item => item.id === conversationId);
  const recent = conversations.filter(item => item.title).sort((a, b) => b.lastSentAt - a.lastSentAt || b.id - a.id);
  const initials = user.full_name.trim().split(/\s+/).slice(0, 2).map(part => Array.from(part)[0]).join('');
  async function signOut() {
    setSigningOut(true);
    setError('');
    try {
      await api('/logout', { method: 'POST' });
      onExpired();
    } catch (error) {
      setError(error.message);
    } finally {
      setSigningOut(false);
    }
  }
  function startChat() {
    const id = nextChatId.current++;
    setConversations(items => [blankConversation(id), ...items.filter(item => item.title)]);
    openConversation(id);
  }
  function openConversation(id) {
    setConversationId(id);
    setDrawer(false);
  }
  const updateConversation = useCallback((id, changes) => {
    setConversations(items => items.map(item => item.id === id ? { ...item, ...changes } : item));
  }, []);
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;
  useEffect(() => {
    const request = new AbortController();
    api('/conversations', { signal: request.signal }).then(({ conversations: saved }) => {
      setConversations(items => [...items, ...saved.filter(item => !items.some(local => local.serverId === item.id))
        .map(savedConversation)]);
    }).catch(failure => {
      if (failure.name === 'AbortError') return;
      if (failure.message === 'signInRequired') onExpiredRef.current();
      else setError(failure.message);
    });
    return () => request.abort();
  }, []);
  async function deleteConversation({ id, serverId }) {
    if (!window.confirm(t('deleteConversationConfirm'))) return;
    try {
      await api(`/conversations/${serverId}`, { method: 'DELETE' });
    } catch (failure) {
      if (failure.message === 'signInRequired') return onExpired();
      if (failure.message !== 'notFound') return setError(failure.message);
    }
    setConversations(items => items.filter(item => item.id !== id));
    if (id === conversationId) startChat();
  }
  const history = <Box component="aside" className="conversation-history">
    <ListItemButton component={Link} draggable={false} to="/chat" className="new-chat" onClick={startChat}>
      <ListItemIcon><AddRounded fontSize="small" /></ListItemIcon><ListItemText>{t('newChat')}</ListItemText>
    </ListItemButton>
    <Typography component="h2" id="conversation-history-title" variant="body2" color="text.secondary">
      {t('conversationHistory')}
    </Typography>
    {recent.length ? <List component="nav" aria-labelledby="conversation-history-title" disablePadding>
      {recent.map(item => <Box key={item.id} className="history-item">
        <ListItemButton component={Link} draggable={false} to="/chat"
          selected={item.id === conversationId} aria-current={item.id === conversationId ? 'true' : undefined}
          title={item.title} onClick={() => openConversation(item.id)}>
          <ListItemText primary={item.title} slotProps={{ primary: { noWrap: true } }} />
        </ListItemButton>
        {item.serverId && !item.pending && <Tooltip title={t('deleteConversation')} placement="right">
          <IconButton size="small" className="history-delete" aria-label={`${t('deleteConversation')}: ${item.title}`}
            onClick={() => deleteConversation(item)}><DeleteOutlineRounded fontSize="small" /></IconButton>
        </Tooltip>}
      </Box>)}
    </List> : <Typography className="history-empty" variant="body2" color="text.secondary">
      {t('noConversations')}
    </Typography>}
  </Box>;
  const navigation = [{ path: '/chat', label: t('chat'), icon: ChatBubbleOutlineRounded, selected: !adminPage }];
  if (user.role === 'admin') {
    for (const [path, { label, icon, children }] of Object.entries(ADMIN_PAGES)) {
      navigation.push({ path, to: lastSubpage.current[path] || path, label: t(label), icon, selected: adminPage === path,
        children: children?.map(([to, key]) => ({ path: to, label: t(key), selected: pathname === to })) });
    }
  }
  const PageIcon = adminPage ? ADMIN_PAGES[adminPage].icon : ChatBubbleOutlineRounded;
  const childLinks = children => children.map(child => <ListItemButton key={child.path} component={Link} draggable={false} to={child.path}
    selected={child.selected} aria-current={child.selected ? 'page' : undefined} onClick={() => setDrawer(false)} className="nav-child">
    <ListItemText>{child.label}</ListItemText>
  </ListItemButton>);
  function renderSidebar(compact) {
    const toggleLabel = t(desktop ? (compact ? 'expandNav' : 'collapseNav') : (compact ? 'openNav' : 'closeNav'));
    const ToggleIcon = compact ? MenuRounded : desktop ? MenuOpenRounded : CloseRounded;
    return <Box className={compact ? 'sidebar sidebar--compact' : 'sidebar'}>
      <Box className="sidebar-heading">
        {!compact && <Brand t={t} />}
        <Tooltip title={toggleLabel} placement="right"><IconButton size="small" aria-label={toggleLabel}
          aria-expanded={desktop ? !compact : drawer} onClick={() => {
            if (desktop) setCollapsed(value => !value);
            else setDrawer(compact);
          }}><ToggleIcon /></IconButton></Tooltip>
      </Box>
      <List component="nav" aria-label={t('workspace')} disablePadding>
        {navigation.map(({ path, to = path, label, icon: Icon, selected, children }) => {
          // Sidebar mở: trang con hiện ngay dưới mục, mở / đóng bằng nút mũi tên (navOpen). Sidebar thu gọn: hover / focus
          // vào biểu tượng hiện submenu bên phải thay cho tooltip tên trang.
          const expanded = navOpen[path] !== false;
          const inline = !compact && children && expanded;
          const flyout = compact && children;
          const link = <Tooltip placement="right" classes={flyout ? { tooltip: 'nav-flyout' } : undefined}
              enterDelay={flyout ? 100 : undefined} leaveDelay={flyout ? 150 : undefined}
              // Bấm chuột vào một trang con làm mục vừa bấm trước đó (biểu tượng hoặc trang con khác) mất focus, và MUI
              // coi đó như rời chuột nên đóng submenu dù chuột vẫn nằm trên nó. Submenu chỉ đóng khi rời chuột hoặc Esc.
              open={navTip === path} onOpen={() => setNavTip(path)}
              onClose={event => { if (!(flyout && event?.type === 'blur')) setNavTip(current => current === path ? null : current); }}
              title={!compact ? '' : flyout ? <Box component="nav" aria-label={label}>
                <Typography className="nav-flyout-title">{label}</Typography>
                {childLinks(children)}
              </Box> : label}>
              <ListItemButton component={Link} draggable={false} to={to} selected={selected && !inline} aria-label={label}
                aria-current={selected && !children ? 'page' : undefined} onClick={() => setDrawer(false)}>
                <ListItemIcon><Icon fontSize="small" /></ListItemIcon>
                {!compact && <ListItemText>{label}</ListItemText>}
              </ListItemButton>
            </Tooltip>;
          const listId = `nav-children${path.replace(/\//g, '-')}`;
          return <Fragment key={path}>
            {!compact && children ? <ListItem component="div" disablePadding className="nav-group" secondaryAction={
              <IconButton size="small" className="nav-toggle" aria-label={t(expanded ? 'collapseSubnav' : 'expandSubnav')}
                aria-expanded={expanded} aria-controls={listId}
                onClick={() => setNavOpen(current => ({ ...current, [path]: !expanded }))}>
                {expanded ? <ExpandLessRounded fontSize="small" /> : <ExpandMoreRounded fontSize="small" />}
              </IconButton>}>{link}</ListItem> : link}
            {inline && <List component="div" disablePadding className="nav-children" id={listId} aria-label={label}>
              {childLinks(children)}
            </List>}
          </Fragment>;
        })}
      </List>
      {!compact && !desktop && !adminPage && history}
      <Stack component="footer" className="sidebar-user" spacing={1.25}>
        {compact ? <Tooltip title={signingOut ? '' : t('signOut')} placement="right">
          <IconButton aria-label={t('signOut')} onClick={signOut} loading={signingOut}>
            <LogoutRounded fontSize="small" />
          </IconButton>
        </Tooltip> : <>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            <Avatar className="account-avatar">{initials}</Avatar>
            <Box className="account-details"><Typography noWrap>{user.full_name}</Typography>
              <Typography noWrap variant="body2" color="text.secondary">{user.department} · {t(user.role)}</Typography></Box>
          </Stack>
          <Button variant="outlined" color="inherit" className="sidebar-logout" onClick={signOut}
            startIcon={<LogoutRounded fontSize="small" />} loading={signingOut} loadingPosition="start">{t('signOut')}</Button>
        </>}
      </Stack>
    </Box>;
  }
  return <Box className="workspace">
    {!adminPage && pathname !== '/chat' && <Navigate to="/chat" replace />}
    {renderSidebar(!desktop || collapsed)}
    {!desktop && <Drawer open={drawer} onClose={() => setDrawer(false)}>{renderSidebar(false)}</Drawer>}
    {desktop && !adminPage && <>
      <Box id="history-pane" ref={historyPane} style={{ width: historyOpen ? historyWidth : 0, '--history-width': `${historyWidth}px` }}
        className={['history-pane', !historyOpen && 'history-pane--closed', resizing && 'history-pane--resizing'].filter(Boolean).join(' ')}
        inert={!historyOpen}>{history}</Box>
      <div className="history-resizer" role="separator" aria-orientation="vertical" aria-controls="history-pane"
        aria-label={t('resizeHistory')} aria-valuemin={0} aria-valuemax={HISTORY.max}
        aria-valuenow={historyOpen ? historyWidth : 0} tabIndex={0}
        onPointerDown={startHistoryResize} onKeyDown={resizeHistoryByKey} />
    </>}
    <Box className="workarea">
      <Box component="header" className="topbar">
        {/* Tiêu đề trang: tên cuộc trò chuyện đang mở, hoặc tên trang quản trị. */}
        <Box className="topbar-title">
          {desktop && !adminPage && <Tooltip title={t(historyOpen ? 'hideHistory' : 'showHistory')}>
            <IconButton size="small" aria-label={t(historyOpen ? 'hideHistory' : 'showHistory')}
              aria-expanded={historyOpen} aria-controls="history-pane" onClick={() => setHistoryOpen(open => !open)}>
              <ViewSidebarOutlined fontSize="small" className="history-toggle-icon" />
            </IconButton>
          </Tooltip>}
          <PageIcon fontSize="small" />
          <Typography component="div" noWrap title={adminPage ? undefined : conversation.title || undefined}>
            {adminPage ? t(ADMIN_PAGES[adminPage].label) : conversation.title || t('newChat')}
          </Typography>
        </Box>
        {preferences}
      </Box>
      {error && <Alert severity="error" onClose={() => setError('')}>{t(error)}</Alert>}
      <Suspense fallback={<Box className="page-loading"><CircularProgress aria-label={t('load')} /></Box>}>
        <Chat t={t} hidden={Boolean(adminPage)} onExpired={onExpired}
          conversation={conversation} updateConversation={updateConversation} />
        {adminPage === '/users' && <Users t={t} user={user} onUser={onUser} onExpired={onExpired} />}
        {adminPage === '/traces' && (pathname.replace(/\/+$/, '') === '/traces/policy'
          ? <Policy t={t} onExpired={onExpired} /> : <Traces t={t} onExpired={onExpired} />)}
      </Suspense>
    </Box>
  </Box>;
}

function App() {
  const location = useLocation();
  const [language, setLanguage] = useState(() => {
    const saved = localStorage.getItem('dept-language');
    return Object.hasOwn(languages, saved) ? saved : 'vi';
  });
  const [mode, setMode] = useState(() => localStorage.getItem('dept-theme') === 'light' ? 'light' : 'dark');
  const [user, setUser] = useState(undefined);
  const reduced = useMediaQuery('(prefers-reduced-motion: reduce)');
  const t = useMemo(() => translator(language), [language]);
  const theme = useMemo(() => workspaceTheme(mode, reduced), [mode, reduced]);
  useEffect(() => { localStorage.setItem('dept-language', language); document.documentElement.lang = language; }, [language]);
  useEffect(() => { localStorage.setItem('dept-theme', mode); document.documentElement.dataset.mode = mode; }, [mode]);
  useEffect(() => { api('/session').then(({ user }) => setUser(user)).catch(() => setUser(null)); }, []);
  const preferences = <Preferences {...{ t, language, setLanguage, mode, setMode }} />;
  return <ThemeProvider theme={theme}><CssBaseline />
    {user === undefined ? <Box className="loading-screen"><CircularProgress aria-label={t('load')} /></Box>
      : !user ? (location.pathname === '/login' ? <Login {...{ t, preferences }} onLogin={setUser} />
        : <Navigate to="/login" replace state={{ from: location.pathname }} />)
        : location.pathname === '/login' ? <Navigate to={adminPageOf(location.state?.from || '') && user.role === 'admin' ? location.state.from : '/chat'} replace />
          : <Workspace {...{ t, preferences, user }} onUser={setUser} onExpired={() => setUser(null)} />}
  </ThemeProvider>;
}

createRoot(document.getElementById('root')).render(<BrowserRouter><App /></BrowserRouter>);
