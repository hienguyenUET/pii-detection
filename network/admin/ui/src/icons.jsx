import { SvgIcon } from '@mui/material';

// Icon nét (viewBox 24) dùng chung cho nút và mục menu; vẽ inline, không thêm thư viện icon.
const PATHS = {
  person: 'M12 3a4 4 0 1 0 0 8 4 4 0 1 0 0-8zM3 21v-2c0-6 18-6 18 0v2z',
  assistant: 'M12 3v4M5 7h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2zM8 12v2m8-2v2M10 17h4',
  add: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  fit: 'M9 4H4v5M15 4h5v5M9 20H4v-5M15 20h5v-5',
  edit: 'M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4',
  delete: 'M5 7h14M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
  power: 'M12 3v9M7 6.5a7 7 0 1 0 10 0',
  save: 'M5 4h11l3 3v13H5zM8 4v5h7V4M8 20v-6h8v6',
  activate: 'M12 3l2.5 5.5L20 9l-4 4 1 6-5-3-5 3 1-6-4-4 5.5-.5z',
  undo: 'M9 14L4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3',
  refresh: 'M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7',
  download: 'M12 4v11M7 10l5 5 5-5M5 20h14',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
  terminal: 'M4 5h16v14H4zM7 9l3 3-3 3M12 15h5',
  hash: 'M5 9h14M5 15h14M10 4L8 20M16 4l-2 16',
  settings: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4',
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4.5-4.5',
  filter: 'M4 5h16l-6 8v6l-4-2v-4z',
  close: 'M6 6l12 12M18 6L6 18',
  check: 'M5 12l5 5L20 7',
  trace: 'M5 4h14v16H5zM8 8h8M8 12h5M8 16h8',
  compare: 'M6 20V10M12 20V4M18 20v-7',
  more: 'M6 9l6 6 6-6',
  first: 'M17 6l-6 6 6 6M7 6v12',
  prev: 'M15 6l-6 6 6 6',
  next: 'M9 6l6 6-6 6',
  up: 'M6 15l6-6 6 6',
  down: 'M6 9l6 6 6-6',
  dots: 'M12 4.8a1.3 1.3 0 1 0 0 2.6 1.3 1.3 0 1 0 0-2.6zM12 10.7a1.3 1.3 0 1 0 0 2.6 1.3 1.3 0 1 0 0-2.6zM12 16.6a1.3 1.3 0 1 0 0 2.6 1.3 1.3 0 1 0 0-2.6z',
  link: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1',
  shield: 'M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z',
  lens: 'M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM15.5 15.5L20 20',
  upstream: 'M14 4h6v6M20 4l-9 9M18 14v5H5V6h5',
  image: 'M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M9 9h.01',
  play: 'M7 5l12 7-12 7z',
  login: 'M9 4H5v16h4M14 8l4 4-4 4M18 12H8',
  logout: 'M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10',
};

// filled: tô kín (chấm của ⋮); mặc định chỉ nét.
export function Icon({ name, size = 18, filled = false }) {
  return <SvgIcon viewBox="0 0 24 24" aria-hidden="true" sx={{ fontSize: size }}>
    <path d={PATHS[name]} fill={filled ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
  </SvgIcon>;
}
