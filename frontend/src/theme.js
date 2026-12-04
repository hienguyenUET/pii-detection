import { createTheme } from '@mui/material/styles';

export const composerSelectMenu = {
  anchorOrigin: { vertical: 'top', horizontal: 'right' },
  transformOrigin: { vertical: 'bottom', horizontal: 'right' },
  slotProps: { list: { disablePadding: true }, paper: { sx: { mt: 0 } } },
};

export function workspaceTheme(mode, reduceMotion) {
  const dark = mode === 'dark';
  return createTheme({
    palette: {
      mode,
      primary: { main: dark ? '#efad82' : '#964626', contrastText: dark ? '#27170e' : '#ffffff' },
      background: { default: dark ? '#1d1917' : '#f9f6f1', paper: dark ? '#27211e' : '#fffcf8' },
      text: { primary: dark ? '#f6ebe2' : '#30241d', secondary: dark ? '#c8b8ac' : '#67564b' },
      divider: dark ? '#40332d' : '#e7dcd2',
    },
    shape: { borderRadius: 12 },
    typography: {
      fontFamily: 'Inter, "Avenir Next", "Segoe UI", "Hiragino Kaku Gothic ProN", system-ui, sans-serif',
      button: { textTransform: 'none', fontWeight: 650 },
    },
    transitions: { duration: { shortest: reduceMotion ? 0 : 120, shorter: reduceMotion ? 0 : 160,
      short: reduceMotion ? 0 : 180, standard: reduceMotion ? 0 : 220, enteringScreen: reduceMotion ? 0 : 220,
      leavingScreen: reduceMotion ? 0 : 160 } },
    components: {
      MuiButton: { defaultProps: { disableElevation: true } },
      MuiMenu: { defaultProps: { transitionDuration: reduceMotion ? 0 : 180 }, styleOverrides: {
        paper: { border: '1px solid', borderColor: dark ? '#493a32' : '#e7dcd2', backgroundImage: 'none', marginTop: 6 },
      } },
      MuiDialog: { defaultProps: { transitionDuration: reduceMotion ? 0 : 200 }, styleOverrides: {
        paper: { borderRadius: 20, backgroundImage: 'none' },
      } },
      MuiDrawer: { defaultProps: { transitionDuration: reduceMotion ? 0 : 220 }, styleOverrides: {
        paper: { backgroundImage: 'none' },
      } },
      MuiTooltip: { defaultProps: { enterDelay: 350 } },
    },
  });
}
