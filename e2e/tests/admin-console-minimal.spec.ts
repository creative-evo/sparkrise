import { createHmac } from 'node:crypto'

import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 管理端 console 点击 spec（真实环境 47.117.60.42）。
 *
 * IdP 已接好（Keycloak realm `sparkrise-platform`，详见 deliverables/47
 * #314~#317 / #326~#327 / #329~#330），登录已通，故本 spec 覆盖两条分支：
 *
 *   1. **未登录**：12 条受保护路由统一重定向到 Keycloak IdP（登录守卫 → OIDC 起点），
 *      无白屏、无 JS 错误、无异常 5xx。
 *   2. **已登录**：真实 OIDC 登录（密码 + TOTP → acr=2 → 303 /tenants）后，
 *      逐条点进 12 条受保护路由，验证后台壳正常渲染（不回落 /login、无白屏、
 *      无 JS 错误、无异常 5xx）。
 *
 * 注：AD-009 路由已由 `/ai` 改为 `/models`（原 `/ai` 与 console nginx
 * `location ~ ^/(?:api|brandvault|ai|public|callbacks)(?:/|$)` 保留路径冲突）。
 */

/** 用 nginx 的本地别名 `console.localhost`（server_name 含它）+ host-resolver 映射到真机；
 *  `console.sparkrise.test` 的 `.test` TLD 会被 Chromium 拒连（ERR_CONNECTION_CLOSED）。 */
const CONSOLE = 'https://console.localhost'
const CONSOLE_HOST = 'console.localhost'
const SERVER_IP = '47.117.60.42'

/** 12 条受保护路由（`admin-frontend/src/app/router/routes.ts` AD-002~013）。 */
const PROTECTED_ROUTES = [
  'tenants',
  'policies',
  'points',
  'operations',
  'operators',
  'audit',
  'runtime',
  'models',
  'content',
  'assets',
  'integrations',
  'site',
]

function totp(secret: string, nowMs = Date.now()): string {
  const counter = Math.floor(nowMs / 1000 / 30)
  const msg = Buffer.alloc(8)
  msg.writeBigUInt64BE(BigInt(counter))
  const h = createHmac('sha1', Buffer.from(secret, 'ascii')).update(msg).digest()
  const o = h[h.length - 1] & 0x0f
  return String(((h.readUInt32BE(o) & 0x7fffffff) % 1_000_000)).padStart(6, '0')
}

test.use({
  ignoreHTTPSErrors: true,
  launchOptions: {
    args: [
      '--no-proxy-server',
      `--host-resolver-rules=MAP ${CONSOLE_HOST} ${SERVER_IP}, MAP idp.localhost ${SERVER_IP}`,
    ],
  },
})

async function login(page: Page): Promise<void> {
  const username = requiredEnv('E2E_ADMIN_USER')
  const password = requiredEnv('E2E_ADMIN_PASSWORD')
  const otpSecret = requiredEnv('E2E_ADMIN_OTP_SECRET')
  await page.goto(`${CONSOLE}/`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  // 前端登录守卫 → OIDC 起点 → Keycloak 登录页
  await page.waitForSelector('#username', { timeout: 20_000 })
  await page.fill('#username', username)
  await page.fill('#password', password)
  await page.click('#kc-login, input[type=submit]')
  // 密码通过 → TOTP 输入页（test-op 已配 TOTP，不再走 setup）
  await page.waitForSelector('#otp', { timeout: 20_000 })
  await page.fill('#otp', totp(otpSecret))
  await page.click('#kc-login, input[type=submit]')
  // 回调 → acr=2 MFA 放行 → 303 进后台 /tenants
  await expect(page).toHaveURL(/\/tenants/, { timeout: 30_000 })
}

test('12 条受保护路由未登录统一重定向到 Keycloak IdP，无白屏无 JS 错误无异常 5xx', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(String(e.message)))
  const bad5xx: string[] = []
  page.on('response', (r) => {
    if (r.status() >= 500) {
      bad5xx.push(`${r.status()} ${r.url().slice(0, 120)}`)
    }
  })

  for (const path of PROTECTED_ROUTES) {
    await page.goto(`${CONSOLE}/${path}`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
    // 未登录 → 登录守卫 → OIDC 起点（MG-01 302）→ Keycloak 授权页（不再是本地 /login）
    await expect(page).toHaveURL(/idp\.localhost/, { timeout: 15_000 })
    const len = ((await page.locator('body').innerText().catch(() => '')) || '')
      .replace(/\s+/g, ' ')
      .trim().length
    expect(len, `/${path} 打开后白屏`).toBeGreaterThan(0)
  }

  expect(errors).toEqual([])
  expect(bad5xx).toEqual([])
})

test('登录后 12 条受保护路由逐个可访问，无白屏无 JS 错误无异常 5xx', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(String(e.message)))
  const bad5xx: string[] = []
  page.on('response', (r) => {
    if (r.status() >= 500) {
      bad5xx.push(`${r.status()} ${r.url().slice(0, 120)}`)
    }
  })

  await login(page)

  for (const path of PROTECTED_ROUTES) {
    await page.goto(`${CONSOLE}/${path}`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
    // 已登录 → 后台壳导航出现（不回落 /login）。用 nav 项做「已渲染」的确定信号，
    // 而不是 not.toHaveURL（URL 瞬时已在目标路由，负向断言会过早通过）。
    await expect(page.locator('body')).toContainText('运维操作', { timeout: 20_000 })
    expect(page.url(), `/${path} 未登录回落 /login`).not.toContain('/login')
    const len = ((await page.locator('body').innerText().catch(() => '')) || '')
      .replace(/\s+/g, ' ')
      .trim().length
    expect(len, `/${path} 打开后白屏`).toBeGreaterThan(0)
  }

  expect(errors).toEqual([])
  expect(bad5xx).toEqual([])
})
