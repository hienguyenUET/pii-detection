import { createRoot } from 'react-dom/client';
import { CacheProvider } from '@emotion/react';
import createCache from '@emotion/cache';
import { CssBaseline } from '@mui/material';
import { createTheme, ThemeProvider } from '@mui/material/styles';
import '@fontsource-variable/roboto';
import App from './App.jsx';
import './styles.css';

const cache = createCache({ key: 'mui', nonce: document.querySelector('meta[name="csp-nonce"]').content });
const theme = createTheme({
  palette: {
    primary: { main: '#1976d2', dark: '#1565c0', light: '#e3f2fd' },
    background: { default: '#f5f7fa', paper: '#ffffff' },
    text: { primary: '#1b2638', secondary: '#64748b' },
    divider: '#e2e8f0',
    success: { main: '#2e7d32' }, error: { main: '#d32f2f' }, warning: { main: '#ed6c02' },
  },
  shape: { borderRadius: 6 },
  typography: {
    fontFamily: '"Roboto Variable", Roboto, Arial, sans-serif', fontSize: 14,
    body1: { fontSize: 14 },
    h5: { fontWeight: 600, letterSpacing: '-0.02em' },
    subtitle1: { fontWeight: 600 }, button: { fontWeight: 500, textTransform: 'none' },
  },
  motion: { reducedMotion: 'system' },
  components: {
    MuiButton: {
      defaultProps: { disableElevation: true },
      styleOverrides: { root: {
        width: 120, minWidth: 120, maxWidth: 120, height: 36, minHeight: 36, maxHeight: 36,
        flexShrink: 0, whiteSpace: 'nowrap', overflow: 'hidden',
      } },
    },
    MuiIconButton: { styleOverrides: { root: { width: 36, height: 36, flexShrink: 0 } } },
    MuiTextField: { defaultProps: { size: 'small', variant: 'outlined' } },
    MuiFormControlLabel: { styleOverrides: { label: { fontSize: 13 } } },
    MuiCheckbox: { defaultProps: { size: 'small' } },
    MuiPaper: { defaultProps: { elevation: 0 }, styleOverrides: { root: { backgroundImage: 'none' } } },
    MuiTab: { styleOverrides: { root: { width: 112, minWidth: 112, maxWidth: 112, minHeight: 44, padding: '0 8px', textTransform: 'none' } } },
    MuiTabs: { styleOverrides: { root: { minHeight: 44 } } },
    MuiListItemButton: { styleOverrides: { root: { borderRadius: 6, minHeight: 44, marginBottom: 4 } } },
    MuiMenuItem: { styleOverrides: { root: { fontSize: 14, minHeight: 40 } } },
    MuiMenu: { defaultProps: { slotProps: { paper: { elevation: 4 } } } },
  },
});

createRoot(document.getElementById('root')).render(
  <CacheProvider value={cache}><ThemeProvider theme={theme}><CssBaseline /><App /></ThemeProvider></CacheProvider>,
);
