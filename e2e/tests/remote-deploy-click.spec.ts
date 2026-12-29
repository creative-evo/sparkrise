import { expect, test } from '@playwright/test'

/**
 * 远程云服务器（47.117.60.42）staging 部署的真实点击测试。
 *
 * 访问路径：本地 SSH 隧道 127.0.0.1:9443 → 服务器 443。
 * - customer 域：https://localhost:9443（nginx customer server_name 含 localhost）
 * - console  域：https://console.localhost:9443（*.localhost 自动解析到 127.0.0.1，server_name 含 console.localhost）
 */
const CUSTOMER = 'https://localhost:9443'
const CONSOLE = 'https://console.localhost:9443'

test.use({
  ignoreHTTPSErrors: true,
  launchOptions: { args: ['--no-proxy-server'] },
})

test('customer 落地页渲染 + 点击登录进入登录页', async ({ page }) => {
  const pageErrors: string[] = []
  page.on('pageerror', (e) => pageErrors.push(String(e.message)))

  await page.goto(`${CUSTOMER}/`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(2000)
  console.log('HOME TITLE:', await page.title())
  expect(await page.title()).toContain('SparkRise')
  const body = await page.locator('body').innerText()
  console.log('HOME BODY:', body.slice(0, 120).replace(/\n/g, ' / '))
  await page.screenshot({ path: 'reports/remote-customer-home.png' })

  // 首页右上角「登录」（未登录首页 = 工作台首页公开形态）→ 进 /login
  await page.locator('[data-testid="home-visitor-login"]').first().click()
  await page.waitForTimeout(2000)
  console.log('AFTER CLICK URL:', page.url())
  expect(page.url()).toContain('/login')
  const loginBody = await page.locator('body').innerText()
  console.log('LOGIN PAGE:', loginBody.slice(0, 100).replace(/\n/g, ' / '))
  await page.screenshot({ path: 'reports/remote-customer-login.png' })

  expect(pageErrors).toEqual([])
})

test('登录表单提交（错误凭据）→ 401 并由页面展示错误', async ({ page }) => {
  const apiResponses: string[] = []
  page.on('response', (r) => {
    if (r.url().includes('/api/')) apiResponses.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`)
  })
  await page.goto(`${CUSTOMER}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(1500)
  await page.locator('input').first().fill('test@example.com')
  await page.locator('input[type=password]').fill('wrong-password')
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2500)
  console.log('API RESPONSES:', apiResponses.join(' | '))
  expect(apiResponses.some((r) => r.includes('401 POST /api/v1/account/sessions'))).toBeTruthy()
  const body = await page.locator('body').innerText()
  console.log('LOGIN ERROR BODY:', body.slice(0, 200).replace(/\n/g, ' / '))
  expect(body).toContain('账号或口令错误')
  await page.screenshot({ path: 'reports/remote-customer-login-error.png' })
})

test('console 管理后台首页可打开', async ({ page }) => {
  await page.goto(`${CONSOLE}/`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(2000)
  console.log('CONSOLE TITLE:', await page.title())
  console.log('CONSOLE BODY:', (await page.locator('body').innerText()).slice(0, 120).replace(/\n/g, ' / '))
  await page.screenshot({ path: 'reports/remote-console-home.png' })
  expect((await page.title()).length).toBeGreaterThan(0)
})
