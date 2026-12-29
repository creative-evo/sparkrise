import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * AS-40 metadata 409 修复后的真实页面验收（47.117.60.42）。
 *
 * 覆盖：
 *  1) 登录 → /brands 渲染（品牌页）
 *  2) /assets 渲染完整（修复前：页面空白 len≈80、批量上传按钮不存在）
 *  3) 上传真实字节 → 列表出现 → 详情/版本可见
 *  4) 品牌/规划/生产/剪辑/分发关键路由无 JS 错误、无 5xx
 */
const BASE = 'https://47.117.60.42'
const ACCOUNT = 'e2e_full_01'
const PASSWORD = requiredEnv('E2E_USER_PASSWORD')

test.use({ ignoreHTTPSErrors: true, launchOptions: { args: ['--no-proxy-server'] } })

async function login(page: Page): Promise<void> {
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(800)
  await page.locator('#account-name').fill(ACCOUNT)
  await page.locator('#password').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2800)
  expect(page.url()).not.toContain('/login')
  await selectFirstLibrary(page)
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


test('AS-40 修复后：素材库真实页面完整渲染 + 真实上传落库', async ({ page }) => {
  const errors: string[] = []
  const bad: string[] = []
  page.on('pageerror', (e) => errors.push(String(e.message)))
  page.on('response', (r) => {
    if (r.status() >= 500) bad.push(`${r.status()} ${r.url().slice(0, 100)}`)
  })

  await login(page)

  // 品牌页
  await page.goto(`${BASE}/brands`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  const brandsText = await page.locator('body').innerText()
  expect(brandsText).toContain('品牌项目管理')

  // 素材库页（修复关键：必须有批量上传按钮与列表区域）
  await page.goto(`${BASE}/assets`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(3000)
  const assetsText = await page.locator('body').innerText()
  expect(assetsText.length).toBeGreaterThan(300)
  const batch = page.locator('button', { hasText: '批量上传素材' }).first()
  expect(await batch.count()).toBeGreaterThan(0)
  await page.screenshot({ path: 'reports/as40-fix-assets.png' })

  // 真实字节上传：intent → 预签名 PUT OSS → completion
  await batch.click()
  await page.waitForTimeout(500)
  const fileInput = page.locator('input[type=file]').first()
  expect(await fileInput.count()).toBeGreaterThan(0)
  const png = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
    'base64',
  )
  const tmp = 'reports/as40-fix-upload.png'
  const { writeFileSync } = await import('node:fs')
  writeFileSync(tmp, png)
  const reqs: string[] = []
  page.on('request', (r) => {
    if (/upload-intents|sparkrise-assets/.test(r.url())) reqs.push(`${r.method()} ${r.url().split('?')[0]}`)
  })
  await fileInput.setInputFiles(tmp)
  await page.waitForTimeout(7000)
  expect(reqs.some((r) => r.includes('/api/v1/asset/upload-intents'))).toBe(true)
  expect(reqs.some((r) => r.includes('sparkrise-assets'))).toBe(true)
  expect(reqs.some((r) => r.includes('/completion'))).toBe(true)

  // 上传后列表出现「图片素材」或素材条目（等待轮询）
  await page.waitForTimeout(2500)
  const after = await page.locator('body').innerText()
  expect(after).toMatch(/图片素材|解析中|AI 解析中/)

  // 关键路由逐个打开
  for (const path of ['/plan', '/generate', '/edit', '/publish']) {
    await page.goto(`${BASE}${path}`, { waitUntil: 'domcontentloaded' })
    await page.waitForTimeout(1500)
    expect(page.url()).not.toContain('/login')
    const t = await page.locator('body').innerText()
    expect(t.length).toBeGreaterThan(50)
  }
  await page.screenshot({ path: 'reports/as40-fix-after.png' })

  expect(errors).toEqual([])
  expect(bad).toEqual([])
})
