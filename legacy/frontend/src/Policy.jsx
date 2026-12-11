// Trang Policy masking (chỉ admin, trang con /traces/policy của Trace request): bộ policy có version mà proxy dùng
// cho mọi lớp che (dictionary, regex, ứng viên tên, NER, OCR / VLM trên ảnh). Chỉ xem: version mới được tạo và
// kích hoạt bằng network/proxy/policy_store.py. Dữ liệu từ GET /api/policy[?version=N] (backend chuyển từ proxy).
import { useEffect, useRef, useState } from 'react';
import { Alert, Box, Button, Chip, CircularProgress, MenuItem, Paper, Stack, Table, TableBody, TableCell,
  TableContainer, TableHead, TableRow, TextField, Typography } from '@mui/material';
import { RefreshRounded } from '@mui/icons-material';
import { api } from './api.js';
import FixedLabel from './FixedLabel.jsx';
import { formatTime } from './traceUi.jsx';

const NAME_SAMPLE = 8; // số từ mẫu hiện cho mỗi danh sách từ của names.json

function Section({ title, aside, children }) {
  return <Box component="section" className="policy-section">
    <Box className="trace-section-title"><Typography component="h3">{title}</Typography>{aside}</Box>
    {children}
  </Box>;
}

function Labels({ values, color, empty }) {
  if (!values?.length) return <Typography variant="body2" color="text.secondary">{empty}</Typography>;
  return <Box className="policy-chips">{values.map(value => <Chip key={value} label={value} size="small" color={color}
    variant="outlined" />)}</Box>;
}

function Departments({ t, policy }) {
  const rows = [...Object.entries(policy.departments || {}), ['default', policy.default]];
  return <Paper variant="outlined" className="directory">
    <TableContainer><Table size="small" aria-label={t('policyDepartments')}>
      <TableHead><TableRow>
        <TableCell>{t('department')}</TableCell><TableCell>{t('policyMasked')}</TableCell>
        <TableCell>{t('allowLabels')}</TableCell><TableCell>{t('blockLabels')}</TableCell><TableCell>{t('unscannedPolicy')}</TableCell>
        <TableCell>{t('policyPaths')}</TableCell>
      </TableRow></TableHead>
      <TableBody>{rows.map(([name, rule]) => <TableRow key={name}>
        <TableCell component="th" scope="row">{name === 'default'
          ? <Typography variant="body2" color="text.secondary">{t('policyDefault')}</Typography>
          : <Chip label={name} size="small" variant="outlined" />}</TableCell>
        <TableCell><Typography variant="body2">{t(rule.allow_labels?.length ? 'policyMaskedOthers' : 'policyMaskedAll')}</Typography></TableCell>
        <TableCell><Labels values={rule.allow_labels} color="success" empty={t('policyNone')} /></TableCell>
        <TableCell><Labels values={rule.block_labels} color="error" empty={t('policyNone')} /></TableCell>
        <TableCell><Chip size="small" color={rule.allow_unscanned_files ? 'default' : 'warning'}
          label={t(rule.allow_unscanned_files ? 'filesAllowed' : 'filesBlocked')} /></TableCell>
        <TableCell><Box className="policy-code-list policy-paths">{(rule.allowed_paths || []).map(path => <code key={path}>{path}</code>)}</Box></TableCell>
      </TableRow>)}</TableBody>
    </Table></TableContainer>
  </Paper>;
}

function Detection({ t, detection, defaults }) {
  const keys = Object.keys(defaults || {});
  return <Box component="dl" className="header-table header-table--plain">
    {keys.map(key => {
      const set = detection && typeof detection[key] === 'number';
      return <Box key={key} className="header-row"><dt>{key}</dt>
        <dd>{set ? detection[key] : defaults[key]} <Typography component="span" variant="body2" color="text.secondary">
          · {t(`policyHint_${key}`)}{set ? '' : ` · ${t('policyDefaultValue')}`}</Typography></dd></Box>;
    })}
  </Box>;
}

