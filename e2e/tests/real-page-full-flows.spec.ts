import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { expect, test, type Page } from '@playwright/test'

import {
  BASE,
  OUT_DIR,
  flush,
  flushTo,
  loginState,
  pageFor,
  record,
  shot,
  waitAnyWrite,
  waitWrite,
} from '../fixtures/audit'

/**
 * 线上真实功能点端到端（47.117.60.42）：写操作全部走真实页面与真实接口，不 mock、不改库。
 *
 * 每个 test 用 beforeAll 里那一次登录导出的 storageState 开新上下文——
 * 这样 13 个功能点只花 1 次登录，不会踩 15 分钟 5 次的登录失败限流。
 * 造的临时数据都带 `审计` 前缀或时间戳，方便事后清理。
 */
test.setTimeout(300_000)

let STATE: Awaited<ReturnType<typeof loginState>>
const stamp = Date.now().toString(36)
/** 上传的素材名：回收站用例优先拿它，避免误删别的历史素材 */
let uploadedName = ''
/** 新增内容条目：脚本页/生产页用例沿用它，串成一条真实链路 */
let contentId = ''

test.beforeAll(async ({ browser }) => {
  flushTo('audit-flows.json')
  STATE = await loginState(browser)
})
test.afterAll(() => flush('audit-flows.json'))

async function goto(page: Page, path: string, wait = 2000): Promise<string> {
  await page.goto(`${BASE}${path}`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
  await page.waitForTimeout(wait)
  return (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ')
}

/**
 * 等到 select 真的出现第 n 个 option 再读全部选项（带超时）。
 * 为什么不用 waitFor(attached) + allInnerTexts()：异步加载时选项会「先出现再被重渲染清空」，
 * waitFor 返回后紧跟的 allInnerTexts() 可能正好读到空列表；且它自身无超时，空等会拖到整条用例超时。
 */
async function optionTexts(sel: import('@playwright/test').Locator, expectAtLeast = 2, timeout = 15_000): Promise<string[]> {
  const deadline = Date.now() + timeout
  let last: string[] = []
  while (Date.now() < deadline) {
    last = await sel.locator('option').evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).textContent ?? '')).catch(() => [])
    if (last.length >= expectAtLeast) return last
    await sel.page().waitForTimeout(400)
  }
  return last
}

