import { createContext, useContext } from 'react';
import { Button, MenuItem, Select } from '@mui/material';

export const AdminContext = createContext(null);
export const useAdmin = () => useContext(AdminContext);

export function FixedButton({ className = '', children, variant, ...props }) {
  const classes = className.split(/\s+/);
  return <Button type="button" variant={variant || (classes.includes('primary') ? 'contained' : classes.includes('ghost') || classes.includes('icon') ? 'text' : 'outlined')}
    color={classes.includes('danger') ? 'error' : 'primary'} {...props} className={`btn ${className}`}>
    <span className="button-label">{children}</span>
  </Button>;
}

export function FilterSelect({ options, value = '', onChange, label, disabled, className = '', name, ...inputProps }) {
  return <Select size="small" displayEmpty value={value} onChange={onChange} disabled={disabled} name={name}
    error={!!inputProps['aria-invalid']} className={`filter-select ${className}`} inputProps={{ 'aria-label': label, ...inputProps }}>
    {value !== '' && !options.some(([key]) => String(key) === String(value)) && <MenuItem value={value}>{value}</MenuItem>}
    {options.map(([key, text]) => <MenuItem key={key} value={key}>{text}</MenuItem>)}
  </Select>;
}

export const clone = (value) => structuredClone(value);
export const time = (value) => value ? String(value).replace('T', ' ').replace(/\+00:00$/, ' UTC').slice(0, 23) : '-';
export const opts = (list, all, name = (v) => v) => [['', all], ...(list || []).map((v) => [String(v), name(v)])];
export const query = (filters) => new URLSearchParams(Object.entries(filters).filter(([, v]) => v !== '' && v != null)).toString();
