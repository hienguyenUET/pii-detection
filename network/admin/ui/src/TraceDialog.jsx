import { useEffect, useRef, useState } from 'react';
import { Drawer, Menu, MenuItem, ListItemIcon, Tab, Tabs, useMediaQuery } from '@mui/material';
import { FixedButton } from './ui.jsx';
import { Icon } from './icons.jsx';
import TraceSteps from './TraceSteps.jsx';
import { ACTIVITY_KINDS, appName, duration, hostPort, kindBadge, localTime, num, serviceByPlaceholder } from './traceData.js';
import { AttributesView, ChatView, DetailsCard, EventsView, HttpMessage, MaskingColumn, ResultCard, download, kv, resultBadge, revealBody, revealEntity, useCopy } from './TraceViews.jsx';

// Span có Chat: span gốc (depth 0), upstream hoặc provider.
const isChatSpan = (span) => Boolean(span) && ((span.depth || 0) === 0 || span.name === 'upstream' || span.name === 'provider');
const stripDetail = ({ body, methods, ...rest }) => rest;  // body / methods là dữ liệu hiển thị, không đưa vào JSON tải về

// Panel chi tiết trace: Drawer phủ từ phải.
export function TraceDialog({ open, onClose, nav, trace, connection, loading, error, isAdmin }) {
  const reduced = useMediaQuery('(prefers-reduced-motion: reduce)');
  let content;
  if (connection) content = <ConnectionContent row={connection} isAdmin={isAdmin} nav={nav} onClose={onClose} />;
  else if (error) content = <SimpleHead nav={nav} onClose={onClose} title="Chi tiết trace"><p className="error" role="alert">{error}</p></SimpleHead>;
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

// Dòng gộp (tunnel / HTTP / CONNECT bị từ chối): chỉ tab Tóm tắt, không có Spans, Chat hay Che dữ liệu.
function ConnectionContent({ row, isAdmin, nav, onClose }) {
  const kind = ACTIVITY_KINDS[row.kind] || row.kind;
  const note = row.kind === 'refused' ? 'CONNECT bị từ chối: proxy không mở kết nối tới host này.'
    : row.kind === 'http' ? 'HTTP thường: proxy chỉ ghi method và path đã chuẩn hoá (không có query, body, header).'
      : 'HTTPS đi tunnel: proxy không giải mã, không có nội dung request / response.';
  return <>
    <header className="td-head">
      <HeadNav nav={nav} title={<span className="td-title-row"><span className={`badge ${kindBadge(row.kind)}`}>{kind}</span>
        <span className="mono">{hostPort(row)}</span></span>}><CloseButton onClose={onClose} /></HeadNav>
      <Tabs value="summary" aria-label="Chế độ xem" className="td-tabs"><Tab value="summary" label="Tóm tắt" /></Tabs>
    </header>
    <div className="td-body">
      <section className="box connection-box" aria-label="Thông tin kết nối">
        <h3>Thông tin kết nối</h3>
        {kv([
          ['Loại', kind],
          ['Host / cổng', hostPort(row)],
          ...(row.kind === 'http' ? [['Method / path', `${row.method || '—'} ${row.path || ''}`]] : []),
          ['Ứng dụng', appName(row.client_app)],
          ...(isAdmin ? [['Máy gửi (IP)', row.client_addr || null]] : []),
          ['Lần đầu', localTime(row.first_seen)],
          ['Lần cuối', localTime(row.ts)],
          ['Số lần còn lưu', num(row.count)],
        ])}
        <p className="muted small">{note}</p>
      </section>
    </div>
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
  const canChat = isChatSpan(span);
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
              {canChat && <Tab value="chat" label="Chat" />}
              <Tab value="masking" label="Che dữ liệu" />
              <Tab value="summary" label="Tóm tắt" />
            </Tabs>
          </div>
          <div className="td-center-body" ref={centerRef} key={active}>
            {(active === 'request' || active === 'response') && <HttpMessage side={active} t={trace}
              view={format} onChange={setFormat} methods={methods} onPick={onPick} />}
            {active === 'attributes' && <AttributesView span={span} />}
            {active === 'events' && <EventsView t={trace} span={span} />}
            {active === 'chat' && <ChatView t={trace} methods={methods} onPick={onPick} />}
            {active === 'masking' && <MaskingColumn t={trace} onJump={ph => jump('request', ph)} isAdmin={isAdmin} />}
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