function Patterns({ t, patterns }) {
  return <Paper variant="outlined" className="directory">
    <TableContainer><Table size="small" aria-label={t('policyRegex')}>
      <TableHead><TableRow>
        <TableCell align="right">#</TableCell><TableCell>{t('policyRule')}</TableCell><TableCell>{t('filterLabel')}</TableCell>
        <TableCell>{t('policyPattern')}</TableCell><TableCell>{t('policyOptions')}</TableCell><TableCell>{t('policyState')}</TableCell>
      </TableRow></TableHead>
      <TableBody>{patterns.map((item, index) => {
        const enabled = item.enabled !== false;
        const options = [item.ignore_case && 'ignore_case', item.check && `check: ${item.check}`,
          item.canonical && `canonical: ${item.canonical}`].filter(Boolean);
        return <TableRow key={item.rule} className={enabled ? undefined : 'policy-disabled'}>
          <TableCell align="right">{index + 1}</TableCell>
          <TableCell><code>{item.rule}</code></TableCell>
          <TableCell><Chip label={item.label} size="small" variant="outlined" /></TableCell>
          <TableCell className="policy-pattern"><code title={item.pattern}>{item.pattern}</code></TableCell>
          <TableCell><Box className="policy-code-list">{options.map(option => <code key={option}>{option}</code>)}</Box></TableCell>
          <TableCell><Chip size="small" color={enabled ? 'success' : 'default'} label={t(enabled ? 'policyOn' : 'policyOff')} /></TableCell>
        </TableRow>;
      })}</TableBody>
    </Table></TableContainer>
  </Paper>;
}

function Terms({ t, terms }) {
  if (!terms.length) return <Alert severity="info" variant="outlined">{t('policyNoTerms')}</Alert>;
  return <Paper variant="outlined" className="directory">
    <TableContainer><Table size="small" aria-label={t('policyDictionary')}>
      <TableHead><TableRow>
        <TableCell>{t('policyRule')}</TableCell><TableCell>{t('filterLabel')}</TableCell>
        <TableCell>{t('policyValues')}</TableCell><TableCell>{t('policyState')}</TableCell>
      </TableRow></TableHead>
      <TableBody>{terms.map(item => {
        const enabled = item.enabled !== false;
        return <TableRow key={item.rule} className={enabled ? undefined : 'policy-disabled'}>
          <TableCell><code>{item.rule}</code></TableCell>
          <TableCell><Chip label={item.label} size="small" variant="outlined" /></TableCell>
          <TableCell><Labels values={item.values} empty={t('policyNone')} /></TableCell>
          <TableCell><Chip size="small" color={enabled ? 'success' : 'default'} label={t(enabled ? 'policyOn' : 'policyOff')} /></TableCell>
        </TableRow>;
      })}</TableBody>
    </Table></TableContainer>
  </Paper>;
}

function NameLists({ t, names }) {
  const lists = Object.entries(names || {}).filter(([key, value]) => !key.startsWith('_') && Array.isArray(value));
  return <Paper variant="outlined" className="directory">
    <TableContainer><Table size="small" aria-label={t('policyNames')}>
      <TableHead><TableRow>
        <TableCell>{t('policyList')}</TableCell><TableCell align="right">{t('policyCount')}</TableCell>
        <TableCell>{t('policySample')}</TableCell>
      </TableRow></TableHead>
      <TableBody>{lists.map(([key, values]) => <TableRow key={key}>
        <TableCell><code>{key}</code></TableCell>
        <TableCell align="right">{values.length}</TableCell>
        <TableCell className="policy-sample">{values.slice(0, NAME_SAMPLE).map(value => Array.isArray(value)
          ? value.join(' … ') : String(value)).join(' · ')}{values.length > NAME_SAMPLE ? ' …' : ''}</TableCell>
      </TableRow>)}</TableBody>
    </Table></TableContainer>
  </Paper>;
}

function Events({ t, events }) {
  return <Paper variant="outlined" className="directory">
    <TableContainer><Table size="small" aria-label={t('policyHistory')}>
      <TableHead><TableRow>
        <TableCell>{t('colTime')}</TableCell><TableCell>{t('policyAction')}</TableCell><TableCell>{t('policyVersion')}</TableCell>
        <TableCell>{t('policyAuthor')}</TableCell><TableCell>{t('policyNote')}</TableCell>
      </TableRow></TableHead>
      <TableBody>{events.map((event, index) => <TableRow key={index}>
        <TableCell>{formatTime(event.at, true)}</TableCell>
        <TableCell>{t(`policyEvent_${event.action}`)}</TableCell>
        <TableCell>v{event.version}</TableCell>
        <TableCell>{event.author}</TableCell>
        <TableCell>{event.note || '—'}</TableCell>
      </TableRow>)}</TableBody>
    </Table></TableContainer>
  </Paper>;
}

