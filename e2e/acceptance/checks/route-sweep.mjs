// 本地只读路由观测器：用已有 frontend/dist + admin-frontend/dist 载入真实 Vue，
// 合成只读 API 响应，逐条核 41 条路由的可达性/落点/标题/JS 错误/控件盘点。
// 这是本地合成证据，不是 G1、不是生产；不写业务数据，不做写入。
import http from 'node:http'
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { resolve, extname } from 'node:path'
import { chromium } from 'playwright'
import { root } from '../runner/policy.mjs'
import { routes } from '../manifests/routes.ts'

const OUT = resolve(root, '../../tmp/route-sweep')
mkdirSync(OUT, { recursive: true })

const now = new Date().toISOString()
const list = (items) => ({ items, next_cursor: null })
const asset = (id) => ({
  asset_id: id, library_id: 'libA', business_node_id: 'node1', category_id: null,
  asset_type: 'image', file_key: 'test/' + id + '.png', sha256_hex: 'a'.repeat(64),
  size_bytes: 32, duration_sec: 0, status: 'ready', version: 1, uploader: 'sweep',
  rights_status: 'cleared', tags: [], ai_tags: [], project_tags: [], channels: [],
  angles_3d: [], degraded: false, commercial: false, revision: '1',
  created_at: now, updated_at: now,
})

// 合成只读路由：覆盖 41 路由所需的最小集合，未列出的 GET 返回空列表。
function payload(u, realm) {
  const p = u.pathname
  const q = u.searchParams
  const common = {
    '/api/v1/account/sessions/current': { authenticated: true, account: { account_id: 'sweep', display_name: '本地观测' } },
    '/api/v1/account/context': { tenant_id: 'tenantA', workspace_id: 'ws1', library_id: 'libA', tenant_name: '样本', workspace_name: '样本工作区', permission_version: 1, credential_version: 1, capabilities: ['asset_manage', 'plan_manage', 'content_edit', 'brand_profile', 'publish', 'data_view_export', 'conversation_use'] },
    '/admin-api/v1/sessions/current': { authenticated: true, realm: 'console', csrf_token: 'sweep-csrf-token', mfa_within_window: true, operator: { operator_id: 'sweep', display_name: '本地观察', role_codes: ['platform_admin'], capabilities: ['audit.read', 'runtime.read', 'ledger.read', 'tenant.read', 'operation.read', 'configuration.read'], permission_version: '1' }, idle_expires_at: now, absolute_expires_at: now },
    '/admin-api/v1/configurations/account.runtime_guard': { config_key: 'account.runtime_guard', scope_kind: 'platform', document: null, document_redacted: true },
    '/api/v1/asset/assets': list([asset('probeA'), asset('probeB')]),
    '/api/v1/asset/libraries': list([{ library_id: 'libA', library_name: '样本库', status: 'active', revision: '1' }]),
    '/api/v1/account/tenants': list([{ tenant_id: 'tenantA', name: '样本' }]),
    '/api/v1/account/notifications': list([]),
    '/api/v1/account/workspaces': list([{ workspace_id: 'ws1', name: '样本工作区' }]),
    '/api/v1/asset/brands': list([{ brand_id: 'brandA', name: '样本品牌', brand_name: '样本品牌', slogan: '', tone: '', tone_tags: [], banned_words_zh: [], target_audience: '', brand_colors: ['#6C4CF6'], logo_rules: {}, revision: '1', status: 'active' }]),
    '/api/v1/distribution/publish-tasks': { items: [], next_cursor: null, summary: { by_status: {} } },
    '/api/v1/plan/plans': list([{ plan_id: 'plan1', status: 'draft', revision: '1', plan_period: '7', audience: '样本受众', product_stage: 'launch', platforms: ['douyin'], content_style: ['实拍'], scenes: ['室内'], selling_points: ['卖点'], custom_fields: {}, knowledge_ids: [], priority_products: [] }]),
    '/api/v1/insight/metric-observations': list([]),
    '/api/v1/viral/viral-items': list([{ viral_id: 'viral1', status: 'ready', revision: '1' }]),
    '/api/v1/production/generation-tasks': list([]),
    '/api/v1/asset/assets/probeA': asset('probeA'),
  }
  if (p === '/api/v1/asset/assets' && q.get('status')) return list([asset('probeA')])
  if (p === '/api/v1/asset/assets/probeA/versions') return list([])
  return common[p] ?? list([])
}

