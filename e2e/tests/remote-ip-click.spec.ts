import { expect, test } from '@playwright/test'

/**
 * 远程云服务器 47.117.60.42 的 IP 存活访问测试（IP 兜底后）。
 * 路径：https://47.117.60.42/ （nginx 的 customer server 已加入 IP server_name，443 default 不再拒绝握手）。
 */
const IP_BASE = 'https://47.117.60.42'

test.use({
  ignoreHTTPSErrors: true,
  launchOptions: { args: ['--no-proxy-server'] },
})

test('IP 直访：落地页渲染 + 点击登录进入登录页', async ({ page }) => {
  const pageErrors: string[] = []
  page.on('pageerror', (e) => pageErrors.push(String(e.message)))

  await page.goto(`${IP_BASE}/`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(2500)
  const title = await page.title()
  console.log('IP HOME TITLE:', title)
  expect(title).toContain('SparkRise')
  const body = await page.locator('body').innerText()
  console.log('IP HOME BODY:', body.slice(0, 80).replace(/\n/g, ' / '))
  await page.screenshot({ path: 'reports/remote-ip-home.png' })

  await page.locator('[data-testid="home-visitor-login"]').first().click()
  await page.waitForTimeout(2000)
  console.log('IP AFTER CLICK URL:', page.url())
  expect(page.url()).toContain('/login')
  await page.screenshot({ path: 'reports/remote-ip-login.png' })
  expect(pageErrors).toEqual([])
})

test('IP 直访：登录表单提交（错凭据）→ 401 页面展示错误', async ({ page }) => {
  const apiResponses: string[] = []
  page.on('response', (r) => {
    if (r.url().includes('/api/')) apiResponses.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`)
  })
  await page.goto(`${IP_BASE}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForTimeout(1500)
  await page.locator('input').first().fill('test@example.com')
  await page.locator('input[type=password]').fill('wrong-password')
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2500)
  console.log('IP API RESPONSES:', apiResponses.join(' | '))
  expect(apiResponses.some((r) => r.includes('401 POST /api/v1/account/sessions'))).toBeTruthy()
  const body = await page.locator('body').innerText()
  console.log('IP LOGIN ERROR:', body.slice(0, 120).replace(/\n/g, ' / '))
  expect(body).toContain('账号或口令错误')
  await page.screenshot({ path: 'reports/remote-ip-login-error.png' })
})
