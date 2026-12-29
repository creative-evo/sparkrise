import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { test } from '@playwright/test'

import { ROUTES } from '../fixtures/routes'

/**
 * 27 条客户路由逐条打开，采集「能否打开 / 是否有 JS 报错 / 页面是否非空」。
 *
 * 清单来源：`frontend/src/app/router/routes.ts`（不自己编）。
 * 采集是**事实记录**，不是断言「必须绿」：未登录时业务页重定向到 /login 是
 * 正常语义，同样算「能打开」——真正要否掉的是白屏与运行时崩溃。
 */

const HERE = dirname(fileURLToPath(import.meta.url))
const OUT_DIR = resolve(HERE, '../reports')
const OUT_JSON = resolve(OUT_DIR, 'routes.json')

interface RouteRecord {
  name: string
  path: string
  source: string
  /** 主文档导航的 HTTP 状态；null 表示没有拿到 document 响应 */
  documentStatus: number | null
  /** 最终落点（重定向后）的 pathname + search */
  finalUrl: string
  bodyLength: number
  bodyPreview: string
  pageErrors: string[]
  consoleErrors: string[]
  badResponses: string[]
  verdict: 'ok' | 'redirected-to-login' | 'blank' | 'js-error'
}

/**
 * 采集结果按 path 收敛到 Map：`retries` 触发重试时同一条会再跑一次，
 * 用 Map 保证「一条路由一条记录」，而不是把重试次数也记成路由。
 */
const COLLECTED = new Map<string, RouteRecord>()

test.beforeAll(() => {
  mkdirSync(OUT_DIR, { recursive: true })
})

test.afterAll(() => {
  // 保持 routes.ts 的顺序（Map 按插入序，重试用 set 覆盖不改变位置）
  const records = ROUTES.map((r) => COLLECTED.get(r.path)).filter(
    (r): r is RouteRecord => Boolean(r),
  )
  writeFileSync(OUT_JSON, `${JSON.stringify(records, null, 2)}\n`, 'utf8')
})

for (const route of ROUTES) {
  test(`路由 ${route.path}`, async ({ page }) => {
    const pageErrors: string[] = []
    const consoleErrors: string[] = []
    const badResponses: string[] = []

    page.on('pageerror', (e) => pageErrors.push(e.message))
    page.on('console', (m) => {
      // 只留「非资源加载」的 console error：资源 401 由 badResponses 记录，避免重复
      if (m.type() === 'error' && !m.text().includes('Failed to load resource')) {
        consoleErrors.push(m.text())
      }
    })
    page.on('response', (r) => {
      if (r.status() >= 400) {
        badResponses.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`)
      }
    })

    let documentStatus: number | null = null
    try {
      const res = await page.goto(route.path, { waitUntil: 'domcontentloaded' })
      documentStatus = res?.status() ?? null
    } catch (err) {
      pageErrors.push(`goto 失败: ${(err as Error).message}`)
    }

    // 等懒加载 chunk 与首个 API 调用落定；超时也继续采集（记录事实，不掩盖）
    await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => {})

    const finalUrl = new URL(page.url()).pathname + new URL(page.url()).search
    const body = (await page.locator('body').innerText().catch(() => '')) || ''
    const bodyLength = body.replace(/\s+/g, ' ').trim().length
    const bodyPreview = body.replace(/\s+/g, ' ').trim().slice(0, 60)

    let verdict: RouteRecord['verdict'] = 'ok'
    if (pageErrors.length > 0) verdict = 'js-error'
    else if (bodyLength === 0) verdict = 'blank'
    else if (finalUrl.startsWith('/login')) verdict = 'redirected-to-login'

    const record: RouteRecord = {
      name: route.name,
      path: route.path,
      source: route.source,
      documentStatus,
      finalUrl,
      bodyLength,
      bodyPreview,
      pageErrors,
      consoleErrors,
      badResponses,
      verdict,
    }
    COLLECTED.set(route.path, record)

    // 硬底线只有两条：没崩（无 pageerror）、不是白屏
    if (pageErrors.length > 0) {
      throw new Error(`${route.path} 有 JS 运行时错误：${pageErrors.join(' | ')}`)
    }
    if (bodyLength === 0) {
      throw new Error(`${route.path} 白屏（body 文本长度为 0），最终地址 ${finalUrl}`)
    }
  })
}
