import { useEffect, useRef, useState } from 'react';
import { Alert, Avatar, Box, Button, Chip, CircularProgress, Dialog, DialogActions, DialogContent,
  DialogContentText, DialogTitle, IconButton, ListItemIcon, ListItemText, Menu, MenuItem, Paper,
  Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Typography } from '@mui/material';
import { AddRounded, DeleteOutlineRounded, EditOutlined, KeyOutlined, MoreHorizRounded } from '@mui/icons-material';
import { api } from './api.js';
import FixedLabel from './FixedLabel.jsx';

const operations = [
  { kind: 'edit', title: 'editUser', icon: EditOutlined },
  { kind: 'reset', title: 'resetPassword', icon: KeyOutlined },
  { kind: 'delete', title: 'deleteUser', icon: DeleteOutlineRounded },
];

function UserDialog({ dialog, onClose, departments, current, t, onDone }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const { kind, user } = dialog;
  const add = kind === 'add';
  const edit = kind === 'edit';
  const profile = add || edit;
  const remove = kind === 'delete';
  const reset = kind === 'reset';
  const title = add ? 'addUser' : operations.find(action => action.kind === kind).title;
  const submitKey = remove ? 'delete' : add ? 'addUser' : 'save';
  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    const body = Object.fromEntries(new FormData(event.currentTarget));
    const path = add ? '/users' : `/users/${encodeURIComponent(user.username)}${reset ? '/password' : ''}`;
    const method = add ? 'POST' : remove ? 'DELETE' : 'PUT';
    try {
      await api(path, { method, body: remove ? undefined : body });
      onDone(add ? 'added' : remove ? 'deleted' : reset ? 'reset' : 'saved', user?.username === current.username,
        reset || remove || (edit && body.username !== user.username));
    } catch (error) {
      if (error.message === 'signInRequired') onDone('', true, true);
      else setError(error.message);
    } finally {
      setBusy(false);
    }
  }
  return <Dialog open={dialog.open} onClose={busy ? undefined : onClose} fullWidth maxWidth="xs"
    aria-labelledby="user-dialog-title" slotProps={{ paper: { component: 'form', onSubmit: submit } }}>
    <DialogTitle id="user-dialog-title">{t(title)}</DialogTitle>
    <DialogContent>
      <Stack spacing={2} sx={{ pt: 0.75 }}>
        {error && <Alert severity="error">{t(error)}</Alert>}
        {remove && <DialogContentText>{t('deleteHelp', { name: user.full_name, username: user.username })}</DialogContentText>}
        {reset && <DialogContentText>{t('resetHelp', { username: user.username })}</DialogContentText>}
        {profile && <>
          <TextField name="username" label={t('username')} required disabled={busy}
            autoFocus={add} defaultValue={user?.username || ''}
            slotProps={{ htmlInput: { maxLength: 64, autoCapitalize: 'none' } }} autoComplete="off" />
          <TextField name="full_name" label={t('fullName')} defaultValue={user?.full_name || ''}
            slotProps={{ htmlInput: { maxLength: 100 } }} required autoFocus={edit} disabled={busy} />
          <TextField name="department" select label={t('department')} defaultValue={user?.department || dialog.department || departments[0]}
            required disabled={busy}>
            {departments.map(department => <MenuItem key={department} value={department}>{department}</MenuItem>)}
          </TextField>
          <TextField name="role" select label={t('role')} defaultValue={user?.role || 'user'} required disabled={busy}>
            {['user', 'admin'].map(role => <MenuItem key={role} value={role}>{t(role)}</MenuItem>)}
          </TextField>
        </>}
        {(add || reset) && <TextField name="password" type="password" label={t('password')} helperText={t('passwordHint')}
          slotProps={{ htmlInput: { minLength: 8, maxLength: 128 } }} autoComplete="new-password" required
          autoFocus={reset} disabled={busy} />}
      </Stack>
    </DialogContent>
    <DialogActions sx={{ px: 3, pb: 2.5 }}>
      <Button color="inherit" onClick={onClose} disabled={busy} autoFocus={remove}>
        <FixedLabel keys={['cancel']}>{t('cancel')}</FixedLabel></Button>
      <Button type="submit" variant="contained" color={remove ? 'error' : 'primary'} disabled={busy}>
        <FixedLabel keys={['load', submitKey]}>{t(busy ? 'load' : submitKey)}</FixedLabel>
      </Button>
    </DialogActions>
  </Dialog>;
}

