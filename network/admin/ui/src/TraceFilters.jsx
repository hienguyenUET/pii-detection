import { useEffect, useId, useRef, useState } from 'react';
import { Autocomplete, Chip, ListItemText, Menu, MenuItem, Popover, TextField } from '@mui/material';
import { FilterSelect, FixedButton, SearchField, query, searchSlots, useAdmin } from './ui.jsx';
import { FILTER_FIELDS, FILTER_FIELD, PINNED_FIELDS, filterChipLabel, num, splitValues } from './traceData.js';

// Bộ lọc kiểu MLflow (docs/design/2026-12-12-trace-filters-capture.md mục 3.1): các trường Monitoring mở sang luôn
// hiện thành chip; trường khác chọn ở menu Thêm bộ lọc. Chọn trường -> nhập / chọn giá trị -> thành chip. Gợi ý lấy từ GET /api/activity/facets theo khoảng thời gian đang chọn (không IP, không nội
// dung). Giá trị là dữ liệu không tin cậy: chỉ hiện qua React (escape).
const PATH_MATCH = [['prefix', 'Bắt đầu bằng'], ['exact', 'Chính xác']];

function timeParams(filters) {
  if (filters.from || filters.to) return { from: filters.from, to: filters.to };
  return { range: filters.range || '24h' };
}

function FilterEditor({ field, filters, facets, onApply, onClose }) {
  const [values, setValues] = useState(() => splitValues(filters[field.key]));
  const [text, setText] = useState(() => filters[field.key] || '');
  const [match, setMatch] = useState(filters.path_match || 'prefix');
  const [invalid, setInvalid] = useState('');
  const counts = new Map((facets?.[field.facet] || []).map(([value, count]) => [String(value), count]));
  const options = [...new Set([...(field.extra || []), ...counts.keys()])];
  const label = (value) => (field.name ? field.name(value) : value);

  function apply() {
    if (field.kind === 'number' || field.kind === 'text') {
      const value = text.trim();
      if (field.kind === 'number' && value && !(Number(value) >= 0)) return setInvalid('Nhập số không âm.');
      return onApply({ [field.key]: value });
    }
    if (field.kind === 'path' && values.some(value => !value.startsWith('/'))) return setInvalid('Path phải bắt đầu bằng /.');
    if (values.length > 20) return setInvalid('Tối đa 20 giá trị.');
    if (values.some(value => value.includes(','))) return setInvalid('Giá trị không được có dấu phẩy.');
    return onApply({ [field.key]: values.join(','), ...(field.kind === 'path' ? { path_match: values.length ? match : '' } : {}) });
  }

  const input = field.kind === 'number' || field.kind === 'text'
    ? <SearchField autoFocus fullWidth type={field.kind === 'number' ? 'number' : 'search'} value={text} label={field.label}
      icon={field.kind !== 'number'} unit={field.unit} placeholder={field.kind === 'number' ? '0' : 'Gõ giá trị'}
      onChange={event => { setText(event.target.value); setInvalid(''); }}
      slotProps={{ htmlInput: { min: 0, maxLength: 300 } }} />
    : <Autocomplete multiple={!field.single} freeSolo size="small" options={options} autoHighlight
      value={field.single ? (values[0] ?? null) : values}
      onChange={(_, next) => { setValues(field.single ? (next ? [String(next)] : []) : next.map(String).map(v => v.trim()).filter(Boolean)); setInvalid(''); }}
      getOptionLabel={option => label(String(option))}
      renderOption={({ key, ...props }, option) => <li key={key} {...props}>
        <ListItemText primary={label(String(option))} />
        {counts.has(String(option)) && <span className="muted facet-count">{num(counts.get(String(option)))}</span>}
      </li>}
      renderInput={params => <TextField {...params} className="search-field" autoFocus placeholder={options.length ? 'Chọn hoặc gõ rồi Enter' : 'Gõ rồi Enter'}
        slotProps={searchSlots({ ...params.slotProps, htmlInput: { ...params.slotProps.htmlInput, maxLength: 300 } }, { label: field.label })} />} />;

  // Popover nằm trong cây React của form tìm kiếm: submit lan qua portal lên form ngoài nếu không chặn.
  return <form className="filter-editor" onSubmit={event => { event.preventDefault(); event.stopPropagation(); apply(); }}>
    <strong>{field.label}</strong>
    {field.kind === 'path' && <FilterSelect label="Cách khớp path" value={match} options={PATH_MATCH} onChange={event => setMatch(event.target.value)} />}
    {input}
    {invalid && <p className="error small" role="alert">{invalid}</p>}
    <div className="row end">
      <FixedButton className="ghost" onClick={onClose}>Huỷ</FixedButton>
      <FixedButton className="primary" icon="check" type="submit">Áp dụng</FixedButton>
    </div>
  </form>;
}

