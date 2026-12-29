import { test, expect } from '@playwright/test'

/**
 * 最小闭环：证明「后端起得来 / 前端渲染得出来 / 未登录不是白屏」。
 *
 * 这三条刻意不登录、不写库——E2E 首期只验证基础设施通，
 * 业务写入用例留给后续（且必须落在 sparkrise_e2e）。
 */

test('后端健康检查 200', async ({ request }) => {
  const res = await request.get('http://127.0.0.1:18000/healthz')
  expect(res.status()).toBe(200)
})

/**
 * 未登录时应用启动会主动探活 `GET /api/v1/account/sessions/current`，
 * 401 是**预期语义**（`app/bootstrap.ts` 捕获后按未登录处理）。
 * 浏览器会把这条 401 记成 console error（"Failed to load resource"），
 * 所以断言按下面三条收口——**不是放宽，是真 JS 错误和真 4xx/5xx 照样失败**：
 *   1. 不允许任何 pageerror（未捕获异常 / 语法错误）
 *   2. 除上述探活 401 之外，不允许任何 4xx/5xx 响应
 *   3. 除「Failed to load resource」外不允许任何 console error；
 *      且 resource 类错误条数不能超过预期 401 的条数
 */
test('首页能打开且无 JS 报错', async ({ page }) => {
  const pageErrors: string[] = []
  const consoleErrors: string[] = []
  const badResponses: string[] = []

  page.on('pageerror', (e) => pageErrors.push(`pageerror: ${e.message}`))
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text())
  })
  page.on('response', (r) => {
    if (r.status() >= 400) {
      badResponses.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`)
    }
  })

  await page.goto('/')
  await expect(page.locator('body')).toBeVisible()

  // 1) 真 JS 异常（含未捕获 Promise、语法错误）一条都不许有
  expect(pageErrors).toEqual([])

  const EXPECTED_PROBE = '401 GET /api/v1/account/sessions/current'
  const expected = badResponses.filter((r) => r === EXPECTED_PROBE)
  const unexpected = badResponses.filter((r) => r !== EXPECTED_PROBE)

  // 2) 除未登录探活 401 外，任何 4xx/5xx 都是真问题
  expect(unexpected).toEqual([])

  // 3) console error 只允许「Failed to load resource」，且条数不超过探活次数
  const nonResource = consoleErrors.filter((t) => !t.includes('Failed to load resource'))
  const resource = consoleErrors.filter((t) => t.includes('Failed to load resource'))
  expect(nonResource).toEqual([])
  expect(resource.length).toBeLessThanOrEqual(expected.length)
})

test('未登录访问业务页会跳到登录或给出明确态', async ({ page }) => {
  await page.goto('/assets', { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => {})
  // 未登录时应该是登录页 或 页面自身的未认证提示，不能是白屏/崩溃
  const body = await page.locator('body').innerText()
  expect(body.length).toBeGreaterThan(0)
})
