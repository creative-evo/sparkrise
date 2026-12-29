import { expect, test } from '@playwright/test'

import { BASE, PASSWORD, flush, flushTo, loginState, pageFor, record, shot, watch } from '../fixtures/audit'

/**
 * 线上全站路由巡检（47.117.60.42）：把 27 条客户侧路由 + 别名/公开页/404 全打开一遍。
 *
 * 断言的基准是「当前线上真实页面」，不是历史文案：逐条给出最小文本长度、
 * 必须出现的关键区块、不能出现的 JS 错误与 5xx。
 * 素材库/规划/生产等有数据的页面额外核对关键控件是否真的渲染出来了（页面兜底成空壳会挂）。
 */
test.setTimeout(300_000)

let STATE: Awaited<ReturnType<typeof loginState>>

test.beforeAll(async ({ browser }) => {
  flushTo('audit-routes.json')
  STATE = await loginState(browser)
})
test.afterAll(() => flush('audit-routes.json'))

interface RouteCase {
  path: string
  /** 页面正文最小长度：低于它说明页面只剩壳/空白 */
  min: number
  /** 必须出现的页面特征（当前线上文案） */
  must: string[]
  /** 必须在场的控件文案（按钮/链接），空数组表示不查 */
  controls?: string[]
}

const ROUTES: RouteCase[] = [
  { path: '/brands', min: 260, must: ['品牌项目管理', '新建品牌'], controls: ['+ 新建品牌'] },
  { path: '/home', min: 400, must: ['一句话，生成一支品牌大片', '全部工具'], controls: ['创作视频', '营销规划', '爆款仿写'] },
  { path: '/assets', min: 300, must: ['品牌素材背景库', '回收站'], controls: ['批量上传素材', '多级标签', '网格视图', '列表视图'] },
  { path: '/plan', min: 420, must: ['营销策略与内容规划 Agent', '营销目标'], controls: ['生成提示词脚本', '导出 Word / Excel', '生成内容日历', '+ 新建计划'] },
  { path: '/generate', min: 300, must: ['内容生产引擎', '生成配置', '选择内容条目'], controls: ['提交生成任务', '返回规划'] },
  { path: '/edit', min: 200, must: ['内容自定义编辑', '选择要编辑的成片'], controls: ['返回生成'] },
  { path: '/publish', min: 320, must: ['内容分发', '选择发布内容'], controls: ['导出全部素材', '刷新账号'] },
  { path: '/data', min: 300, must: ['数据回流与 AI 分析迭代 Agent'], controls: ['手动导入数据', '同步数据'] },
  { path: '/viral', min: 240, must: ['爆款仿写 Agent', '导入爆款'], controls: ['发现爆款', '粘贴文案', '开始仿写'] },
  { path: '/libraries', min: 150, must: ['库列表'], controls: ['新建素材库'] },
  { path: '/knowledge', min: 120, must: ['知识库'], controls: ['新建知识'] },
  { path: '/avatars', min: 120, must: ['数字人'], controls: ['新建数字人'] },
  { path: '/models', min: 240, must: ['可用模型', '模型准入策略'], controls: ['查询可用模型'] },
  { path: '/script', min: 100, must: ['缺少 content_id，无法打开脚本'] },
  { path: '/preview', min: 100, must: ['任务观测', '缺少 task_id'] },
  { path: '/products', min: 200, must: ['成品', '筛选'], controls: ['刷新'] },
  { path: '/auth', min: 240, must: ['授权管理', '授权状态：'], controls: ['刷新账号'] },
  { path: '/report', min: 100, must: ['报告地址不完整'] },
  { path: '/viral/report', min: 100, must: ['缺少 viral_id，无法打开爆款报告'] },
  { path: '/viral/result', min: 100, must: ['缺少 viral_id，无法打开仿写结果'] },
  { path: '/settings', min: 200, must: ['账号', '退出登录'] },
  { path: '/agent', min: 180, must: ['我的会话', '新建会话'] },
  { path: '/brand', min: 300, must: ['品牌素材背景库'] },
  { path: '/invite', min: 40, must: ['领取团队邀请'] },
  { path: '/not-a-real-route-for-audit', min: 40, must: ['页面不存在', '404'], },
]

