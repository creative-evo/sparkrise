import http from 'node:http'
import { readFileSync } from 'node:fs'
import { resolve, extname } from 'node:path'
import { chromium } from 'playwright'
const dist = resolve('D:/git_project/sparkrise/frontend/dist')
const now = new Date().toISOString()
const list = (items) => ({ items, next_cursor: null })
const asset = (id) => ({ asset_id: id, library_id: 'libA', business_node_id: 'node1', category_id: null, asset_type: 'image', file_key: 'test/' + id + '.png', sha256_hex: 'a'.repeat(64), size_bytes: 32, duration_sec: 0, status: 'ready', version: 1, uploader: 'sweep', rights_status: 'cleared', tags: [], ai_tags: [], project_tags: [], channels: [], angles_3d: [], degraded: false, commercial: false, revision: '1', created_at: now, updated_at: now })
function payload(u) {
  const p = u.pathname
  const common = {
    '/api/v1/account/sessions/current': { authenticated: true, account: { account_id: 'sweep', display_name: '本地观测' } },
    '/api/v1/account/context': { tenant_id: 'tenantA', workspace_id: 'ws1', library_id: 'libA', tenant_name: '样本', workspace_name: '样本工作区', permission_version: 1, credential_version: 1, capabilities: ['asset_manage','plan_manage','content_edit','brand_profile','publish','data_view_export','conversation_use'] },
    '/api/v1/asset/assets': list([asset('probeA'), asset('probeB')]),
    '/api/v1/asset/libraries': list([{ library_id: 'libA', library_name: '样本库', status: 'active', revision: '1' }]),
    '/api/v1/account/tenants': list([{ tenant_id: 'tenantA', name: '样本' }]),
    '/api/v1/account/notifications': list([]),
    '/api/v1/account/workspaces': list([{ workspace_id: 'ws1', name: '样本工作区' }]),
    '/api/v1/asset/brands': list([{ brand_id: 'brandA', name: '样本品牌', revision: '1' }]),
    '/api/v1/plan/plans': list([{ plan_id: 'plan1', status: 'draft', revision: '1' }]),
  }
  return common[p] ?? list([])
}
const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://127.0.0.1')
  if (u.pathname.startsWith('/api/') || u.pathname.startsWith('/admin-api/') || u.pathname.startsWith('/public/')) { res.setHeader('Content-Type', 'application/json'); return res.end(JSON.stringify(payload(u))) }
  const name = /^\/assets\/[\w.-]+\.(js|css|woff2?|png|svg)$/.test(u.pathname) ? u.pathname.slice(1) : 'index.html'
  res.setHeader('Content-Type', ({ '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript' })[extname(name)] ?? 'application/octet-stream')
  try { res.end(readFileSync(resolve(dist, name))) } catch { res.writeHead(404).end() }
})
await new Promise((ok) => server.listen(0, '127.0.0.1', ok))
const base = 'http://127.0.0.1:' + server.address().port
const browser = await chromium.launch()
for (const path of ['/home', '/brand', '/plan']) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' })
  const page = await ctx.newPage()
  const logs = []
  page.on('console', (m) => { if (m.type() === 'error') logs.push('console:' + m.text().slice(0, 160)) })
  page.on('pageerror', (e) => logs.push('pageerror:' + String(e).slice(0, 160)))
  await page.goto(base + path, { waitUntil: 'domcontentloaded', timeout: 12000 }).catch(() => {})
  await page.waitForLoadState('networkidle', { timeout: 4000 }).catch(() => {})
  console.log('===', path, 'url', page.url(), 'logs', JSON.stringify(logs.slice(0, 4)))
  await ctx.close()
}
await browser.close(); server.close()
