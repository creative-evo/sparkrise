import {test,expect} from '@playwright/test'
import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {menu} from '../components/shell'
import {controls} from './controls'
import {routes} from '../manifests/routes'

const customer=['','工作台','素材库','品牌素材背景库','品牌素材背景库','知识库','数字人','模型',
'营销策略与内容规划','W2 脚本','内容生产引擎','任务观测','成品','内容自定义编辑','内容分发','授权管理',
'数据回流','报告','爆款仿写','爆款分析报告','仿写结果','设置','登录 SparkRise','品牌项目管理',
'工作台','领取团队邀请','AI 对话','AI 对话','注册 SparkRise']
const admin=['','平台工作人员登录','租户','权益与价格','点数与资金','运维操作','平台工作人员','审计','运行摘要',
  '模型与 Prompt','内容默认值','素材策略','平台集成','站点信息']
const suffix:Record<string,string>={
  'P-009':'?content_id=content1','P-011':'?task_id=task1&run_id=run1&owner=production',
  'P-013':'?task_id=task1','P-017':'?type=content_performance&id=report1',
  'P-019':'?viral_id=viral1','P-020':'?viral_id=viral1'
}
const anonymous=new Set(['P-022','P-024','P-025','P-028','AD-001'])
for(const [id,path] of Object.entries(routes)){
 test(id,async({context,page})=>{
  const consoleRealm=id.startsWith('AD')
  const number=Number(id.split('-')[1])
  const title=(consoleRealm?admin:customer)[number]
  const base='https://127.0.0.1:'+Number(process.env[consoleRealm?'W2_CONSOLE':'W2_CUSTOMER'])
  const url=base+path.replace(':conversationId','conversation1')+(suffix[id]??'')
  const errors:string[]=[], api:string[]=[], actions:string[]=[]
  if(!anonymous.has(id)){
    await context.addCookies([{name:consoleRealm?'__Host-sr_admin':'__Host-sr_customer',
      value:process.env[consoleRealm?'W2_ADMIN':'W2_EDITOR']!,url:base,secure:true,httpOnly:true,sameSite:'Strict'}])
  }
  const blocked:string[]=[]
  await context.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url())
    const quote=!consoleRealm&&req.method()==='POST'&&u.pathname==='/api/v1/account/points-quotes'
    if((req.method()!=='GET'&&!quote)||u.origin!==base||u.username||u.password){
      if(id==='P-008'&&u.origin===base&&req.method()==='PATCH'&&u.pathname==='/api/v1/plan/plans'){
        blocked.push('PATCH '+u.pathname)
        return r.abort()
      }
      errors.push('blocked '+req.method()+' '+u.pathname)
      return r.abort()
    }
    return r.continue()
  })
  await context.routeWebSocket('**/*',s=>{errors.push('socket');return s.close()})
  page.on('pageerror',()=>errors.push('js'))
  page.on('response',res=>{
    const p=new URL(res.url()).pathname
    if(/^\/(api|admin-api|public)\//.test(p))api.push(res.status()+' '+p)
    if(id==='AD-001'&&res.status()===503&&p==='/admin-api/v1/auth/oidc/start')return
    if(res.status()>=400 && !(anonymous.has(id)&&res.status()===401&&p.endsWith('/sessions/current')))errors.push(res.status()+' '+p)
  })
  const record={id,history:false,viaMenu:false,blocked,touched:[] as number[],errors,api,actions,path:'',headings:[] as string[],controls:[] as string[],notices:[] as string[],verified:false}
  try{
    const start=anonymous.has(id)?(consoleRealm?'/runtime':path==='/'?'/login':'/'):
      consoleRealm?(path==='/runtime'?'/tenants':'/runtime'):(path==='/home'?'/assets':'/home')
    await page.goto(base+start,{waitUntil:'networkidle'})
    const previous=page.url()
    if(!anonymous.has(id)&&(consoleRealm||['/home','/brands','/assets','/plan','/generate','/edit','/publish','/data','/viral','/agent','/settings'].includes(path))&&!suffix[id]){
      await menu(page,path)
      record.viaMenu=true
    }else await page.goto(url)
    await page.waitForLoadState('networkidle')
    const target=page.url()
    if(target!==previous){
      await page.goBack({waitUntil:'networkidle'})
      await expect(page).toHaveURL(previous)
      await page.goForward({waitUntil:'networkidle'})
      await expect(page).toHaveURL(target)
      record.history=true
    }
    await page.waitForLoadState('networkidle',{timeout:7000})
    await expect(page).toHaveURL(u=>u.pathname===(id==='P-003'?'/assets':new URL(url).pathname))
    await page.reload({waitUntil:'networkidle'})
    if(!anonymous.has(id)){
      expect(api.filter(x=>x===(consoleRealm?'200 /admin-api/v1/sessions/current':'200 /api/v1/account/sessions/current')).length).toBeGreaterThanOrEqual(2)
    }
    record.path=new URL(page.url()).pathname
    record.headings=await page.locator('h1:visible,h2:visible,[role="dialog"]:visible').evaluateAll(els=>els.map(e=>e.textContent?.trim().slice(0,32)??''))
    await page.exposeFunction('w2Touched',(i:number)=>{if(!record.touched.includes(i))record.touched.push(i)})
    record.controls=await page.locator('button:visible,a:visible,input:visible,textarea:visible,select:visible,[role=button]:visible').evaluateAll(els=>els.map((e,i)=>{
      for(const name of ['click','input','change'])e.addEventListener(name,event=>{
        if(event.isTrusted)(window as any).w2Touched(i)
      })
      const tag=e.tagName.toLowerCase()
      const label=e.getAttribute('aria-label')||e.getAttribute('placeholder')||e.getAttribute('title')||e.textContent?.trim().replace(/\s+/g,' ').slice(0,28)||tag
      return (e.matches(':disabled,[aria-disabled=true]')?'!':'')+tag+':'+label
    }))
    record.notices=(await page.locator('body').innerText()).split('\n').filter(t=>/失败|错误|未找到|无权|不存在|暂不可|未就绪|缺少|暂时无法|出错/.test(t)).slice(0,6).map(t=>t.slice(0,42))
    expect(record.path).toBe(id==='P-003'?'/assets':new URL(url).pathname)
    if(id==='P-003')expect(new URL(page.url()).searchParams.get('tab')).toBe('brand')
    if(id==='P-001'||id==='P-024')await expect(page.getByRole('region',{name:'工作台'})).toBeVisible()
    else await expect(page.locator('body')).toContainText(title)
    if(id==='P-025')await expect(page.locator('body')).toContainText('邀请链接')
    else expect(record.controls.length).toBeGreaterThan(0)
    await controls(page,id,actions)
    await page.waitForLoadState('networkidle')
    if(id!=='P-025')expect(record.touched.length).toBeGreaterThan(0)
    if(id==='P-008')expect(blocked).toHaveLength(1)
    if(errors.length)throw Error(errors[0])
    record.verified=true
  }finally{
    writeFileSync(join(process.env.W2_OUTPUT!,id+'.json'),JSON.stringify(record))
  }
 })
}