export default function Users({ t, user, onUser, onExpired }) {
  const [data, setData] = useState(null);
  const [department, setDepartment] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [menu, setMenu] = useState(null);
  const [dialog, setDialog] = useState(null);
  const [version, setVersion] = useState(0);
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;
  useEffect(() => {
    const request = new AbortController();
    setError('');
    api('/users', { signal: request.signal }).then(setData).catch(error => {
      if (error.name === 'AbortError') return;
      if (error.message === 'signInRequired') onExpiredRef.current();
      else setError(error.message);
    });
    return () => request.abort();
  }, [version]);
  const rows = data?.users.filter(user => !department || user.department === department) || [];
  const departments = data?.departments || [];

  function closeDialog() { setDialog(previous => previous && { ...previous, open: false }); }
  async function done(message, self, invalidate) {
    closeDialog();
    if (self && invalidate) return onExpired();
    setNotice(message);
    setVersion(value => value + 1);
    if (self) {
      try { onUser((await api('/session')).user); }
      catch (error) {
        if (error.message === 'signInRequired') onExpired();
        else setError(error.message);
      }
    }
  }
  function openDialog(kind, selected) {
    setMenu(null);
    setNotice('');
    setDialog({ kind, user: selected, department, open: true, id: Date.now() });
  }

  return <Box component="main" className="users-page animate-page">
    <Box className="users-content">
      <Box className="users-heading">
        <Box><Typography component="h1" className="section-title">{t('users')}</Typography>
          <Typography color="text.secondary">{t('userIntro')}</Typography></Box>
        <Button variant="contained" startIcon={<AddRounded />} disabled={!departments.length}
          onClick={() => openDialog('add')}><FixedLabel keys={['addUser']}>{t('addUser')}</FixedLabel></Button>
      </Box>
      {notice && <Alert severity="success" onClose={() => setNotice('')} sx={{ mb: 2 }}>{t(notice)}</Alert>}
      {error && <Alert severity="error" sx={{ mb: 2 }} action={<Button color="inherit"
        onClick={() => setVersion(value => value + 1)}><FixedLabel keys={['retry']}>{t('retry')}</FixedLabel></Button>}>{t(error)}</Alert>}
      <Paper variant="outlined" className="directory">
        <Box className="directory-toolbar">
          <TextField select size="small" label={t('department')} value={department} disabled={!data}
            onChange={event => setDepartment(event.target.value)} sx={{ minWidth: 182 }}>
            <MenuItem value="">{t('allDepartments')}</MenuItem>
            {departments.map(department => <MenuItem key={department} value={department}>{department}</MenuItem>)}
          </TextField>
          {data && <Typography variant="body2" color="text.secondary">{t('accountCount', { count: rows.length })}</Typography>}
        </Box>
        {data ? <TableContainer>
          <Table aria-label={t('users')}>
            <TableHead><TableRow>
              <TableCell>{t('fullName')}</TableCell><TableCell>{t('department')}</TableCell>
              <TableCell>{t('role')}</TableCell><TableCell align="right">{t('actions')}</TableCell>
            </TableRow></TableHead>
            <TableBody>
              {rows.map(row => <TableRow key={row.username} hover>
                <TableCell component="th" scope="row"><Stack direction="row" spacing={1.5} sx={{ alignItems: 'center' }}>
                  <Avatar className="table-avatar" aria-hidden="true">{Array.from(row.full_name.trim())[0]?.toLocaleUpperCase()}</Avatar>
                  <Box><Typography fontWeight={650}>{row.full_name}</Typography>
                    <Typography variant="body2" color="text.secondary">@{row.username}</Typography></Box>
                </Stack></TableCell>
                <TableCell><Chip label={row.department} size="small" variant="outlined" /></TableCell>
                <TableCell><Chip label={t(row.role)} size="small" color={row.role === 'admin' ? 'primary' : 'default'} /></TableCell>
                <TableCell align="right"><IconButton size="small" aria-label={`${t('actions')} · ${row.username}`}
                  aria-haspopup="menu" aria-expanded={menu?.user.username === row.username}
                  onClick={event => setMenu({ anchor: event.currentTarget, user: row })}><MoreHorizRounded /></IconButton></TableCell>
              </TableRow>)}
              {!rows.length && <TableRow><TableCell colSpan={4} align="center" sx={{ py: 5 }}>{t('emptyUsers')}</TableCell></TableRow>}
            </TableBody>
          </Table>
        </TableContainer> : !error && <Box className="directory-loading"><CircularProgress size={24} aria-label={t('load')} /></Box>}
      </Paper>
      <Menu anchorEl={menu?.anchor} open={Boolean(menu)} onClose={() => setMenu(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }} transformOrigin={{ vertical: 'top', horizontal: 'right' }}>
        {operations.map(({ kind, title, icon: Icon }) => <MenuItem key={kind} onClick={() => openDialog(kind, menu.user)}
          sx={kind === 'delete' ? { color: 'error.main' } : undefined}>
          <ListItemIcon sx={{ color: 'inherit' }}><Icon fontSize="small" /></ListItemIcon><ListItemText>{t(title)}</ListItemText>
        </MenuItem>)}
      </Menu>
      {dialog && <UserDialog key={dialog.id} {...{ dialog, departments, t }} current={user} onClose={closeDialog} onDone={done} />}
    </Box>
  </Box>;
}
