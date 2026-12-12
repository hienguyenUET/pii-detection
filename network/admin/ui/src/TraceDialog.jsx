import { useEffect, useRef, useState } from 'react';
import { Drawer, Menu, MenuItem, ListItemIcon, Tab, Tabs, useMediaQuery } from '@mui/material';
import { FixedButton, useAdmin } from './ui.jsx';
import { Icon } from './icons.jsx';
import TraceSteps from './TraceSteps.jsx';
import { ROLES, appName, compareRequests, curlOf, duration, localTime, num, parseJson, serviceByPlaceholder, shortId } from './traceData.js';
import { AttributesView, ChatView, DetailsCard, EventsView, HttpMessage, MaskingColumn, ResultCard, download, kv, resultBadge, revealBody, revealEntity, useCopy } from './TraceViews.jsx';

const stripDetail = ({ body, methods, ...rest }) => rest;  // body / methods là dữ liệu hiển thị, không đưa vào JSON tải về

// Panel chi tiết trace: Drawer phủ từ phải.
export function TraceDialog({ open, onClose, nav, trace, loading, error, isAdmin }) {
  const reduced = useMediaQuery('(prefers-reduced-motion: reduce)');
  let content;
  if (error) content = <SimpleHead nav={nav} onClose={onClose} title="Chi tiết trace"><p className="error" role="alert">{error}</p></SimpleHead>;
  else if (trace) content = <TraceContent key={trace.id} trace={trace} isAdmin={isAdmin} nav={nav} onClose={onClose} />;
  else content = <SimpleHead nav={nav} onClose={onClose} title="Chi tiết trace"><p role="status" className="muted">Đang tải…</p></SimpleHead>;
  return <Drawer anchor="right" open={open} onClose={onClose} className="trace-drawer-root"
    transitionDuration={reduced ? 0 : { enter: 240, exit: 180 }}
    slotProps={{ paper: { className: 'trace-dialog', role: 'dialog', 'aria-modal': true, 'aria-label': 'Chi tiết trace' } }}>
    {open && content}
  </Drawer>;
}

function HeadNav({ nav, title, meta, children }) {
  return <div className="td-head-row">
    <h2 className="td-title">{title}</h2>
    <span className="spacer" />
    {meta}
    <div className="td-nav">
      <FixedButton className="ghost icon" aria-label="Trước" title="Trước (↑ hoặc k)" disabled={!nav.hasPrev} onClick={nav.onPrev}><Icon name="up" /></FixedButton>
      <FixedButton className="ghost icon" aria-label="Sau" title="Sau (↓ hoặc j)" disabled={!nav.hasNext} onClick={nav.onNext}><Icon name="down" /></FixedButton>
    </div>
    {children}
  </div>;
}

const CloseButton = ({ onClose }) => <FixedButton className="ghost icon" aria-label="Đóng" title="Đóng (Esc)" onClick={onClose}><Icon name="close" /></FixedButton>;

function SimpleHead({ nav, onClose, title, children }) {
  return <>
    <header className="td-head"><HeadNav nav={nav} title={title}><CloseButton onClose={onClose} /></HeadNav></header>
    <div className="td-body">{children}</div>
  </>;
}

