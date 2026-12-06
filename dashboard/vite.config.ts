import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// The browser talks to /ch; Vite proxies it to ClickHouse's HTTP interface and
// adds the read-only dashboard credentials, so they never reach the browser.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'CH_')
  const target = env.CH_URL ?? 'http://localhost:8123'
  return {
    plugins: [react()],
    server: {
      proxy: {
        '/ch': {
          target,
          changeOrigin: true,
          rewrite: (p) => p.replace(/^\/ch/, ''),
          headers: {
            'X-ClickHouse-User': env.CH_USER ?? 'dashboard',
            'X-ClickHouse-Key': env.CH_PASSWORD ?? 'dashboard',
          },
        },
      },
    },
  }
})
