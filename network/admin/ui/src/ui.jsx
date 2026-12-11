import { createContext, useContext, useId, useState } from 'react';
import { Button, Divider, ListItemIcon, Menu, MenuItem, Select } from '@mui/material';
import { Icon } from './icons.jsx';

export const AdminContext = createContext(null);
export const useAdmin = () => useContext(AdminContext);

export function FixedButton({ className = '', children, variant, icon, endIcon, ...props }) {
  const classes = className.split(/\s+/);
  return <Button type="button" variant={variant || (classes.includes('primary') ? 'contained' : classes.includes('ghost') || classes.includes('icon') ? 'text' : 'outlined')}
    color={classes.includes('danger') ? 'error' : 'primary'} startIcon={icon && <Icon name={icon} />} endIcon={endIcon && <Icon name={endIcon} />}
    {...props} className={`btn ${className}`}>
    <span className="button-label">{children}</span>
  </Button>;
}

// Chỉ có một action thì hiện thẳng thành nút; từ hai action trở lên mới gom vào menu "Thao tác".
export function ActionMenu({ items, label = 'Thao tác', ...props }) {
  const [anchor, setAnchor] = useState(null);
  const id = useId();
  if (items.length === 1) {
    const [{ label: text, onClick, icon, className = '', disabled, 'aria-label': name }] = items;
    return <FixedButton {...props} className={`${props.className || ''} ${className}`.trim()} aria-label={name || text}
      icon={icon} disabled={props.disabled || disabled} onClick={onClick}>{text}</FixedButton>;
  }
  return <>
    <FixedButton {...props} id={id} aria-haspopup="menu" aria-expanded={!!anchor} endIcon="more"
      aria-controls={anchor ? `${id}-menu` : undefined} onClick={e => setAnchor(e.currentTarget)}>
      {label}
    </FixedButton>
    <Menu anchorEl={anchor} open={!!anchor} onClose={() => setAnchor(null)}
      anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }} transformOrigin={{ vertical: 'top', horizontal: 'right' }}
      slotProps={{ paper: { className: 'dropdown-menu' }, list: { id: `${id}-menu`, 'aria-labelledby': id } }}>
      {/* Action nguy hiểm (xoá) tách khỏi nhóm trên bằng một đường kẻ. */}
      {items.flatMap(({ label, onClick, icon, ...item }, i) => [
        i > 0 && item.className === 'danger' && items[i - 1].className !== 'danger' && <Divider key={`d${i}`} />,
        <MenuItem key={i} {...item} onClick={() => {
          setAnchor(null);
          onClick();
        }}>{icon && <ListItemIcon><Icon name={icon} /></ListItemIcon>}<span className="menu-label">{label}</span></MenuItem>,
      ]).filter(Boolean)}
    </Menu>
  </>;
}

export function FilterSelect({ options, value = '', onChange, label, disabled, className = '', name, ...inputProps }) {
  return <Select size="small" displayEmpty value={value} onChange={onChange} disabled={disabled} name={name}
    MenuProps={{ slotProps: { paper: { className: 'dropdown-menu' } } }}
    error={!!inputProps['aria-invalid']} className={`filter-select ${className}`} inputProps={{ 'aria-label': label, ...inputProps }}>
    {value !== '' && !options.some(([key]) => String(key) === String(value)) && <MenuItem value={value}>{value}</MenuItem>}
    {options.map(([key, text]) => <MenuItem key={key} value={key}>{text}</MenuItem>)}
  </Select>;
}

export const clone = (value) => structuredClone(value);
export const time = (value) => value ? String(value).replace('T', ' ').replace(/\+00:00$/, ' UTC').slice(0, 23) : '-';
export const opts = (list, all, name = (v) => v) => [['', all], ...(list || []).map((v) => [String(v), name(v)])];
export const query = (filters) => new URLSearchParams(Object.entries(filters).filter(([, v]) => v !== '' && v != null)).toString();
