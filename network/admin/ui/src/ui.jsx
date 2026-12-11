import { createContext, useContext } from 'react';
import { Button, NativeSelect } from '@mui/material';

export const AdminContext = createContext(null);
export const useAdmin = () => useContext(AdminContext);

export function FixedButton({ className = '', children, ...props }) {
  return <Button variant="outlined" type="button" {...props} className={`btn ${className}`}>
    <span className="button-label">{children}</span>
  </Button>;
}

export function FilterSelect({ options, value = '', onChange, label, ...props }) {
  return <NativeSelect disableUnderline value={value} onChange={onChange} className="filter-select"
    inputProps={{ 'aria-label': label, ...props }}>
    {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
  </NativeSelect>;
}

export const clone = (value) => structuredClone(value);
export const time = (value) => value ? String(value).replace('T', ' ').replace(/\+00:00$/, ' UTC').slice(0, 23) : '-';
export const opts = (list, all, name = (v) => v) => [['', all], ...(list || []).map((v) => [String(v), name(v)])];
export const query = (filters) => new URLSearchParams(Object.entries(filters).filter(([, v]) => v !== '' && v != null)).toString();
