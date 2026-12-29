import { createHash } from 'node:crypto'
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { resolve } from 'node:path'

export const root = fileURLToPath(new URL('../', import.meta.url))
export const work = resolve(root, '../../tmp/pw-w1')
export const pilot = ['UI01','UI02','UI16']
// 允许批准单显式携带 cases（仍须是已知 pilot 键的子集）；缺省保持旧 3 键。
export function casesOf(b){ return Array.isArray(b?.cases) && b.cases.length ? b.cases : pilot }
export const assert = (value, code) => { if (!value) throw new Error(code) }

export function digest() {
  const h = createHash('sha256')
  for (const file of readdirSync(root,{recursive:true}).sort()) {
    if (/\.(ts|mjs)$/.test(file)) h.update(file.replaceAll('\\','/')).update(readFileSync(resolve(root,file)))
  }
  return h.update(readFileSync(resolve(root,'../package-lock.json'))).digest('hex')
}

export function validate(b, now=Date.now()) {
  assert(b && ['LOCAL-sample','G1-pilot'].includes(b.batch), 'BAD_BATCH')
  const local = b.batch === 'LOCAL-sample'
  assert(Number.isSafeInteger(b.expires) && now < b.expires && b.expires-now <= 3600000,'WINDOW')
  assert(b.customer !== b.console && b.cost === 0 && b.maxActions === 30, 'LIMIT')
  assert(Array.isArray(b.cases) && b.cases.length>0 && b.cases.every(c=>pilot.includes(c)) && new Set(b.cases).size===b.cases.length, 'CASE_SET')
  for (const key of ['customer','console']) {
    const u = new URL(b[key])
    assert(b[key]===u.origin && (local ? u.hostname==='127.0.0.1' && u.protocol==='http:' && u.port :
      u.protocol==='https:' && u.hostname.split('.').includes('g1')), 'ORIGIN')
  }
  for (const k of ['account','operator','tenant','library','workspace','target','other','failed','build']) {
    assert(typeof b[k]==='string' && /^[a-zA-Z0-9_-]{1,96}$/.test(b[k]), 'BAD_REFERENCE')
  }
  assert(new Set([b.target,b.other,b.failed]).size===3,'OBJECTS')
  return b
}

export function grant() {
  // Provisioned outside the checkout by the G1 owner. Never infer a target from old configs.
  assert(/^[a-f0-9]{64}$/.test(process.env.SR_G1_APPROVED_SHA256??''),'NO_APPROVAL')
  const raw=readFileSync('D:/secrets/sparkrise/g1-pilot.json')
  assert(createHash('sha256').update(raw).digest('hex')===process.env.SR_G1_APPROVED_SHA256,'APPROVAL')
  const b=validate(JSON.parse(raw))
  assert(b.batch==='G1-pilot' && b.scriptHash===digest() && b.isolated===true,'UNAPPROVED')
  return b
}

export function allowed(b, realm, method, url, now=Date.now()) {
  if(method!=='GET'||now>=b.expires || !['customer','console'].includes(realm)) return false
  const u=new URL(url)
  if(u.origin!==b[realm]||u.username||u.password) return false
  for(const [param,key] of [['tenant_id','tenant'],['workspace_id','workspace'],['library_id','library']]){
    if(u.searchParams.getAll(param).some(id=>id!==b[key]))return false
  }
  const p=u.pathname
  if(/^\/assets\/[\w.-]+\.(js|css|woff2?|png|svg)$/.test(p)) return true
  if(realm==='console' && p==='/admin-api/v1/configurations/account.runtime_guard')
    return u.search==='?scope=platform'
  if(realm==='console') return ['/audit','/runtime','/admin-api/v1/sessions/current',
    '/admin-api/v1/runtime-summary','/admin-api/v1/audit-events'].includes(p)
  return ['/home','/assets','/plan','/viral','/generate',
    '/api/v1/account/sessions/current','/api/v1/account/context','/api/v1/account/notifications',
    '/api/v1/account/points-accounts','/api/v1/account/workspaces','/api/v1/account/tenants',
    '/api/v1/asset/libraries','/api/v1/asset/brands','/api/v1/asset/business-nodes',
    '/api/v1/asset/categories','/api/v1/asset/avatars','/api/v1/asset/assets',
    '/api/v1/asset/model-options','/api/v1/asset/custom-fields','/api/v1/asset/recycle-bin',
    '/api/v1/plan/plans','/api/v1/plan/content-items','/api/v1/insight/metric-observations',
    '/api/v1/viral/viral-items','/api/v1/production/generation-tasks',
    ...[b.target,b.other,b.failed].flatMap(id=>['/api/v1/asset/assets/'+id,'/api/v1/asset/assets/'+id+'/versions'])].includes(p)
}
