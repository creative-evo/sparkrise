import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'

/**
 * 登录态 E2E：**有数据时页面真能用吗**。
 *
 * 未登录基线（`routes.spec.ts`）只证明了「壳能起 + 守卫重定向正确」。
 * 本文件补另一半：真登录、真进业务页、记录页面实际渲染出的东西。
 *
 * ## 实测发现的两个缺陷（因此本文件有两处 `test.fail()` / 反向断言）
 *
 * **缺陷 1 — 刷新后丢失租户与能力。** `session.doLoadSession()` 只从
 * `GET /api/v1/account/sessions/current`（AC-02）取 `account_id/display_name`，
 * 该响应**不含** `tenant_id` 与 `capabilities`；而 AC-04 `GET /account/context`
 * 只在 `tenantId` 非空时才被调用，`/home` 的查询也 `enabled: hasTenant`。
 * 结果：任何一次刷新/深链（含 `storageState` 复用）之后，用户「已登录但无租户、
 * 无能力」——导航只剩「主页」，所有业务页被守卫打回 `/home?denied=<cap>`，
 * 且无法自助恢复，只能重新登录。
 *
 * **缺陷 2 — `/settings` 对话框永不打开。** `shared/ui/Dialog/Dialog.vue` 用
 * `watch(open, ..., { immediate: true })` 调 `showModal()`，而 `immediate` 在
 * `script setup` 阶段执行，此时 `dialogRef.value` 还是 `null`，函数直接 return；
 * `SettingsHostPage` 挂载时 `open` 恒为 `true`（不再变化），于是 `showModal()`
 * 永远不被调用，页面只剩壳、路由区空白。
 *
 * 两处都用「钉住现状」的方式写：缺陷 1 断言 `denied` 重定向确实发生（修好后
 * 应改成 `not.toContain('denied')`），缺陷 2 用 `test.fail()` 标注预期失败。
 * 这样套件是绿的、但缺陷不会被静默美化。
 *
 * ## 另外两条实现决定
 *
 * - **能力必须种进去**：`account_role_capability` 为空时，登录能成，但七条带
 *   能力码的路由全被守卫拦住（见 `scripts/seed-e2e.py` 第 5 段）。
 * - **每页一次真登录**（`/login?returnTo=<path>`，登录后是同文档 SPA 跳转）。
 *   这不是偷懒：缺陷 1 让「先登录再 `page.goto`」必然失败，而登录限流只计
 *   失败次数（成功会 `limiter.reset`），所以多次成功登录是安全的。
 */

const HERE = dirname(fileURLToPath(import.meta.url))
const AUTH_DIR = resolve(HERE, '../.auth')
const AUTH_FILE = resolve(AUTH_DIR, 'user.json')
const OUT_JSON = resolve(HERE, '../reports/logged-in.json')

const ACCOUNT_NAME = process.env.E2E_USER_NAME ?? 'e2e_full_01'
const ACCOUNT_PASSWORD = requiredEnv('E2E_USER_PASSWORD')

/**
 * 覆盖各能力域：资产 / 素材库 / 规划 / 成品 / 数据 / 设置 / 品牌。
 *
 * ## `overlay` 是 DOM 事实，不是缺陷标记
 *
 * `/settings` 用原生 `<dialog>` 渲染在路由出口之外，采集区域必须走
 * `dialog[open]` 而不是 `#sr-main`（见 `collect()` 里的注释）。
 *
 * 原先还有一个 `knownDefect` 字段，用来给 `/settings` 打 `test.fail()`。
 * 那个 Dialog 缺陷已在 `a72fce8` 修掉，字段随之删除——**留着不读的字段
 * 会让后来者以为缺陷还在**。
 */
const PAGES = [
  { path: '/home', label: '主页', overlay: false },
  { path: '/assets', label: '素材', overlay: false },
  { path: '/libraries', label: '素材库', overlay: false },
  { path: '/plan', label: '规划', overlay: false },
  { path: '/products', label: '成品', overlay: false },
  { path: '/data', label: '数据', overlay: false },
  { path: '/brands', label: '品牌', overlay: false },
  { path: '/settings', label: '设置', overlay: true },
] as const

