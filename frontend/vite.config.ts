import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

/**
 * 开发期把 `/api`、`/admin-api` 反代到后端 :8000。
 *
 * 为什么必须走代理而不是直连后端：
 * 会话是**同源 Cookie**（`__Host-sr_customer`，`03` §1/§2）。若前端直连
 * `127.0.0.1:8000`，浏览器会把它当成跨源请求，Cookie 与 CSRF/Origin 校验
 * 全部失效。开发期让 Vite 代理伪装成同源，生产期由 Nginx 做同样的事。
 */
const DEV_PROXY_TARGET = process.env.VITE_DEV_PROXY_TARGET ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: DEV_PROXY_TARGET, changeOrigin: true },
      '/admin-api': { target: DEV_PROXY_TARGET, changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
})
