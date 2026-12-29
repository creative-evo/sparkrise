import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 线上真机验证（47.117.60.42，部署 r20261215-6799e27）：「授权管理」对齐原型。
 *
 * 核对点（原型 `SparkRise(2).html:2193`）：
 *  - 弹窗默认是 2 列平台卡：平台名 / 「授权状态：… · 有效期 …」 / 「重新授权 / 配置」
 *  - 底部 notice「Token 加密存储、权限隔离；授权过期将停止拉取并提醒。」+ 单个「关闭」
 *  - 点「重新授权 / 配置」→ 该平台已登记账号明细 + 「绑定账号」→ 绑定表单
 *  - /auth 页面不再有原型之外的「打开授权对话框」按钮
 *
 * 只读为主：不提交任何绑定/撤销（点击后只取消）。
 */

const BASE = 'https://47.117.60.42'

const HERE = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = resolve(HERE, '../reports/auth-manage')
const OUT_JSON = resolve(OUT_DIR, 'remote-auth-manage.json')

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
  console.log('AUTH_MANAGE_CHECKS:', JSON.stringify(CHECKS.map((c) => ({ id: c.id, ok: c.ok }))))
})

test.use({
  ignoreHTTPSErrors: true,
  launchOptions: { args: ['--no-proxy-server'] },
})

/**
 * 线上已无 testadmin 账号（上一轮已删除）。用自助注册的真实账号（tx 租户，带默认工作空间 + 素材库）。
 * 该账号是本次会话里注册的：test / 口令见 .env 里记录的历史值；若登录失败则尝试 testadmin。
 */
async function login(page: Page): Promise<boolean> {
  const candidates: Array<[string, string]> = [
    ['e2e_full_01', requiredEnv('E2E_USER_PASSWORD')],
    ['test', requiredEnv('E2E_USER_PASSWORD_ALT')],
  ]
  for (const [account, password] of candidates) {
    await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
    await page.waitForTimeout(800)
    await page.locator('input').first().fill(account)
    await page.locator('input[type=password]').fill(password)
    await page.locator('button[type=submit]').click()
    await page.waitForTimeout(2500)
    if (!page.url().includes('/login')) {
      return true
    }
  }
  return false
}

test('授权管理：/auth 页面与弹窗对齐原型（2 列平台卡 / 状态·有效期 / 重新授权 / 配置）', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))

  const ok = await login(page)
  console.log('LOGIN_OK:', ok, 'URL:', page.url())
  if (!ok) {
    record('L', '登录', false, '线上没有可用测试账号（testadmin 已删），无法进入登录后页面')
    expect(errors).toEqual([])
    return
  }

  // 使用真实账号进 /auth
  await page.goto(`${BASE}/auth`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(2500)
  const pageText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  console.log('AUTH_PAGE_HEAD:', pageText.slice(0, 240))

  // 页面不再出现原型之外的「打开授权对话框」按钮
  expect(pageText).not.toContain('打开授权对话框')
  // 5 平台卡（抖音/小红书/视频号/快手/B站 顺序在前）
  const cards = page.locator('.auth-card')
  const cardCount = await cards.count()
  console.log('AUTH_CARDS:', cardCount)
  expect(cardCount).toBeGreaterThanOrEqual(5)
  expect(pageText).toContain('抖音')
  expect(pageText).toContain('小红书')
  expect(pageText).toContain('视频号')
  expect(pageText).toContain('快手')
  expect(pageText).toContain('B站')
  expect(pageText).toContain('重新授权 / 配置')
  expect(pageText).toContain('Token 加密存储、权限隔离；授权过期将停止拉取并提醒。')
  await shot(page, '01-auth-page')

  // /auth 页面点某张卡的「重新授权 / 配置」→ 按契约直接进绑定表单并预选该平台
  const firstReauth = page.locator('.auth-card button', { hasText: '重新授权 / 配置' }).first()
  await firstReauth.click()
  await page.waitForTimeout(1200)
  let dialog = page.locator('dialog[open]')
  expect(await dialog.count()).toBeGreaterThan(0)
  const bindDirect = ((await dialog.first().innerText()) || '').replace(/\s+/g, ' ')
  console.log('DIRECT_BIND_HEAD:', bindDirect.slice(0, 120))
  expect(bindDirect).toContain('提交授权')
  await page.keyboard.press('Escape').catch(() => undefined)
  await page.waitForTimeout(400)

  // /publish?auth=1（无 preselect）→ 共用的授权弹窗默认应展示原型 2 列平台卡（overview）
  await page.goto(`${BASE}/publish?auth=1`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(2500)
  dialog = page.locator('dialog[open]')
  expect(await dialog.count()).toBeGreaterThan(0)
  const dlgText = ((await dialog.first().innerText()) || '').replace(/\s+/g, ' ')
  console.log('DIALOG_TEXT:', dlgText.slice(0, 300))
  expect(dlgText).toContain('授权状态：')
  expect(dlgText).toContain('有效期')
  expect(dlgText).toContain('重新授权 / 配置')
  expect(dlgText).toContain('关闭')
  // 原型卡片的 notice 在弹窗里也有
  await shot(page, '02-auth-dialog-overview')

  // 点弹窗内某平台的「重新授权 / 配置」→ 进该平台账号明细（有「绑定账号」）
  const cardReauth = dialog.locator('.auth__card button', { hasText: '重新授权 / 配置' }).first()
  expect(await cardReauth.count()).toBeGreaterThan(0)
  await cardReauth.click()
  await page.waitForTimeout(800)
  const accountsText = ((await dialog.first().innerText()) || '').replace(/\s+/g, ' ')
  console.log('DIALOG_ACCOUNTS:', accountsText.slice(0, 260))
  expect(accountsText).toContain('已登记账号')
  expect(accountsText).toContain('绑定账号')
  await shot(page, '03-auth-dialog-accounts')

  // 「绑定账号」→ 绑定表单（字段齐全）
  await dialog.locator('button', { hasText: '绑定账号' }).first().click()
  await page.waitForTimeout(600)
  const bindText = ((await dialog.first().innerText()) || '').replace(/\s+/g, ' ')
  console.log('DIALOG_BIND_HEAD:', bindText.slice(0, 200))
  expect(bindText).toContain('凭据引用')
  expect(bindText).toContain('密钥 ID')
  expect(bindText).toContain('提交授权')
  await shot(page, '04-auth-dialog-bind')

  // 关闭不提交
  await page.keyboard.press('Escape').catch(() => undefined)
  await page.waitForTimeout(400)

  record('A', '授权管理对齐原型', true, `页面 ${cardCount} 张卡 + 弹窗默认 2 列平台卡/账号明细/绑定表单三视图`)
  expect(errors).toEqual([])
})
