import {test,expect} from '../fixtures/session'
import {response} from '../assertions/network'
import {menu} from '../components/shell'
import {regions} from '../manifests/controls'
test('UI16',async({pilot:{page,check,act}})=>{
  await test.step('W1-summary',async()=>{
    const [data]=await Promise.all([response(page,'/admin-api/v1/runtime-summary'),act('menu',()=>menu(page,'/runtime'))])
    expect(data.items).toHaveLength(1)
    const summary=data.items[0]
    expect(summary.scope).toBe('platform')
    const observed=Date.parse(summary.observed_at)
    expect(Number.isFinite(observed)).toBe(true)
    const stamp=new Date(observed).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})
    await expect(page.locator('.sr-toolbar')).toContainText(stamp)
    for(const name of regions)await expect(page.getByRole('region',{name,exact:true})).toBeVisible()
    const counters=page.locator('[aria-labelledby="rt-counters"] dd')
    await expect(counters.nth(0)).toHaveText(String(summary.dead_letters_pending))
    await expect(counters.nth(1)).toHaveText(String(summary.operations_expired_unreconciled))
    for(const [id,counts] of [['alerts',summary.alerts_by_severity],['ops',summary.operations_by_status]]){
      for(const [key,n] of Object.entries(counts))
        await expect(page.locator('[aria-labelledby="rt-'+id+'"]')).toContainText(key+'：'+n)
    }
    check()
  })
  await test.step('W1-audit',async()=>{
    await act('menu',()=>menu(page,'/audit'))
    const [events]=await Promise.all([response(page,'/admin-api/v1/audit-events'),
      act('query',()=>page.getByRole('button',{name:'查询',exact:true}).click())])
    const fields=['audit_event_id','time','owner','action','decision','safe_code','trace_id','target_tenant_id','operation_id']
    expect(events.items.every((event:any)=>Object.keys(event).every(k=>fields.includes(k)))).toBe(true)
    if(events.items.length){
      const rows=page.getByRole('table',{name:'审计事件列表'}).locator('tbody tr')
      await expect(rows).toHaveCount(events.items.length)
      await expect(rows.first()).toContainText(events.items[0].action)
    }else await expect(page.getByText('该区间没有审计事件')).toBeVisible()
    await expect(page.getByRole('heading',{name:'审计',exact:true})).toBeVisible()
    await expect(page.getByRole('heading',{name:'查询条件'})).toBeVisible()
    check()
  })
})
