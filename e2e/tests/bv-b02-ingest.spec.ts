import { test } from '@playwright/test'
import { requiredEnv } from '../fixtures/env'

const BASE = 'https://47.117.60.42'
const ACCOUNT = 'e2e_full_01'
const PASSWORD = requiredEnv('E2E_USER_PASSWORD')
const VERSION_ID = 'ver_5d05f30b95ae7ed9d4c35740'
const LIB = 'lib_26deb9852a63bd68fc90c065'
const WORKSPACE = 'wsp_ffaf5f9bb29f9b30c94e5ad9'

test.use({ ignoreHTTPSErrors: true, launchOptions: { args: ['--no-proxy-server'] } })

test('BV-B02 ingest：登录→选库→AS-16→轮询', async ({ page }) => {
  // 捕获登录响应（csrf_token + tenant_id + workspace_id）
  let csrf = '', tenant = '', workspace = ''
  page.on('response', async (r) => {
    if (r.url().includes('/login') || r.url().includes('/auth') || r.url().includes('/sessions')) {
      try {
        const j = await r.json()
        if (j.csrf_token) csrf = j.csrf_token
        if (j.tenant_id) tenant = j.tenant_id
        if (j.workspace_id) workspace = j.workspace_id
        if (j.csrf_token) console.log('CSRF-CAPTURED tenant=', tenant, 'ws=', workspace)
      } catch { /* ignore */ }
    }
  })
  // 登录
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(800)
  await page.locator('#account-name').fill(ACCOUNT)
  await page.locator('#password').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2800)

  // 选库 lib_26deb
  const sel = await page.request.post(`${BASE}/api/v1/account/context-selections`, {
    headers: { 'X-CSRF-Token': csrf },
    data: { tenant_id: tenant || 'ten_c44737aa73323b081b7654e1', workspace_id: WORKSPACE, library_id: LIB, business_node_id: null },
  })
  console.log('SELECT-SCOPE:', sel.status(), await sel.text().catch(() => ''))

  // AS-16 ingest
  const resp = await page.request.post(`${BASE}/api/v1/ai/assets/ingest`, {
    headers: { 'X-CSRF-Token': csrf, 'Idempotency-Key': `bv-b02-${Date.now()}` },
    data: { asset_version_id: VERSION_ID },
  })
  const status = resp.status()
  const body = await resp.text()
  console.log('AS16-STATUS:', status)
  console.log('AS16-BODY:', body.slice(0, 1500))

  let taskId = ''
  try { taskId = JSON.parse(body).task_id || '' } catch { /* ignore */ }
  if (taskId) {
    for (let i = 0; i < 12; i++) {
      await page.waitForTimeout(4000)
      const t = await page.request.get(`${BASE}/api/v1/ai/tasks/${taskId}`)
      const tb = await t.text()
      console.log(`TASK-POLL ${i + 1}:`, t.status(), tb.slice(0, 600))
      if (t.status() !== 200) break
      try { const j = JSON.parse(tb); if (j.status === 'done' || j.status === 'failed') break } catch { /* ignore */ }
    }
  }
  await page.screenshot({ path: 'reports/bv-b02-ingest.png' })
})