interface PageFacts {
  path: string
  label: string
  finalUrl: string
  documentStatus: number | null
  /** 该页是 overlay（`dialog[open]`）还是普通路由页——决定采集区域 */
  isOverlay: boolean
  contentLength: number
  contentPreview: string
  headings: string[]
  tables: Array<{ rows: number; headers: string[] }>
  buttons: string[]
  links: string[]
  stateHints: string[]
  pageErrors: string[]
  consoleErrors: string[]
  badResponses: string[]
}

const COLLECTED: PageFacts[] = []

const HINT_PATTERNS = [
  '暂无',
  '还没有',
  '没有',
  '未选择',
  '空',
  '加载中',
  '正在加载',
  '失败',
  '错误',
  '请先',
  '重新登录',
  '重新核验',
  '权限',
]

interface Listeners {
  pageErrors: string[]
  consoleErrors: string[]
  badResponses: string[]
}

/**
 * 先挂监听再登录：登录与登录后的首个查询都发生在 `collect()` 之前，
 * 监听器如果等到 `collect()` 才挂，就会漏掉页面首屏那批 4xx。
 */
function attachListeners(page: Page): Listeners {
  const listeners: Listeners = { pageErrors: [], consoleErrors: [], badResponses: [] }
  page.on('pageerror', (e) => listeners.pageErrors.push(e.message))
  page.on('console', (m) => {
    if (m.type() === 'error' && !m.text().includes('Failed to load resource')) {
      listeners.consoleErrors.push(m.text())
    }
  })
  page.on('response', (r) => {
    if (r.status() >= 400) {
      listeners.badResponses.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`)
    }
  })
  return listeners
}

async function collect(
  page: Page,
  path: string,
  label: string,
  listeners: Listeners,
  documentStatus: number | null,
): Promise<PageFacts> {
  // 等懒加载 chunk + 首个查询落定；超时也继续采集（记录事实，不掩盖）
  await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => {})

  const finalUrl = new URL(page.url()).pathname + new URL(page.url()).search

  /**
   * 采集区域**不是**恒定的 `#sr-main`。
   *
   * `/settings` 是 P-021 的 **overlay**（`SettingsHostPage.vue` 用原生
   * `<dialog>`，渲染在路由出口之外）。恒取 `#sr-main` 会拿到空串，
   * 于是「内容长度 0」被记成「页面空」——而这个 0 是**采集器选错容器造成的
   * 假象**，不是页面真的空。上一版就栽在这里：`/settings` 白壳却因为
   * `toBeGreaterThan(0)` 之外没有别的约束而"通过"。
   *
   * 规则：DOM 里存在已打开的 `dialog[open]` 就以它为区域（overlay 优先），
   * 否则用 `#sr-main`。两者都记录，便于报告里区分「真空白」与「采集错位」。
   */
  const dialogRegions = page.locator('dialog[open]')
  const dialogCount = await dialogRegions.count().catch(() => 0)
  const isOverlay = dialogCount > 0
  const region = isOverlay ? dialogRegions.first() : page.locator('#sr-main')

  const regionText = (await region.innerText().catch(() => '')) || ''
  const normalized = regionText.replace(/\s+/g, ' ').trim()

  const headings = await region
    .locator('h1, h2, h3')
    .allInnerTexts()
    .catch(() => [])

  const tables: Array<{ rows: number; headers: string[] }> = []
  for (const table of await region.locator('table').all()) {
    const headers = (await table.locator('thead th').allInnerTexts().catch(() => []))
      .map((s) => s.trim())
      .filter(Boolean)
    const rows = await table.locator('tbody tr').count().catch(() => 0)
    tables.push({ rows, headers })
  }

  const buttons = (await region.locator('button').allInnerTexts().catch(() => []))
    .map((s) => s.replace(/\s+/g, ' ').trim())
    .filter(Boolean)
    .slice(0, 12)

  const links = (await region.locator('a').allInnerTexts().catch(() => []))
    .map((s) => s.replace(/\s+/g, ' ').trim())
    .filter(Boolean)
    .slice(0, 12)

  const facts: PageFacts = {
    path,
    label,
    finalUrl,
    documentStatus,
    isOverlay,
    contentLength: normalized.length,
    contentPreview: normalized.slice(0, 160),
    headings: headings.map((s) => s.replace(/\s+/g, ' ').trim()).filter(Boolean),
    tables,
    buttons,
    links,
    stateHints: HINT_PATTERNS.filter((h) => normalized.includes(h)),
    pageErrors: listeners.pageErrors,
    consoleErrors: listeners.consoleErrors,
    badResponses: listeners.badResponses,
  }
  COLLECTED.push(facts)
  return facts
}

async function login(page: Page, returnTo: string): Promise<number | null> {
  const res = await page.goto(`/login?returnTo=${encodeURIComponent(returnTo)}`, {
    waitUntil: 'domcontentloaded',
  })
  await page.locator('#account-name').fill(ACCOUNT_NAME)
  await page.locator('#password').fill(ACCOUNT_PASSWORD)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  // 登录成功后 `router.replace(returnTo)`；留在 /login 就是失败
  await expect(page).not.toHaveURL(/\/login/, { timeout: 20_000 })
  return res?.status() ?? null
}

test.describe.configure({ mode: 'serial' })

test.beforeAll(() => {
  mkdirSync(AUTH_DIR, { recursive: true })
})

test.afterAll(() => {
  writeFileSync(OUT_JSON, `${JSON.stringify(COLLECTED, null, 2)}\n`, 'utf8')
})

// ---------------------------------------------------------------------------
// 1. 登录本身
// ---------------------------------------------------------------------------
test('登录成功：提交凭据 → 离开 /login → 出现已登录壳', async ({ page }) => {
  await login(page, '/home')

  // 壳的三处证据：主导航、租户名、用户显示名
  await expect(page.locator('nav[aria-label="主导航"]')).toBeVisible()
  await expect(page.locator('.sr-shell__user')).toContainText('E2E 演示租户')
  await expect(page.locator('.sr-shell__user')).toContainText('E2E 管理员')

  // 能力过滤后的导航：admin 有八项能力，七项带能力码的入口应全部可见
  const navLabels = (await page.locator('nav[aria-label="主导航"] a').allInnerTexts()).map((s) =>
    s.trim(),
  )
  expect(navLabels).toEqual(['主页', '素材', '规划', '生成', '发布', '数据', '对话'])

  // 没有「无能力」告警条：有的话说明 account_role_capability 没种对
  await expect(page.locator('.sr-banner--warning')).toHaveCount(0)

  // 会话层证据：租户上下文已落地
  await expect(page.locator('#sr-main')).toContainText('e2e-tenant-0001')

  // 落盘登录态（供「会话恢复」与「登出」两条用例复用）
  await page.context().storageState({ path: AUTH_FILE })
})

// ---------------------------------------------------------------------------
// 2. 会话恢复（storageState 复用）——曾经的缺陷现场，现为回归守卫
// ---------------------------------------------------------------------------
test.describe('会话恢复', () => {
  test.use({ storageState: AUTH_FILE })

  /**
   * ## 这条用例的历史（别再把断言改回去）
   *
   * 它原先叫「刷新后能力丢失 → /assets 被打回 /home?denied（缺陷 1，钉住现状）」，
   * 断言的是**缺陷现场**：`toHaveURL(/denied=asset_manage/)` +
   * `.sr-shell__user` 含「未选择租户」。当时这样写是对的——先钉住现状，
   * 修好后再把断言翻过来。
   *
   * 缺陷已于 commit `a72fce8` 修掉，根因是两处 `tenant_id` 互锁：
   *   1. `AC-02`（currentSession）不含 tenant_id/capabilities，而
   *      `doLoadSession` 不补拉 `AC-04`；
   *   2. `refreshContext` 要求 `authenticated && tenantId`、
   *      `HomePage.enabled` 要求 `hasTenant` —— 无 tenant 就永不拉 context。
   * 修法：`session.ts` 的 `refreshContext` 只看是否已认证，`doLoadSession`
   * 恢复后主动 `await refreshContext()`，`HomePage` 的 enabled 去掉 hasTenant。
   *
   * 所以断言现在翻转为**正确行为**：刷新后应停在 `/assets`，不应出现 denied，
   * 且壳里认得出租户。如果哪天它又红了，说明上面那三处有一处退化了。
   */
  test('刷新后租户与能力仍在：/assets 不被守卫打回', async ({ page }) => {
    await page.goto('/assets', { waitUntil: 'domcontentloaded' })
    await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => {})

    // 反向断言：绝不能再出现能力被拒的横幅或 URL
    await expect(page).not.toHaveURL(/denied=/, { timeout: 10_000 })
    await expect(page).not.toHaveURL(/\/login/)

    // 正向断言：壳里认得出租户（不是「未选择租户」）
    await expect(page.locator('.sr-shell__user')).toContainText('E2E 演示租户')
    await expect(page.locator('.sr-shell__user')).not.toContainText('未选择租户')
  })

  test('登出后回到未登录态：/assets 再次被守卫拦到 /login', async ({ page }) => {
    await page.goto('/home', { waitUntil: 'domcontentloaded' })
    await expect(page.locator('.sr-shell__user')).toContainText('E2E 管理员')

    await page.getByRole('button', { name: '退出' }).click()
    await expect(page).toHaveURL(/\/login/, { timeout: 15_000 })

    // 会话 Cookie 已清：再访问业务页必须被守卫拦回登录
    await page.goto('/assets', { waitUntil: 'domcontentloaded' })
    await expect(page).toHaveURL(/\/login/, { timeout: 15_000 })
  })
})

// ---------------------------------------------------------------------------
// 3. 每页一次真登录（同文档 SPA 跳转）
// ---------------------------------------------------------------------------
for (const target of PAGES) {
  test(`${target.label} ${target.path} 登录后真渲染`, async ({ page }) => {
    /**
     * `/settings` 的 `test.fail()` 已移除：Dialog 的 `watch(immediate)` 缺陷
     * 已在 `a72fce8` 修掉（`Dialog.vue` 补了 `onMounted(() => syncOpen(props.open))`）。
     * 保留 `overlay` 标记是因为采集区域仍要按 `dialog[open]` 取——它是 DOM 事实，
     * 与「弹层有没有真的打开」是两件事。
     */
    const listeners = attachListeners(page)
    const documentStatus = await login(page, target.path)
    const facts = await collect(page, target.path, target.label, listeners, documentStatus)

    expect(facts.pageErrors, `${target.path} 有 JS 运行时错误`).toEqual([])
    expect(facts.finalUrl, `${target.path} 被重定向到登录页`).not.toContain('/login')
    expect(facts.finalUrl, `${target.path} 被能力守卫打回`).not.toContain('denied')

    /**
     * ## 为什么是三条互补断言，而不是一条 `> 0`
     *
     * 上一版只断言 `contentLength > 0` 且 `headings.length > 0`，`/settings`
     * 仍以「通过」记入报告——但它在报告里 `contentLength === 0`。原因是
     * 采集器恒取 `#sr-main`，而 `/settings` 是原生 `<dialog>` overlay，
     * 内容渲染在路由出口之外：**采集区域选错，测的就不是那一页**。
     *
     * 单独的长度指标两头都不牢：选错容器 → 假阴性（真页面被判空白）；
     * 壳里残留一行字 → 假阳性（白壳被判有内容）。所以拆成三条：
     *   1. 区域文本 ≥ 10 字 —— 挡住 0 / 纯空白；
     *   2. 区域里至少有标题/表格/按钮/链接之一 —— 挡住「只有一行残留文字」；
     *   3. overlay 页必须真的存在 `dialog[open]` —— 挡住「弹层没弹出来」。
     */
    expect(
      facts.contentLength,
      `${target.path} 路由/覆盖层区域近乎为空（白壳）`,
    ).toBeGreaterThanOrEqual(10)

    const structuralSignals =
      facts.headings.length + facts.tables.length + facts.buttons.length + facts.links.length
    expect(
      structuralSignals,
      `${target.path} 只有文字没有结构（无标题/表格/按钮/链接，疑似白壳残留）`,
    ).toBeGreaterThan(0)

    if (target.overlay) {
      expect(facts.isOverlay, `${target.path} 是 overlay 页，但没有 dialog[open] 弹出`).toBe(true)
    }
  })
}
