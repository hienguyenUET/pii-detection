import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    // /api -> web backend (backend/web/app.py, cổng 8000); backend mới gọi proxy.
    proxy: { '/api': process.env.DEPT_PROXY_URL || 'http://127.0.0.1:8000' },
  },
});
