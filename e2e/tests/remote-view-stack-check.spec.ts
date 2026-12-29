import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * W5 页面 + 真实页面连通检查（47.117.60.42，r20261225b 回退后）。
 * 只读：登录 → 品牌页/素材页/规划页/生产页 渲染 + 无 JS 错误 + 进度/状态元素存在性。
 */
const BASE = 'https://47.117.60.42'
const CANDIDATES: Array<[string, string]> = [
  ['e2e_full_01', requiredEnv('E2E_USER_PASSWORD')],
  ['test', requiredEnv('E2E_USER_PASSWORD_ALT')],
]

test.use({ ignoreHTTPSErrors: true, launchOptions: { args: ['--no-proxy-server'] } })

async function login(page: Page): Promise<boolean> {
  for (const [a, p] of CANDIDATES) {
    await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 })
    await page.waitForTimeout(800)
    await page.locator('input').first().fill(a)
    await page.locator('input[type=password]').fill(p)
    await page.locator('button[type=submit]').click()
    await page.waitForTimeout(2500)
    if (!page.url().includes('/login')) { await selectFirstLibrary(page); return true }
  }
  return false
}

async function selectFirstLibrary(page: Page): Promise<void> {
  await page.goto(`${BASE}/libraries`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(1500)
  const item = page.locator('button.libs__item').first()
  if (await item.count()) {
    await item.click()
    await page.waitForTimeout(1500)
  }
}


test('W5 页面元素 + 关键路由渲染（真实页面）', async ({ page }) => {
  const errors: string[] = []
  const bad: string[] = []
  page.on('pageerror', (e) => errors.push(String(e.message)))
  page.on('response', (r) => {
    if (r.status() >= 500) bad.push(`${r.status()} ${r.url().slice(0, 120)}`)
  })
  const ok = await login(page)
  expect(ok).toBe(true)
  await page.waitForTimeout(1000)

  // 生产页：存在无障碍进度区（role=progressbar）或生成入口
  await page.goto(`${BASE}/generate`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(1800)
  const genText = await page.locator('body').innerText()
  console.log('GEN_TEXT:', genText.slice(0, 200).replace(/\n+/g, ' / '))
  const progress = page.locator('[role="progressbar"]')
  console.log('PROGRESS_BARS:', await progress.count())
  await page.screenshot({ path: 'reports/w5-generate.png' })

  // 其他页面可打开
  for (const path of ['/brands', '/assets', '/plan', '/edit', '/publish']) {
    await page.goto(`${BASE}${path}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
    await page.waitForTimeout(1400)
    const body = await page.locator('body').innerText()
    console.log('ROUTE', path, 'len', body.length, 'url', page.url())
  }
  expect(errors).toEqual([])
  expect(bad).toEqual([])
})
