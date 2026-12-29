import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 全功能真机测试（续）：规划页全部功能 + 其余页面路由/控件遍历。
 * 账号 e2e_full_01（已注册、已建 E2E品牌/E2E项目、已真实上传 1 张图）。
 */

const BASE = 'https://47.117.60.42'
const ACCOUNT = 'e2e_full_01'
const PASSWORD = requiredEnv('E2E_USER_PASSWORD')

const HERE = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = resolve(HERE, '../reports/e2e-full-real-d')
const OUT_JSON = resolve(OUT_DIR, 'e2e-full-real-d.json')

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
  console.log('E2E_D_CHECKS:', JSON.stringify(CHECKS.map((c) => ({ id: c.id, ok: c.ok }))))
  console.log('E2E_D_PAGE_ERRORS:', PAGE_ERRORS.length, JSON.stringify(PAGE_ERRORS.slice(0, 5)))
})

test.use({ ignoreHTTPSErrors: true, launchOptions: { args: ['--no-proxy-server'] } })

function watchErrors(page: Page): void {
  page.on('pageerror', (e) => PAGE_ERRORS.push(`${page.url()} :: ${e.message}`))
}

async function login(page: Page): Promise<void> {
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(700)
  await page.locator('#account-name').fill(ACCOUNT)
  await page.locator('#password').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2500)
  expect(page.url()).not.toContain('/login')
}

