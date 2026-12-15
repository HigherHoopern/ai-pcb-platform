import { defineConfig, Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import path from 'node:path';

const BACKEND_PORT = process.env.TURBOPCB_BACKEND_PORT || '18960';
const FRONTEND_PORT = Number(process.env.TURBOPCB_FRONTEND_PORT || '15160');
const BACKEND_TARGET = `http://127.0.0.1:${BACKEND_PORT}`;

function adminDevRewritePlugin(): Plugin {
  return {
    name: 'turbopcb-admin-dev-rewrite',
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const url = req.url || '';
        if (url === '/admin' || url === '/admin/' || url.startsWith('/admin?')) {
          req.url = '/admin.html';
        }
        next();
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), adminDevRewritePlugin()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  server: {
    host: '127.0.0.1',
    port: FRONTEND_PORT,
    proxy: {
      '/api': {
        target: BACKEND_TARGET,
        changeOrigin: true,
        ws: true,
        timeout: 3_600_000,
        proxyTimeout: 3_600_000,
      },
      '/static': {
        target: BACKEND_TARGET,
        changeOrigin: true,
      },
      '/bom': {
        target: BACKEND_TARGET,
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2022',
    sourcemap: false,
    rollupOptions: {
      input: {
        main: path.resolve(__dirname, 'index.html'),
      },
    },
  },
});