const servers = []
let batch = { build: 'local-dist' }
for (const [realm, dir] of [['customer', 'frontend'], ['console', 'admin-frontend']]) {
  const dist = resolve(root, '../../' + dir + '/dist')
  const server = http.createServer((req, res) => {
    const u = new URL(req.url, 'http://127.0.0.1')
    if (req.method !== 'GET') return res.writeHead(405).end()
    if (u.pathname.startsWith('/api/') || u.pathname.startsWith('/admin-api/') || u.pathname.startsWith('/public/')) {
      res.setHeader('Content-Type', 'application/json')
      return res.end(JSON.stringify(payload(u, realm)))
    }
    const name = /^\/assets\/[\w.-]+\.(js|css|woff2?|png|svg)$/.test(u.pathname) ? u.pathname.slice(1) : 'index.html'
    res.setHeader('Content-Type', ({ '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript' })[extname(name)] ?? 'application/octet-stream')
    try { res.end(readFileSync(resolve(dist, name))) } catch { res.writeHead(404).end() }
  })
  await new Promise((ok, fail) => server.once('error', fail).listen(0, '127.0.0.1', ok))
  servers.push(server)
  batch[realm] = 'http://127.0.0.1:' + server.address().port
}

let browser = await chromium.launch()
const results = []
const entries = Object.entries(routes)

async function ensureBrowser(b) {
  if (b && b.isConnected()) return b
  try { await b?.close() } catch {}
  return await chromium.launch()
}
async function sweepOne(b, id, path) {
  const consoleRealm = id.startsWith('AD') ? 'console' : 'customer'
  const base = batch[consoleRealm]
  const url = base + path.replace(':conversationId', 'conversation1')
  const ctx = await b.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN', timezoneId: 'Asia/Shanghai', serviceWorkers: 'block' })
  const page = await ctx.newPage()
  const pageErrors = []
  page.on('pageerror', (e) => pageErrors.push('pageerror:' + String(e).slice(0, 160)))
  page.on('console', (m) => { if (m.type() === 'error') pageErrors.push('console:' + String(m.text()).slice(0, 400)) })
  let status = 0, finalUrl = '', title = '', controlCount = 0
  try {
    const resp = await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 12000 })
    status = resp?.status() ?? 0
    await page.waitForLoadState('networkidle', { timeout: 4000 }).catch(() => {})
    finalUrl = page.url()
    const h = await page.locator('h1:visible,h2:visible').first().textContent().catch(() => '') ?? ''
    title = (h || await page.title().catch(() => '')).trim().slice(0, 80)
    controlCount = await page.locator('button:visible, a:visible, input:visible, select:visible, [role=tab]:visible').count()
  } catch (e) {
    return { id, path, realm: consoleRealm, status, finalUrl, title, controlCount, errors: [...new Set(pageErrors)], verified: false, error: String(e).slice(0, 90) }
  } finally { await ctx.close().catch(() => {}) }
  return { id, path, realm: consoleRealm, status, finalUrl, title, controlCount, errors: [...new Set(pageErrors)], verified: status === 200 && pageErrors.length === 0 && finalUrl.length > 0 }
}

for (const [id, path] of entries) {
  let r
  for (let attempt = 0; attempt < 2; attempt++) {
    try { browser = await ensureBrowser(browser); r = await sweepOne(browser, id, path); break }
    catch (e) { r = { id, path, realm: id.startsWith('AD') ? 'console' : 'customer', status: 0, finalUrl: '', title: '', controlCount: 0, errors: ['crash'], verified: false, error: String(e).slice(0, 80) }; try { await browser.close() } catch {} }
  }
  results.push(r)
}
await browser.close().catch(() => {})
servers.forEach((s) => { s.close(); s.closeAllConnections() })

const out = { batch: 'local-dist-route-sweep', note: '本地合成，非 G1，非生产', total: results.length, verified: results.filter((r) => r.verified).length, results }
writeFileSync(resolve(OUT, 'route-sweep.json'), JSON.stringify(out, null, 1))
console.log('route-sweep', out.verified + '/' + out.total, 'verified →', resolve(OUT, 'route-sweep.json'))
for (const f of results.filter((r) => !r.verified)) console.log('FAIL', f.id, f.path, f.status, f.finalUrl, (f.errors ?? []).join(','), f.error?.slice(0, 70) ?? '')
