import path from 'node:path'
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// The browser talks to /ch; Vite proxies it to ClickHouse's HTTP interface and
// adds the credentials, so they never reach the browser. Settings come from the
// repo-root .env (CLICKHOUSE_*), overridable by CH_* variables.
// Every request is forced to readonly=2: SELECTs and per-query settings only,
// no writes or DDL, whatever the configured user is allowed to do.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, path.resolve(__dirname, '..'), ['CLICKHOUSE_', 'CH_'])
  const secure = /^(1|true|yes)$/i.test(env.CH_SECURE ?? env.CLICKHOUSE_SECURE ?? '')
  const host = env.CH_HOST ?? env.CLICKHOUSE_HOST ?? 'localhost'
  const port = env.CH_PORT ?? env.CLICKHOUSE_PORT ?? (secure ? '8443' : '8123')
  const target = env.CH_URL ?? `${secure ? 'https' : 'http'}://${host}:${port}`
  // Local docker-compose has a dedicated read-only user; elsewhere use the .env user.
  const isLocal = host === 'localhost' || host === '127.0.0.1'
  const user = env.CH_USER ?? (isLocal ? 'dashboard' : env.CLICKHOUSE_USERNAME ?? 'default')
  const password = env.CH_PASSWORD ?? (isLocal ? 'dashboard' : env.CLICKHOUSE_PASSWORD ?? '')

  console.log(`[clickhouse proxy] /ch -> ${target} as ${user} (readonly=2)`)
  return {
    plugins: [react()],
    server: {
      proxy: {
        '/ch': {
          target,
          changeOrigin: true,
          secure: true,
          rewrite: (p) => {
            const url = new URL(p.replace(/^\/ch/, '') || '/', 'http://x')
            for (const k of [...url.searchParams.keys()]) {
              if (k === 'readonly' || k === 'user' || k === 'password' || k === 'query') url.searchParams.delete(k)
            }
            url.searchParams.set('readonly', '2')
            return url.pathname + url.search
          },
          headers: { 'X-ClickHouse-User': user, 'X-ClickHouse-Key': password },
        },
      },
    },
  }
})
