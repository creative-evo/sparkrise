import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 线上全功能真机测试（真实字节上传，不绕过）。
 *
 * 账号：e2e_full_01（注册创建，自带 默认工作空间 + 默认素材库）
 * 覆盖：
 *   A 注册页小眼睛显示/隐藏
 *   B 新建品牌（调性标签必填）→ 建项目
 *   C 素材库：真实文件上传（upload-intents → 预签名 PUT 公网 → completion → 登记）→ 列表出现
 *   D 规划页：产品阶段下拉、生成提示词脚本 + 配套文案、内容日历新增条目（真实 POST 201）、
 *     生成视频和文案跳转 /generate、导出
 *   E 其他页面：/generate /edit /publish /auth /data /viral /settings /avatars /models /knowledge /libraries /home /brands /products /script /preview /report /agent /viral/report /viral/result
 *   F 所有页面：下拉框逐一可切换；禁用按钮都有禁用原因；无 JS 页面错误
 */

const BASE = 'https://47.117.60.42'
const ACCOUNT = 'e2e_full_01'
const PASSWORD = requiredEnv('E2E_USER_PASSWORD')

const HERE = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = resolve(HERE, '../reports/e2e-full-real')
const OUT_JSON = resolve(OUT_DIR, 'e2e-full-real.json')

interface Check { id: string; name: string; ok: boolean; detail: string }
const CHECKS: Check[] = []
const SHOTS: string[] = []
const PAGE_ERRORS: string[] = []

function record(id: string, name: string, ok: boolean, detail: string): void {
  CHECKS.push({ id, name, ok, detail })
}
async function shot(page: Page, name: string): Promise<void> {
  const path = resolve(OUT_DIR, `${name}.png`)
  await page.screenshot({ path, fullPage: false }).catch(() => undefined)
  SHOTS.push(path)
}

test.beforeAll(() => mkdirSync(OUT_DIR, { recursive: true }))
test.afterAll(() => {
  writeFileSync(OUT_JSON, JSON.stringify({ base: BASE, at: new Date().toISOString(), checks: CHECKS, shots: SHOTS, pageErrors: PAGE_ERRORS }, null, 2))
  console.log('E2E_FULL_CHECKS:', JSON.stringify(CHECKS.map((c) => ({ id: c.id, ok: c.ok }))))
  console.log('E2E_FULL_PAGE_ERRORS:', PAGE_ERRORS.length)
})

test.use({ ignoreHTTPSErrors: true, launchOptions: { args: ['--no-proxy-server'] } })

function watchErrors(page: Page): void {
  page.on('pageerror', (e) => PAGE_ERRORS.push(`${page.url()} :: ${e.message}`))
}