function TraceContent({ trace, isAdmin, nav, onClose }) {
  const copy = useCopy();
  const [selected, setSelected] = useState(0);
  const [active, setActive] = useState('request');
  const [format, setFormat] = useState('Pretty');
  const [search, setSearch] = useState('');
  const [menu, setMenu] = useState(null);
  const centerRef = useRef(null);
  const target = useRef(null);
  const spans = trace.spans || [];
  const span = spans[selected] || null;
  const methods = trace.methods || serviceByPlaceholder(trace.findings || []);
  const title = `${trace.method || ''} ${trace.path || ''}`.trim() || trace.id;

  function selectSpan(index) {
    setSelected(index);
    setActive(spans[index].depth ? 'attributes' : 'request');
  }

  function jump(tab, ph) {
    target.current = ph;
    setActive(tab);
  }
  useEffect(() => {
    if (!target.current) return;
    const reveal = active === 'masking' ? revealEntity : revealBody;
    reveal(centerRef.current, target.current);
    target.current = null;
  }, [active]);

  const downloadJson = () => download(`trace-${trace.id}.json`, JSON.stringify(stripDetail(trace), null, 2));
  const onPick = ph => jump('masking', ph);
  return <>
    <header className="td-head">
      <HeadNav nav={nav} title={title} meta={<div className="td-meta">
        <code>{trace.id}</code>{resultBadge(trace)}<span>{duration(trace.duration_ms)}</span>
      </div>}>
        <FixedButton className="ghost icon" aria-label="Thao tác với trace" title="Thao tác" aria-haspopup="menu"
          aria-expanded={!!menu} onClick={(event) => setMenu(event.currentTarget)}><Icon name="dots" filled /></FixedButton>
        <Menu anchorEl={menu} open={!!menu} onClose={() => setMenu(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
          transformOrigin={{ vertical: 'top', horizontal: 'right' }} slotProps={{ paper: { className: 'dropdown-menu' } }}>
          <MenuItem onClick={() => { setMenu(null); downloadJson(); }}><ListItemIcon><Icon name="download" /></ListItemIcon>Tải trace JSON</MenuItem>
          <MenuItem onClick={() => { setMenu(null); copy(trace.id, 'Trace ID'); }}><ListItemIcon><Icon name="copy" /></ListItemIcon>Sao chép Trace ID</MenuItem>
          <MenuItem disabled={!trace.request?.body} onClick={() => { setMenu(null); copy(trace.request.body, 'body request (đã che)'); }}><ListItemIcon><Icon name="copy" /></ListItemIcon>Sao chép request JSON</MenuItem>
          <MenuItem disabled={!trace.request?.url} onClick={() => { setMenu(null); copy(curlOf(trace.request), 'lệnh cURL'); }}><ListItemIcon><Icon name="terminal" /></ListItemIcon>Sao chép lệnh cURL</MenuItem>
        </Menu>
        <CloseButton onClose={onClose} />
      </HeadNav>
      <label className="span-search">
        <Icon name="search" size={17} />
        <input type="search" aria-label="Lọc span theo tên" placeholder="Tìm bước xử lý" maxLength={100}
          value={search} onChange={event => setSearch(event.target.value)} />
      </label>
    </header>
    <div className="td-body">
      <div className="td-cols">
        <TraceSteps spans={spans} selected={selected} search={search}
          onSelect={selectSpan} findings={trace.findings || []} />
        <section className="td-center" aria-label="Chi tiết span">
          <div className="td-center-nav">
            <Tabs className="td-center-head" value={active} onChange={(_, value) => setActive(value)}
              variant="scrollable" scrollButtons="auto" allowScrollButtonsMobile aria-label="Nội dung span">
              <Tab value="request" label="Request" />
              <Tab value="response" label="Response" />
              <Tab value="attributes" label="Attributes" />
              <Tab value="events" label="Events" />
              <Tab value="masking" label="Che dữ liệu" />
              {trace.previous_id && <Tab value="compare" label="So sánh" />}
              <Tab value="summary" label="Tóm tắt" />
            </Tabs>
          </div>
          <div className="td-center-body" ref={centerRef} key={active}>
            {(active === 'request' || active === 'response') && <HttpMessage side={active} t={trace}
              view={format} onChange={setFormat} methods={methods} onPick={onPick} />}
            {active === 'attributes' && <AttributesView span={span} />}
            {active === 'events' && <EventsView t={trace} span={span} />}
            {active === 'masking' && <MaskingColumn t={trace} onJump={ph => jump('request', ph)} isAdmin={isAdmin} />}
            {active === 'compare' && trace.previous_id && <CompareView trace={trace} />}
            {active === 'summary' && <div className="td-summary">
              <ResultCard t={trace} />
              <DetailsCard t={trace} isAdmin={isAdmin} />
              <ChatView t={trace} methods={methods} onPick={onPick} />
            </div>}
          </div>
        </section>
      </div>
    </div>
  </>;
}

// So sánh với request trước cùng hội thoại hoặc cùng ứng dụng + máy gửi + path (previous_id của API), như diff của
// claude-tap. Chỉ trên bản đã che; chữ hiện qua React (escape).
function CompareView({ trace }) {
  const { api } = useAdmin();
  const [previous, setPrevious] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    setPrevious(null);
    setError('');
    api(`/api/traces/${encodeURIComponent(trace.previous_id)}`).then(data => { if (live) setPrevious(data); })
      .catch(failure => { if (live && failure.name !== 'AbortError') setError(failure.message); });
    return () => { live = false; };
  }, [api, trace.previous_id]);
  if (error) return <p className="error" role="alert">{error}</p>;
  if (!previous) return <p className="muted" role="status">Đang tải request trước…</p>;
  const before = parseJson(previous.request?.body), after = trace.body ?? parseJson(trace.request?.body);
  if (!before || !after) return <p className="muted">Một trong hai request không có body đã lưu để so sánh.</p>;
  const diff = compareRequests(before, after);
  const [head, removed, added, tail] = diff.system.parts;
  const changes = diff.turns.filter(turn => turn.status !== 'same').length;
  return <div className="compare-view">
    <p className="muted small">So với request trước <code title={previous.id}>{shortId(previous.id)}</code> lúc {localTime(previous.ts)}:{' '}
      {changes ? `${num(changes)} lượt khác` : 'không khác lượt nào'}{diff.system.changed ? ', system prompt đổi' : ''}
      {diff.tools.added.length || diff.tools.removed.length ? ', danh sách tool đổi' : ''}.</p>
    {diff.model.before !== diff.model.after && <p>Model: <del>{diff.model.before || '—'}</del> → <ins>{diff.model.after || '—'}</ins></p>}
    {diff.system.changed && <section className="box" aria-label="System prompt">
      <h3>System prompt</h3>
      <pre className="diff-text">{head}{removed && <del>{removed}</del>}{added && <ins>{added}</ins>}{tail}</pre>
    </section>}
    {(diff.tools.added.length > 0 || diff.tools.removed.length > 0) && <section className="box" aria-label="Tool">
      <h3>Tool</h3>
      {diff.tools.added.map(name => <div key={`+${name}`} className="diff-line added">+ {name}</div>)}
      {diff.tools.removed.map(name => <div key={`-${name}`} className="diff-line removed">− {name}</div>)}
    </section>}
    <section className="box" aria-label="Các lượt hội thoại">
      <h3>Các lượt</h3>
      {diff.turns.map((turn, index) => <details key={index} className={`diff-line ${turn.status}`} open={turn.status !== 'same'}>
        <summary>{turn.status === 'added' ? '+ ' : turn.status === 'removed' ? '− ' : ''}{ROLES[turn.role] || turn.role}
          {turn.status === 'same' && <span className="muted small"> (giống)</span>}</summary>
        <pre className="diff-text">{turn.text}</pre>
      </details>)}
    </section>
  </div>;
}
