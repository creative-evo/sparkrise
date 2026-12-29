import { createHmac } from 'node:crypto'

import { expect, test } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 管理端真实登录 spec（远程 47.117.60.42）。
 *
 * 走完整 OIDC + MFA 链：console SPA → MG-01 授权请求 → Keycloak 密码 →
 * TOTP → 回调（acr=2）→ MFA 闸门放行 → 303 进 /tenants 运营后台。
 *
 * 前置：Keycloak realm `sparkrise-platform` + 测试账号 test-op（已配 TOTP），
 * 操作员 opr_bd01e252320c7d11d9611008 绑 test-op、role_codes=["platform_admin"]。
 * 详见 deliverables/47 的 #314~#317 / #326~#327 / #329~#330。
 */

const SERVER = '47.117.60.42'
const CONSOLE = 'https://console.localhost'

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
      `--host-resolver-rules=MAP console.localhost ${SERVER}, MAP idp.localhost ${SERVER}`,
    ],
  },
})

test('管理端 OIDC 登录：密码 + TOTP → 进入运营后台 /tenants', async ({ page }) => {
  const username = requiredEnv('E2E_ADMIN_USER')
  const password = requiredEnv('E2E_ADMIN_PASSWORD')
  const otpSecret = requiredEnv('E2E_ADMIN_OTP_SECRET')
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(String(e.message)))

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

  const text = ((await page.locator('body').innerText()) || '').replace(/\s+/g, ' ')
  expect(text).toContain('运营后台')
  expect(text).toContain('platform_admin')

  expect(errors).toEqual([])
})