export function FilterMenu({ filters, onChange, active }) {
  const { api } = useAdmin();
  const id = useId();
  const button = useRef(null);
  const [menu, setMenu] = useState(null);
  const [editing, setEditing] = useState(null);  // { key, anchor }: trường đang sửa (mở từ menu hoặc từ chip)
  const [facets, setFacets] = useState(null);
  const time = query(timeParams(filters));
  useEffect(() => { setFacets(null); }, [time]);
  useEffect(() => {
    if (!active || (!menu && !editing) || facets) return undefined;
    let live = true;
    api(`/api/activity/facets?${time}`).then(data => { if (live) setFacets(data); }).catch(() => { if (live) setFacets({}); });
    return () => { live = false; };
  }, [active, menu, editing, facets, time, api]);

  const open = (key, anchor) => {
    setMenu(null);
    setEditing({ key, anchor: anchor || button.current });
  };
  const remove = key => onChange({ [key]: '', ...(key === 'path' ? { path_match: '' } : {}) });
  return <>
    <FixedButton ref={button} id={id} className="w-wide" icon="filter" aria-haspopup="menu" aria-expanded={!!menu}
      aria-controls={menu ? `${id}-menu` : undefined} onClick={event => setMenu(event.currentTarget)}>Thêm bộ lọc</FixedButton>
    <Menu anchorEl={menu} open={!!menu} onClose={() => setMenu(null)}
      slotProps={{ paper: { className: 'dropdown-menu filter-menu' }, list: { id: `${id}-menu`, 'aria-labelledby': id } }}>
      {FILTER_FIELDS.filter(field => !PINNED_FIELDS.includes(field.key)).map(field => <MenuItem key={field.key} onClick={() => open(field.key)}>
        <span className="menu-label">{field.label}</span>{filters[field.key] && <span className="muted small">đang lọc</span>}
      </MenuItem>)}
    </Menu>
    <Popover open={!!editing} anchorEl={editing?.anchor} onClose={() => setEditing(null)}
      anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }} slotProps={{ paper: { className: 'filter-popover' } }}>
      {editing && <FilterEditor key={editing.key} field={FILTER_FIELD[editing.key]} filters={filters} facets={facets}
        onClose={() => setEditing(null)} onApply={changes => { setEditing(null); onChange(changes); }} />}
    </Popover>
    <FilterChips filters={filters} onEdit={open} onRemove={remove} />
  </>;
}

// Trường ghim luôn hiện (chưa lọc thì "Tất cả"), sau đó là chip của các trường khác đang lọc.
function FilterChips({ filters, onEdit, onRemove }) {
  const extra = FILTER_FIELDS.map(field => field.key).filter(key => filters[key] && !PINNED_FIELDS.includes(key));
  return <div className="trace-fields" role="group" aria-label="Lọc theo trường">
    {[...PINNED_FIELDS, ...extra].map(key => {
      if (!filters[key]) {
        const label = `${FILTER_FIELD[key].label}: Tất cả`;
        return <Chip key={key} className="field-filter" variant="outlined" label={label} title={`Lọc theo ${FILTER_FIELD[key].label}`}
          onClick={event => onEdit(key, event.currentTarget)} />;
      }
      const label = filterChipLabel(key, filters[key], filters);
      return <Chip key={key} className="field-filter active-filter" color="primary" label={label} title={`Sửa: ${label}`}
        onClick={event => onEdit(key, event.currentTarget)} onDelete={() => onRemove(key)}
        slotProps={{ deleteIcon: { 'aria-label': `Bỏ lọc ${label}` } }} />;
    })}
  </div>;
}
