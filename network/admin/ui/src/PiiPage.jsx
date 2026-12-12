import { useEffect, useState } from 'react';
import { Tab, Tabs } from '@mui/material';
import { useAdmin } from './ui.jsx';
import Rules from './Rules.jsx';
import { Versions } from './PolicyPages.jsx';

// Tab PII: mỗi loại rule một tab con (Rules.jsx; Khoá JSON = rule theo khoá); Version là bản chụp rule hiện có. Rule tên người không có tab
// (vẫn chạy ở backend); link #pii/names cũ về Keyword.
// Rule chỉ admin xem (keyword có thể chứa dữ liệu nội bộ): viewer chỉ có tab Version.
export const PII_SUBS = [['keyword', 'Keyword'], ['regex', 'Regex'], ['keys', 'Khoá JSON'], ['detection', 'NER / OCR'], ['versions', 'Version']];
const subFromHash = (isAdmin) => {
  const name = location.hash.slice(1).split('/')[1];
  if (!isAdmin) return 'versions';
  return PII_SUBS.some(([key]) => key === name) ? name : 'keyword';
};
export default function PiiPage({ active }) {
  const { isAdmin } = useAdmin();
  const [sub, setSub] = useState(() => subFromHash(isAdmin));
  useEffect(() => { if (active) setSub(subFromHash(isAdmin)); }, [active, isAdmin]);
  const subs = isAdmin ? PII_SUBS : PII_SUBS.filter(([key]) => key === 'versions');
  return <>
    <div className="section-head"><div><h2>PII</h2></div></div>
    <Tabs value={sub} onChange={(_, value) => {
      setSub(value);
      history.replaceState(null, '', `#pii/${value}`);
    }} variant="scrollable" scrollButtons="auto" aria-label="PII">
      {subs.map(([key, label]) => <Tab key={key} value={key} label={<span className="button-label">{label}</span>} id={`pii-${key}`} aria-controls="pii-panel" />)}
    </Tabs>
    {!isAdmin && <p className="muted">Chỉ quản trị viên được xem và sửa rule vì keyword có thể chứa dữ liệu nội bộ.</p>}
    <div id="pii-panel" role="tabpanel" aria-labelledby={`pii-${sub}`} className="traces-sub">
      {isAdmin && <div hidden={sub === 'versions'}><Rules active={active} view={sub} /></div>}
      <div hidden={sub !== 'versions'}><Versions active={active && sub === 'versions'} /></div>
    </div>
  </>;
}
