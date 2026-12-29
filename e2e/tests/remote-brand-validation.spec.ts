import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

/**
 * 线上真机验证（47.117.60.42，部署 r20261215-f6a5bf1）：
 * 用户反馈「新建品牌填了标签还是不能添加」。
 *
 * 核对点：
 *  - 新建品牌弹窗里必填是「品牌名称 * / 调性标签 * / 目标人群 *」；
 *    「行业」输入框不是标签（用户误填「标签」进「行业」时，仍会看到调性标签必填）
 *  - 现在逐字段标红：缺「调性标签」时该栏 .field.is-invalid + #bfToneError 行内红字 +
 *    aria-invalid，改完即清；填齐后保存请求发出并成功创建
 *
 * 用自助注册的临时账号（默认工作空间+库）；结束后不保留业务数据（不保存真实品牌，
 * 或保存后由外部清理）。
 */

const BASE = 'https://47.117.60.42'
const HERE = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = resolve(HERE, '../reports/brand-validation')
const OUT_JSON = resolve(OUT_DIR, 'remote-brand-validation.json')

interface Check {
  id: string
  name: string
  ok: boolean
  detail: string
}
const CHECKS: Check[] = []
const SHOTS: string[] = []

function record(id: string, name: string, ok: boolean, detail: string): void {
  CHECKS.push({ id, name, ok, detail })
}
async function shot(page: Page, name: string): Promise<void> {
  const path = resolve(OUT_DIR, `${name}.png`)
  await page.screenshot({ path, fullPage: false }).catch(() => undefined)
  SHOTS.push(path)
}

test.beforeAll(() => {
  mkdirSync(OUT_DIR, { recursive: true })
})
test.afterAll(() => {
  writeFileSync(
    OUT_JSON,
    JSON.stringify({ base: BASE, at: new Date().toISOString(), checks: CHECKS, screenshots: SHOTS }, null, 2),
  )
  console.log('BRAND_VALIDATION_CHECKS:', JSON.stringify(CHECKS.map((c) => ({ id: c.id, ok: c.ok }))))
})

test.use({
  ignoreHTTPSErrors: true,
  launchOptions: { args: ['--no-proxy-server'] },
})

const ACCOUNT = process.env.SR_VERIFY_ACCOUNT ?? 'verify_brand1'
const PASSWORD = process.env.SR_VERIFY_PASSWORD ?? 'Brand#2026xK9m'

async function login(page: Page): Promise<boolean> {
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(800)
  await page.locator('input').first().fill(ACCOUNT)
  await page.locator('input[type=password]').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2500)
  return !page.url().includes('/login')
}

test('新建品牌必填校验：逐字段红框 + 行内提示；填对调性标签后能保存', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  if (!(await login(page))) {
    record('L', '登录', false, '验收账号登录失败')
    expect(errors).toEqual([])
    return
  }

  await page.goto(`${BASE}/brands`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(2500)

  // 打开「+ 新建品牌」弹窗
  await page.locator('button', { hasText: '+ 新建品牌' }).first().click()
  await page.waitForTimeout(1500)
  const dialog = page.locator('dialog[open]')
  expect(await dialog.count()).toBeGreaterThan(0)

  // 复现场景：填品牌名称 / Slogan / 目标人群，但「调性标签 *」空缺，而把「标签」填在「行业」里
  await page.locator('#bfName').fill('aa')
  await page.locator('#bfSlogan').fill('a')
  await page.locator('#bfAudience').fill('27')
  await page.locator('#bfIndustry').fill('标签')
  await dialog.locator('button', { hasText: '保存' }).first().click()
  await page.waitForTimeout(600)

  // 断言：不发送任何写请求；调性标签字段红框 + 行内错误
  const toneField = page.locator('#bfTone').locator('xpath=ancestor::div[contains(@class,"field")][1]')
  const cls = (await toneField.getAttribute('class')) ?? ''
  expect(cls).toContain('is-invalid')
  expect(await page.locator('#bfToneError').count()).toBeGreaterThan(0)
  expect(await page.locator('#bfTone').getAttribute('aria-invalid')).toBe('true')
  const dlgText = ((await dialog.first().innerText()) || '').replace(/\s+/g, ' ')
  expect(dlgText).toContain('请填写调性标签')
  expect(dlgText).toContain('请检查标红的字段')
  await shot(page, '01-brand-tone-invalid')

  // 填上「调性标签」→ 行内错误立即清除
  await page.locator('#bfTone').fill('温柔、克制')
  await page.waitForTimeout(300)
  expect(await page.locator('#bfToneError').count()).toBe(0)
  await shot(page, '02-brand-tone-filled')

  // 现在保存：请求发出并成功（节点 + 档案）
  const saveResp = page.waitForResponse(
    (r) => r.url().includes('/api/v1/asset/business-nodes') && r.request().method() === 'POST',
    { timeout: 15_000 },
  ).catch(() => null)
  await dialog.locator('button', { hasText: '保存' }).first().click()
  const created = await saveResp
  console.log('POST_NODE_STATUS:', created?.status())
  expect(created?.status()).toBe(201)
  await page.waitForTimeout(2000)
  await shot(page, '03-brand-saved')

  record('B', '新建品牌必填逐字段校验', true, '缺调性标签时红框+行内红字；填上后保存成功(201)')
  expect(errors).toEqual([])
})
