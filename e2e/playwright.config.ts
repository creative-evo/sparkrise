import { fileURLToPath } from 'node:url'

import { defineConfig, devices } from '@playwright/test'

/**
 * SparkRise v2 · E2E 配置（独立目录，不进 frontend 主依赖）。
 *
 * 三层依赖，全在这里自动拉起：
 *   1. MySQL / Redis —— **不**由 Playwright 拉起，需要事先有 SSH 隧道
 *      （`tools/paramiko_tunnel.py`，端口 3306/6390/6391）
 *   2. 后端 uvicorn :18000（`--env-file` 见 scripts/start-backend.sh，绑 sparkrise_e2e 独立库）
 *   3. 前端 vite :5173（`VITE_DEV_PROXY_TARGET` 指到 18000，而不是本地开发的 8000）
 *
 * 端口选 18000 / 5183：
 * - 18000 与本地开发 8000 错开，避免「测的其实是另一个后端」。
 * - 5183 与开发者自己的 5173 dev server 错开：vite 8 有 project 级 command-lock，
 *   且若复用开发者那个 5173（代理指向 8000）会静默测错后端。
 */

const E2E_DIR = fileURLToPath(new URL('.', import.meta.url))
const BACKEND_PORT = 18000
const FRONTEND_PORT = 5183

const backendUrl = `http://127.0.0.1:${BACKEND_PORT}`
const frontendUrl = `http://127.0.0.1:${FRONTEND_PORT}`

export default defineConfig({
  testDir: './tests',
  // 冷启动（后端 + vite 首编译）比单测慢，单条给 90s
  timeout: 90_000,
  expect: { timeout: 10_000 },
  // 串行：两条 webServer 共用一个后端/前端，并发只会互相抢登录态
  fullyParallel: false,
  workers: 1,
  // 本地也留 1 次重试：vite 首次依赖预构建/重新优化时会整页重载，
  // 偶发让首条导航超过超时。真失败会以 flaky/failed 明确标出，不会静默变绿。
  retries: 1,
  forbidOnly: !!process.env.CI,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: frontendUrl,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: [
    {
      command: 'bash scripts/start-backend.sh',
      cwd: E2E_DIR,
      url: `${backendUrl}/healthz`,
      reuseExistingServer: !process.env.CI,
      // 后端冷启动 + Redis/DB 连接：给 120s
      timeout: 120_000,
      stdout: 'pipe',
      stderr: 'pipe',
    },
    {
      command: `npx vite --port ${FRONTEND_PORT} --strictPort --host 127.0.0.1 --bypass-lock`,
      cwd: fileURLToPath(new URL('../frontend', import.meta.url)),
      url: frontendUrl,
      reuseExistingServer: !process.env.CI,
      // vite 首次依赖预构建约 10~30s
      timeout: 120_000,
      env: {
        // 关键：代理目标必须是 E2E 后端 18000，不是 vite.config.ts 默认的 8000
        VITE_DEV_PROXY_TARGET: backendUrl,
      },
    },
  ],
})
