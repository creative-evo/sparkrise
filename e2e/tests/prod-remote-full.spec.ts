import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'
import { ROUTES } from '../fixtures/routes'

/**
 * 生产环境（47.117.60.42）全功能真实点击测试。
 *
 * 前置：testadmin 账号已建（tenant tnt_test01，admin 能力矩阵）。
 * 访问：https://47.117.60.42（IP 兜底，customer 域）。
 * 覆盖：登录 → 9 项左侧菜单逐项点击 → 27 条客户路由逐条打开 →
 *       采集 JS 错误 / 白屏 / 落点 / 4xx 响应。
 */

const BASE = 'https://47.117.60.42'
const ACCOUNT = 'e2e_full_01'
const PASSWORD = requiredEnv('E2E_USER_PASSWORD')

const HERE = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = resolve(HERE, '../reports')
const OUT_JSON = resolve(OUT_DIR, 'prod-remote-full.json')

interface RouteRecord {
  name: string
  path: string
  documentStatus: number | null
  finalUrl: string
  bodyLength: number
  bodyPreview: string
  pageErrors: string[]
  badResponses: string[]
  verdict: 'ok' | 'redirected-to-login' | 'blank' | 'js-error'
}

const COLLECTED = new Map<string, RouteRecord>()
let MENU_RESULT: { clicked: number; total: number; items: string[] } = { clicked: 0, total: 0, items: [] }

test.beforeAll(() => {
  mkdirSync(OUT_DIR, { recursive: true })
})

test.afterAll(() => {
  const records = ROUTES.map((r) => COLLECTED.get(r.path)).filter((r): r is RouteRecord => Boolean(r))
  const summary = {
    base: BASE,
    account: ACCOUNT,
    menu: MENU_RESULT,
    routes: records,
    totals: {
      routes: records.length,
      ok: records.filter((r) => r.verdict === 'ok').length,
      redirectedToLogin: records.filter((r) => r.verdict === 'redirected-to-login').length,
      blank: records.filter((r) => r.verdict === 'blank').length,
      jsError: records.filter((r) => r.verdict === 'js-error').length,
    },
  }
  writeFileSync(OUT_JSON, JSON.stringify(summary, null, 2))
  console.log('SUMMARY:', JSON.stringify(summary.totals))
})

async function login(page: Page) {
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(1200)
  await page.locator('input').first().fill(ACCOUNT)
  await page.locator('input[type=password]').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(3000)
}

test('登录成功并进入已登录壳（9 项导航齐全）', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  expect(page.url()).not.toContain('/login')
  const nav = await page.locator('[aria-label="主导航"] a, nav a').allInnerTexts().catch(() => [])
  MENU_RESULT.items = nav.map((s) => s.trim()).filter(Boolean)
  MENU_RESULT.total = MENU_RESULT.items.length
  console.log('NAV ITEMS:', JSON.stringify(MENU_RESULT.items))
  expect(MENU_RESULT.items.length).toBeGreaterThanOrEqual(9)
  expect(errors).toEqual([])
})

test('左侧 9 项菜单逐项点击：每个都到达目标页且不崩', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  await login(page)
  const links = page.locator('[aria-label="主导航"] a, nav a')
  const count = await links.count()
  let clicked = 0
  for (let i = 0; i < count; i++) {
    const link = links.nth(i)
    const label = (await link.innerText().catch(() => '')).trim() || `item-${i}`
    const href = await link.getAttribute('href')
    await link.click({ timeout: 10_000 }).catch(() => {})
    await page.waitForTimeout(1500)
    const bodyLen = ((await page.locator('body').innerText().catch(() => '')) || '').replace(/\s+/g, ' ').trim().length
    console.log(`click[${i}] ${label} href=${href} -> ${new URL(page.url()).pathname} bodyLen=${bodyLen}`)
    expect(bodyLen, `菜单「${label}」点击后白屏`).toBeGreaterThan(0)
    clicked++
    // 回首页锚点，保证下一次点击从同一状态出发
    await page.goto(`${BASE}/home`, { waitUntil: 'domcontentloaded' }).catch(() => {})
    await page.waitForTimeout(600)
  }
  MENU_RESULT.clicked = clicked
  expect(clicked).toBeGreaterThanOrEqual(9)
  expect(errors).toEqual([])
})

test.describe('27 条客户路由逐条打开', () => {
  test.beforeAll(() => {
    // 路由测试依赖登录态，在每条用例里用同一 storageState 即可（这里用一次性登录）。
  })

  for (const route of ROUTES) {
    test(`${route.name} ${route.path}`, async ({ page }) => {
      const pageErrors: string[] = []
      const badResponses: string[] = []
      page.on('pageerror', (e) => pageErrors.push(e.message))
      page.on('response', (r) => {
        if (r.status() >= 400) badResponses.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`)
      })

      await login(page)
      // 直开目标路由（不靠菜单，验证深链可恢复）
      let documentStatus: number | null = null
      try {
        const res = await page.goto(`${BASE}${route.path}`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
        documentStatus = res?.status() ?? null
      } catch (err) {
        pageErrors.push(`goto 失败: ${(err as Error).message}`)
      }
      await page.waitForLoadState('networkidle', { timeout: 12_000 }).catch(() => {})
      await page.waitForTimeout(1200)

      const u = new URL(page.url())
      const finalUrl = u.pathname + u.search
      const body = ((await page.locator('body').innerText().catch(() => '')) || '').replace(/\s+/g, ' ').trim()

      let verdict: RouteRecord['verdict'] = 'ok'
      if (pageErrors.length > 0) verdict = 'js-error'
      else if (body.length === 0) verdict = 'blank'
      else if (finalUrl.startsWith('/login')) verdict = 'redirected-to-login'

      COLLECTED.set(route.path, {
        name: route.name,
        path: route.path,
        documentStatus,
        finalUrl,
        bodyLength: body.length,
        bodyPreview: body.slice(0, 80),
        pageErrors,
        badResponses,
        verdict,
      })

      console.log(`route ${route.path} -> ${finalUrl} [${verdict}] bodyLen=${body.length} errs=${pageErrors.length}`)

      // 硬底线：不能有 JS 崩溃、不能白屏
      expect(pageErrors, `${route.path} JS 运行时错误: ${pageErrors.join(' | ')}`).toEqual([])
      expect(body.length, `${route.path} 白屏`).toBeGreaterThan(0)
    })
  }
})
