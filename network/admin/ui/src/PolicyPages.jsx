import { Paper, TextField } from "@mui/material";
import { useEffect, useState } from 'react';
import { ActionMenu, FixedButton, time, useAdmin } from './ui.jsx';

const EVENT_LABELS = { create: 'Sửa rule', activate: 'Kích hoạt', tag: 'Tạo version' };

// Version = bản chụp rule hiện có (keyword, regex, tên người, NER / OCR), tạo lúc nào cũng được; bảng endpoint không
// thuộc version. Kích hoạt một version là quay rule về lúc chụp.
export function Versions({ active }) {
  const { api, flash, isAdmin } = useAdmin();
  const [data, setData] = useState({ versions: [], events: [], revision: null, tagged: true }),
    [busy, setBusy] = useState(false), [note, setNote] = useState('');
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
  async function run(work) {
    setBusy(true);
    try {
      await work();
      await load();
    } catch (error) {
      if (error.name !== 'AbortError') flash(error.message, true);
    } finally {
      setBusy(false);
    }
  }
  const create = () => run(async () => {
    const result = await api('/api/versions', { note });
    flash(`Đã tạo v${result.version} từ rule hiện có (r${data.revision}).`);
    setNote('');
  });
  const activate = (tag) => {
    if (!confirm(`Kích hoạt v${tag}? Rule (keyword, regex, tên người, NER / OCR) quay về lúc chụp v${tag}; bảng endpoint giữ nguyên.`)) return;
    run(async () => {
      const result = await api(`/api/versions/${tag}/activate`, { note: '' });
      flash(`Đã kích hoạt v${tag} (bản sửa r${result.revision}).`);
    });
  };
  // Nhiều version có thể chụp cùng một bản sửa: chỉ version mới nhất của bản đang chạy hiện "Đang dùng",
  // các version cũ hơn cùng nội dung ghi "giống vN" (kích hoạt chúng không đổi gì).
  const current = data.versions.find(v => v.active);
  const status = v => v.active ? (v.tag === current.tag ? <span className="badge active">Đang dùng</span>
    : <span className="muted small">giống v{current.tag}</span>) : isAdmin && <ActionMenu disabled={busy} items={[
      { label: 'Kích hoạt', icon: 'activate', 'aria-label': `Kích hoạt version ${v.tag}`, onClick: () => activate(v.tag) }
    ]} />;
  return <>
    <Paper component="section" className="card version-panel" variant="outlined" aria-label="Tạo version">
      <div className="card-head"><div><h3>Tạo version</h3>
        <p>Rule đang chạy: bản sửa <strong>r{data.revision ?? '—'}</strong>
          {data.revision != null && !data.tagged && <span className="muted"> · chưa có version nào chụp bản này</span>}</p>
      </div></div>
      {isAdmin && <div className="row">
        <TextField label="Ghi chú version" size="small" value={note} onChange={e => setNote(e.target.value)}
          slotProps={{ htmlInput: { maxLength: 300 } }} />
        <FixedButton className="primary w-wide" icon="save" disabled={busy} onClick={create}>Tạo version</FixedButton>
      </div>}
      <p className="muted small">Version chụp keyword, regex, tên người và ngưỡng NER / OCR đang chạy; tạo lúc nào cũng được, kể cả khi không có thay đổi. Sửa rule có hiệu lực ngay, không cần tạo version. Bảng endpoint không thuộc version.</p>
    </Paper>
    <Paper className="card table-scroll" variant="outlined"><div className="card-head"><h3>Version policy</h3><FixedButton icon="refresh" onClick={load}>Tải lại</FixedButton></div>
      <table className="grid" aria-label="Version policy"><thead><tr>{['STT', 'Version', 'Bản sửa', 'Tạo lúc', 'Người tạo', 'Ghi chú', 'SHA-256', ''].map((h, i) => <th key={i} className={h === 'STT' ? 'num' : undefined}>{h}</th>)}</tr></thead>
      <tbody>{data.versions.map((v, i) => <tr key={v.tag}><td className="num">{i + 1}</td><td className="num">v{v.tag}</td><td className="num">r{v.version}</td><td>{time(v.created_at)}</td><td>{v.author}</td><td>{v.note}</td><td><code>{v.sha256.slice(0, 12)}</code></td>
        <td>{status(v)}</td></tr>)}</tbody></table></Paper>
    <Paper className="card table-scroll" variant="outlined"><h3>Lịch sử</h3><table className="grid" aria-label="Lịch sử version"><thead><tr>{['STT', 'Lúc', 'Việc', 'Version', 'Bản sửa', 'Người làm', 'Ghi chú'].map(h => <th key={h} className={h === 'STT' ? 'num' : undefined}>{h}</th>)}</tr></thead>
      <tbody>{data.events.map((e, i) => <tr key={i}><td className="num">{i + 1}</td><td>{time(e.at)}</td><td>{EVENT_LABELS[e.action] || e.action}</td>
        <td className="num">{e.tag ? `v${e.tag}` : ''}</td><td className="num">r{e.version}</td><td>{e.author}</td><td>{e.note}</td></tr>)}</tbody></table></Paper>
  </>;
}