export default function Policy({ t, onExpired }) {
  const [version, setVersion] = useState(''); // '' = version đang kích hoạt
  const [reload, setReload] = useState(0);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const onExpiredRef = useRef(onExpired);
  onExpiredRef.current = onExpired;

  useEffect(() => {
    const request = new AbortController();
    setLoading(true);
    setError('');
    api(`/policy${version ? `?version=${version}` : ''}`, { signal: request.signal })
      .then(setData)
      .catch(failure => {
        if (failure.name === 'AbortError') return;
        if (failure.message === 'signInRequired') onExpiredRef.current();
        else setError(failure.message);
      }).finally(() => { if (!request.signal.aborted) setLoading(false); });
    return () => request.abort();
  }, [version, reload]);

  const item = data?.policy;
  const content = item?.content;
  const active = data?.versions?.find(entry => entry.active);
  const patterns = content?.regex?.patterns || [];
  const terms = content?.dictionary?.terms || [];

  return <Box component="main" className="users-page traces-page animate-page">
    <Box className="traces-content">
      <Box className="users-heading">
        <Box><Typography component="h1" className="section-title">{t('policyTitle')}</Typography>
          <Typography color="text.secondary">{t('tracesIntro_policy')}</Typography></Box>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
          <TextField select size="small" label={t('policyVersion')} value={version} className="policy-version"
            onChange={event => setVersion(event.target.value)} disabled={!data}
            slotProps={{ select: { displayEmpty: true }, inputLabel: { shrink: true } }}>
            <MenuItem value="">{t('policyActiveVersion', { version: active?.version ?? '—' })}</MenuItem>
            {(data?.versions || []).map(entry => <MenuItem key={entry.version} value={String(entry.version)}>
              v{entry.version} · {formatTime(entry.created_at, true)} · {entry.author}{entry.active ? ` · ${t('policyActive')}` : ''}
            </MenuItem>)}
          </TextField>
          <Button variant="outlined" color="inherit" startIcon={<RefreshRounded />}
            onClick={() => setReload(value => value + 1)}><FixedLabel keys={['refresh']}>{t('refresh')}</FixedLabel></Button>
        </Stack>
      </Box>
      {error && <Alert severity="error" sx={{ mb: 2 }} action={<Button color="inherit"
        onClick={() => setReload(value => value + 1)}><FixedLabel keys={['retry']}>{t('retry')}</FixedLabel></Button>}>{t(error)}</Alert>}
      {!item ? !error && <Box className="directory-loading"><CircularProgress size={24} aria-label={t('load')} /></Box>
        : <Stack spacing={3} className={loading ? 'is-refetching' : undefined}>
          {data.loaded_version !== active?.version && <Alert severity="warning">
            {t('policyNotLoaded', { active: active?.version ?? '—', loaded: data.loaded_version ?? '—' })}</Alert>}
          {!item.active && <Alert severity="info" variant="outlined">{t('policyOldVersion', { version: item.version })}</Alert>}
          <Paper variant="outlined" className="policy-summary">
            <Box component="dl" className="header-table header-table--plain">
              <Box className="header-row"><dt>{t('policyVersion')}</dt><dd>v{item.version} {item.active
                && <Chip size="small" color="success" label={t('policyActive')} />}</dd></Box>
              <Box className="header-row"><dt>{t('policyCreated')}</dt><dd>{formatTime(item.created_at, true)} · {item.author}</dd></Box>
              {item.active && <Box className="header-row"><dt>{t('policyActivated')}</dt>
                <dd>{formatTime(item.activated_at, true)} · {item.activated_by}</dd></Box>}
              <Box className="header-row"><dt>{t('policyNote')}</dt><dd>{item.note || '—'}</dd></Box>
              <Box className="header-row"><dt>sha256</dt><dd title={item.sha256}>{item.sha256.slice(0, 16)}…</dd></Box>
              <Box className="header-row"><dt>{t('policyLayers')}</dt><dd>{t('policyLayersValue', {
                regex: patterns.filter(entry => entry.enabled !== false).length,
                terms: terms.filter(entry => entry.enabled !== false).length,
              })}</dd></Box>
            </Box>
          </Paper>
          <Section title={t('policyDepartments')}><Departments t={t} policy={content.policy} /></Section>
          <Section title={t('policyDetection')}>
            <Detection t={t} detection={content.policy.detection} defaults={data.detection_defaults} /></Section>
          <Section title={`${t('policyRegex')} · ${patterns.length}`}
            aside={<Typography variant="body2" color="text.secondary">{t('policyRegexHint')}</Typography>}>
            <Patterns t={t} patterns={patterns} /></Section>
          <Section title={`${t('policyDictionary')} · ${terms.length}`}
            aside={<Typography variant="body2" color="text.secondary">{t('policyDictionaryHint')}</Typography>}>
            <Terms t={t} terms={terms} /></Section>
          <Section title={t('policyNames')}
            aside={<Typography variant="body2" color="text.secondary">{t('policyNamesHint')}</Typography>}>
            <NameLists t={t} names={content.names} /></Section>
          <Section title={t('policyHistory')}><Events t={t} events={data.events || []} /></Section>
        </Stack>}
    </Box>
  </Box>;
}
