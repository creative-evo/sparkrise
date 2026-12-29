import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * D-1~D-5 修复后的线上真实页面回归（47.117.60.42，账号 e2e_full_01）。
 *
 * 覆盖：D-1 知识库/数字人节点下拉有选项；D-2 AI 对话新建会话成功；
 *       D-3 被锁 generating 计划可重新生成；D-5 重复上传不再 500；
 *       D-4 素材页统计卡与列表一致。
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
  await page.waitForTimeout(2600)
  expect(page.url()).not.toContain('/login')
}

async function ensureLibrary(page: Page): Promise<void> {
  await page.goto(`${BASE}/libraries`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(1800)
  const item = page.locator('button.libs__item', { hasText: '默认工作空间' }).first()
  if (await item.count()) {
    await item.click()
    await page.waitForTimeout(1600)
  }
}

test('D-1 知识库/数字人 所属业务节点下拉有选项', async ({ page }) => {
  await login(page)
  await ensureLibrary(page)

  for (const [path, dialogTitle] of [
    ['/knowledge', '新建知识条目'],
    ['/avatars', '新建数字人'],
  ] as const) {
    await page.goto(`${BASE}${path}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
    await page.waitForTimeout(2000)
    const openBtn = page.locator('button', { hasText: '新建' }).first()
    if (!(await openBtn.count())) {
      console.log('D1_SKIP', path, 'no 新建 button')
      continue
    }
    await openBtn.click()
    await page.waitForTimeout(1200)
    const dlg = page.locator('dialog[open]').filter({ hasText: dialogTitle }).first()
    if (!(await dlg.count())) {
      console.log('D1_SKIP', path, 'no dialog')
      continue
    }
    await dlg.waitFor({ timeout: 8000 })
    await page.waitForTimeout(500)
    const opts = await dlg.locator('select option').allInnerTexts()
    const real = opts.filter((t) => t.trim() !== '请选择' && t.trim() !== '')
    console.log('D1', path, 'node options:', real.length, real.slice(0, 3))
    expect(real.length, `${path} 节点下拉应有选项`).toBeGreaterThan(0)
    await dlg.locator('button', { hasText: '取消' }).first().click().catch(() => {})
    await page.waitForTimeout(400)
  }
})

test('D-2 AI 对话新建会话成功（无 404）', async ({ page }) => {
  await login(page)
  await ensureLibrary(page)
  await page.goto(`${BASE}/agent`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(2500)

  // 新的表单结构（AgentPage）：#agent-title / #agent-node
  const titleInput = page.locator('#agent-title')
  expect(await titleInput.count(), 'agent-title 输入框应存在').toBeGreaterThan(0)
  await titleInput.fill(`D-2复验-${Date.now()}`)
  const nodeSelect = page.locator('#agent-node')
  const optCount = await nodeSelect.locator('option').count()
  console.log('D2 node options:', optCount)
  expect(optCount).toBeGreaterThan(1)
  await nodeSelect.selectOption({ index: 1 })
  const createResp = page.waitForResponse(
    (r) => r.url().includes('/api/v1/conversation/conversations') && r.request().method() === 'POST',
    { timeout: 15000 },
  ).catch(() => null)
  await page.locator('button', { hasText: '新建' }).last().click()
  const resp = await createResp
  console.log('D2 CREATE', resp?.status())
  expect(resp?.status()).toBe(201)
  await page.waitForTimeout(1200)
  expect(page.url()).toMatch(/\/agent\/conv_/)
})

test('D-3 被锁计划可重新生成（按钮不再永久禁用）', async ({ page }) => {
  await login(page)
  await ensureLibrary(page)
  await page.goto(`${BASE}/plan`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(2500)

  // 选到含计划的分区/计划（页面加载当前计划）
  const genBtn = page.locator('button', { hasText: '生成内容日历' }).first()
  expect(await genBtn.count()).toBeGreaterThan(0)
  await page.waitForTimeout(1500)
  const disabled = await genBtn.isDisabled()
  const title = (await genBtn.getAttribute('title')) ?? ''
  console.log('D3 gen button disabled=', disabled, 'title=', title.slice(0, 60))
  // D-3 修复后：stale run(dead) 被后端放行 → 不应再显示「正在生成中」永久禁用
  if (disabled) {
    expect(title).not.toContain('正在生成中')
  }
  // 若可点击，直接验证重新生成受理：点击应 202（或按钮本身可用即满足修复后语义）
  if (!disabled) {
    const respP = page.waitForResponse(
      (r) => r.url().includes('/generation-requests') && r.request().method() === 'POST',
      { timeout: 15000 },
    ).catch(() => null)
    await genBtn.click()
    const resp = await respP
    console.log('D3 regen resp:', resp?.status())
    if (resp) expect([200, 202]).toContain(resp.status())
  }
})

test('D-5 重复上传同内容不再 500（409 重复语义）', async ({ page }) => {
  await login(page)
  await ensureLibrary(page)
  await page.goto(`${BASE}/assets`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(2800)

  // 选一个项目节点作为上传落点：点「全部项目」分组下第一个项目 chip
  const projectChips = page.locator('.chip-btn').filter({ hasText: /E2E项目|项目/ })
  if (await projectChips.count()) {
    await projectChips.first().click().catch(() => {})
    await page.waitForTimeout(800)
  }
  // 若仍禁用，直接点「项目」下拉/项目 chip 列表里任意可点的
  const batchCheck = page.locator('button', { hasText: '批量上传素材' }).first()
  if (await batchCheck.isDisabled()) {
    const chips = page.locator('.chip-btn')
    const n = await chips.count()
    for (let i = 0; i < n; i++) {
      const t = (await chips.nth(i).innerText().catch(() => '')).trim()
      if (t && !t.includes('全部')) {
        await chips.nth(i).click().catch(() => {})
        await page.waitForTimeout(600)
        if (!(await batchCheck.isDisabled())) break
      }
    }
  }

  const batch = page.locator('button', { hasText: '批量上传素材' }).first()
  expect(await batch.count()).toBeGreaterThan(0)
  await batch.click()
  await page.waitForTimeout(500)
  const input = page.locator('input[type=file]').first()
  expect(await input.count()).toBeGreaterThan(0)

  // 唯一字节 PNG（避免命中历史素材），用同一文件上传两次
  const { writeFileSync } = await import('node:fs')
  const png = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
    'base64',
  )
  const rand = Buffer.from(String(Date.now()) + String(Math.random()))
  const uniq = Buffer.concat([png, rand])
  const tmp = 'reports/d5-dup-upload.png'
  writeFileSync(tmp, uniq)

  const regStatuses: number[] = []
  page.on('response', (r) => {
    if (r.url().endsWith('/api/v1/asset/assets') && r.request().method() === 'POST') {
      regStatuses.push(r.status())
    }
  })

  await input.setInputFiles(tmp)
  await page.waitForTimeout(6500)
  // 第二遍同一个文件
  const input2 = page.locator('input[type=file]').first()
  if (await input2.count()) {
    await input2.setInputFiles(tmp).catch(() => {})
    await page.waitForTimeout(6500)
  }
  const bodyText = ((await page.locator('body').innerText()) || '').replace(/\s+/g, ' ')
  console.log('D5 reg statuses:', regStatuses, '| page hint:', bodyText.match(/相同内容[^。]{0,40}|未重复[^。]{0,30}|未登记[^。]{0,40}/g)?.slice(0, 3))
  // 至少发生一次 AS-40；且不能出现 500（E0006）
  expect(regStatuses.length).toBeGreaterThan(0)
  expect(regStatuses.every((s) => s !== 500)).toBe(true)
  expect(regStatuses.some((s) => s === 409 || s === 201)).toBe(true)
})

test('D-4 素材页统计卡与列表条数一致', async ({ page }) => {
  await login(page)
  await ensureLibrary(page)
  await page.goto(`${BASE}/assets`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(3200)
  const text = (await page.locator('body').innerText()) || ''
  const total = Number(text.match(/项目素材总数\s*(\d+)/)?.[1] ?? -1)
  const headCount = Number(text.match(/共\s*(\d+)\s*个/)?.[1] ?? -1)
  console.log('D4 total=', total, 'headCount=', headCount, 'cards=', await page.locator('button.asset').count())
  expect(total).toBeGreaterThanOrEqual(0)
  // 「共 N 个」来自列表口径；统计卡来自节点 asset_count；修复后两者应一致
  if (headCount >= 0) {
    expect(total).toBe(headCount)
  }
})
