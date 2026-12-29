import {expect,type Page} from '@playwright/test'
import {homeEntries} from '../manifests/controls'
import {menu} from '../components/shell'

export async function controls(page:Page,id:string,log:string[]){
  const btn=(name:string)=>page.getByRole('button',{name,exact:true})
  const text=(s:string)=>page.getByText(s,{exact:true})
  const click=async(name:string)=>{
    await btn(name).click()
    log.push(name)
  }
  const refresh=async(name:string,path:string)=>{
    const [r]=await Promise.all([page.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/'+path),{timeout:5000}),click(name)])
    expect(r.status()).toBe(200)
  }
  const tab=async(name:string)=>{
    const t=page.getByRole('tab',{name,exact:true})
    await t.click()
    await expect(t).toHaveAttribute('aria-selected','true')
    log.push(name)
  }
  const open=async(name:string)=>{
    await click(name)
    const modal=page.getByRole('dialog').last()
    await expect(modal).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(modal).toBeHidden()
    log.push('Esc')
  }
  const go=async(name:string,to:string)=>{
    await text(name).click()
    await expect(page).toHaveURL(u=>u.pathname===to)
    log.push(name)
  }
  const select=async(index:number)=>{
    const field=page.locator('select:visible').nth(index)
    const original=await field.inputValue()
    const options=await field.locator('option:not(:disabled)').evaluateAll(nodes=>nodes.map(n=>(n as HTMLOptionElement).value))
    const other=options.find(v=>v!==original)
    expect(other).toBeDefined()
    await field.selectOption(other!)
    await expect(field).toHaveValue(other!)
    await field.selectOption(original)
    await expect(field).toHaveValue(original)
    log.push('切换并还原选项'+index)
  }
  const fill=async(selector:string)=>{
    const field=page.locator(selector).first()
    await field.fill('W2-ui')
    await expect(field).toHaveValue('W2-ui')
    await field.clear()
    log.push('输入并清空')
  }
  switch(id){
    case 'P-001':
      for(const [label,button,path,heading] of homeEntries){
        const tab=page.getByRole('tab',{name:label})
        await tab.click()
        await expect(tab).toHaveAttribute('aria-selected','true')
        await click(button)
        await expect(page).toHaveURL(u=>u.pathname===path)
        await expect(page.getByRole('heading',{name:heading,exact:true})).toBeVisible()
        await menu(page,'/home')
        log.push('返回首页')
      }
      break
    case 'P-002':await open('新建素材库');break
    case 'P-003':
      await tab('素材详情')
      await tab('品牌档案')
      await expect(page.locator('.inspector-sticky')).toContainText('品牌')
      break
    case 'P-004':{
      const grid=page.locator('.asset-grid button.asset')
      await expect(page.locator('.asset-stats .sv')).toHaveText(['3','2','0','1'])
      await click('列表视图')
      await expect(page.locator('.asset-grid')).toHaveClass(/list-mode/)
      await click('网格视图')
      await expect(page.locator('.asset-grid')).not.toHaveClass(/list-mode/)
      await page.getByLabel('按解析状态筛选').selectOption('ready')
      await expect(grid).toHaveCount(2)
      await page.getByLabel('搜索素材').fill('probeA.png')
      await expect(grid).toHaveCount(1)
      await grid.click()
      await expect(page.locator('.inspector-sticky')).toContainText('probeA.png')
      await click('清空搜索')
      await page.getByLabel('按解析状态筛选').selectOption('')
      await expect(grid).toHaveCount(3)
      log.push('状态、搜索、详情、还原')
      break
    }
    case 'P-005':await open('新建知识');break
    case 'P-006':await open('新建数字人');break
    case 'P-007':await refresh('查询可用模型','model-options');break
    case 'P-008':
      await Promise.all([
        page.waitForEvent('requestfailed',{predicate:r=>r.method()==='PATCH'&&new URL(r.url()).pathname==='/api/v1/plan/plans',timeout:4000}),
        click('6 视图')
      ])
      log.push('自动保存被拦截')
      await open('新增条目')
      break
    case 'P-009':
      await click('新建修订')
      await expect(page.getByText(/提交后才成为新版本/)).toBeVisible()
      break
    case 'P-010':
      await click('AI + 实拍混剪')
      await click('16:9')
      await click('纯 AI 全生成')
      await click('9:16')
      await expect(page.locator('body')).toContainText('生成配置')
      break
    case 'P-011':await refresh('刷新','runs/run1');break
    case 'P-012':await select(0);await refresh('刷新','generation-tasks');break
    case 'P-013':await go('返回生成','/generate');break
    case 'P-014':await page.getByRole('link',{name:'授权管理',exact:true}).click()
      await expect(page).toHaveURL(u=>u.pathname==='/auth')
      log.push('授权管理')
      ;break
    case 'P-015':await refresh('刷新账号','platform-accounts');break
    case 'P-016':await open('手动导入数据');break
    case 'P-017':await refresh('刷新','reports/report1');break
    case 'P-018':
      await tab('粘贴文案')
      await expect(page.locator('textarea:visible').first()).toBeVisible()
      await tab('爆款链接')
      await expect(page.getByLabel('爆款链接',{exact:true})).toBeVisible()
      break
    case 'P-019':await go('查看仿写结果','/viral/result');break
    case 'P-020':await go('返回分析报告','/viral/report');break
    case 'P-021':
      await text('点数').click()
      await text('账号').click()
      await expect(page.getByRole('dialog')).toBeVisible()
      log.push('点数、账号')
      break
    case 'P-022':await fill('input:visible');await go('立即注册','/register');break
    case 'P-023':await open('+ 新建品牌');break
    case 'P-024':await go('登录','/login');break
    case 'P-025':
      await expect(page.locator('body')).toContainText('新链接')
      await expect(page.locator('button:visible')).toHaveCount(0)
      log.push('缺少凭证时无领取入口')
      break
    case 'P-026':await fill('input:visible');break
    case 'P-027':
      await expect(page.locator('body')).toContainText('W2 对话')
      await go('回主页','/home')
      break
    case 'P-028':{
      const toggles=btn('显示口令')
      await expect(toggles).toHaveCount(2)
      await toggles.first().click()
      await expect(page.locator('input[type=password]')).toHaveCount(1)
      await btn('隐藏口令').click()
      await expect(page.locator('input[type=password]')).toHaveCount(2)
      log.push('显示与隐藏口令')
      break
    }
    case 'AD-001':
      await expect(text('OIDC 登录未配置')).toBeVisible()
      await click('重新检查配置')
      await expect(text('OIDC 登录未配置')).toBeVisible()
      break
    case 'AD-002':await select(0);await refresh('刷新','tenants');break
    case 'AD-003':await select(0);await refresh('刷新','policy-versions');break
    case 'AD-004':
      for(const label of ['充值订单','现金账','点数账']){
        await text(label).click()
        log.push(label)
      }
      await expect(btn('查询')).toBeVisible()
      break
    case 'AD-005':
      for(const label of ['我发起的','待我审批','全部可见']){
        await text(label).click()
        log.push(label)
      }
      await refresh('刷新','operations')
      break
    case 'AD-006':await refresh('刷新','operators');break
    case 'AD-007':await select(0);await refresh('查询','audit-events');break
    case 'AD-008':
      await refresh('刷新','runtime-summary')
      await expect(page.locator('[aria-labelledby=rt-counters] dd').first()).toHaveText('0')
      await expect(page.locator('#rt-alerts')).toBeVisible()
      await expect(page.locator('#rt-ops')).toBeVisible()
      break
    default:
      if(!/^AD-0(09|1[0-3])$/.test(id))throw Error('unmapped')
      await refresh('刷新目录','configuration-catalog')
  }
  expect(log.length).toBeGreaterThan(0)
}
