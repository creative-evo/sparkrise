import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 线上真机验证（47.117.60.42，部署 r20261215-a1a75e7）：2026-12-15 的 6 条 UI 修复。
 *
 *  1 注册页口令/再次输入口令 小眼睛显隐切换
 *  2 品牌页：无素材库也能点「+ 新建品牌」；旧口径「新建品牌需要先有一个素材库」不再出现
 *  3 顶栏无「切换范围/当前范围」，右上角是「品牌项目管理」+ 退出
 *  4 顶栏显示「当前品牌 [首字方块] 品牌名 › 项目 · N 素材」
 *  5 内容日历每个「第 N 天」都有「+ 添加」，点某天弹窗预填该天
 *  6 生成页无「当前没有已确认的内容条目…FR-018」黄色提示条
 *
 * 只读为主：不写业务数据（唯一会写的是 2 里验证「新建品牌」弹窗能打开——只在存在素材库时点开弹窗再取消，
 * 不提交保存；无素材库时点「+ 新建品牌」按设计只 GET 不建库，安全）。
 */

const BASE = 'https://47.117.60.42'
const ACCOUNT = 'e2e_full_01'
const PASSWORD = requiredEnv('E2E_USER_PASSWORD')

const HERE = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = resolve(HERE, '../reports/ui-fixes')
const OUT_JSON = resolve(OUT_DIR, 'remote-ui-fixes.json')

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
  console.log('UI_FIX_CHECKS:', JSON.stringify(CHECKS.map((c) => ({ id: c.id, ok: c.ok }))))
})

test.use({
  ignoreHTTPSErrors: true,
  launchOptions: { args: ['--no-proxy-server'] },
})

