import { defineConfig, devices } from '@playwright/test'

/**
 * 针对远程生产环境（47.117.60.42）的 Playwright 配置。
 * 不启动本地 webServer：直接用真实 HTTPS 访问（ignoreHTTPSErrors 接受自签证书）。
 * 通过 --no-proxy-server 绕过本机代理（此前代理 502 阻断）。
 * baseURL 供相对路径导航的 spec（如 logged-in.spec.ts 的 `/login`、`/home`）解析到远程真机，
 * 否则 page.goto('/login') 会报「Cannot navigate to invalid URL」。
 */
export default defineConfig({
  testDir: './tests',
  timeout: 120_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 1,
  reporter: [['list']],
  use: {
    baseURL: 'https://47.117.60.42',
    ignoreHTTPSErrors: true,
    screenshot: 'only-on-failure',
    video: 'off',
    launchOptions: { args: ['--no-proxy-server'] },
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
  ],
})