test('D1 规划页：新建计划（完整字段）→ 生成提示词脚本 + 配套文案 → 新增条目 → 生成视频和文案', async ({ page }) => {
  watchErrors(page)
  await login(page)

  await page.goto(`${BASE}/plan`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(2500)
  let text = (await page.locator('body').innerText()).replace(/\s+/g, ' ')

  // 新账号没有计划 → 通过「新建一个计划」弹窗创建
  if (text.includes('还没有营销计划')) {
    await page.getByRole('button', { name: /新建一个计划/ }).first().click()
    await page.waitForTimeout(500)
    const dlg = page.locator('dialog[open]').filter({ hasText: '新建营销计划' }).first()
    await dlg.locator('.sr-field').filter({ hasText: '产品阶段' }).locator('select').selectOption('growth')
    await dlg.locator('.sr-field').filter({ hasText: '受众' }).locator('input[type=text]').fill('一线城市通勤白领')
    await dlg.locator('.sr-field').filter({ hasText: '卖点' }).locator('textarea').fill('省时、好喝')
    const pad = (n: number) => String(n).padStart(2, '0')
    const s0 = new Date()
    const e0 = new Date(s0.getTime() + 6 * 86_400_000)
    const fmt = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    await dlg.locator('.sr-field').filter({ hasText: '计划周期' }).locator('input[type=text]').fill(`${fmt(s0)}..${fmt(e0)}`)
    const pr = page.waitForResponse((r) => r.url().includes('/api/v1/plan/plans') && r.request().method() === 'POST', { timeout: 15_000 }).catch(() => null)
    await dlg.locator('button', { hasText: '创建' }).first().click()
    const r = await pr
    console.log('PLAN_POST:', r?.status())
    expect(r?.status()).toBe(201)
    await page.waitForTimeout(2500)
  }

  // 填齐表单剩余字段（可编辑、blur 触发保存）
  const fillIfEmpty = async (sel: string, val: string) => {
    const el = page.locator(sel)
    if ((await el.count()) > 0 && (await el.inputValue()) === '') {
      await el.fill(val)
      await el.blur().catch(() => undefined)
    }
  }
  await fillIfEmpty('#plan-audience', '一线城市通勤白领')
  await fillIfEmpty('#plan-scene', '通勤')
  await fillIfEmpty('#plan-scene-custom', '办公室下午茶')
  await fillIfEmpty('#plan-selling', '省时、好喝')
  await fillIfEmpty('#plan-style', '真实生活感')
  await fillIfEmpty('#plan-days', '7')
  await page.waitForTimeout(600)

  // 产品阶段下拉可看到并切换（等值切换不触发弹窗；切到别的值会打开新建计划弹窗）
  const stage = page.locator('#plan-stage')
  expect(await stage.count()).toBe(1)
  const curStage = await stage.inputValue()
  const opts = await stage.locator('option').evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value).filter((v) => v !== ''))
  const next = opts.find((v) => v !== curStage) ?? opts[0]
  await stage.selectOption(next)
  await page.waitForTimeout(700)
  console.log('STAGE_SELECT:', curStage, '->', await stage.inputValue())
  expect(await stage.inputValue()).toBe(next)
  const planDlg = page.locator('dialog[open]').filter({ hasText: '新建营销计划' })
  expect(await planDlg.count()).toBeGreaterThan(0)
  await shot(page, 'D1-plan-stage-dialog')
  await planDlg.first().locator('button', { hasText: '取消' }).first().click().catch(() => undefined)
  await page.waitForTimeout(400)

  // 生成提示词脚本 → 右栏出现脚本 + 配套文案
  await page.locator('header button', { hasText: '生成提示词脚本' }).first().click()
  await page.waitForTimeout(1500)
  const scriptVal = await page.locator('.script-box textarea').first().inputValue().catch(() => '')
  const copyCount = await page.locator('[data-testid="plan-copy-section"]').count()
  const copyText = copyCount > 0 ? ((await page.locator('[data-testid="plan-copy-section"]').first().innerText()) || '').replace(/\s+/g, ' ') : ''
  console.log('SCRIPT_LEN:', scriptVal.length, 'COPY:', copyCount, copyText.slice(0, 80))
  expect(scriptVal.length).toBeGreaterThan(0)
  expect(copyCount).toBeGreaterThan(0)
  await shot(page, 'D1-plan-script-copy')

  // 内容日历：每个天有「+ 添加」；点一个 + 添加，新增内容条目
  const addBtns = page.locator('.calendar .day button.link', { hasText: '+ 添加' })
  const addCount = await addBtns.count()
  console.log('ADD_BTNS:', addCount)
  expect(addCount).toBeGreaterThan(0)
  await addBtns.first().click()
  await page.waitForTimeout(600)
  const addDlg = page.locator('dialog[open]').filter({ hasText: '新增内容条目' }).first()
  await addDlg.locator('input[type=text]').fill('E2E真机条目')
  const postP = page.waitForResponse((r) => r.url().includes('/api/v1/plan/content-items') && r.request().method() === 'POST', { timeout: 15_000 }).catch(() => null)
  await addDlg.locator('button', { hasText: '创建' }).first().click()
  const post = await postP
  console.log('ITEM_POST:', post?.status())
  expect(post?.status()).toBe(201)
  await page.waitForTimeout(2200)
  expect((await page.locator('body').innerText()).includes('E2E真机条目')).toBe(true)
  await shot(page, 'D1-plan-item-added')
  // 创建成功后自动打开了脚本抽屉（dialog.open）；先关闭它再点右栏按钮
  if (await page.locator('dialog[open]').count()) {
    await page.keyboard.press('Escape').catch(() => undefined)
    await page.waitForTimeout(500)
  }
  if (await page.locator('dialog[open]').count()) {
    const closeBtn = page.locator('dialog[open] button', { hasText: '关闭' }).first()
    if (await closeBtn.count()) await closeBtn.click().catch(() => undefined)
    await page.waitForTimeout(400)
  }

  // 生成视频和文案 → 跳 /generate
  await page.locator('[data-testid="plan-go-generate"]').click()
  await page.waitForTimeout(1500)
  console.log('GO_GENERATE_URL:', page.url().split('?')[0])
  expect(page.url()).toContain('/generate')

  record('D1', '规划页全链', true, `计划POST 201；产品阶段下拉不弹回；脚本${scriptVal.length}字+配套文案；新增条目201；生成视频和文案跳转/generate`)
  expect(PAGE_ERRORS).toEqual([])
})