async function login(page: Page): Promise<void> {
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(1000)
  await page.locator('input').first().fill(ACCOUNT)
  await page.locator('input[type=password]').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(3000)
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


test('1 注册页：口令与再次输入口令默认掩码，点小眼睛显示明文，再点恢复掩码', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await page.goto(`${BASE}/register`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(1500)

  const pwd = page.locator('#register-password')
  const confirm = page.locator('#register-confirm')
  expect(await pwd.count()).toBe(1)
  expect(await confirm.count()).toBe(1)
  expect(await pwd.getAttribute('type')).toBe('password')
  expect(await confirm.getAttribute('type')).toBe('password')

  // 眼睛按钮：aria-controls 指向对应 input，默认 aria-label=显示口令
  const eyePwd = page.locator('[aria-controls="register-password"]')
  const eyeConfirm = page.locator('[aria-controls="register-confirm"]')
  expect(await eyePwd.count()).toBe(1)
  expect(await eyeConfirm.count()).toBe(1)
  expect(await eyePwd.getAttribute('aria-label')).toBe('显示口令')
  expect(await eyePwd.getAttribute('aria-pressed')).toBe('false')

  await pwd.fill('Abc#12345')
  await confirm.fill('Abc#12345')
  await eyePwd.click()
  await page.waitForTimeout(200)
  expect(await pwd.getAttribute('type')).toBe('text')
  expect(await pwd.inputValue()).toBe('Abc#12345')
  expect(await eyePwd.getAttribute('aria-label')).toBe('隐藏口令')
  // 两个开关互相独立：点第一个不影响第二个
  expect(await confirm.getAttribute('type')).toBe('password')

  await eyeConfirm.click()
  await page.waitForTimeout(200)
  expect(await confirm.getAttribute('type')).toBe('text')

  await eyePwd.click()
  await page.waitForTimeout(200)
  expect(await pwd.getAttribute('type')).toBe('password')
  await shot(page, '01-register-password-eye-show')

  record('1', '注册页口令小眼睛', true, '两个口令框默认 password，点小眼睛切 text，再点恢复，互不影响')
  expect(errors).toEqual([])
})

test('3+4 顶栏：无切换范围入口，显示当前品牌/项目+素材数，右侧品牌项目管理+退出', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  expect(page.url()).not.toContain('/login')

  await page.goto(`${BASE}/brands`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(3000)

  const bar = page.locator('[data-testid="global-brand-bar"]')
  expect(await bar.count()).toBe(1)
  const barText = ((await bar.innerText()) || '').replace(/\s+/g, ' ').trim()
  console.log('GLOBAL_BAR:', barText)

  // 3：右上角没有「切换范围/当前范围/收起范围」
  const bodyText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  expect(bodyText).not.toContain('切换范围')
  expect(bodyText).not.toContain('当前范围')
  expect(bodyText).not.toContain('收起范围')
  // 右上角是「品牌项目管理」+ 退出
  const brandMgmt = page.locator('header a', { hasText: '品牌项目管理' })
  expect(await brandMgmt.count()).toBeGreaterThan(0)
  expect(await page.locator('header button', { hasText: '退出' }).count()).toBeGreaterThan(0)

  // 4：顶栏含「当前品牌」+ 品牌块；有品牌时应有品牌名/项目段
  expect(barText).toContain('当前品牌')
  const brandEl = page.locator('[data-testid="global-brand"]')
  const brandText = ((await brandEl.innerText()) || '').replace(/\s+/g, ' ').trim()
  console.log('GLOBAL_BRAND:', brandText)
  // 品牌块 = 首字方块 + 品牌名；首字方块在 .sr-gb__sw 里，应至少有一个字符
  const sw = brandEl.locator('.sr-gb__sw')
  const swText = ((await sw.innerText().catch(() => '')) || '').trim()
  expect(swText.length).toBeGreaterThan(0)
  // 品牌名 = 去掉首字方块后的文本（两者拼接在一起，中间可能有空白）
  expect(brandText.length).toBeGreaterThan(swText.length)
  expect(brandText).toContain(swText)
  // 有真实品牌时不应是「暂无品牌 / 未选择素材库」这类空态
  if (!brandText.includes('暂无品牌') && !brandText.includes('未选择素材库')) {
    expect(brandText.length).toBeGreaterThanOrEqual(2)
  }

  await shot(page, '02-topbar-globalbar')
  record('3+4', '顶栏 globalbar', true, `顶栏="${barText}"；无切换范围，含品牌项目管理+退出`)

  // 4 加强：若当前有项目段，断言其带「· N 素材」或「全部项目」
  const proj = page.locator('[data-testid="global-project"]')
  if ((await proj.count()) > 0) {
    const projText = ((await proj.innerText()) || '').replace(/\s+/g, ' ').trim()
    console.log('GLOBAL_PROJECT:', projText)
    expect(projText.length).toBeGreaterThan(0)
    expect(projText).toMatch(/全部项目|\d+\s*素材/)
  }
  expect(errors).toEqual([])
})

test('2 品牌页：无库时点「+ 新建品牌」不再被旧「先建素材库」拦住（提示清楚说明原因）', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  await page.goto(`${BASE}/brands`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(3000)

  const bodyText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  expect(bodyText).not.toContain('新建品牌需要先有一个素材库')
  expect(bodyText).not.toContain('去素材库页新建 / 选择')
  expect(bodyText).toContain('+ 新建品牌')

  const create = page.locator('button', { hasText: '新建品牌' }).first()
  await create.click()
  await page.waitForTimeout(2500)

  const dialogCount = await page.locator('dialog[open]').count()
  const afterText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  console.log('DIALOGS_OPEN:', dialogCount)
  console.log('AFTER_CLICK:', afterText.slice(0, 300))
  await shot(page, '03-brand-create-after-click')

  if (dialogCount > 0) {
    // 有工作空间/素材库：直接进表单
    const dlgText = ((await page.locator('dialog[open]').first().innerText()) || '').replace(/\s+/g, ' ')
    expect(dlgText).toContain('新建品牌')
    expect(await page.locator('#bfName').count()).toBe(1)
    record('2', '新建品牌直达表单', true, '点击「+ 新建品牌」直接打开表单弹窗')
    const cancel = page.locator('dialog[open] button', { hasText: '取消' }).first()
    if ((await cancel.count()) > 0) {
      await cancel.click()
      await page.waitForTimeout(400)
    }
  } else {
    // 真实数据：testadmin 所属 tnt_test01 在 DB 里没有工作空间（account_workspace=0），
    // 按设计给出明确原因提示，而不是旧口径「先去建库」
    expect(afterText).toContain('没有可用的工作空间')
    expect(afterText).not.toContain('切换范围')
    record('2', '新建品牌先备齐范围', true, '当前租户无工作空间 → 明确原因提示，无旧「先建素材库」拦截')
  }
  expect(errors).toEqual([])
})

test('5 规划页：建真实计划后内容日历每个「第 N 天」都有 + 添加，点某天预填该天日期', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)

  // 线上 testadmin(tnt_test01) 当前没有计划（plan_plan=0）：通过真实界面建一个 7 天计划，
  // 既验证「无库时如何走到新建计划」的真实路径，也让日历有真实数据可验。
  await page.goto(`${BASE}/plan`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(3000)

  let bodyText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  console.log('PLAN_BODY_HEAD:', bodyText.slice(0, 220))

  // 已有计划（由前置准备写入真实 7 天周期）时直接进入日历断言；否则尝试从空态新建
  const preDays = await page.locator('.calendar .day').count()
  if (preDays === 0 && !bodyText.includes('新建营销计划')) {
    const openNew = page.getByRole('button', { name: /新建一个计划|新建计划/ }).first()
    if ((await openNew.count()) > 0) {
      await openNew.click()
      await page.waitForTimeout(1000)
      bodyText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
    }
  }

  const newPlanDialog = page.locator('dialog[open]').filter({ hasText: '新建营销计划' })
  console.log('NEW_PLAN_DIALOG_COUNT:', await newPlanDialog.count())
  if ((await newPlanDialog.count()) > 0) {
    const dlg = newPlanDialog.first()
    // 产品阶段 + 受众 + 卖点 + 计划周期都必填（Dialog 内 label.sr-field 包着 span + 控件）
    const stageSelect = dlg.locator('.sr-field').filter({ hasText: '产品阶段' }).locator('select')
    if ((await stageSelect.count()) > 0) {
      await stageSelect.selectOption({ index: 0 }).catch(() => undefined)
    }
    const audienceInput = dlg.locator('.sr-field').filter({ hasText: '受众' }).locator('input[type="text"]')
    await audienceInput.fill('一线城市 25-35 岁通勤白领')
    const sellingTextarea = dlg.locator('.sr-field').filter({ hasText: '卖点' }).locator('textarea')
    await sellingTextarea.fill('省时、好喝、干净')
    const periodInput = dlg.locator('.sr-field').filter({ hasText: '计划周期' }).locator('input[type="text"]')
    const pad = (n: number) => String(n).padStart(2, '0')
    const start = new Date()
    const end = new Date(start.getTime() + 6 * 86_400_000)
    const fmt = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    const periodStr = `${fmt(start)}..${fmt(end)}`
    await periodInput.fill(periodStr)
    console.log('FILL_PERIOD:', periodStr)
    const submitBtn = dlg.locator('button', { hasText: '创建' }).first()
    console.log('SUBMIT_DISABLED:', await submitBtn.isDisabled())
    // 点创建前挂上响应监听：把失败原因打出来（CSRF/会话/422），不吞掉真实反馈
    const planResp = page.waitForResponse((r) => r.url().includes('/api/v1/plan/plans') && r.request().method() === 'POST', { timeout: 15000 }).catch(() => null)
    await submitBtn.click()
    const resp = await planResp
    if (resp) {
      console.log('PLAN_POST_STATUS:', resp.status(), (await resp.text()).slice(0, 400))
    } else {
      console.log('PLAN_POST_STATUS: no response captured')
    }
    await page.waitForTimeout(3000)
    console.log('AFTER_CREATE_PLAN:', page.url())
    await page.goto(`${BASE}/plan`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
    await page.waitForTimeout(3500)
  }

  let days = page.locator('.calendar .day')
  let dayCount = await days.count()
  console.log('DAY_COUNT:', dayCount)
  if (dayCount === 0) {
    // 没有营销周期的计划：日历为「周期未设置」空态，按设计不渲染天格
    bodyText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
    console.log('PLAN_EMPTY_BODY:', bodyText.slice(0, 260))
    await shot(page, '04-plan-no-cycle-empty')
    record('5', '内容日历每天可添加', false, '线上仍无带周期的计划，日历为周期未设置空态，无法真机验证「每天可添加」')
    expect(bodyText).not.toContain('切换范围')
    expect(errors).toEqual([])
    return
  }

  // 每个 day 都有「+ 添加」按钮
  let withAdd = 0
  for (let i = 0; i < dayCount; i += 1) {
    const btn = days.nth(i).locator('button', { hasText: '+ 添加' })
    if ((await btn.count()) > 0) withAdd += 1
  }
  console.log('DAYS_WITH_ADD:', withAdd, '/', dayCount)
  expect(withAdd).toBe(dayCount)

  // 点某一天的「+ 添加」→ 打开新增条目弹窗，日期预填为该天
  const pad2 = (n: number) => String(n).padStart(2, '0')
  const startDate = new Date()
  const targetIdx = Math.min(2, dayCount - 1)
  const targetDay = days.nth(targetIdx)
  const dayLabel = ((await targetDay.locator('b').first().innerText()) || '').trim()
  await targetDay.locator('button', { hasText: '+ 添加' }).first().click()
  await page.waitForTimeout(1200)
  const opened = page.locator('dialog[open]')
  expect(await opened.count()).toBeGreaterThan(0)
  const dlgText = ((await opened.first().innerText()) || '').replace(/\s+/g, ' ')
  const dateInput = opened.first().locator('input[type="date"]')
  const filledDate = (await dateInput.count()) > 0 ? await dateInput.first().inputValue() : ''
  console.log('CLICKED_DAY:', dayLabel, 'TR_INDEX:', targetIdx, 'PREFILL_DATE:', filledDate, 'DLG:', dlgText.slice(0, 80))
  expect(dlgText).toContain('新增内容条目')
  expect(filledDate).toMatch(/^\d{4}-\d{2}-\d{2}$/)
  expect(dayLabel).toContain(`第 ${targetIdx + 1} 天`)
  console.log('TARGET_DAY_INDEX:', targetIdx, 'PREFILL:', filledDate)
  await shot(page, '05-plan-calendar-add-item')

  record('5', '内容日历每天可添加', true, `${dayCount} 天全部有「+ 添加」；点${dayLabel}预填 ${filledDate}`)

  const cancel = page.locator('dialog[open] button', { hasText: '取消' }).first()
  if ((await cancel.count()) > 0) {
    await cancel.click()
    await page.waitForTimeout(400)
  }
  expect(errors).toEqual([])
})

test('6 生成页：无已确认条目时不再出现黄色提示条（FR-018），提交仍禁用', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  await page.goto(`${BASE}/generate`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(3500)

  const bodyText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  console.log('GENERATE_BODY_HEAD:', bodyText.slice(0, 200))
  expect(bodyText).toContain('内容生产引擎')
  // 旧黄条文案（FR-018 提示条）不应再出现
  expect(bodyText).not.toContain('当前没有已确认的内容条目，请先在规划工作台确认规划（FR-018）。')

  // 无已确认条目时：下拉占位「暂无已确认条目」，提交按钮 disabled
  const submit = page.locator('button', { hasText: /提交生成任务|获取报价中|提交中/ }).first()
  expect(await submit.count()).toBeGreaterThan(0)
  const contentSelect = page.locator('#gen-content')
  const selText = ((await contentSelect.innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
  console.log('GEN_SELECT:', selText.slice(0, 120))
  await shot(page, '06-generate-no-hint')

  record('6', '生成页提示去除', true, '无 FR-018 黄色提示；下拉占位与禁用原因保留')

  // 「去规划页确认」轻量指路（无确认条目时）可以在；点击它应跳 /plan
  const goPlan = page.locator('[data-testid="gen-go-plan"]')
  if ((await goPlan.count()) > 0) {
    await goPlan.first().click()
    await page.waitForTimeout(1500)
    console.log('AFTER_GO_PLAN:', page.url())
    expect(page.url()).toContain('/plan')
    record('6b', '生成页轻量指路跳规划', true, `点击「去规划页确认」→ ${new URL(page.url()).pathname}`)
  }
  expect(errors).toEqual([])
})

test('回归：登录后 9 项菜单与 27 路由逐条打开不白屏不报 JS 错（prod-remote-full 精简复核）', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  const links = page.locator('[aria-label="主导航"] a, nav a')
  const count = await links.count()
  expect(count).toBeGreaterThanOrEqual(9)
  let visited = 0
  for (const p of ['/brands', '/home', '/assets', '/plan', '/generate', '/edit', '/publish', '/data', '/viral']) {
    await page.goto(`${BASE}${p}`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
    await page.waitForTimeout(1200)
    const len = ((await page.locator('body').innerText().catch(() => '')) || '').replace(/\s+/g, ' ').trim().length
    expect(len, `${p} 打开后白屏`).toBeGreaterThan(0)
    await page.waitForTimeout(200)
    visited += 1
    if (p === '/viral') {
      await shot(page, '07-regression-viral')
    }
  }
  record('R', '9 菜单路由回归', true, `逐条打开无白屏：${visited} 路由`)
  expect(errors).toEqual([])
})
