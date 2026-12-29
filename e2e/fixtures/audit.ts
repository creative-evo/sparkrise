/**
 * 线上真实页面审计的公共小工具（仅本批 audit/flows 两个 spec 使用）。
 *
 * 为什么要它：远端账号每跑一次都要登录，而登录失败会计入 15 分钟 5 次的限流。
 * 所以「每个 spec 登录一次 + 复用 storageState」——不做第二个 e2e 框架，只搬登录与记录。
 */
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import type { Browser, BrowserContext, Page } from '@playwright/test'

import { requiredEnv } from './env'

export const BASE = 'https://47.117.60.42'
export const ACCOUNT = 'e2e_full_01'
export const PASSWORD = requiredEnv('E2E_USER_PASSWORD')

const HERE = dirname(fileURLToPath(import.meta.url))
export const OUT_DIR = resolve(HERE, '../reports/real-audit')

export type Status = 'pass' | 'fail' | 'limit' | 'skip'

export interface Check {
  id: string
  page: string
  point: string
  status: Status
  detail: string
}

const CHECKS: Check[] = []
let flushTarget: string | null = null

export function record(check: Check): void {
  CHECKS.push(check)
  console.log(`[${check.status.toUpperCase()}] ${check.id} ${check.page} · ${check.point} :: ${check.detail.replace(/\s+/g, ' ').slice(0, 220)}`)
  // 每条都落盘：test 超时被杀时 worker 会被重启，只在 afterAll 写会丢掉已跑完的结论
  if (flushTarget) flush(flushTarget)
}

/**
 * 写盘时按 (id, page, point) 合并已有文件：
 * worker 重启后模块里的 CHECKS 是空的，直接覆盖会把前一个 worker 的结论冲掉。
 */
export function flush(file: string): void {
  mkdirSync(OUT_DIR, { recursive: true })
  const target = resolve(OUT_DIR, file)
  const key = (c: Check) => `${c.id}|${c.page}|${c.point}`
  let merged = CHECKS
  try {
    const old = JSON.parse(readFileSync(target, 'utf-8')) as { checks?: Check[] }
    const mine = new Set(CHECKS.map(key))
    merged = [...(old.checks ?? []).filter((c) => !mine.has(key(c))), ...CHECKS]
  } catch {
    // 首次写入：文件还不存在
  }
  writeFileSync(
    target,
    JSON.stringify({ base: BASE, account: ACCOUNT, at: new Date().toISOString(), checks: merged }, null, 1),
  )
}

export function flushTo(file: string): void {
  // 同一 worker 进程里多个 spec 共用这个模块：切文件时清空内存集合，
  // 否则后一个 spec 会把前一个 spec 的结论写进自己的 JSON
  CHECKS.length = 0
  flushTarget = file
  flush(file)
}

export async function shot(page: Page, name: string): Promise<void> {
  mkdirSync(OUT_DIR, { recursive: true })
  await page.screenshot({ path: resolve(OUT_DIR, `${name}.png`) }).catch(() => undefined)
}

/** 登录一次，导出会话；后续 test 用它新建上下文，不再重复登录。 */
export async function loginState(browser: Browser): Promise<Awaited<ReturnType<BrowserContext['storageState']>>> {
  const ctx = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1440, height: 950 } })
  const page = await ctx.newPage()
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(800)
  await page.locator('#account-name').fill(ACCOUNT)
  await page.locator('#password').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2600)
  if (page.url().includes('/login')) {
    await ctx.close()
    throw new Error('登录失败（很可能命中了登录限流）：先清 redis 的 rl key 再重跑')
  }
  await ensureDefaultLibrary(page)
  const state = await ctx.storageState()
  await ctx.close()
  return state
}

/**
 * 把「当前库」定到默认工作空间。
 *
 * 为什么必须做：范围选择按会话存，新会话是空的；而自动选库只在「候选只有一个」时发生
 * （ScopeSwitcher：0 个或多个候选都不自动选）。账号下只要多过库（本批审计建过临时库），
 * 新会话就会停在「未选当前库」，素材/规划/知识/数字人一律被阻断——那是环境状态，不是页面缺陷。
 */
export async function ensureDefaultLibrary(page: Page, libraryName = '默认工作空间'): Promise<boolean> {
  const current = await page
    .evaluate(async () => {
      const r = await fetch('/api/v1/account/context', { credentials: 'include' })
      const b = await r.json().catch(() => null)
      return (b as { library_id?: string | null } | null)?.library_id ?? null
    })
    .catch(() => null)
  if (current) return true
  await page.goto(`${BASE}/libraries`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(2200)
  const item = page.locator('button.libs__item', { hasText: libraryName }).first()
  if ((await item.count()) === 0) return false
  await item.click()
  await page.waitForTimeout(2200)
  return true
}

export interface Watcher {
  pageErrors: string[]
  consoleErrors: string[]
  api4xx: string[]
  api5xx: string[]
}

/**
 * 已知噪音，不计入缺陷：
 * - `/account/sessions/current` 的 401 是首屏会话探测（未登录态必然发生一次）；
 * - 品牌/产品档案按节点寻址时 404 表示「该节点还没有档案」，页面已有兜底文案。
 */
const NOISE: RegExp[] = [
  /\/api\/v1\/account\/sessions\/current/,
  /\/api\/v1\/asset\/business-nodes\/[^/]+\/profile$/,
]

export function watch(page: Page): Watcher {
  const w: Watcher = { pageErrors: [], consoleErrors: [], api4xx: [], api5xx: [] }
  page.on('pageerror', (e) => w.pageErrors.push(String(e.message).slice(0, 300)))
  page.on('console', (m) => {
    if (m.type() !== 'error') return
    // 4xx/5xx 由 response 钩子单独统计，这里只收真正的脚本/框架报错，避免重复记两遍
    if (/Failed to load resource/i.test(m.text())) return
    w.consoleErrors.push(`${m.text().slice(0, 200)} @${m.location().url.replace(BASE, '')}`)
  })
  page.on('response', (r) => {
    const status = r.status()
    if (status < 400) return
    const url = r.url()
    if (NOISE.some((re) => re.test(url))) return
    const line = `${status} ${r.request().method()} ${url.replace(BASE, '').split('?')[0]}`
    if (status >= 500) w.api5xx.push(line)
    else w.api4xx.push(line)
  })
  return w
}

export async function pageFor(browser: Browser, state: Awaited<ReturnType<BrowserContext['storageState']>>) {
  const ctx = await browser.newContext({
    ignoreHTTPSErrors: true,
    storageState: state,
    viewport: { width: 1440, height: 950 },
  })
  const page = await ctx.newPage()
  const w = watch(page)
  return { ctx, page, w }
}

/** 等一次写请求（找不到就返回 null，交给断言给出可读原因）。 */
export function waitWrite(page: Page, matcher: RegExp, method?: string, timeout = 25_000) {
  return page
    .waitForResponse(
      (r) => matcher.test(r.url()) && (!method || r.request().method() === method),
      { timeout },
    )
    .catch(() => null)
}

export function waitAnyWrite(page: Page, methods: string[], matcher: RegExp, timeout = 25_000) {
  return page
    .waitForResponse((r) => matcher.test(r.url()) && methods.includes(r.request().method()), { timeout })
    .catch(() => null)
}