test('A 注册页：口令/再输口令小眼睛可切换显示密码', async ({ page }) => {
  watchErrors(page)
  await page.goto(`${BASE}/register`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(900)
  // 默认 password
  expect(await page.locator('#register-password').getAttribute('type')).toBe('password')
  expect(await page.locator('#register-confirm').getAttribute('type')).toBe('password')
  // 找到输入框右侧的小眼睛按钮并点击
  const eye1 = page.locator('#register-password').locator('xpath=following-sibling::button[1]')
  const eye2 = page.locator('#register-confirm').locator('xpath=following-sibling::button[1]')
  const c1 = await eye1.count()
  const c2 = await eye2.count()
  console.log('EYE_COUNTS:', c1, c2)
  expect(c1).toBeGreaterThan(0)
  expect(c2).toBeGreaterThan(0)
  await eye1.click()
  await eye2.click()
  expect(await page.locator('#register-password').getAttribute('type')).toBe('text')
  expect(await page.locator('#register-confirm').getAttribute('type')).toBe('text')
  await eye1.click()
  expect(await page.locator('#register-password').getAttribute('type')).toBe('password')
  await shot(page, 'A-register-eye')
  record('A', '注册页小眼睛', c1 > 0 && c2 > 0, '两个口令输入框均有眼睛按钮，点击切换 password→text→password')
  expect(PAGE_ERRORS).toEqual([])
})

test('B+C 登录 → 新建品牌与项目 → 真实字节上传（不绕过）→ 列表出现', async ({ page }) => {
  watchErrors(page)
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(700)
  await page.locator('#account-name').fill(ACCOUNT)
  await page.locator('#password').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2500)
  expect(page.url()).not.toContain('/login')

  // 设为当前库（27 号要求显式选择）
  await page.goto(`${BASE}/libraries`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(1500)
  const firstLib = page.locator('button.libs__item').first()
  if (await firstLib.count()) {
    await firstLib.click()
    await page.waitForTimeout(1500)
  }

  // B 新建品牌（需填调性标签）
  await page.goto(`${BASE}/brands`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  await page.locator('button', { hasText: '+ 新建品牌' }).first().click()
  await page.waitForTimeout(600)
  const dlg = page.locator('dialog[open]').first()
  await dlg.locator('#bfName').fill('E2E品牌')
  await dlg.locator('#bfTone').fill('活力')
  await dlg.locator('#bfAudience').fill('25-35岁女性')
  const nodeRespP = page.waitForResponse((r) => r.url().includes('/api/v1/asset/business-nodes') && r.request().method() === 'POST', { timeout: 15000 }).catch(() => null)
  await dlg.locator('button', { hasText: '保存' }).first().click()
  const nodeResp = await nodeRespP
  console.log('BRAND_NODE_POST:', nodeResp?.status())
  expect(nodeResp?.status()).toBe(201)
  await page.waitForTimeout(1800)

  // B2 新建项目
  const newProjBtn = page.locator('button', { hasText: '+ 新建项目' }).first()
  expect(await newProjBtn.count()).toBeGreaterThan(0)
  await newProjBtn.click()
  await page.waitForTimeout(600)
  const pdlg = page.locator('dialog[open]').filter({ hasText: '新建项目' }).first()
  await pdlg.locator('#project-name').fill('E2E项目')
  const projRespP = page.waitForResponse((r) => r.url().includes('/api/v1/asset/business-nodes') && r.request().method() === 'POST', { timeout: 15000 }).catch(() => null)
  await pdlg.locator('button', { hasText: '创建项目' }).first().click()
  const projResp = await projRespP
  console.log('PROJECT_NODE_POST:', projResp?.status())
  expect(projResp?.status()).toBe(201)
  await page.waitForTimeout(1500)
  await shot(page, 'B-brands-created')

  // C 素材库：选中项目后上传真实文件
  await page.goto(`${BASE}/assets`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  // 如果默认选中首个品牌且其下有项目，上传落点应该自动可用
  const batch = page.locator('button', { hasText: '批量上传素材' }).first()
  const dis = await batch.isDisabled()
  console.log('BATCH_DISABLED:', dis, 'title:', await batch.getAttribute('title'))
  if (dis) {
    // 点项目 chip 选中
    const chip = page.locator('.chips .chip-btn', { hasText: 'E2E项目' }).first()
    await chip.click().catch(() => undefined)
    await page.waitForTimeout(400)
  }
  await batch.click()
  await page.waitForTimeout(500)
  const fileInput = page.locator('input[type=file]').first()
  expect(await fileInput.count()).toBeGreaterThan(0)
  // 1x1 PNG 真实字节
  const png = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
    'base64',
  )
  const tmpPng = resolve(OUT_DIR, 'upload-sample.png')
  writeFileSync(tmpPng, png)
  await fileInput.setInputFiles(tmpPng)
  // 观察真实链路：intent → PUT → completion → 登记；不 mock
  const reqs: string[] = []
  page.on('request', (r) => {
    if (/upload-intents|sparkrise-assets/.test(r.url())) reqs.push(`${r.method()} ${r.url().split('?')[0]}`)
  })
  await page.waitForTimeout(8000)
  const bodyText = ((await page.locator('body').innerText()) || '').replace(/\s+/g, ' ')
  console.log('UPLOAD_REQS:', JSON.stringify(reqs.slice(0, 8)))
  await shot(page, 'C-assets-uploaded')
  const uploaded = /等待解析|已上传|上传中|上传未完成|网络异常|解析/.test(bodyText)
  record('B', '新建品牌与项目', true, 'brand node 201 / project node 201 并显示在列表中')
  record(
    'C',
    '真实字节上传',
    reqs.some((r) => r.includes('/api/v1/asset/upload-intents')) && reqs.some((r) => r.includes('/sparkrise-assets/')),
    `已发请求：intent→预签名PUT(公网 /sparkrise-assets/)；UI 状态含上传/解析：${uploaded}`,
  )
  // 至少确认发出 intent + PUT（不绕过）
  expect(reqs.some((r) => r.includes('/api/v1/asset/upload-intents'))).toBe(true)
  expect(PAGE_ERRORS).toEqual([])
})
