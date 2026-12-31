import { test } from '@playwright/test'
import { requiredEnv } from '../fixtures/env'
import { writeFileSync } from 'node:fs'

const BASE = 'https://47.117.60.42'
const ACCOUNT = 'e2e_full_01'
const PASSWORD = requiredEnv('E2E_USER_PASSWORD')

test.use({ ignoreHTTPSErrors: true, launchOptions: { args: ['--no-proxy-server'] } })

test('BV-B02 setup：建品牌 + 上传素材，抓 ID 落盘', async ({ page }) => {
  const stamp = Date.now().toString(36)
  const brandName = `联调品牌${stamp}`
  // 1) 登录 + 选库
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(800)
  await page.locator('#account-name').fill(ACCOUNT)
  await page.locator('#password').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2800)
  await page.goto(`${BASE}/libraries`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)
  const libItem = page.locator('button.libs__item').first()
  if (await libItem.count()) { await libItem.click(); await page.waitForTimeout(1500) }

  // 2) 新建品牌
  await page.goto(`${BASE}/brands`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  await page.locator('button', { hasText: '+ 新建品牌' }).first().click()
  await page.waitForTimeout(700)
  const dlg = page.locator('dialog[open]').first()
  await dlg.locator('#bfName').fill(brandName)
  await dlg.locator('#bfTone').fill('活力')
  await dlg.locator('#bfAudience').fill('25-35岁女性')
  await dlg.locator('button', { hasText: '保存' }).first().click()
  await page.waitForTimeout(2500)

  // 2b) 在品牌下新建项目（素材需要项目节点作挂载点）
  const card = page.locator('article.bm-brand').filter({ hasText: brandName }).first()
  await card.locator('button', { hasText: '+ 新建项目' }).first().click()
  await page.waitForTimeout(900)
  const pDlg = page.locator('dialog[open]').filter({ hasText: '新建项目' }).first()
  await pDlg.locator('#project-name').fill(`联调项目${stamp}`)
  await pDlg.locator('button', { hasText: '创建项目' }).first().click()
  await page.waitForTimeout(2500)

  // 3) 等 B01 品牌同步（异步推送 BV）
  await page.waitForTimeout(10000)

  // 4) 上传一张真实图
  await page.goto(`${BASE}/assets`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(3000)
  const batch = page.locator('button', { hasText: '批量上传素材' }).first()
  await batch.click()
  await page.waitForTimeout(500)
  const fileInput = page.locator('input[type=file]').first()
  const png = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
    'base64',
  )
  const pngPath = 'D:/git_project/sparkrise/tmp/b02-upload.png'
  writeFileSync(pngPath, png)
  const upReqs: string[] = []
  page.on('request', (r) => {
    const u = r.url()
    if (u.includes('upload-intents') || u.includes('sparkrise-assets') || u.includes('completion') || u.includes('/api/v1/asset/assets')) {
      upReqs.push(`${r.method()} ${u.split('?')[0].replace(BASE, '')}`)
    }
  })
  await fileInput.setInputFiles(pngPath)
  // 上传是异步多步（intent→PUT→completion→register），轮询列表直到出现
  let items: any[] = []
  for (let i = 0; i < 20; i++) {
    await page.waitForTimeout(3000)
    const resp = await page.request.get(`${BASE}/api/v1/asset/assets`)
    const text = await resp.text()
    const j = (() => { try { return JSON.parse(text) } catch { return {} } })()
    items = j?.items || j?.data?.items || []
    if (items.length > 0) break
  }
  const latest = items[0] || {}
  const out = {
    brandName,
    asset_id: latest.asset_id || '',
    version_id: latest.current_version_id || '',
    business_node_id: latest.business_node_id || '',
    library_id: latest.library_id || '',
    tenant_id: latest.tenant_id || '',
    status: latest.status || '',
    itemsCount: items.length,
    latest: JSON.stringify(latest).slice(0, 800),
  }
  writeFileSync('D:/git_project/sparkrise/tmp/bv-b02-ids.json', JSON.stringify(out, null, 2))
  console.log('UPLOAD-REQS:', JSON.stringify(upReqs))
  console.log('BV-B02 SETUP RESULT:', JSON.stringify(out))
  await page.screenshot({ path: 'reports/bv-b02-assets.png' })
})
