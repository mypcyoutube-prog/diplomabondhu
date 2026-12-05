import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // Dev convenience: forward /api/* to the local backend so the panel works
    // without setting VITE_API_URL. The backend dev port is 4100 (see docs and
    // mobile API_BASE_URL examples); override with VITE_API_PROXY_TARGET if the
    // backend runs elsewhere. In production VITE_API_URL is always set.
    proxy: {
      '/api': { target: process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:4100', changeOrigin: true }
    }
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test/setup.ts'
  }
});
