import { Paper } from '@mui/material';
import { useEffect, useState } from 'react';
import { ActionMenu, FilterSelect, time, useAdmin } from './ui.jsx';
import { suggestId } from './endpointData.js';
// Endpoint › Đã gặp (API History cũ, thiết kế docs/design/2026-12-11-endpoint-exceptions-traces-traffic.md).
// Lọc: tất cả, hoặc chỉ API chưa khớp dòng nào trong bảng Endpoint (version đang kích hoạt).
const SCOPES = [['unmatched', 'Chưa có trong bảng Endpoint'], ['all', 'Tất cả endpoint']];
// Traffic không giải mã (traces.db, hosts_seen): HTTPS đi tunnel, HTTP thường, CONNECT bị từ chối.
const KINDS = { tunnel: ['HTTPS (tunnel)', 'tunnel'], http: ['HTTP', 'http'], refused: ['Bị từ chối', 'block'] };
const KIND_FILTER = [['', 'Mọi loại'], ...Object.entries(KINDS).map(([kind, [label]]) => [kind, label])];
export default function Traffic({ active }) {
  const { api, flash, isAdmin, navigate, setPendingEndpoint } = useAdmin();
  const [rows, setRows] = useState([]),
    [hosts, setHosts] = useState({ rows: [], error: null }),
    [scope, setScope] = useState('unmatched'),
    [kind, setKind] = useState('');
  async function load() {
    try {
      const data = await api('/api/seen');
      setRows(data.rows);
      setHosts({ rows: data.hosts || [], error: data.hosts_error || null });
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    }
  }
  useEffect(() => {
    if (active) load();
  }, [active]);
  async function clear() {
    if (!confirm('Xoá toàn bộ danh sách Traffic, gồm cả traffic không giải mã? (không ảnh hưởng trace request và bảng Endpoint)')) return;
    try {
      const result = await api('/api/seen/clear', {});
      flash(`Đã xoá ${result.deleted} endpoint và ${result.hosts_deleted ?? 0} dòng traffic không giải mã.`);
      load();
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    }
  }
  // Mở popup thêm endpoint / sub-endpoint đã điền sẵn ở mục Cấu hình (chưa ghi cho tới khi Áp dụng).
  function propose(draft, message) {
    setPendingEndpoint(draft);
    navigate('endpoints');
    flash(message);
  }
  const shown = rows.filter(row => scope === 'all' || !row.now?.endpoint);
  return <>
    <Paper className="card table-scroll" variant="outlined">
      <div className="card-head"><div><h3>Endpoint trên host được giải mã</h3>
        <p className="muted">Mọi API proxy đã gặp, kể cả request không có body (không lưu nội dung). Dòng tô vàng được cho qua mà không quét.</p></div>
        <div className="row"><FilterSelect label="Lọc endpoint" className="w-seen" value={scope} options={SCOPES} onChange={e => setScope(e.target.value)} />
          <ActionMenu aria-label="Thao tác Traffic" items={[
            { label: 'Tải lại', icon: 'refresh', onClick: load },
            ...(isAdmin ? [{ label: 'Xoá danh sách', icon: 'delete', className: 'danger', onClick: clear }] : [])
          ]} /></div></div>
      <table className="grid" aria-label="Endpoint đã gặp"><thead><tr>{['Host', 'Method', 'Path', 'Hiện tại', 'Số lần', 'Bị chặn', 'Status', 'Khoá body', 'Lần cuối', ''].map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
        <tbody>{shown.map((row, i) => {
          const now = row.now || { decision: 'block', label: 'Không đọc được bảng Endpoint' };
          return <tr key={i} className={now.decision === 'default' ? 'needs' : ''}>
            <td>{row.host}</td><td>{row.method}</td><td><code>{row.path}</code></td>
            <td><span className={`badge ${now.decision}`}>{now.label}</span>{now.endpoint && <div className="keys">{now.endpoint}</div>}</td>
            <td className="num">{row.count.toLocaleString('vi-VN')}</td><td className="num">{row.blocked.toLocaleString('vi-VN')}</td><td className="num">{row.last_status ?? '-'}</td>
            <td className="keys">{(row.body_keys || []).join(', ') || row.content_type || ''}</td><td>{time(row.last_seen)}</td>
            <td>{isAdmin && row.now && !now.endpoint && now.decision !== 'tunnel' && <ActionMenu items={[
              { label: 'Thêm vào bảng Endpoint', icon: 'add', 'aria-label': `Thêm API ${i + 1} vào bảng Endpoint`, onClick: () => propose(
                { id: suggestId(row), app: '', host: row.host, method: row.method, path: row.suggest_path, action: 'block',
                  note: `từ Endpoint › Đã gặp: ${row.method} ${row.path}` },
                'Đã thêm sub-endpoint nháp (Chặn). Đổi sang Cho qua / Che PII nếu cần rồi lưu.') }
            ]} />}</td>
          </tr>;
        })}</tbody></table>
      {!shown.length && <p className="muted empty">{scope === 'all' || !rows.length ? 'Chưa có endpoint nào.' : 'Mọi API đã gặp đều đã có trong bảng Endpoint.'}</p>}</Paper>
    <Hosts data={hosts} kind={kind} setKind={setKind} onPropose={propose} />
  </>;
}
function Hosts({ data, kind, setKind, onPropose }) {
  const { isAdmin } = useAdmin();
  const shown = data.rows.filter(row => !kind || row.kind === kind);
  const heads = ['Loại', 'Host', 'Cổng', 'Method', 'Path', ...(isAdmin ? ['Máy'] : []), 'Ứng dụng', 'Số lần', 'Lần đầu', 'Lần cuối', ...(isAdmin ? [''] : [])];
  return <Paper className="card table-scroll hosts-card" variant="outlined">
    <div className="card-head"><div><h3>Traffic không giải mã</h3>
      <p className="muted">Host ngoài bảng Endpoint: HTTPS đi tunnel nên proxy chỉ biết host và cổng; HTTP thường có thêm method và path (bỏ query).</p></div>
      <FilterSelect label="Lọc loại traffic" className="w-seen" value={kind} options={KIND_FILTER} onChange={e => setKind(e.target.value)} /></div>
    <table className="grid" aria-label="Traffic không giải mã"><thead><tr>{heads.map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
      <tbody>{shown.map((row, i) => {
        const [label, badge] = KINDS[row.kind] || [row.kind, 'tunnel'];
        return <tr key={i}>
          <td><span className={`badge ${badge}`}>{label}</span></td><td>{row.host}</td><td className="num">{row.port}</td>
          <td>{row.method || '-'}</td><td>{row.path ? <code>{row.path}</code> : <span className="muted">không giải mã</span>}</td>
          {isAdmin && <td>{row.client_addr || '-'}</td>}<td>{row.client_app || '-'}</td>
          <td className="num">{row.count.toLocaleString('vi-VN')}</td><td>{time(row.first_seen)}</td><td>{time(row.last_seen)}</td>
          {isAdmin && <td><ActionMenu items={[{ label: 'Thêm vào bảng Endpoint', icon: 'add', 'aria-label': `Thêm host ${row.host}`, onClick: () => onPropose(
            { kind: 'host', host: row.host, note: `từ Endpoint › Đã gặp: ${label}` },
            'Đã thêm endpoint nháp (Cho qua). Lưu để proxy bắt đầu giải mã host này; thêm sub-endpoint để Chặn / Che PII.') }]} /></td>}
        </tr>;
      })}</tbody></table>
    {!shown.length && <p className="muted empty">{data.error || (data.rows.length ? 'Không có dòng nào thuộc loại này.' : 'Chưa có traffic không giải mã nào.')}</p>}
  </Paper>;
}
