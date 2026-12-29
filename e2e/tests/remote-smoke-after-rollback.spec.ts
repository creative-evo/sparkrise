import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 远程真机页面冒烟（47.117.60.42）。
 * 账号 test / 口令见 E2E_USER_PASSWORD_ALT（如失效会尝试 e2e_full_01）。
 */
const BASE = 'https://47.117.60.42'
const CANDIDATES: Array<[string, string]> = [
  ['e2e_full_01', requiredEnv('E2E_USER_PASSWORD')],
  ['test', requiredEnv('E2E_USER_PASSWORD_ALT')],
]

test.use({
  ignoreHTTPSErrors: true,
  launchOptions: { args: ['--no-proxy-server'] },
})

async function login(page: Page): Promise<boolean> {
  for (const [a, p] of CANDIDATES) {
    await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 })
    await page.waitForTimeout(800)
    await page.locator('input').first().fill(a)
    await page.locator('input[type=password]').fill(p)
    await page.locator('button[type=submit]').click()
    await page.waitForTimeout(2500)
    if (!page.url().includes('/login')) return true
  }
  return false
}

test('登录后首页与关键路由无 JS 错误', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(String(e.message)))
  const ok = await login(page)
  console.log('LOGIN_OK:', ok, 'URL:', page.url())
  expect(ok).toBe(true)
  await page.waitForTimeout(1500)
  const text = await page.locator('body').innerText()
  expect(text.length).toBeGreaterThan(50)
  console.log('HOME_TEXT:', text.slice(0, 120).replace(/\n+/g, ' / '))
  await page.screenshot({ path: 'reports/smoke-home.png' })
  for (const path of ['/assets', '/plan', '/generate']) {
    await page.goto(`${BASE}${path}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
    await page.waitForTimeout(1800)
    const body = await page.locator('body').innerText()
    console.log('ROUTE', path, 'len', body.length, 'url', page.url())
    expect(page.url()).not.toContain('/login')
    await page.screenshot({ path: `reports/smoke-${path.replace(/\//g, '_')}.png` })
  }
  expect(errors).toEqual([])
})
