import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Paper, Snackbar, TextField, Typography } from '@mui/material';
import { AdminContext, FixedButton } from './ui.jsx';
import Endpoints from './Endpoints.jsx';
import Shell, { NAV_ITEMS } from './Shell.jsx';
import { Seen, Versions } from './PolicyPages.jsx';
import Traces from './Traces.jsx';
import Monitoring from './Monitoring.jsx';
import Rules from './Rules.jsx';
import Logs from './Logs.jsx';

const TABS = NAV_ITEMS.map(([key, label]) => [key, label]);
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
  const dirtySections = useRef(new Set());
  const markDirty = useCallback((section, changed) => {
    if (changed) dirtySections.current.add(section);
    else dirtySections.current.delete(section);
    dirty.current = dirtySections.current.size > 0;
  }, []);
  const refreshEndpoints = useCallback(() => {
    if (!dirtySections.current.has('endpoints')) setDraft(null);
  }, []);
  const flash = useCallback((message, error = false) => setNotice({ message, error, id: Date.now() }), []);
  const clearSession = useCallback(() => {
    requests.current.abort();
    requests.current = new AbortController();
    dirty.current = false;
    dirtySections.current.clear();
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
  if (!me) return <section className="login">
    <div className="login-story"><div className="login-brand"><span className="logo" aria-hidden="true" /><Typography variant="h6">Proxy Admin</Typography></div>
      <div><Typography component="h1" variant="h3">Kiểm soát dữ liệu.<br />An tâm sử dụng AI.</Typography>
        <Typography className="login-intro">Quản lý quy tắc truy cập, kiểm tra request và theo dõi hoạt động proxy trong một không gian làm việc.</Typography>
        <div className="login-features"><div>01 <span>Quy tắc endpoint</span></div><div>02 <span>Theo dõi request</span></div><div>03 <span>Giám sát policy</span></div></div></div>
      <Typography variant="caption">Console quản trị dữ liệu AI</Typography>
    </div>
    <div className="login-form-wrap"><Paper variant="outlined" component="form" onSubmit={login} className="login-card">
      <Typography variant="overline" color="primary">Chào mừng trở lại</Typography><Typography component="h2" variant="h5">Đăng nhập tài khoản</Typography>
      <p className="muted">Sử dụng tài khoản quản trị proxy của bạn.</p>
      <TextField label="Tên đăng nhập" name="username" autoComplete="username" required slotProps={{ htmlInput: { maxLength: 64 } }} fullWidth />
      <TextField label="Mật khẩu" name="password" type="password" autoComplete="current-password" required fullWidth />
      <p className="error" role="alert">{loginError}</p>
      <FixedButton className="primary w-wide" icon="login" type="submit" disabled={loggingIn}>{loggingIn ? 'Đang đăng nhập…' : 'Đăng nhập'}</FixedButton>
    </Paper></div>
  </section>;
  const context = { me, isAdmin: me.role === 'admin', api, flash, clearSession, navigate, draft, setDraft, dirty, markDirty, refreshEndpoints, pendingEndpoint, setPendingEndpoint };
  return <AdminContext.Provider value={context}>
    <Shell me={me} tab={tab} navigate={navigate} onLogout={logout}>
      {TABS.map(([key, label]) => <section key={key} id={`tab-${key}`} className="tab-panel" role="region" aria-label={label} hidden={tab !== key}>
        {key === 'endpoints' && <Endpoints active={tab === key} />}
        {key === 'rules' && <Rules active={tab === key} />}
        {key === 'seen' && <Seen active={tab === key} />}
        {key === 'versions' && <Versions active={tab === key} />}
        {key === 'traces' && <Traces active={tab === key} preset={preset} />}
        {key === 'monitoring' && <Monitoring active={tab === key} />}
        {key === 'logs' && <Logs active={tab === key} />}
      </section>)}
    </Shell>
    <Snackbar open={!!notice} key={notice?.id} autoHideDuration={notice?.error ? 10000 : 5000} onClose={() => setNotice(null)} anchorOrigin={{ vertical: 'top', horizontal: 'right' }}>
      <Alert severity={notice?.error ? 'error' : 'success'} onClose={() => setNotice(null)}>{notice?.message}</Alert>
    </Snackbar>
  </AdminContext.Provider>;
}
