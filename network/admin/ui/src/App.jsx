import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Avatar, Paper, Snackbar, Tab, Tabs, TextField } from '@mui/material';
import { AdminContext, FixedButton } from './ui.jsx';
import Endpoints from './Endpoints.jsx';
import { Seen, Versions } from './PolicyPages.jsx';
import Traces from './Traces.jsx';
import Monitoring from './Monitoring.jsx';

const TABS = [['endpoints', 'Endpoint'], ['seen', 'Đã gặp'], ['versions', 'Version'], ['traces', 'Traces'], ['monitoring', 'Monitoring']];
const initialTab = () => TABS.some(([key]) => key === location.hash.slice(1).split('/')[0]) ? location.hash.slice(1).split('/')[0] : 'endpoints';

export default function App() {
  const [me, setMe] = useState(null);
  const [checked, setChecked] = useState(false);
  const [tab, setTab] = useState(initialTab);
  const [preset, setPreset] = useState(null);
  const [notice, setNotice] = useState(null);
  const [loginError, setLoginError] = useState('');
  const [loggingIn, setLoggingIn] = useState(false);
  const [busy, setBusy] = useState(0);
  const [draft, setDraft] = useState(null);
  const [pendingEndpoint, setPendingEndpoint] = useState(null);
  const requests = useRef(new AbortController());
  const dirty = useRef(false);
  const flash = useCallback((message, error = false) => setNotice({ message, error, id: Date.now() }), []);
  const clearSession = useCallback(() => {
    requests.current.abort();
    requests.current = new AbortController();
    dirty.current = false;
    setMe(null); setDraft(null); setPendingEndpoint(null); setPreset(null); setNotice(null); setLoginError('');
  }, []);
  const api = useCallback(async (path, body) => {
    const signal = requests.current.signal;
    setBusy((n) => n + 1);
    try {
      const response = await fetch(path, { credentials: 'same-origin', signal, ...(body === undefined ? {} : {
        method: 'POST', body: JSON.stringify(body), headers: { 'content-type': 'application/json', 'x-dept-admin': '1' },
      }) });
      const data = await response.json().catch(() => ({}));
      signal.throwIfAborted();
      if (response.status === 401 && path !== '/api/login') clearSession();
      if (!response.ok) throw new Error(data.error || `Lỗi ${response.status}`);
      return data;
    } finally { setBusy((n) => Math.max(0, n - 1)); }
  }, [clearSession]);
  const navigate = useCallback((name, filters) => {
    setTab(name); setPreset(filters || null);
    history.replaceState(null, '', `#${name}`);
  }, []);
  useEffect(() => { api('/api/me').then(setMe).catch(() => {}).finally(() => setChecked(true)); }, [api]);
  useEffect(() => { document.body.classList.toggle('busy', busy > 0); }, [busy]);
  useEffect(() => {
    const before = (event) => { if (dirty.current) event.preventDefault(); };
    window.addEventListener('beforeunload', before);
    return () => window.removeEventListener('beforeunload', before);
  }, []);
  useEffect(() => {
    let active = true, last = null, warned = false;
    const poll = async () => {
      try {
        const response = await fetch('/dev/reload', { cache: 'no-store' });
        if (!active || !response.ok) return;
        const now = await response.json();
        if (!last) { last = now; return; }
        const changed = Object.keys({ ...last.files, ...now.files }).filter((name) => last.files[name] !== now.files[name]);
        if (now.boot === last.boot && !changed.length) return;
        if (now.boot === last.boot && changed.every((name) => /\.(css|svg)$/.test(name))) {
          document.querySelectorAll('link[rel=stylesheet]').forEach((link) => {
            const url = new URL(link.href); url.searchParams.set('v', Date.now()); link.href = url.href;
          });
          last = now; return;
        }
        if (dirty.current) {
          if (!warned) flash('Code Admin UI vừa đổi: lưu hoặc huỷ thay đổi, trang sẽ tự tải lại.', true);
          warned = true; return;
        }
        location.reload();
      } catch { /* Server có thể đang khởi động lại. */ }
    };
    poll();
    const timer = setInterval(poll, 1000);
    return () => { active = false; clearInterval(timer); };
  }, [flash]);
  async function login(event) {
    event.preventDefault();
    const form = event.currentTarget, data = new FormData(form);
    setLoggingIn(true); setLoginError('');
    try {
      const user = await api('/api/login', { username: data.get('username'), password: data.get('password') });
      form.reset(); setMe(user);
    } catch (error) { setLoginError(error.message); }
    finally { setLoggingIn(false); }
  }
  async function logout() {
    setLoggingIn(true); clearSession();
    try { await api('/api/logout', {}).catch(() => {}); } finally { setLoggingIn(false); }
  }
  if (!checked) return <p role="status" className="empty">Đang tải…</p>;
  if (!me) return <section className="login"><Paper component="form" onSubmit={login} className="card login-card">
    <div className="logo" aria-hidden="true" /><h1>Proxy Admin</h1>
    <p className="muted">Đăng nhập bằng tài khoản quản trị proxy.</p>
    <TextField label="Tên đăng nhập" name="username" autoComplete="username" required slotProps={{ htmlInput: { maxLength: 64 } }} />
    <TextField label="Mật khẩu" name="password" type="password" autoComplete="current-password" required />
    <p className="error" role="alert">{loginError}</p>
    <FixedButton className="primary w-wide" type="submit" disabled={loggingIn}>{loggingIn ? 'Đang đăng nhập…' : 'Đăng nhập'}</FixedButton>
  </Paper></section>;
  const context = { me, isAdmin: me.role === 'admin', api, flash, clearSession, navigate, draft, setDraft, dirty, pendingEndpoint, setPendingEndpoint };
  return <AdminContext.Provider value={context}>
    <header className="topbar">
      <div className="brand"><span className="logo sm" aria-hidden="true" />Proxy Admin</div>
      <Tabs value={tab} onChange={(_, value) => navigate(value)} variant="scrollable" scrollButtons="auto" aria-label="Trang quản trị">
        {TABS.map(([key, label]) => <Tab key={key} value={key} label={label} id={`nav-${key}`} aria-controls={`tab-${key}`} />)}
      </Tabs>
      <div className="who"><Avatar className="avatar">{me.username.slice(0, 1)}</Avatar><span className="who-name"><b>{me.username}</b><span>{context.isAdmin ? 'Quản trị' : 'Chỉ xem'}</span></span>
        <FixedButton className="ghost" onClick={logout}>Đăng xuất</FixedButton></div>
    </header>
    <main key={me.username}>
      {TABS.map(([key]) => <section key={key} id={`tab-${key}`} className="tab-panel" role="tabpanel" aria-labelledby={`nav-${key}`} hidden={tab !== key}>
        {key === 'endpoints' && <Endpoints active={tab === key} />}
        {key === 'seen' && <Seen active={tab === key} />}
        {key === 'versions' && <Versions active={tab === key} />}
        {key === 'traces' && <Traces active={tab === key} preset={preset} />}
        {key === 'monitoring' && <Monitoring active={tab === key} />}
      </section>)}
    </main>
    <Snackbar open={!!notice} key={notice?.id} autoHideDuration={notice?.error ? 10000 : 5000} onClose={() => setNotice(null)} anchorOrigin={{ vertical: 'top', horizontal: 'right' }}>
      <Alert severity={notice?.error ? 'error' : 'success'} onClose={() => setNotice(null)}>{notice?.message}</Alert>
    </Snackbar>
  </AdminContext.Provider>;
}
