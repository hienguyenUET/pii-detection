import { useState } from 'react';
import { AppBar, Avatar, Box, Breadcrumbs, Chip, Divider, Drawer, IconButton, List, ListItemButton, ListItemIcon, ListItemText, SvgIcon, Toolbar, Typography, useMediaQuery, useTheme } from '@mui/material';
import { FixedButton } from './ui.jsx';

export const NAV_ITEMS = [
  ['endpoints', 'Endpoint', 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z'],
  ['pii', 'PII', 'M4 7h16M4 17h16M8 4v6M16 14v6'],  // rule che PII (Keyword / Regex / Khoá JSON / NER / OCR), chỉ admin
  ['traces', 'Traces', 'M5 4h14v16H5zM8 8h8M8 12h5M8 16h8'],
  ['monitoring', 'Monitoring', 'M4 4v16h16M8 15v-4M12 15V7M16 15V9'],
  ['logs', 'Logs', 'M5 5h14M5 9h14M5 13h9M5 17h11'],
];
// Mục chỉ admin thấy: rule PII có thể chứa dữ liệu nội bộ, viewer không có tab con nào trong PII.
const ADMIN_ONLY = new Set(['pii']);
export const navItems = (isAdmin) => NAV_ITEMS.filter(([key]) => isAdmin || !ADMIN_ONLY.has(key));

export default function Shell({ me, tab, navigate, onLogout, children }) {
  const items = navItems(me.role === 'admin');
  const theme = useTheme();
  const mobile = useMediaQuery(theme.breakpoints.down('md'));
  const reduced = useMediaQuery('(prefers-reduced-motion: reduce)');
  const [menuOpen, setMenuOpen] = useState(false);
  const selected = items.find(([key]) => key === tab);
  return <>
    <Drawer variant={mobile ? 'temporary' : 'permanent'} open={!mobile || menuOpen} onClose={() => setMenuOpen(false)}
      transitionDuration={reduced ? 0 : 200} slotProps={{ paper: { className: 'app-sidebar' } }}>
      <Box className="sidebar-brand"><span className="logo" aria-hidden="true" /><div><Typography variant="subtitle1">Proxy Admin</Typography><Typography variant="caption" color="text.secondary">Console quản trị</Typography></div></Box>
      <Divider />
      <List component="nav" aria-label="Điều hướng chính" className="sidebar-nav">
        {items.map(([key, label, path], i) => <div key={key}>
          {(i === 0 || key === 'traces') && <Typography className="nav-group" variant="overline">{i === 0 ? 'Cấu hình' : 'Quan sát'}</Typography>}
          {/* Nút thay cho link: không hiện URL khi rê chuột, không bị trình duyệt kéo link khi bấm. */}
          <ListItemButton selected={tab === key} aria-current={tab === key ? 'page' : undefined}
            onClick={() => { navigate(key); setMenuOpen(false); }}>
            <ListItemIcon><SvgIcon viewBox="0 0 24 24" sx={{ fontSize: 20 }}><path d={path} fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></SvgIcon></ListItemIcon>
            <ListItemText primary={label} slotProps={{ primary: { fontSize: 14, fontWeight: tab === key ? 600 : 400 } }} />
          </ListItemButton>
        </div>)}
      </List>
      <Box className="sidebar-footer"><Divider /><Typography variant="caption" color="text.secondary">Cấu hình và giám sát dữ liệu AI</Typography></Box>
    </Drawer>
    <AppBar position="sticky" color="inherit" elevation={0} className="topbar">
      <Toolbar className="app-toolbar">
        {mobile && <IconButton aria-label="Mở điều hướng" onClick={() => setMenuOpen(true)} edge="start"><SvgIcon><path d="M4 6h16M4 12h16M4 18h16" fill="none" stroke="currentColor" strokeWidth="2" /></SvgIcon></IconButton>}
        <Breadcrumbs className="app-breadcrumb" separator="/" aria-label="Vị trí"><Typography variant="body2" color="text.secondary">Quản trị</Typography><Typography variant="body2" color="text.primary">{selected?.[1]}</Typography></Breadcrumbs>
        <div className="who"><Chip size="small" variant="outlined" label={me.role === 'admin' ? 'Quản trị viên' : 'Chỉ xem'} className="role-chip" />
          <Avatar className="avatar">{me.username.slice(0, 1)}</Avatar><Typography variant="body2" className="who-username">{me.username}</Typography>
          <FixedButton className="ghost" icon="logout" onClick={onLogout}>Đăng xuất</FixedButton></div>
      </Toolbar>
    </AppBar>
    <main className="app-main">{children}</main>
  </>;
}