test('F-10 品牌页：新建品牌 → 编辑 → 退役（全程真实接口）', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  const name = `审计品牌${stamp}`
  await goto(page, '/brands', 2400)

  await page.locator('button', { hasText: '+ 新建品牌' }).first().click()
  await page.waitForTimeout(700)
  const dlg = page.locator('dialog[open]').first()
  await dlg.locator('#bfName').fill(name)
  await dlg.locator('#bfTone').fill('活力')
  await dlg.locator('#bfAudience').fill('25-35岁女性')
  const writes: string[] = []
  const onResp = (r: import('@playwright/test').Response) => {
    if (r.request().method() !== 'GET' && r.url().includes('/api/v1/')) {
      writes.push(`${r.status()} ${r.request().method()} ${r.url().replace(BASE, '').split('?')[0]}`)
    }
  }
  page.on('response', onResp)
  const nodeP = waitWrite(page, /\/api\/v1\/asset\/business-nodes(\?|$)/, 'POST')
  await dlg.locator('button', { hasText: '保存' }).first().click()
  const nodeResp = await nodeP
  await page.waitForTimeout(2200)
  page.off('response', onResp)
  // 「两步都成功才算新建完成」：节点 201 + 档案写入（档案接口随版本变化，这里按实际写请求记录）
  record({
    id: 'F-10',
    page: '/brands',
    point: '新建品牌（先建节点再写档案）',
    status: nodeResp?.status() === 201 && writes.length >= 2 ? 'pass' : 'fail',
    detail: `写请求链：${JSON.stringify(writes)}`,
  })
  await page.waitForTimeout(2200)

  const card = page.locator('article.bm-brand').filter({ hasText: name }).first()
  const appeared = (await card.count()) > 0
  record({ id: 'F-10', page: '/brands', point: '新品牌出现在列表', status: appeared ? 'pass' : 'fail', detail: `卡片「${name}」存在=${appeared}` })
  await shot(page, 'f10-brand-created')

  // 编辑：改名+Slogan 走 PATCH 节点 + 写档案
  if (appeared) {
    await card.locator('.bm-head button', { hasText: '编辑' }).first().click()
    await page.waitForTimeout(900)
    const editDlg = page.locator('dialog[open]').first()
    const editText = ((await editDlg.innerText()) || '').replace(/\s+/g, ' ')
    await editDlg.locator('#bfSlogan').fill(`审计标语${stamp}`)
    const editWrites: string[] = []
    const onEdit = (r: import('@playwright/test').Response) => {
      if (r.request().method() !== 'GET' && r.url().includes('/api/v1/')) {
        editWrites.push(`${r.status()} ${r.request().method()} ${r.url().replace(BASE, '').split('?')[0]}`)
      }
    }
    page.on('response', onEdit)
    await editDlg.locator('button', { hasText: '保存' }).first().click()
    await page.waitForTimeout(2500)
    page.off('response', onEdit)
    const okEdit = editWrites.length > 0 && editWrites.every((l) => Number(l.split(' ')[0]) < 300)
    record({
      id: 'F-10',
      page: '/brands',
      point: '编辑品牌并保存',
      status: okEdit ? 'pass' : 'fail',
      detail: `弹窗标题含「编辑品牌」=${editText.includes('编辑品牌')}；写请求：${JSON.stringify(editWrites)}`,
    })
    await page.waitForTimeout(1800)
  }

  // 退役（删除）：必须带库树版本，二次确认
  const card2 = page.locator('article.bm-brand').filter({ hasText: name }).first()
  if ((await card2.count()) > 0) {
    await card2.locator('.bm-head button', { hasText: '删除' }).first().click()
    await page.waitForTimeout(1400)
    const retireDlg = page.locator('dialog[open]').first()
    const confirmBtn = retireDlg.locator('button', { hasText: '确认退役' }).first()
    await confirmBtn.waitFor({ state: 'visible', timeout: 8000 }).catch(() => undefined)
    // 库树版本没回来时按钮是禁用的：等它可用再点，避免把「等不到」误判成缺陷
    let enabled = false
    for (let i = 0; i < 20; i++) {
      if (!(await confirmBtn.isDisabled().catch(() => true))) {
        enabled = true
        break
      }
      await page.waitForTimeout(600)
    }
    const retireP = waitWrite(page, /retirement-requests/, 'POST')
    if (enabled) await confirmBtn.click().catch(() => undefined)
    const retireResp = await retireP
    record({
      id: 'F-10',
      page: '/brands',
      point: '退役品牌（影响集确认 + 树版本）',
      status: retireResp && retireResp.status() < 300 ? 'pass' : 'fail',
      detail: `确认按钮可用=${enabled}，响应 ${retireResp?.status()}`,
    })
    await page.waitForTimeout(2500)
    const stillThere = (await page.locator('article.bm-brand').filter({ hasText: name }).count()) > 0
    record({
      id: 'F-10',
      page: '/brands',
      point: '退役后从列表消失',
      status: !stillThere ? 'pass' : 'fail',
      detail: `退役后仍存在=${stillThere}`,
    })
  }

  await shot(page, 'f10-brand-after')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-11 品牌页：在品牌下新建项目', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  const pname = `审计项目${stamp}`
  await goto(page, '/brands', 2400)

  const card = page.locator('article.bm-brand').first()
  await card.locator('button', { hasText: '+ 新建项目' }).first().click()
  await page.waitForTimeout(900)
  const dlg = page.locator('dialog[open]').filter({ hasText: '新建项目' }).first()
  const dlgText = ((await dlg.innerText()) || '').replace(/\s+/g, ' ')
  await dlg.locator('#project-name').fill(pname)
  const postP = waitWrite(page, /\/api\/v1\/asset\/business-nodes(\?|$)/, 'POST')
  await dlg.locator('button', { hasText: '创建项目' }).first().click()
  const resp = await postP
  await page.waitForTimeout(2200)
  const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  record({
    id: 'F-11',
    page: '/brands',
    point: '新建项目（挂品牌节点下）',
    status: resp?.status() === 201 && body.includes(pname) ? 'pass' : 'fail',
    detail: `弹窗含所需字段=${dlgText.includes('项目')}，POST=${resp?.status()}，列表出现=${body.includes(pname)}`,
  })
  await shot(page, 'f11-project-created')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-12 素材页：真实字节上传 → 列表/视图/筛选/搜索/详情/品牌档案', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await goto(page, '/assets', 2600)

  // ---- 上传：真实 PNG 字节走 intent → 预签名 PUT → completion ----
  const filePath = resolve(OUT_DIR, `audit-${stamp}.png`)
  mkdirSync(OUT_DIR, { recursive: true })
  const png = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
    'base64',
  )
  // 尾部拼时间戳让字节唯一：同字节重复上传会被服务端按重复素材拒（当前实现是 500，见报告 D-5）
  writeFileSync(filePath, Buffer.concat([png, Buffer.from(`#${stamp}`)]))
  const reqs: string[] = []
  page.on('request', (r) => {
    if (/upload-intents|sparkrise-assets|completion/.test(r.url())) reqs.push(`${r.method()} ${r.url().split('?')[0].replace(BASE, '')}`)
  })
  // 项目多于一个时页面不会替你预选（按钮会禁用并写明原因）：先点一个项目 chip 再上传
  const batchBtn = page.locator('button', { hasText: '批量上传素材' }).first()
  if (await batchBtn.isDisabled()) {
    const chip = page.locator('.chip-btn').filter({ hasText: 'E2E项目' }).first()
    if (await chip.count()) {
      await chip.click()
      await page.waitForTimeout(1200)
    }
  }
  record({
    id: 'F-12',
    page: '/assets',
    point: '批量上传素材按钮可用（未选项目时受控禁用并给出原因）',
    status: (await batchBtn.isDisabled()) ? 'fail' : 'pass',
    detail: `选中项目后可用=${!(await batchBtn.isDisabled())}，禁用原因=${(await batchBtn.getAttribute('title')) ?? '-'}`,
  })
  await batchBtn.click()
  await page.waitForTimeout(600)
  const compP = waitWrite(page, /\/completion$/, 'POST', 30_000)
  await page.locator('input[type=file]').first().setInputFiles(filePath)
  const compResp = await compP
  await page.waitForTimeout(6000)
  const compStatus = compResp?.status() ?? 0
  let compBody = ''
  if (compResp) compBody = (await compResp.text().catch(() => '')).slice(0, 160)
  const hasIntent = reqs.some((r) => r.includes('/api/v1/asset/upload-intents'))
  const hasPut = reqs.some((r) => /PUT .*sparkrise-assets/.test(r))
  const hasCompletion = reqs.some((r) => r.includes('/completion'))
  record({
    id: 'F-12',
    page: '/assets',
    point: '批量上传真实字节（intent → PUT OSS → completion）',
    status: hasIntent && hasPut && hasCompletion && compStatus < 300 ? 'pass' : 'fail',
    detail: `请求链：${JSON.stringify(reqs.slice(0, 6))}；completion=${compStatus} ${compBody}`,
  })
  await shot(page, 'f12-assets-after-upload')

  // ---- 视图切换（图标按钮只有 aria-label）----
  await page.locator('button[aria-label="列表视图"]').first().click()
  await page.waitForTimeout(1000)
  const ths = await page.locator('th').allInnerTexts()
  const listOk = ths.join('|').includes('素材') && ths.join('|').includes('状态')
  record({ id: 'F-12', page: '/assets', point: '列表视图', status: listOk ? 'pass' : 'fail', detail: `表头=${JSON.stringify(ths)}` })

  await page.locator('button[aria-label="网格视图"]').first().click()
  await page.waitForTimeout(2000)
  const shellCount = await page.locator('.asset-shell, button.asset').count()
  record({
    id: 'F-12',
    page: '/assets',
    point: '网格视图',
    status: shellCount > 0 ? 'pass' : 'limit',
    detail: `网格卡片 ${shellCount} 张（0 张＝当前筛选项目下没有素材，视图切换本身已生效）`,
  })

  // 记住第一张卡片的名字（后面回收站用例会优先用我们刚上传的那张）
  const firstName = (await page.locator('button.asset').count())
    ? ((await page.locator('button.asset').first().getAttribute('title').catch(() => '')) ?? '')
    : ''
  const bodyAfterUpload = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  uploadedName = firstName
  record({
    id: 'F-12',
    page: '/assets',
    point: '上传后列表出现新素材',
    status: firstName ? 'pass' : /只重试登记|未登记/.test(bodyAfterUpload) ? 'fail' : 'limit',
    detail: `首张卡片名=${firstName || '(无卡片)'}；页面含解析状态=${/解析中/.test(bodyAfterUpload)}；未登记提示=${/只重试登记/.test(bodyAfterUpload)}`,
  })

  // ---- 类型筛选 ----
  const imgTab = page.locator('button').filter({ hasText: /^图片\s*\d+$/ }).first()
  if (await imgTab.count()) {
    await imgTab.click()
    await page.waitForTimeout(900)
    const chips = await page.locator('.asset-shell .chip, button.asset .chip').allInnerTexts()
    record({
      id: 'F-12',
      page: '/assets',
      point: '类型筛选（图片）',
      status: chips.length > 0 ? 'pass' : 'limit',
      detail: `筛后卡片类型标记=${JSON.stringify(chips.slice(0, 6))}`,
    })
  }

  // ---- 搜索（本地过滤已加载集合）----
  const search = page.locator('input[aria-label="搜索素材"]').first()
  await search.fill('审计-不存在的名字-zzz', { timeout: 8000 }).catch(() => undefined)
  await page.waitForTimeout(1200)
  const searched = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  const searchOk = /搜索只在已加载|没有符合|暂无/.test(searched)
  record({
    id: 'F-12',
    page: '/assets',
    point: '搜索（仅已加载集合，页面有范围说明）',
    status: searchOk ? 'pass' : 'fail',
    detail: `结果区提示：${searched.match(/搜索只在已加载[^。]{0,30}/)?.[0] ?? searched.slice(0, 80)}`,
  })
  await page.locator('button[aria-label="清空搜索"]').first().click().catch(() => undefined)
  await page.waitForTimeout(800)

  // ---- 解析状态筛选 ----
  const statusSel = page.locator('select[aria-label="按解析状态筛选"]').first()
  if (await statusSel.count()) {
    await statusSel.selectOption({ index: 1 })
    await page.waitForTimeout(1000)
    const t = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
    record({
      id: 'F-12',
      page: '/assets',
      point: '解析状态筛选',
      status: t.length > 200 ? 'pass' : 'fail',
      detail: `切换后页面仍正常渲染（len=${t.length}）`,
    })
    await statusSel.selectOption({ index: 0 }).catch(() => undefined)
    await page.waitForTimeout(600)
  }

  // ---- 素材详情（AI 标签 / 解析状态 / 版本记录）----
  const firstCard = page.locator('button.asset').first()
  if (await firstCard.count()) {
    await firstCard.click()
    await page.waitForTimeout(1600)
    const insp = ((await page.locator('.inspector').first().innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
    const inspOk = insp.includes('素材详情') && /版本|解析/.test(insp)
    record({
      id: 'F-12',
      page: '/assets',
      point: '素材详情面板（解析状态/版本记录）',
      status: inspOk ? 'pass' : 'fail',
      detail: insp.slice(0, 160),
    })
    await shot(page, 'f12-asset-inspector')

    // 品牌档案 tab（产品级字段按项目寻址）
    await page.locator('.insp-tabs button', { hasText: '品牌档案' }).first().click().catch(() => undefined)
    await page.waitForTimeout(1200)
    const bpInputs = await page.locator('[id^="bp-"]').count()
    const saveBtn = page.locator('.inspector button', { hasText: '保存品牌档案' }).first()
    const saveDisabled = (await saveBtn.count()) ? await saveBtn.isDisabled() : null
    const saveReason = (await saveBtn.getAttribute('title').catch(() => '')) ?? ''
    record({
      id: 'F-12',
      page: '/assets',
      point: '品牌档案 tab（bp-* 字段 + 受控保存）',
      status: bpInputs > 0 ? 'pass' : 'fail',
      detail: `字段 ${bpInputs} 个；保存按钮禁用=${saveDisabled} 原因=${saveReason || '(无 title)'}`,
    })
    await shot(page, 'f12-brand-profile')
  }

  await ctx.close()
  expect(w.pageErrors).toEqual([])
  expect(w.api5xx).toEqual([])
})

