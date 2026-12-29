import {test as base,expect} from '@playwright/test'
import type {Page} from '@playwright/test'
import type {PilotData} from './data'
import {actions,type Act} from './ledger'
import {guard} from './guard'
import {identity} from './scope'
import {validate,grant,assert} from '../runner/policy.mjs'
import {cases} from '../manifests/cases'
import {response} from '../assertions/network'

export {expect}
export const test=base.extend<{pilot:{page:Page,b:PilotData,check:()=>void,act:Act}}>({
  pilot:async({context},use,info)=>{
    const b:PilotData=validate(JSON.parse(process.env.SR_W1_PLAN!))
    const realm=cases[info.title as keyof typeof cases].realm
    const admin=realm==='console'
    if(b.batch==='G1-pilot'){
      assert(JSON.stringify(grant())===JSON.stringify(b),'APPROVAL_CHANGED')
      const cookies=JSON.parse(process.env[admin?'SR_W1_CONSOLE':'SR_W1_CUSTOMER']??'[]')
      assert(cookies.length>0,'LOGIN_REQUIRED')
      await context.addCookies(cookies.map(({name,value}:any)=>({name,value,url:b[realm],httpOnly:true,secure:true,sameSite:'Strict'})))
    }
    const act=actions(b.maxActions,b.expires)
    const check=await guard(context,b,realm)
    const page=await context.newPage()
    await base.step('W1-scope',async()=>{
      const session=response(page,admin?'/admin-api/v1/sessions/current':'/api/v1/account/sessions/current')
      const scope=admin?undefined:response(page,'/api/v1/account/context')
      const [s,c]=await Promise.all([session,scope,act('open',()=>page.goto(b[realm]+(admin?'/audit':'/home')))])
      identity(b,realm,s,c)
      await expect(page.getByRole('navigation',{name:admin?'管理导航':'主导航'})).toBeVisible()
      check()
    })
    await use({page,b,check,act})
    await page.close()
    check()
  }
})
