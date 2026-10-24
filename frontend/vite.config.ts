import { fileURLToPath, URL } from 'node:url';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vitest/config';
import { loadEnv } from 'vite';
import { devProxyTarget } from './src/lib/dev-proxy';

export default defineConfig(({ command, mode }) => {
  const target =
    command === 'serve'
      ? devProxyTarget(
          // Defaults to the local development backend (`python -m api_platform.dev`).
          loadEnv(mode, process.cwd(), 'API_DEV_').API_DEV_BACKEND_URL ??
            'http://127.0.0.1:8000',
        )
      : undefined;
  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
    },
    test: {
      environment: 'node',
      include: ['src/**/*.test.{ts,tsx}'],
    },
    server: {
      proxy: target ? { '/api': { target, changeOrigin: false } } : undefined,
    },
  };
});