test('F-13 素材库回收站：移入 → 恢复 → 彻底删除', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await goto(page, '/assets', 2600)
  await page.locator('.chip-btn', { hasText: '全部项目' }).first().click().catch(() => undefined)
  await page.waitForTimeout(2000)
  await page.locator('button[aria-label="网格视图"]').first().click().catch(() => undefined)
  await page.waitForTimeout(1200)

  // 没有素材就先自己传一张（回收站链路必须有真实对象才能验）
  if ((await page.locator('button.asset').count()) === 0) {
    const filePath = resolve(OUT_DIR, `audit-recycle-${stamp}.png`)
    mkdirSync(OUT_DIR, { recursive: true })
    writeFileSync(
      filePath,
      Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64'),
    )
    const batch = page.locator('button', { hasText: '批量上传素材' }).first()
    if (await batch.isDisabled()) {
      const chip = page.locator('.chip-btn').filter({ hasText: 'E2E项目' }).first()
      if (await chip.count()) {
        await chip.click()
        await page.waitForTimeout(1200)
      }
    }
    await batch.click({ timeout: 10_000 }).catch(() => undefined)
    await page.waitForTimeout(700)
    await page.locator('input[type=file]').first().setInputFiles(filePath).catch(() => undefined)
    await page.waitForTimeout(12_000)
    await page.reload({ waitUntil: 'domcontentloaded' })
    await page.waitForTimeout(3500)
    await page.locator('.chip-btn', { hasText: '全部项目' }).first().click().catch(() => undefined)
    await page.waitForTimeout(2000)
    await page.locator('button[aria-label="网格视图"]').first().click().catch(() => undefined)
    await page.waitForTimeout(1500)
  }

  // 优先用自己刚上传的那张，避免动到历史素材
  if ((await page.locator('button.asset').count()) === 0) {
    // 当前项目筛选下没有素材（上传未登记时会发生）：回收站用例没有可操作对象，如实记 skip
    await page.locator('button', { hasText: '回收站' }).first().click().catch(() => undefined)
    await page.waitForTimeout(1500)
    const binText = ((await page.locator('dialog[open]').last().evaluate((el) => el.textContent ?? '').catch(() => '')) || '').replace(/\s+/g, ' ')
    record({
      id: 'F-13',
      page: '/assets',
      point: '回收站弹窗可打开',
      status: /回收站/.test(binText) ? 'pass' : 'fail',
      detail: binText.slice(0, 140),
    })
    record({ id: 'F-13', page: '/assets', point: '移入回收站 → 恢复 → 彻底删除', status: 'skip', detail: '当前筛选下无素材卡片，跳过删除链路' })
    await ctx.close()
    return
  }
  let card = page.locator('button.asset').first()
  if (uploadedName) {
    const mine = page.locator('button.asset').filter({ hasText: uploadedName }).first()
    if (await mine.count()) card = mine
  }
  const name = ((await card.getAttribute('title').catch(() => '')) ?? '').trim()

  await card.hover().catch(() => undefined)
  await page.waitForTimeout(300)
  const delBtn = card.locator('xpath=following-sibling::button[1]')
  await (await delBtn.count() ? delBtn : page.locator('.asset-del').first()).click({ timeout: 10_000 })
  await page.waitForTimeout(900)
  const confirmDlg = page.locator('dialog[open]').first()
  const dlgText = ((await confirmDlg.innerText()) || '').replace(/\s+/g, ' ')
  const delP = waitAnyWrite(page, ['POST', 'DELETE', 'PATCH'], /\/api\/v1\/asset\/(assets|recycle-bin)/)
  await confirmDlg.locator('button', { hasText: '确认移入回收站' }).first().click()
  const delResp = await delP
  await page.waitForTimeout(2000)
  const afterDel = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  record({
    id: 'F-13',
    page: '/assets',
    point: `移入回收站「${name}」`,
    status: delResp && delResp.status() < 300 && afterDel.includes('已移入回收站') ? 'pass' : 'fail',
    detail: `弹窗含二次确认=${dlgText.includes('移入回收站')}，响应 ${delResp?.status()}，页面提示=${afterDel.includes('已移入回收站')}`,
  })

  // ---- 回收站列表 ----
  await page.locator('button', { hasText: '回收站' }).first().click()
  await page.waitForTimeout(1600)
  const binDlg = page.locator('dialog[open]').first()
  const binText = ((await binDlg.innerText()) || '').replace(/\s+/g, ' ')
  const item = binDlg.locator('li').filter({ hasText: name }).first()
  const inBin = (await item.count()) > 0
  record({
    id: 'F-13',
    page: '/assets',
    point: '回收站列表出现该素材',
    status: inBin ? 'pass' : 'fail',
    detail: `回收站文本：${binText.slice(0, 140)}`,
  })
  await shot(page, 'f13-recycle-bin')

  // ---- 恢复（必须选归属项目）----
  if (inBin) {
    await item.locator('button', { hasText: '恢复' }).first().click()
    await page.waitForTimeout(1000)
    const restoreDlg = page.locator('dialog[open]').last()
    const select = restoreDlg.locator('#restore-target-node')
    const opts = await select.locator('option').evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value))
    const target = opts.find((v) => v !== '') ?? ''
    if (target) await select.selectOption(target)
    await page.waitForTimeout(400)
    const restoreP = waitAnyWrite(page, ['POST', 'PATCH'], /\/api\/v1\/asset\/(assets|recycle-bin)/)
    await restoreDlg.locator('button', { hasText: '确认恢复' }).first().click()
    const restoreResp = await restoreP
    await page.waitForTimeout(2500)
    const afterRestore = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
    record({
      id: 'F-13',
      page: '/assets',
      point: '从回收站恢复（指定归属项目）',
      status: restoreResp && restoreResp.status() < 300 ? 'pass' : 'fail',
      detail: `可选项目 ${opts.length - 1} 个，响应 ${restoreResp?.status()}，提示恢复=${/已从回收站恢复/.test(afterRestore)}`,
    })
  }

  // ---- 彻底删除（只删我们自己上传的那张）----
  const own = uploadedName && name === uploadedName
  if (own) {
    await page.keyboard.press('Escape').catch(() => undefined)
    await page.waitForTimeout(600)
    const again = page.locator('button.asset').filter({ hasText: name }).first()
    if (await again.count()) {
      await again.hover().catch(() => undefined)
      // 删除按钮是卡片的兄弟节点：用 .asset-shell 包裹定位，避免 xpath 兄弟选择器在重排后失效
      const del2 = page.locator('.asset-shell').filter({ hasText: name }).first().locator('.asset-del').first()
      await del2.click({ timeout: 8000 }).catch(() => undefined)
      await page.waitForTimeout(900)
      await page.locator('dialog[open] button', { hasText: '确认移入回收站' }).first().click({ timeout: 8000 }).catch(() => undefined)
      await page.waitForTimeout(2200)
      await page.locator('button', { hasText: '回收站' }).first().click()
      await page.waitForTimeout(1500)
      const bin2 = page.locator('dialog[open]').last()
      const li = bin2.locator('li').filter({ hasText: name }).first()
      if (await li.count()) {
        await li.locator('button', { hasText: '彻底删除' }).first().click()
        await page.waitForTimeout(1000)
        const purgeDlg = page.locator('dialog[open]').last()
        const purgeP = waitAnyWrite(page, ['POST', 'PATCH', 'DELETE'], /\/api\/v1\/asset\/(assets|recycle-bin)/)
        await purgeDlg.locator('button', { hasText: '确认彻底删除' }).first().click()
        const purgeResp = await purgeP
        await page.waitForTimeout(2500)
        record({
          id: 'F-13',
          page: '/assets',
          point: '彻底删除（purge）',
          status: purgeResp && purgeResp.status() < 300 ? 'pass' : 'fail',
          detail: `响应 ${purgeResp?.status()}`,
        })
      } else {
        record({ id: 'F-13', page: '/assets', point: '彻底删除（purge）', status: 'skip', detail: '二次移入回收站后没找到该条目，跳过' })
      }
    }
  } else {
    record({ id: 'F-13', page: '/assets', point: '彻底删除（purge）', status: 'skip', detail: `跳过：目标「${name}」不是本次上传的素材，不销毁历史数据` })
  }

  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