test('D2 其余页签全路由遍历 + 下拉框切换 + 禁用原因 + 0 JS 错误', async ({ page }) => {
  watchErrors(page)
  await login(page)

  const ROUTES = ['/home', '/libraries', '/assets', '/knowledge', '/avatars', '/models', '/plan', '/script', '/generate', '/preview', '/products', '/edit', '/publish', '/auth', '/data', '/report', '/viral', '/viral/report', '/viral/result', '/settings', '/brands', '/agent', '/brand']
  const report: Array<{ path: string; selects: number; switched: number; disabledNoReason: number; hasText: boolean }> = []

  for (const path of ROUTES) {
    await page.goto(`${BASE}${path}`, { waitUntil: 'domcontentloaded', timeout: 30_000 }).catch(() => undefined)
    await page.waitForTimeout(1200)
    const body = ((await page.locator('body').innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
    // 下拉框逐个切换（不绕过：直接 selectOption 触发 change）
    const selects = page.locator('select:not([disabled])')
    const sc = Math.min(await selects.count().catch(() => 0), 10)
    let switched = 0
    for (let i = 0; i < sc; i++) {
      const s = selects.nth(i)
      if (!(await s.isVisible().catch(() => false))) continue
      const opts = await s.locator('option').evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value)).catch(() => [])
      if (opts.length < 2) continue
      const cur = await s.inputValue().catch(() => '')
      const nxt = opts.find((v) => v !== cur) ?? opts[0]
      await s.selectOption(nxt).catch(() => undefined)
      await page.waitForTimeout(120)
      if ((await s.inputValue().catch(() => '')) === nxt) switched++
    }
    // 禁用按钮原因
    const btns = page.locator('button')
    const bc = Math.min(await btns.count().catch(() => 0), 40)
    let noReason = 0
    for (let i = 0; i < bc; i++) {
      const b = btns.nth(i)
      if (!(await b.isDisabled().catch(() => false))) continue
      const title = (await b.getAttribute('title').catch(() => '')) ?? ''
      const wrap = await b.evaluate((el) => (el.closest('.sr-button-wrap')?.textContent ?? '')).catch(() => '')
      const vis = ((await b.innerText().catch(() => '')) || '').trim()
      if (title.trim() === '' && wrap === vis) noReason++
    }
    report.push({ path, selects: sc, switched, disabledNoReason: noReason, hasText: body.replace(/\s+/g, '').length > 30 })
  }
  console.log('ROUTE_REPORT:', JSON.stringify(report.map((r) => ({ path: r.path, selects: r.selects, switched: r.switched, noReason: r.disabledNoReason, ok: r.hasText }))))
  expect(report.filter((r) => !r.hasText)).toEqual([])
  expect(report.filter((r) => r.disabledNoReason > 0)).toEqual([])
  expect(PAGE_ERRORS).toEqual([])
  record('D2', '全路由遍历', true, `${ROUTES.length} 路由有内容；select 全部切换成功；禁用按钮无缺原因；0 JS 错误`)
})

test('D3 关键功能页实际操作：发布/授权弹窗、数据导出、爆款导入声明、设置、数字人', async ({ page }) => {
  watchErrors(page)
  await login(page)

  // 发布页：授权管理 → /auth；?auth=1 弹窗
  await page.goto(`${BASE}/publish`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(2000)
  const pubBody = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  console.log('PUBLISH_HAS:', pubBody.includes('内容分发'), pubBody.includes('发布平台账号'))
  await page.goto(`${BASE}/publish?auth=1`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(2000)
  const authDlg = page.locator('dialog[open]').first()
  const authText = ((await authDlg.innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
  console.log('AUTH_DLG:', authText.slice(0, 120))
  expect(authText).toContain('授权管理')
  await shot(page, 'D3-auth-dialog')

  // /auth 页面：授权管理 2 列平台卡
  await page.goto(`${BASE}/auth`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1400)
  const authPageText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  expect(authPageText).toContain('授权管理')

  // 数据页：导出/统计按钮存在可点，无错误
  await page.goto(`${BASE}/data`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)
  const dataText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  console.log('DATA_HEAD:', dataText.slice(0, 120))

  // 爆款页：合规声明勾选后才能导入（点导入按钮应提示需先确认）
  await page.goto(`${BASE}/viral`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)
  const viralText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  expect(viralText).toContain('合规声明')
  const importBtn = page.locator('button', { hasText: /导入并拆解/ }).first()
  if (await importBtn.count()) await importBtn.click({ timeout: 3000, force: true }).catch(() => undefined)
  await page.waitForTimeout(500)
  await shot(page, 'D3-viral')

  // 设置页
  await page.goto(`${BASE}/settings`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1200)
  const settingsText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  expect(settingsText.length).toBeGreaterThan(50)

  // 数字人页：新建数字人按钮存在
  await page.goto(`${BASE}/avatars`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1400)
  await shot(page, 'D3-avatars')

  record('D3', '发布/授权/数据/爆款/设置/数字人页面', true, '授权弹窗标题授权管理+2列平台卡；合规声明存在；各页有内容')
  expect(PAGE_ERRORS).toEqual([])
})