test('F-01 全路由巡检：渲染内容 / 关键控件 / 无 JS 错误 / 无 5xx', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  const failures: string[] = []

  for (const rc of ROUTES) {
    await page.goto(`${BASE}${rc.path}`, { waitUntil: 'domcontentloaded', timeout: 30_000 }).catch((e) => {
      failures.push(`${rc.path} 打开失败：${String(e.message).slice(0, 80)}`)
    })
    await page.waitForTimeout(1800)
    const text = (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ')
    const missing = rc.must.filter((m) => !text.includes(m))
    const missingControls: string[] = []
    const controls: string[] = []
    for (const c of rc.controls ?? []) {
      // 图标按钮没有可见文案，只有 aria-label / title（如网格视图切换），两种都要认
      const byText = await page.locator('button, a').filter({ hasText: c }).count()
      const byLabel = await page.locator(`button[aria-label="${c}"], button[title="${c}"]`).count()
      const n = Math.max(byText, byLabel)
      controls.push(`${c}×${n}`)
      if (n === 0) missingControls.push(c)
    }
    const ok = text.length >= rc.min && missing.length === 0 && missingControls.length === 0
    record({
      id: 'F-01',
      page: rc.path,
      point: '页面渲染 + 关键区块 + 关键控件',
      status: ok ? 'pass' : 'fail',
      detail: `len=${text.length}(≥${rc.min}) 缺区块=[${missing.join(',')}] 缺控件=[${missingControls.join(',')}] 控件计数=[${controls.join(' ')}]`,
    })
    if (!ok) failures.push(`${rc.path}: len=${text.length} 缺区块[${missing.join(',')}] 缺控件[${missingControls.join(',')}]`)
  }

  await shot(page, 'f01-last-route-404')
  // 已知限制：点数/定价未开通时 points-quotes 直接 503（后端 SERVER_ACTION_POINTS 为空），
  // 页面已如实上屏「该动作暂未开放（定价…）」，不算缺陷。
  const knownLimit5xx = w.api5xx.filter((l) => /points-quotes/.test(l))
  const real5xx = w.api5xx.filter((l) => !/points-quotes/.test(l))
  if (knownLimit5xx.length) {
    record({ id: 'F-01c', page: '全站', point: '定价/点数未开通（503 已知限制）', status: 'limit', detail: knownLimit5xx.join(' , ') })
  }
  record({
    id: 'F-01b',
    page: '全站',
    point: '运行期错误（pageerror / console error / 5xx）',
    status: w.pageErrors.length === 0 && w.consoleErrors.length === 0 && real5xx.length === 0 ? 'pass' : 'fail',
    detail: `pageerror=${JSON.stringify(w.pageErrors)} console=${JSON.stringify(w.consoleErrors)} 5xx=${JSON.stringify(w.api5xx)}`,
  })
  await ctx.close()

  expect(failures, `路由巡检失败项：\n${failures.join('\n')}`).toEqual([])
  expect(w.pageErrors, 'JS 页面错误').toEqual([])
  expect(w.consoleErrors, '控制台错误').toEqual([])
  expect(real5xx, '5xx 响应').toEqual([])
})

test('F-02 未登录守卫：受保护路由一律跳登录页', async ({ browser }) => {
  const ctx = await browser.newContext({ ignoreHTTPSErrors: true })
  const page = await ctx.newPage()
  const w = watch(page)
  const results: string[] = []
  for (const path of ['/brands', '/assets', '/plan', '/generate', '/data']) {
    await page.goto(`${BASE}${path}`, { waitUntil: 'domcontentloaded', timeout: 30_000 })
    await page.waitForTimeout(1400)
    const url = page.url()
    const hasForm = (await page.locator('#account-name').count()) > 0 && (await page.locator('#password').count()) > 0
    const guarded = url.includes('/login') && hasForm
    results.push(`${path}→${url.replace(BASE, '')}`)
    record({
      id: 'F-02',
      page: path,
      point: '未登录访问受保护路由',
      status: guarded ? 'pass' : 'fail',
      detail: `落地 ${url.replace(BASE, '')}，登录表单存在=${hasForm}`,
    })
  }
  // 未登录首屏是 visitor 形态的工作台首页，右上角给 登录/注册
  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)
  const homeText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  const visitorOk = /登录/.test(homeText) && /注册/.test(homeText) && homeText.length > 200
  record({
    id: 'F-02',
    page: '/',
    point: '未登录首页（visitor 形态）',
    status: visitorOk ? 'pass' : 'fail',
    detail: `len=${homeText.length}，含登录/注册入口=${visitorOk}`,
  })
  await ctx.close()
  expect(w.pageErrors).toEqual([])
  expect(visitorOk).toBe(true)
})

