import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

/**
 * 管理端独立工程的 Vite 配置。
 *
 * 为什么端口是 5174 而不是 5173：两套前端是**两个独立构建产物**（`23` §19.1），
 * 客户域与 console 域各用自己的 Cookie/Origin/CSRF（`27` §5「互不接受」）。
 * 若开发期共用 5173，浏览器里两个 origin 的 Cookie 会互相覆盖，
 * 「客户会话送到管理端」这类 realm 错误就永远测不出来。
 *
 * 代理只放 `/admin-api`：管理端**不该**能访问 `/api/v1` 客户数据接口
 * （`23` §12 原文「console 不代理客户数据接口」）。少一条代理就少一条误用路径。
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
    port: 5174,
    proxy: {
      '/admin-api': { target: DEV_PROXY_TARGET, changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
})
