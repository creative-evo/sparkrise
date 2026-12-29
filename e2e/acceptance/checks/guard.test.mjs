import test from 'node:test'
import assert from 'node:assert/strict'
import {chromium} from '@playwright/test'
import {createServer} from 'node:http'
import {allowed,validate,work} from '../runner/policy.mjs'
import {plan} from '../runner/preflight.mjs'
import {payload} from './sample.mjs'
import {verifyIdentity,installBoundary} from '../fixtures/boundary.mjs'
const b=plan('LOCAL-sample')
test('invalid grants fail closed',()=>{
  for(const bad of [{expires:0},{console:b.customer},{cost:1},{cases:[]},{maxActions:31},
    {customer:'https://prod.invalid'},{batch:'prod'},{other:b.target}])
    assert.throws(()=>validate({...b,...bad}))
  assert.throws(()=>plan('prod'))
})
test('reject wrong identity, tenant, role or library',()=>{
  const s=payload({pathname:'/api/v1/account/sessions/current'})
  const c=payload({pathname:'/api/v1/account/context'})
  verifyIdentity(b,'customer',s,c)
  for(const bad of [{tenant_id:'B'},{workspace_id:'B'},{library_id:'B'},{capabilities:[]}])
    assert.throws(()=>verifyIdentity(b,'customer',s,{...c,...bad}))
  assert.throws(()=>verifyIdentity(b,'customer',{...s,account:{}},c))
  assert.throws(()=>verifyIdentity(b,'console',s))
})
test('only approved reads in the active window',()=>{
  const path=b.customer+'/api/v1/asset/assets/'
  assert.ok(allowed(b,'customer','GET',path+b.target+'/versions'))
  assert.ok(!allowed(b,'customer','GET',path+'stranger'))
  assert.ok(!allowed(b,'customer','GET',path+b.target,b.expires))
  assert.ok(!allowed(b,'customer','GET',path+b.target+'?library_id=libA&library_id=B'))
  assert.ok(!allowed(b,'console','GET',b.console+'/admin-api/v1/configurations/account.runtime_guard?scope=tenant'))
  for(const method of ['POST','PATCH','PUT','DELETE'])assert.ok(!allowed(b,'customer',method,path+b.target))
})
test('Chromium denies writes, cross-origin navigation and redirected reads before target receives them',async()=>{
  const seen=[]
  const server=createServer((req,res)=>{
    seen.push(req.method+' '+req.url)
    if(req.url==='/home')res.writeHead(302,{location:'/forbidden'})
    res.end('ok')
  })
  await new Promise(ok=>server.listen(0,'127.0.0.1',ok))
  let browser
  try{
    process.env.TEMP=process.env.TMP=process.env.TMPDIR=work
    const {mkdirSync}=await import('node:fs')
    mkdirSync(work,{recursive:true})
    browser=await chromium.launch()
    const context=await browser.newContext({serviceWorkers:'block'})
    const blocked=[]
    const customer='http://127.0.0.1:'+server.address().port
    await installBoundary(context,{...b,customer},'customer',code=>blocked.push(code))
    const page=await context.newPage()
    await page.goto(customer+'/assets')
    await page.evaluate(()=>fetch('/api/v1/asset/assets',{method:'POST'}).catch(()=>null))
    await assert.rejects(page.goto(b.console+'/runtime'))
    await assert.rejects(page.goto(customer+'/home'))
    assert.deepEqual(seen,['GET /assets','GET /home'])
    assert.deepEqual(blocked,['DENIED','DENIED','REDIRECT'])
  }finally{await browser?.close();server.close();server.closeAllConnections()}
})
