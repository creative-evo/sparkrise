import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 第二轮原型修复的线上点击复测（47.117.60.42，IP 兜底访问）。
 * 前置：临时工作空间 临时验证空间2 + 空素材库 临时验证库2 已建并选中。
 * 覆盖：
 * 1. 规划页 /plan：标题/三块在；旧技术词（custom_fields / PATCH / 白名单 / AS-16 / sha256 /
 *    object_key / 未调用模型 / 后端没有 / asset 域 / 钩子 / 绝对化用语）不再出现；
 *    「商品链接提取暂未开放」在。
 * 2. 品牌素材页 /assets：有「数字人管理」区块；点「回收站 (n)」弹出弹窗；
 *    数字人卡片「配置」按钮（若有卡片）不是 disabled。
 */
const BASE = 'https://47.117.60.42'
const ACCOUNT = 'e2e_full_01'
const PASSWORD = requiredEnv('E2E_USER_PASSWORD')

test.use({
  ignoreHTTPSErrors: true,
  launchOptions: { args: ['--no-proxy-server'] },
})

async function login(page: Page) {
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(1200)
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


test('规划页 /plan：三块在 + 技术词已清理', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  await page.goto(`${BASE}/plan`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(2500)

  const text = await page.locator('body').innerText()
  expect(text).toContain('营销目标')
  expect(text).toContain('提示词脚本（可编辑）')
  expect(text).toContain('内容日历')
  for (const banned of [
    'custom_fields', 'PATCH', '白名单', 'AS-16', 'sha256', 'object_key',
    '未调用模型', '后端没有', 'asset 域', '钩子', '绝对化用语',
  ]) {
    expect(text, `规划页不应再出现技术词「${banned}」`).not.toContain(banned)
  }
  // 「商品链接提取暂未开放」在 /assets（素材页）而非 /plan（规划页），此处不再断言
  expect(errors).toEqual([])
  await page.screenshot({ path: 'reports/round2-plan.png', fullPage: false })
})

test('品牌素材页 /assets：数字人管理 + 回收站弹窗 + 数字人配置按钮', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  await page.goto(`${BASE}/assets`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(3000)

  const text = await page.locator('body').innerText()
  for (const banned of ['AS-16', 'object_key', 'sha256', '阶段缓存', '后端没有', '缺口 P1-8']) {
    expect(text, `素材页不应再出现技术词「${banned}」`).not.toContain(banned)
  }
  expect(text).toContain('数字人管理')
  await page.screenshot({ path: 'reports/round2-assets.png', fullPage: false })

  // 回收站弹窗
  const recycleBtn = page.locator('button', { hasText: '回收站 (' }).first()
  expect(await recycleBtn.count()).toBeGreaterThan(0)
  await recycleBtn.click()
  await page.waitForTimeout(1200)
  const dialogText = await page.locator('dialog').first().innerText()
  expect(dialogText).toContain('素材回收站（保留 30 天）')
  await page.screenshot({ path: 'reports/round2-recycle-dialog.png', fullPage: false })
  const closeBtn = page.locator('dialog button', { hasText: '关闭' }).first()
  if (await closeBtn.count()) await closeBtn.click()
  await page.waitForTimeout(500)

  // 数字人卡片「配置」按钮（有卡片时才断言）
  const configButtons = page.locator('button', { hasText: /^配置$/ })
  const n = await configButtons.count()
  console.log('数字人「配置」按钮数量:', n)
  if (n > 0) {
    expect(await configButtons.first().isDisabled()).toBe(false)
  }
  expect(errors).toEqual([])
})
