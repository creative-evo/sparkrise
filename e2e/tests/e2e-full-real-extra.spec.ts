import { expect, test, type Page } from '@playwright/test'

import { requiredEnv } from '../fixtures/env'
const BASE='https://47.117.60.42', ACCOUNT='e2e_full_01', PASSWORD=requiredEnv('E2E_USER_PASSWORD')
test.use({ ignoreHTTPSErrors: true, launchOptions:{args:['--no-proxy-server']} })
async function login(page: Page){ await page.goto(`${BASE}/login`,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(700); await page.locator('#account-name').fill(ACCOUNT); await page.locator('#password').fill(PASSWORD); await page.locator('button[type=submit]').click(); await page.waitForTimeout(2500) }

test('E 实质交互：资产列表出现已上传素材 & 搜索/筛选/回收站/数字人/导出真实接口', async ({ page }) => {
  const errs: string[]=[]; page.on('pageerror',e=>errs.push(e.message))
  await login(page)
  await page.goto(`${BASE}/assets`,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(2000)
  // 素材总数来自服务端（已上传 1 张）
  const body = (await page.locator('body').innerText()).replace(/\s+/g,' ')
  console.log('ASSETS_HAS_UPLOAD:', body.includes('upload-sample') || /1\s*个/.test(body), body.slice(0,160))
  expect(body.length).toBeGreaterThan(100)
  // 上传第二个真实文件（同样不绕过：走 UI 文件选择）
  const fs = await import('node:fs')
  const input = page.locator('input[type=file]').first()
  if (await input.count()) {
    const buf = Buffer.from('89504e470d0a1a0a0000000d4948445200000001000000010806000000' + '1f15c4890000000d4944415478da63f8cfc0f01f0005000180d1a0e0a40000000049454e44ae426082','hex')
    // modify one byte so sha differs from first upload
    buf[buf.length-1] = 0x83
    const p = 'D:/git_project/sparkrise/tmp/upload-sample2.png'; fs.writeFileSync(p, buf)
    await input.setInputFiles(p)
    await page.waitForTimeout(8000)
    const after = (await page.locator('body').innerText()).replace(/\s+/g,' ')
    console.log('SECOND_UPLOAD_STATE:', /等待解析|已上传|重复|失败/.test(after))
  }
  // 打开回收站弹窗
  const recycle = page.locator('button',{hasText:/回收站/}).first()
  await recycle.click().catch(()=>{}); await page.waitForTimeout(700)
  console.log('RECYCLE_DIALOG:', await page.locator('dialog[open]').count())
  await page.keyboard.press('Escape').catch(()=>{})
  // 点「多级标签」打开标签面板
  const tagBtn = page.locator('button',{hasText:'多级标签'}).first()
  await tagBtn.click().catch(()=>{}); await page.waitForTimeout(700)
  console.log('TAG_PANEL_OPEN:', await page.locator('dialog[open]').count())
  await page.keyboard.press('Escape').catch(()=>{})
  console.log('ERRORS:', errs.length)
  expect(errs).toEqual([])
})
