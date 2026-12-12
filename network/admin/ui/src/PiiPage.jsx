import { useEffect, useState } from 'react';
import { Tab, Tabs } from '@mui/material';
import { useAdmin } from './ui.jsx';
import Rules from './Rules.jsx';

// Tab PII: mỗi loại rule một tab con (Rules.jsx; Khoá JSON = rule theo khoá). Rule tên người không có tab
// (vẫn chạy ở backend); link #pii/names cũ về Keyword. Version (tag) đã tạm bỏ (docs/design/2026-12-12-remove-policy-tags.md).
// Rule chỉ admin xem (keyword có thể chứa dữ liệu nội bộ): viewer không có mục PII (Shell.navItems, App chuyển về Endpoint).
export const PII_SUBS = [['keyword', 'Keyword'], ['regex', 'Regex'], ['keys', 'Khoá JSON'], ['detection', 'NER / OCR']];
const subFromHash = () => {
  const name = location.hash.slice(1).split('/')[1];
  return PII_SUBS.some(([key]) => key === name) ? name : 'keyword';
};
export default function PiiPage({ active }) {
  const { isAdmin } = useAdmin();
  const [sub, setSub] = useState(subFromHash);
  useEffect(() => { if (active) setSub(subFromHash()); }, [active]);
  if (!isAdmin) return null;
  return <>
    <div className="section-head"><div><h2>PII</h2></div></div>
    <Tabs value={sub} onChange={(_, value) => {
      setSub(value);
      history.replaceState(null, '', `#pii/${value}`);
    }} variant="scrollable" scrollButtons="auto" aria-label="PII">
      {PII_SUBS.map(([key, label]) => <Tab key={key} value={key} label={<span className="button-label">{label}</span>} id={`pii-${key}`} aria-controls="pii-panel" />)}
    </Tabs>
    <div id="pii-panel" role="tabpanel" aria-labelledby={`pii-${sub}`} className="traces-sub">
      <Rules active={active} view={sub} />
    </div>
  </>;
}
