import { Checkbox, FormControlLabel, Paper } from "@mui/material";
import { useEffect, useState } from 'react';
import { FixedButton, time, useAdmin } from './ui.jsx';
import { suggestId } from './endpointData.js';
const NEEDS = new Set(['unknown-block', 'unknown-pass']);
export function Seen({
  active
}) {
  const {
    api,
    flash,
    isAdmin,
    navigate,
    setPendingEndpoint
  } = useAdmin();
  const [rows, setRows] = useState([]),
    [onlyOpen, setOnlyOpen] = useState(true);
  async function load() {
    try {
      setRows((await api('/api/seen')).rows);
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    }
  }
  useEffect(() => {
    if (active) load();
  }, [active]);
  const shown = rows.filter(row => !onlyOpen || NEEDS.has(row.now?.decision));
  return <>
    <div className="section-head"><div><h2>Endpoint proxy đã gặp</h2><p className="muted">Chỉ lưu host, method, path (đoạn giống id thay bằng {'{id}'}) và tên khoá body; không có nội dung. Cột “Hiện tại” tính theo version đang kích hoạt.</p></div>
      <div className="row"><FormControlLabel className="inline" control={<Checkbox checked={onlyOpen} onChange={e => setOnlyOpen(e.target.checked)} />} label="Chỉ endpoint cần cấu hình" />
        <FixedButton onClick={load}>Tải lại</FixedButton>{isAdmin && <FixedButton className="ghost" onClick={async () => {
          if (!confirm('Xoá toàn bộ danh sách endpoint đã gặp? (không ảnh hưởng bảng endpoint)')) return;
          try {
            const result = await api('/api/seen/clear', {});
            flash(`Đã xoá ${result.deleted} dòng.`);
            load();
          } catch (error) {
            if (error.name !== 'AbortError') flash(error.message, true);
          }
        }}>Xoá danh sách</FixedButton>}</div></div>
    <Paper className="card table-scroll" variant="outlined"><table className="grid"><thead><tr>{['Host', 'Method', 'Path', 'Hiện tại', 'Số lần', 'Bị chặn', 'Status', 'Khoá body', 'Lần cuối', ''].map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
      <tbody>{shown.map((row, i) => {
            const now = row.now || {
              decision: 'unknown-block',
              label: 'Không đọc được bảng endpoint'
            };
            return <tr key={i} className={NEEDS.has(now.decision) ? 'needs' : ''}>
          <td>{row.host}</td><td>{row.method}</td><td><code>{row.path}</code></td>
          <td><span className={`badge ${now.decision}`}>{now.label}</span>{now.endpoint && <div className="keys">{now.endpoint}</div>}</td>
          <td className="num">{row.count.toLocaleString('vi-VN')}</td><td className="num">{row.blocked.toLocaleString('vi-VN')}</td><td className="num">{row.last_status ?? '-'}</td>
          <td className="keys">{(row.body_keys || []).join(', ') || row.content_type || ''}</td><td>{time(row.last_seen)}</td>
          <td>{isAdmin && NEEDS.has(now.decision) && <FixedButton onClick={() => {
                  setPendingEndpoint({
                    id: suggestId(row),
                    app: '',
                    host: row.host,
                    method: row.method,
                    path: row.suggest_path,
                    action: 'block',
                    note: `từ Đã gặp: ${row.method} ${row.path}`
                  });
                  navigate('endpoints');
                  flash('Đã thêm dòng nháp. Chọn hành động (Che + parser / Cho qua / Chặn) rồi lưu.');
                }}>Cấu hình</FixedButton>}</td>
        </tr>;
          })}</tbody></table>{!shown.length && <p className="muted empty">Chưa có endpoint nào.</p>}</Paper>
  </>;
}
export function Versions({
  active
}) {
  const {
    api,
    flash,
    isAdmin,
    setDraft
  } = useAdmin();
  const [data, setData] = useState({
      versions: [],
      events: []
    }),
    [activating, setActivating] = useState(false);
  async function load() {
    try {
      setData(await api('/api/versions'));
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    }
  }
  useEffect(() => {
    if (active) load();
  }, [active]);
  async function activate(version) {
    if (!confirm(`Kích hoạt v${version}? Proxy dùng version này cho mọi request trong vài giây.`)) return;
    setActivating(true);
    try {
      await api(`/api/versions/${version}/activate`, {
        note: ''
      });
      flash(`Đã kích hoạt v${version}.`);
      setDraft(null);
      await load();
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    } finally {
      setActivating(false);
    }
  }
  return <>
    <div className="section-head"><div><h2>Version policy</h2><p className="muted">Mỗi version là cả bộ policy (rule che + bảng endpoint), không sửa được. Kích hoạt version cũ để quay lại.</p></div><FixedButton onClick={load}>Tải lại</FixedButton></div>
    <Paper className="card table-scroll" variant="outlined"><table className="grid"><thead><tr>{['Version', 'Tạo lúc', 'Người tạo', 'Ghi chú', 'SHA-256', ''].map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
      <tbody>{data.versions.map(v => <tr key={v.version}><td className="num">v{v.version}</td><td>{time(v.created_at)}</td><td>{v.author}</td><td>{v.note}</td><td><code>{v.sha256.slice(0, 12)}</code></td>
        <td>{v.active ? <span className="badge active">Đang dùng</span> : isAdmin && <FixedButton disabled={activating} onClick={() => activate(v.version)}>Kích hoạt</FixedButton>}</td></tr>)}</tbody></table></Paper>
    <Paper className="card table-scroll" variant="outlined"><h3>Lịch sử</h3><table className="grid"><thead><tr>{['Lúc', 'Việc', 'Version', 'Người làm', 'Ghi chú'].map(h => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>{data.events.map((e, i) => <tr key={i}><td>{time(e.at)}</td><td>{{
                create: 'Tạo',
                activate: 'Kích hoạt'
              }[e.action] || e.action}</td><td className="num">v{e.version}</td><td>{e.author}</td><td>{e.note}</td></tr>)}</tbody></table></Paper>
  </>;
}