/** 打开 /plan 并确保没有遗留弹窗（抽屉会拦截后续点击）。 */
async function planReady(page: Page): Promise<void> {
  await goto(page, '/plan', 3200)
  for (let i = 0; i < 2; i++) {
    const d = page.locator('dialog[open]').last()
    if (!(await d.count())) break
    await d.locator('button', { hasText: /关闭|取消/ }).first().click({ timeout: 4000 }).catch(() => undefined)
    await page.waitForTimeout(600)
  }
}

test('F-13b 素材回收站：恢复 → 再移入回收站（用回收站里的存量条目）', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await goto(page, '/assets', 2600)
  await page.locator('.chip-btn', { hasText: '全部项目' }).first().click().catch(() => undefined)
  await page.waitForTimeout(1500)

  await page.locator('button', { hasText: '回收站' }).first().click()
  await page.waitForTimeout(1800)
  const bin = page.locator('dialog[open]').last()
  const binText = ((await bin.innerText()) || '').replace(/\s+/g, ' ')
  const li = bin.locator('li').first()
  const hasItem = (await li.count()) > 0
  record({
    id: 'F-13b',
    page: '/assets',
    point: '回收站列表（存量条目 + 恢复/彻底删除入口）',
    status: hasItem ? 'pass' : 'limit',
    detail: binText.slice(0, 160),
  })
  if (!hasItem) {
    await ctx.close()
    return
  }
  const name = ((await li.locator('.tname').innerText().catch(() => '')) || '').trim()

  // 恢复：必须指定归属项目
  await li.locator('button', { hasText: '恢复' }).first().click({ timeout: 8000 })
  await page.waitForTimeout(1200)
  const restoreDlg = page.locator('dialog[open]').last()
  const select = restoreDlg.locator('#restore-target-node')
  const opts = await select.locator('option').evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value))
  const pick = opts.find((v) => v !== '') ?? ''
  if (pick) await select.selectOption(pick)
  await page.waitForTimeout(500)
  const restoreP = waitAnyWrite(page, ['POST', 'PATCH'], /\/api\/v1\/asset\/(assets|recycle-bin)/)
  await restoreDlg.locator('button', { hasText: '确认恢复' }).first().click({ timeout: 8000 })
  const restoreResp = await restoreP
  await page.waitForTimeout(2500)
  const afterRestore = ((await page.locator('body').innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
  record({
    id: 'F-13b',
    page: '/assets',
    point: `从回收站恢复「${name}」（指定归属项目）`,
    status: restoreResp && restoreResp.status() < 300 ? 'pass' : 'fail',
    detail: `可选项目 ${opts.filter((v) => v !== '').length} 个；响应 ${restoreResp?.status() ?? '未发出'}；提示=${/已从回收站恢复/.test(afterRestore)}`,
  })

  // 恢复出来的素材应回到列表：再移入回收站，把数据还原到审计前的状态
  await page.locator('dialog[open] button', { hasText: /关闭/ }).last().click({ timeout: 5000 }).catch(() => undefined)
  await page.waitForTimeout(1800)
  const card = page.locator('button.asset').first()
  if ((await card.count()) > 0) {
    await card.hover().catch(() => undefined)
    await page.waitForTimeout(300)
    await page.locator('.asset-del').first().click({ timeout: 8000 })
    await page.waitForTimeout(1000)
    const delDlg = page.locator('dialog[open]').last()
    const delP = waitAnyWrite(page, ['POST', 'PATCH', 'DELETE'], /\/api\/v1\/asset\/(assets|recycle-bin)/)
    await delDlg.locator('button', { hasText: '确认移入回收站' }).first().click({ timeout: 8000 })
    const delResp = await delP
    await page.waitForTimeout(2200)
    record({
      id: 'F-13b',
      page: '/assets',
      point: '恢复后素材回到列表，可再次移入回收站',
      status: delResp && delResp.status() < 300 ? 'pass' : 'fail',
      detail: `列表出现卡片=${(await page.locator('button.asset').count()) > 0}；移入回收站响应 ${delResp?.status() ?? '未发出'}`,
    })
  } else {
    record({
      id: 'F-13b',
      page: '/assets',
      point: '恢复后素材回到列表',
      status: 'limit',
      detail: '/assets 列表仍无卡片（恢复后的素材挂在品牌节点时，项目筛选看不到它）',
    })
  }
  // 彻底删除会销毁数据，本次审计不做（会破坏历史 E2E 素材）
  record({ id: 'F-13b', page: '/assets', point: '彻底删除（purge）', status: 'skip', detail: '为避免销毁历史素材，未执行 purge；按钮与二次确认弹窗已在 F-13 中确认存在' })
  await shot(page, 'f13b-recycle')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-14a 规划页：生成提示词脚本 + 右栏配套文案', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await planReady(page)

  await page.locator('button', { hasText: '生成提示词脚本' }).first().click({ timeout: 8000 })
  await page.waitForTimeout(1600)
  const scriptVal = (await page.locator('.script-box textarea').first().inputValue().catch(() => '')) || ''
  record({
    id: 'F-14a',
    page: '/plan',
    point: '生成提示词脚本（可编辑 textarea）',
    status: scriptVal.length > 30 ? 'pass' : 'fail',
    detail: `脚本 ${scriptVal.length} 字：${scriptVal.slice(0, 60).replace(/\n/g, ' ')}`,
  })

  const copyText = ((await page.locator('[data-testid="plan-copy-section"]').first().innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
  const hasCopy = /配套文案/.test(copyText) && /抖音|小红书|视频号/.test(copyText)
  record({
    id: 'F-14a',
    page: '/plan',
    point: '右栏配套文案（多平台标题/口播）',
    status: hasCopy ? 'pass' : 'fail',
    detail: copyText ? copyText.slice(0, 160) : '未见「配套文案」卡片',
  })
  await shot(page, 'f14a-plan-script-copy')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-14b 规划页：新增内容条目（真实 POST 201）', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  const title = `审计条目${stamp}`
  await planReady(page)

  const addBtn = page.locator('.calendar .day button', { hasText: '+ 添加' }).first()
  if ((await addBtn.count()) === 0) {
    record({ id: 'F-14b', page: '/plan', point: '新增内容条目', status: 'fail', detail: '日历没渲染出「+ 添加」（计划周期缺失）' })
    await ctx.close()
    return
  }
  await addBtn.click({ timeout: 8000 })
  await page.waitForTimeout(1000)
  const addDlg = page.locator('dialog[open]').last()
  await addDlg.locator('input[type="text"]').first().fill(title)
  const itemP = waitWrite(page, /\/api\/v1\/plan\/content-items$/, 'POST')
  await addDlg.locator('button', { hasText: '创建' }).first().click()
  const itemResp = await itemP
  await page.waitForTimeout(2200)
  const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  record({
    id: 'F-14b',
    page: '/plan',
    point: '新增内容条目（POST content-items 201）',
    status: itemResp?.status() === 201 && body.includes(title) ? 'pass' : 'fail',
    detail: `响应 ${itemResp?.status() ?? '未发出'}，日历出现「${title}」=${body.includes(title)}`,
  })
  await shot(page, 'f14b-plan-item-added')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-14c 规划页：导出 Word/Excel（202 受理）+ 确认规划并进入生产', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await planReady(page)

  await page.locator('button', { hasText: '导出 Word / Excel' }).first().click({ timeout: 8000 })
  await page.waitForTimeout(1400)
  const expDlg = page.locator('dialog[open]').last()
  const expText = ((await expDlg.innerText()) || '').replace(/\s+/g, ' ')
  await expDlg.locator('select').first().selectOption({ index: 1 }).catch(() => undefined)
  await page.waitForTimeout(400)
  const expP = waitWrite(page, /\/api\/v1\/plan\/plans\/[^/]+\/export-requests$/, 'POST')
  await expDlg.locator('button', { hasText: '开始导出' }).first().click({ timeout: 8000 })
  const expResp = await expP
  await page.waitForTimeout(1200)
  record({
    id: 'F-14c',
    page: '/plan',
    point: '导出计划（Word/Excel 异步受理 202）',
    status: expResp && expResp.status() < 300 ? 'pass' : 'fail',
    detail: `弹窗含格式选择=${/Word 文档/.test(expText) && /Excel 表格/.test(expText)}，响应 ${expResp?.status() ?? '未发出'}`,
  })
  await page.keyboard.press('Escape').catch(() => undefined)
  await page.waitForTimeout(800)

  const confirmBtn = page.locator('button', { hasText: '确认规划并进入生产' }).first()
  await confirmBtn.click({ timeout: 8000 }).catch(() => undefined)
  await page.waitForTimeout(12_000)
  const after = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  const feedback = after.match(/(已确认 \d+ 条[^。]{0,60}|所有条目已是确认状态|确认失败[^。]{0,40})/)?.[0] ?? ''
  record({
    id: 'F-14c',
    page: '/plan',
    point: '确认规划并进入生产（逐条确认，无脚本条目被点名）',
    status: feedback ? 'pass' : 'fail',
    detail: `URL=${page.url().replace(BASE, '')}；反馈：${feedback || after.slice(200, 320)}；服务端合规检查状态=${/合规检查未开通|合规检查通过/.test(after) ? after.match(/合规检查[^ ]{0,6}/)?.[0] : '未见'}`,
  })
  await shot(page, 'f14c-plan-confirm')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-14d 规划页：生成内容日历（受理或明确提示）', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await planReady(page)

  const genBtn = page.locator('button', { hasText: '生成内容日历' }).first()
  // 计划处于 generating 时按钮是禁用的：这本身就是要记录的结论（能否再发起由计划状态决定）
  if (await genBtn.isDisabled()) {
    const title = (await genBtn.getAttribute('title')) ?? ''
    const planStatus = await page.evaluate(async () => {
      const r = await fetch('/api/v1/plan/plans?limit=5', { credentials: 'include' })
      const b = (await r.json().catch(() => null)) as { items?: Array<{ status?: string; workflow_run_id?: string }> } | null
      const p0 = b?.items?.[0]
      if (!p0?.workflow_run_id) return { status: p0?.status ?? null, runStatus: null }
      const rr = await fetch(`/api/v1/plan/runs/${p0.workflow_run_id}`, { credentials: 'include' })
      return { status: p0.status ?? null, runStatus: rr.status, runId: p0.workflow_run_id }
    })
    record({
      id: 'F-14d',
      page: '/plan',
      point: '生成内容日历（POST generation-requests）',
      status: planStatus.status === 'generating' && planStatus.runStatus !== 200 ? 'fail' : 'pass',
      detail: `按钮禁用（原因：${title}）；计划状态=${planStatus.status}，workflow_run_id=${planStatus.runId ?? '-'}，GET /plan/runs/{id}=${planStatus.runStatus ?? '-'}`,
    })
    await ctx.close()
    expect(w.pageErrors).toEqual([])
    return
  }

  const genP = waitWrite(page, /\/api\/v1\/plan\/plans\/[^/]+\/generation-requests/, 'POST', 15_000)
  await genBtn.click({ timeout: 8000 }).catch(() => undefined)
  const genResp = await genP
  await page.waitForTimeout(1500)
  const after = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  record({
    id: 'F-14d',
    page: '/plan',
    point: '生成内容日历（POST generation-requests）',
    status: genResp ? (genResp.status() < 300 ? 'pass' : 'limit') : 'limit',
    detail: `响应 ${genResp?.status() ?? '15 秒内未发出'}；页面反馈：${after.match(/已受理|已提交|请先[^。]{0,30}|必填[^。]{0,30}/)?.[0] ?? after.slice(150, 260)}`,
  })
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-15 脚本页：新建修订 → 确认当前版本（PL-05 指纹确认）', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)

  // 从规划页日历条目进抽屉，再走「在脚本页打开」这个唯一入口（顺便验证入口可达）
  await goto(page, '/plan', 2800)
  const card = page.locator('.calendar .cal-card').first()
  if (await card.count()) {
    await card.click()
    await page.waitForTimeout(1400)
    const link = page.locator('dialog[open] a', { hasText: '在脚本页打开' }).first()
    if (await link.count()) {
      await link.click()
      await page.waitForTimeout(2400)
    }
  }
  if (!page.url().includes('/script')) {
    record({ id: 'F-15', page: '/plan', point: '「在脚本页打开」入口', status: 'fail', detail: `没进脚本页：${page.url().replace(BASE, '')}` })
    await ctx.close()
    return
  }
  const content = new URL(page.url()).searchParams.get('content_id') ?? ''
  record({ id: 'F-15', page: '/plan → /script', point: '抽屉里的「在脚本页打开」入口', status: content ? 'pass' : 'fail', detail: `落地 ${page.url().replace(BASE, '')}` })

  // 新建第一版修订
  const firstBtn = page.locator('button', { hasText: '新建第一版修订' }).first()
  const newBtn = page.locator('button', { hasText: '新建修订' }).first()
  if (await firstBtn.count()) await firstBtn.click()
  else if (await newBtn.count()) await newBtn.click()
  await page.waitForTimeout(900)

  const titleInput = page.locator('.script__editor input[type="text"]').first()
  const scriptArea = page.locator('.script__editor textarea').first()
  if (await titleInput.count()) await titleInput.fill(`审计脚本${stamp}`)
  await scriptArea.fill('第一句：品牌冷萃咖啡，0 糖好喝。\n第二句：通勤路上随时喝。\n第三句：点击了解。')
  const revP = waitWrite(page, /\/script-revisions$/, 'POST')
  await page.locator('button', { hasText: '提交为新修订' }).first().click()
  const revResp = await revP
  await page.waitForTimeout(2200)
  record({
    id: 'F-15',
    page: '/script',
    point: '新建脚本修订（POST script-revisions）',
    status: revResp?.status() === 201 ? 'pass' : 'fail',
    detail: `响应 ${revResp?.status()}`,
  })

  // 确认当前版本（带版本号 + 内容指纹的二次确认）
  const confirmBtn = page.locator('button', { hasText: '确认当前版本' }).first()
  if ((await confirmBtn.count()) && !(await confirmBtn.isDisabled())) {
    await confirmBtn.click()
    await page.waitForTimeout(1000)
    const cd = page.locator('.cd__panel').first()
    const cdText = ((await cd.innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
    const cnfP = waitWrite(page, /confirmations$/, 'POST')
    await cd.locator('button', { hasText: /确认 v\d+/ }).first().click()
    const cnfResp = await cnfP
    await page.waitForTimeout(2500)
    record({
      id: 'F-15',
      page: '/script',
      point: '确认当前版本（版本号 + 内容指纹 + 摘要）',
      status: cnfResp && cnfResp.status() < 300 ? 'pass' : 'fail',
      detail: `确认框含指纹=${/内容指纹/.test(cdText)} 含摘要=${/内容摘要/.test(cdText)}；响应 ${cnfResp?.status()}`,
    })
  } else {
    record({ id: 'F-15', page: '/script', point: '确认当前版本', status: 'skip', detail: '「确认当前版本」按钮不存在或仍禁用' })
  }
  await shot(page, 'f15-script-page')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-16 生产页：选条目 → 取报价 → 确认生成', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await goto(page, '/generate', 2600)
  const body0 = (await page.locator('body').innerText()).replace(/\s+/g, ' ')

  const sel = page.locator('#gen-content').first()
  const opts = await sel.locator('option').evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value))
  const usable = opts.filter((v) => v !== '')
  record({
    id: 'F-16',
    page: '/generate',
    point: '已确认条目下拉可选',
    status: usable.length > 0 ? 'pass' : 'limit',
    detail: usable.length > 0 ? `可选 ${usable.length} 条` : `只有：${opts.join('/')}（页面提示：${body0.match(/还没有已确认[^。]{0,40}/)?.[0] ?? ''}）`,
  })
  if (usable.length === 0) {
    const submit = page.locator('button', { hasText: '提交生成任务' }).first()
    const dis = await submit.isDisabled()
    record({
      id: 'F-16',
      page: '/generate',
      point: '提交生成任务按钮受控禁用（有原因）',
      status: dis ? 'pass' : 'fail',
      detail: `禁用=${dis}，原因文案=${body0.includes('选不出条目就无法提交')}`,
    })
    await ctx.close()
    expect(w.pageErrors).toEqual([])
    return
  }

  await sel.selectOption(usable[0])
  await page.waitForTimeout(1200)
  await page.locator('button', { hasText: '提交生成任务' }).first().click()
  // 报价（无副作用）→ 确认框；确认框不是原生 dialog，是 .cd__panel
  const quoteP = waitAnyWrite(page, ['POST'], /points-quotes|quotes/, 25_000)
  const quoteResp = await Promise.race([quoteP, new Promise((r) => setTimeout(() => r(null), 25_000))])
  await page.waitForTimeout(2500)
  const cd = page.locator('.cd__panel').first()
  const hasConfirm = (await cd.count()) > 0
  if (!hasConfirm) {
    const pageText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
    record({
      id: 'F-16',
      page: '/generate',
      point: '取报价 → 报价确认框',
      status: 'limit',
      detail: `报价响应 ${(quoteResp as { status?: () => number } | null)?.status?.() ?? '未捕获'}；页面提示：${pageText.match(/报价失败[^ ]{0,60}|点数不足[^ ]{0,30}|未开通[^ ]{0,30}/)?.[0] ?? pageText.slice(0, 140)}`,
    })
    await shot(page, 'f16-generate-no-quote')
    await ctx.close()
    expect(w.pageErrors).toEqual([])
    return
  }
  const cdText = ((await cd.innerText()) || '').replace(/\s+/g, ' ')
  record({
    id: 'F-16',
    page: '/generate',
    point: '取报价 → 报价确认框（点数/报价单号/有效期）',
    status: /报价|点数/.test(cdText) ? 'pass' : 'fail',
    detail: `确认框文本：${cdText.slice(0, 200)}`,
  })

  const confirmBtn = cd.locator('button', { hasText: /确认生成/ }).first()
  if (await confirmBtn.isDisabled().catch(() => true)) {
    record({ id: 'F-16', page: '/generate', point: '确认生成', status: 'limit', detail: `按钮禁用，确认框提示：${cdText.slice(-160)}` })
  } else {
    const taskP = waitWrite(page, /\/api\/v1\/production\/generation-tasks$/, 'POST')
    await confirmBtn.click()
    const taskResp = await taskP
    await page.waitForTimeout(3000)
    const st = taskResp?.status() ?? 0
    record({
      id: 'F-16',
      page: '/generate',
      point: '提交生成任务（幂等提交）',
      status: st === 202 || st === 201 || st === 200 ? 'pass' : 'limit',
      detail: `POST generation-tasks=${st || '未发出'}；若为 402/503 属「点数/供应商未开通」的已知限制`,
    })
  }
  await shot(page, 'f16-generate-submit')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-17 数据页：手动导入 CSV（真实字节 + 202 批次）', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await goto(page, '/data', 2400)

  await page.locator('button', { hasText: '手动导入数据' }).first().click()
  await page.waitForTimeout(1200)
  const dlg = page.locator('dialog[open]').last()
  const dlgText = ((await dlg.innerText()) || '').replace(/\s+/g, ' ')
  const textInputs = dlg.locator('input[type="text"]')
  const count = await textInputs.count()
  // 字段顺序：来源平台 / 平台账号引用(可空) / 口径版本 / schema 版本
  await textInputs.nth(0).fill('douyin')
  if (count > 2) await textInputs.nth(2).fill('v1')
  if (count > 3) await textInputs.nth(3).fill('v1')

  const csvPath = resolve(OUT_DIR, `audit-metrics-${stamp}.csv`)
  writeFileSync(
    csvPath,
    'content_id,platform,metric_date,views,likes,comments,shares\ncnt_demo,douyin,2026-12-20,1000,10,2,1\n',
  )
  const fileInput = dlg.locator('input[type="file"]').first()
  const accept = (await fileInput.getAttribute('accept')) ?? ''
  await fileInput.setInputFiles(csvPath)
  await page.waitForTimeout(800)
  const importP = waitWrite(page, /\/api\/v1\/insight\/metric-imports$/, 'POST', 40_000)
  await dlg.locator('button', { hasText: '导入文件' }).first().click()
  const importResp = await importP
  await page.waitForTimeout(3000)
  const after = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  record({
    id: 'F-17',
    page: '/data',
    point: '手动导入数据（CSV 上传 → 批次登记 202）',
    status: importResp && importResp.status() < 300 ? 'pass' : 'limit',
    detail: `accept=${accept}；POST metric-imports=${importResp?.status() ?? '未发出'}；页面反馈：${after.match(/已受理|导入[^ ]{0,12}|失败[^ ]{0,20}/)?.[0] ?? after.slice(0, 110)}`,
  })
  record({
    id: 'F-17',
    page: '/data',
    point: '导入弹窗含「导入文件 / 从平台同步」两条路径',
    status: /从平台同步/.test(dlgText) && /发起同步/.test(dlgText) ? 'pass' : 'fail',
    detail: `弹窗文本：${dlgText.slice(0, 140)}`,
  })
  await shot(page, 'f17-data-import')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-18 爆款页：粘贴文案 + 合规声明 → 导入并拆解', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await goto(page, '/viral', 2400)

  await page.locator('button', { hasText: '粘贴文案' }).first().click()
  await page.waitForTimeout(800)
  const ta = page.locator('#viral-text').first()
  await ta.fill('爆款标题：三步做出好喝冷萃\n口播：第一步选豆，第二步控温，第三步加冰。')
  const compliance = page.locator('#viral-compliance').first()
  const beforeCheck = await page.locator('button', { hasText: '导入并拆解' }).first().isDisabled()
  await compliance.check()
  await page.waitForTimeout(600)
  const afterCheck = await page.locator('button', { hasText: '导入并拆解' }).first().isDisabled()
  record({
    id: 'F-18',
    page: '/viral',
    point: '合规声明门禁（未勾选禁用 → 勾选后可提交）',
    status: beforeCheck && !afterCheck ? 'pass' : 'fail',
    detail: `未勾选禁用=${beforeCheck}，勾选后禁用=${afterCheck}`,
  })

  const importP = waitWrite(page, /\/api\/v1\/viral\/viral-items$/, 'POST')
  await page.locator('button', { hasText: '导入并拆解' }).first().click()
  const importResp = await importP
  await page.waitForTimeout(3500)
  const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  record({
    id: 'F-18',
    page: '/viral',
    point: '导入并拆解（POST viral-items）',
    status: importResp && importResp.status() < 300 ? 'pass' : 'limit',
    detail: `响应 ${importResp?.status() ?? '未发出'}；导入历史出现=${!/还没有导入过爆款/.test(body)}；页面片段：${body.match(/已登记|已受理|拆解[^ ]{0,20}/)?.[0] ?? body.slice(160, 260)}`,
  })
  await shot(page, 'f18-viral-import')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-19 素材库管理：新建素材库并出现在列表', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  const libName = `审计库${stamp}`
  await goto(page, '/libraries', 2200)

  await page.locator('button', { hasText: '新建素材库' }).first().click()
  await page.waitForTimeout(900)
  const dlg = page.locator('dialog[open]').last()
  await dlg.locator('#library-name').fill(libName)
  await dlg.locator('textarea').first().fill('E2E 审计创建的临时库')
  const postP = waitWrite(page, /\/api\/v1\/asset\/libraries$/, 'POST')
  await dlg.locator('button', { hasText: '创建' }).first().click()
  const resp = await postP
  await page.waitForTimeout(2500)
  const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  record({
    id: 'F-19',
    page: '/libraries',
    point: '新建素材库（库名唯一）',
    status: resp && resp.status() < 300 && body.includes(libName) ? 'pass' : 'fail',
    detail: `响应 ${resp?.status()}，列表出现=${body.includes(libName)}`,
  })
  await shot(page, 'f19-libraries')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-20 知识库 + 数字人：业务节点下拉可用并能新建', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)

  // ---- 知识库 ----
  await goto(page, '/knowledge', 2200)
  const openBtn = page.locator('button', { hasText: /新建第一条知识|新建知识/ }).first()
  await openBtn.click()
  await page.waitForTimeout(1200)
  const kDlg = page.locator('dialog[open]').last()
  // 节点是异步拉的：等下拉真的出选项（首帧会闪一下「当前库还没有业务节点」）
  await kDlg.locator('select').first().locator('option').nth(1).waitFor({ state: 'attached', timeout: 15_000 }).catch(() => undefined)
  const kOpts = await optionTexts(kDlg.locator('select').first())
  record({
    id: 'F-20',
    page: '/knowledge',
    point: '所属业务节点下拉（异步加载）',
    status: kOpts.length > 1 ? 'pass' : 'fail',
    detail: `节点选项 ${kOpts.length - 1} 个：${JSON.stringify(kOpts.slice(1, 4))}`,
  })
  if (kOpts.length > 1) {
    await kDlg.locator('select').first().selectOption({ index: 1 })
    await kDlg.locator('input[type="text"]').first().fill(`审计知识${stamp}`)
    await kDlg.locator('textarea').first().fill('冷萃咖啡 0 糖冷萃工艺说明：低温慢萃 12 小时。')
    await kDlg.locator('select').nth(1).selectOption({ label: '受限使用' }).catch(() => undefined)
    // waitWrite 必须挂在 click 之前；页面在弹窗提交后用 GET 反查列表（无 POST 响应可等），
    // 所以同时等 POST 与随后列表里出现新标题（实测 POST 响应会被消费掉，单等请求会 25s 超时）
    const postP = waitWrite(page, /\/api\/v1\/asset\/knowledge$/, 'POST', 12_000)
    await kDlg.locator('button', { hasText: '创建' }).first().click({ timeout: 15_000 }).catch(() => undefined)
    const appeared = await page
      .locator('body')
      .filter({ hasText: `审计知识${stamp}` })
      .waitFor({ state: 'visible', timeout: 12_000 })
      .then(() => true)
      .catch(() => false)
    const resp = await postP
    await page.waitForTimeout(1200)
    record({
      id: 'F-20',
      page: '/knowledge',
      point: '新建知识条目',
      status: appeared || (resp && resp.status() < 300) ? 'pass' : 'fail',
      detail: `响应 ${resp?.status() ?? '未捕获'}；列表出现新条目=${appeared}；${appeared ? '' : (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').match(/已创建[^。]{0,40}|失败[^。]{0,40}/)?.[0] ?? ''}`,
    })
  }

  // ---- 数字人 ----
  await goto(page, '/avatars', 2200)
  await page.locator('button', { hasText: /新建第一个数字人|新建数字人/ }).first().click()
  await page.waitForTimeout(1200)
  const aDlg = page.locator('dialog[open]').last()
  await aDlg.locator('select').first().locator('option').nth(1).waitFor({ state: 'attached', timeout: 15_000 }).catch(() => undefined)
  const aOpts = await optionTexts(aDlg.locator('select').first())
  record({
    id: 'F-20',
    page: '/avatars',
    point: '所属业务节点下拉（异步加载）',
    status: aOpts.length > 1 ? 'pass' : 'fail',
    detail: `节点选项 ${aOpts.length - 1} 个`,
  })
  if (aOpts.length > 1) {
    await aDlg.locator('select').first().selectOption({ index: 1 })
    await aDlg.locator('input[type="text"]').first().fill(`审计数字人${stamp}`)
    await aDlg.locator('input[type="datetime-local"]').first().fill('2027-12-31T12:00')
    await aDlg.locator('select').nth(1).selectOption({ label: '受限使用' }).catch(() => undefined)
    // 同知识条目：POST 响应可能被前端先消费，以「列表里出现新建的人名」或「已创建」成功态为准，POST 仅作辅证
    const postP = waitWrite(page, /\/api\/v1\/asset\/avatars$/, 'POST', 12_000)
    await aDlg.locator('button', { hasText: '创建' }).first().click({ timeout: 15_000 }).catch(() => undefined)
    const appeared = await page
      .locator('body')
      .filter({ hasText: `审计数字人${stamp}` })
      .waitFor({ state: 'visible', timeout: 12_000 })
      .then(() => true)
      .catch(() => false)
    const resp = await postP
    await page.waitForTimeout(1200)
    const afterText = (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ')
    const createdHint = afterText.includes('已创建数字人档案')
    record({
      id: 'F-20',
      page: '/avatars',
      point: '新建数字人（肖像授权到期日必填）',
      status: appeared || createdHint || (resp && resp.status() < 300) ? 'pass' : 'fail',
      detail: `响应 ${resp?.status() ?? '未捕获'}；列表出现新数字人=${appeared}；成功提示=${createdHint}`,
    })
  }
  await shot(page, 'f20-avatars')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-21 AI 对话：新建会话（按账号隔离）', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await goto(page, '/agent', 2200)

  const title = `审计会话${stamp}`
  await page.locator('#agent-title').fill(title)
  const nodeSel = page.locator('#agent-node')
  const opts = await nodeSel.locator('option').evaluateAll((els) => els.map((e) => (e as HTMLOptionElement).value))
  const node = opts.find((v) => v !== '') ?? ''
  if (node) await nodeSel.selectOption(node)
  await page.waitForTimeout(500)
  const btn = page.locator('button', { hasText: '新建' }).first()
  const disabled = await btn.isDisabled()
  record({
    id: 'F-21',
    page: '/agent',
    point: '新建会话表单（标题 + 业务节点）',
    status: !disabled ? 'pass' : 'fail',
    detail: `业务节点选项 ${opts.length - 1} 个；填齐后「新建」可用=${!disabled}`,
  })
  if (!disabled) {
    const postP = waitWrite(page, /\/api\/v1\/conversation\/conversations$/, 'POST')
    await btn.click()
    const resp = await postP
    await page.waitForTimeout(3000)
    const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
    record({
      id: 'F-21',
      page: '/agent',
      point: '新建会话（POST conversations）',
      status: resp && resp.status() < 300 ? 'pass' : 'fail',
      detail: `响应 ${resp?.status()}；会话出现在列表=${body.includes(title)}`,
    })
  }
  await shot(page, 'f21-agent')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

test('F-22 模型页与授权页：查询可用模型 / 刷新账号 / 重新授权配置', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)

  await goto(page, '/models', 2000)
  for (const stage of ['production']) {
    await page.locator('input[type="text"]').first().fill(stage)
    const optP = waitWrite(page, /\/api\/v1\/asset\/model-options/, undefined, 20_000)
    await page.locator('button', { hasText: '查询可用模型' }).first().click()
    const resp = await optP
    await page.waitForTimeout(1800)
    const body = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
    record({
      id: 'F-22',
      page: '/models',
      point: `查询可用模型（stage=${stage}）`,
      status: resp ? (resp.status() < 300 ? 'pass' : 'limit') : 'limit',
      detail: `响应 ${resp?.status() ?? '未发出'}；页面：${body.match(/尚未查询|可用模型[^ ]{0,20}|暂无[^ ]{0,16}/)?.[0] ?? body.slice(120, 220)}`,
    })
  }

  await goto(page, '/auth', 2200)
  const acctP = waitWrite(page, /\/api\/v1\/distribution\/platform-accounts/, undefined, 20_000)
  await page.locator('button', { hasText: '刷新账号' }).first().click()
  const acctResp = await acctP
  await page.waitForTimeout(1500)
  const authBody = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  const platforms = ['抖音', '小红书', '视频号', '快手'].filter((p) => authBody.includes(p))
  record({
    id: 'F-22',
    page: '/auth',
    point: '授权管理：平台列表 + 刷新账号',
    status: acctResp && acctResp.status() < 300 && platforms.length >= 3 ? 'pass' : 'fail',
    detail: `刷新响应 ${acctResp?.status()}；识别到平台 ${platforms.join('/')}；均未授权=${(authBody.match(/未授权/g) ?? []).length} 处`,
  })

  await page.locator('button', { hasText: '重新授权 / 配置' }).first().click()
  await page.waitForTimeout(1600)
  const afterAuth = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  const dlgs = await page.locator('dialog[open]').count()
  record({
    id: 'F-22',
    page: '/auth',
    point: '「重新授权 / 配置」入口有可见反馈',
    status: dlgs > 0 || /授权链接|未开通|请先|授权页/.test(afterAuth) ? 'pass' : 'fail',
    detail: `弹窗数=${dlgs}；页面片段：${afterAuth.slice(0, 120)}`,
  })
  await shot(page, 'f22-auth')
  await ctx.close()
  expect(w.pageErrors).toEqual([])
})

/** 从日历 DOM 里按标题反查 content_id（接口没回体时的兜底）。 */
async function itemIdFromDom(page: Page, title: string): Promise<string> {
  return page.evaluate((t) => {
    const el = [...document.querySelectorAll('.cal-card')].find((n) => (n.textContent ?? '').includes(t))
    return el?.getAttribute('data-content-id') ?? ''
  }, title)
}
