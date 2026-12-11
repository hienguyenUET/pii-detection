import React from 'react';
import { createRoot } from 'react-dom/client';
import { CacheProvider } from '@emotion/react';
import createCache from '@emotion/cache';
import { createTheme, ThemeProvider } from '@mui/material/styles';
import App from './App.jsx';
import './styles.css';

const cache = createCache({ key: 'mui', nonce: document.querySelector('meta[name="csp-nonce"]').content });
const theme = createTheme({
  palette: { primary: { main: '#2f54eb' } },
  typography: { fontFamily: 'Inter, ui-sans-serif, system-ui, sans-serif', fontSize: 14, button: { textTransform: 'none' } },
  motion: { reducedMotion: 'system' },
  components: {
    MuiButton: {
      defaultProps: { disableElevation: true },
      styleOverrides: {
        root: {
          width: 120, minWidth: 120, maxWidth: 120, height: 32, minHeight: 32, maxHeight: 32,
          flexShrink: 0, whiteSpace: 'nowrap', overflow: 'hidden', textTransform: 'none',
          transition: 'background-color 140ms ease, border-color 140ms ease, color 140ms ease, box-shadow 140ms ease',
        },
      },
    },
    MuiTab: { styleOverrides: { root: { width: 112, minWidth: 112, maxWidth: 112, height: 36, minHeight: 36, padding: '0 8px', textTransform: 'none' } } },
    MuiTabs: { styleOverrides: { root: { minHeight: 36 }, indicator: { transition: 'transform 240ms cubic-bezier(.2,.8,.2,1), left 240ms cubic-bezier(.2,.8,.2,1)' } } },
  },
});

createRoot(document.getElementById('root')).render(
  <CacheProvider value={cache}><ThemeProvider theme={theme}><App /></ThemeProvider></CacheProvider>,
);