test('F-03 公开页：登录 / 注册 / 邀请（无凭证）/ 404', async ({ browser }) => {
  const ctx = await browser.newContext({ ignoreHTTPSErrors: true })
  const page = await ctx.newPage()
  const w = watch(page)

  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(800)
  const loginForm = (await page.locator('#account-name').count()) > 0 && (await page.locator('#password').count()) > 0
  record({ id: 'F-03', page: '/login', point: '登录表单', status: loginForm ? 'pass' : 'fail', detail: `账号框/口令框存在=${loginForm}` })

  await page.goto(`${BASE}/register`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(900)
  const regText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  const regOk = (await page.locator('#register-password').count()) > 0
  record({ id: 'F-03', page: '/register', point: '自助注册表单', status: regOk ? 'pass' : 'fail', detail: `口令框存在=${regOk}；页面含「注册」=${regText.includes('注册')}` })

  await page.goto(`${BASE}/invite`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(800)
  const invText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  const invOk = invText.includes('领取团队邀请') && invText.includes('没有邀请凭证')
  record({ id: 'F-03', page: '/invite', point: '邀请页（无凭证时的兜底提示）', status: invOk ? 'pass' : 'fail', detail: `仅 ${invText.length} 字，含「没有邀请凭证」=${invOk}` })

  await page.goto(`${BASE}/definitely-not-exist-xyz`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(800)
  const nfText = (await page.locator('body').innerText()).replace(/\s+/g, ' ')
  const nfOk = nfText.includes('页面不存在') && nfText.includes('/definitely-not-exist-xyz')
  record({ id: 'F-03', page: '/definitely-not-exist-xyz', point: '404 兜底（不静默跳首页）', status: nfOk ? 'pass' : 'fail', detail: `含 404 文案与原始路径=${nfOk}` })

  await ctx.close()
  expect(w.pageErrors).toEqual([])
  expect([loginForm, regOk, invOk, nfOk]).toEqual([true, true, true, true])
})

test('F-04 左侧导航 9 项逐一点击可达', async ({ browser }) => {
  const { ctx, page, w } = await pageFor(browser, STATE)
  await page.goto(`${BASE}/brands`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)

  const NAV: Array<[string, string]> = [
    ['品牌', '/brands'],
    ['首页', '/home'],
    ['素材库', '/assets'],
    ['规划', '/plan'],
    ['生产', '/generate'],
    ['剪辑', '/edit'],
    ['分发', '/publish'],
    ['数据', '/data'],
    ['爆款', '/viral'],
  ]
  const failures: string[] = []
  for (const [label, path] of NAV) {
    await page.locator('nav a, .rail a, a', { hasText: new RegExp(`^\\s*${label}\\s*$`) }).first().click({ timeout: 8000 }).catch(() => undefined)
    await page.waitForTimeout(1200)
    const url = page.url().replace(BASE, '')
    const ok = url.startsWith(path)
    record({ id: 'F-04', page: label, point: '导航点击跳转', status: ok ? 'pass' : 'fail', detail: `点击「${label}」→ ${url}（期望 ${path}）` })
    if (!ok) failures.push(`${label}→${url}`)
  }
  await ctx.close()
  expect(failures).toEqual([])
  expect(w.pageErrors).toEqual([])
})

test('F-05 设置页：打开/关闭、账号与点数页签、退出登录', async ({ browser }) => {
  const ctx = await browser.newContext({ ignoreHTTPSErrors: true })
  const page = await ctx.newPage()
  const w = watch(page)

  // 独立上下文里现登录一次（顺便验证登录链路本身）
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(700)
  await page.locator('#account-name').fill('e2e_full_01')
  await page.locator('#password').fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(2600)
  const landed = page.url().replace(BASE, '')
  record({ id: 'F-05', page: '/login', point: '账号登录（默认落 /brands）', status: landed.startsWith('/brands') ? 'pass' : 'fail', detail: `登录后落地 ${landed}` })

  await page.goto(`${BASE}/settings`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(2000)
  const dlg = page.locator('dialog[open]').first()
  const dlgText = ((await dlg.innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
  const accountOk = dlgText.includes('租户') && dlgText.includes('素材库') && dlgText.includes('能力项')
  record({ id: 'F-05', page: '/settings', point: '设置弹窗（账号维度信息）', status: accountOk ? 'pass' : 'fail', detail: `文本 ${dlgText.length} 字，含租户/素材库/能力项=${accountOk}` })

  await dlg.locator('button', { hasText: '点数' }).first().click().catch(() => undefined)
  await page.waitForTimeout(1200)
  const pointsText = ((await page.locator('dialog[open]').first().innerText().catch(() => '')) || '').replace(/\s+/g, ' ')
  const pointsOk = /点数|余额|积分/.test(pointsText)
  record({ id: 'F-05', page: '/settings', point: '点数页签', status: pointsOk ? 'pass' : 'fail', detail: `文本：${pointsText.slice(0, 120)}` })
  await shot(page, 'f05-settings-points')

  // 退出登录：必须在「账号」页签上（点数页签不渲染这个按钮）
  await page.locator('dialog[open] button', { hasText: '账号' }).first().click({ timeout: 8000 }).catch(() => undefined)
  await page.waitForTimeout(900)
  await page.locator('dialog[open] button', { hasText: '退出登录' }).first().click({ timeout: 8000 })
  await page.waitForTimeout(2500)
  const afterLogout = page.url().replace(BASE, '')
  await page.goto(`${BASE}/brands`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)
  const backToLogin = page.url().includes('/login')
  record({
    id: 'F-05',
    page: '/settings',
    point: '退出登录',
    status: afterLogout.includes('/login') && backToLogin ? 'pass' : 'fail',
    detail: `退出后 URL=${afterLogout}；再访问 /brands → ${page.url().replace(BASE, '')}`,
  })

  await ctx.close()
  expect(w.pageErrors).toEqual([])
})
