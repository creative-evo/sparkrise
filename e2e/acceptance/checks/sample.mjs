// Local negative/positive harness only. Serve the existing Vue builds without rewriting them.
// Synthetic read-only backend. This can never produce a G1 result.
import http from 'node:http'
import {readFileSync} from 'node:fs'
import {resolve,extname} from 'node:path'
import {root,pilot} from '../runner/policy.mjs'

export const sample = {batch:'LOCAL-sample', account:'sample-editor',operator:'sample-observer',
  workspace:'ws1',tenant:'tenantA',library:'libA',target:'probeA',other:'probeB',failed:'probeC',
  cases:pilot,build:'local-dist',maxActions:30,cost:0}
const list=items=>({items,next_cursor:null})
const rows=[sample.other,sample.target,sample.failed].map(id=>({
  asset_id:id,library_id:'libA',business_node_id:'node1',category_id:null,asset_type:'image',
  file_key:'test/'+id+'.png',sha256_hex:'a'.repeat(64),size_bytes:32,duration_sec:0,
  status:id===sample.failed?'failed':'ready',version:1,uploader:sample.account,rights_status:'cleared',
  tags:[],ai_tags:[],project_tags:[],channels:[],angles_3d:[],degraded:false,commercial:false,
  revision:'1',created_at:'2026-01-01T00:00:00Z',updated_at:'2026-01-01T00:00:00Z'
}))
export function payload(u) {
  const p=u.pathname
  switch(p) {
    case '/api/v1/account/sessions/current':return {authenticated:true,account:{account_id:sample.account,display_name:'样本编辑'}}
    case '/api/v1/account/context':return {tenant_id:sample.tenant,workspace_id:sample.workspace,
      library_id:sample.library,tenant_name:'样本',workspace_name:'样本工作区',permission_version:1,
      credential_version:1,capabilities:['asset_manage','plan_manage','content_edit','brand_profile']}
    case '/admin-api/v1/sessions/current':return {realm:'console',operator:{operator_id:sample.operator,
      display_name:'样本观察员',role_codes:['R'],capabilities:['audit.read','runtime.read'],permission_version:'1'},
      idle_expires_at:new Date(Date.now()+900000).toISOString(),absolute_expires_at:new Date(Date.now()+3600000).toISOString()}
    case '/admin-api/v1/configurations/account.runtime_guard':return {config_key:'account.runtime_guard',scope_kind:'platform',document:null,document_redacted:true}
    case '/admin-api/v1/audit-events':return list([{audit_event_id:'sample-id',time:new Date().toISOString(),
      owner:'account',action:'sample.read',decision:'allow',safe_code:'OK',trace_id:'sample',target_tenant_id:null,operation_id:null}])
    case '/admin-api/v1/runtime-summary':return list([{scope:'platform',alerts_by_severity:{warning:2},
      dead_letters_pending:3,operations_by_status:{unknown:1},operations_expired_unreconciled:0,
      runtime_guard:null,observed_at:new Date().toISOString()}])
    case '/api/v1/asset/assets': return list(rows.filter(a=>!u.searchParams.get('status')||a.status===u.searchParams.get('status')))
    case '/api/v1/asset/libraries':return list([{library_id:'libA',library_name:'样本库',status:'active',revision:'1'}])
    default:return rows.find(a=>p==='/api/v1/asset/assets/'+a.asset_id)??list([])
  }
}
export async function start() {
  const servers=[]
  const batch={...sample,expires:Date.now()+600000}
  for(const [realm,dir] of [['customer','frontend'],['console','admin-frontend']]) {
    const dist=resolve(root,'../../'+dir+'/dist')
    const server=http.createServer((req,res)=>{
      const u=new URL(req.url,'http://127.0.0.1')
      if(req.method!=='GET')return res.writeHead(405).end()
      if(u.pathname.startsWith('/api/')||u.pathname.startsWith('/admin-api/')){
        res.setHeader('Content-Type','application/json')
        return res.end(JSON.stringify(payload(u)))
      }
      const name=/^\/assets\/[\w.-]+\.(js|css|woff2?|png|svg)$/.test(u.pathname)?u.pathname.slice(1):'index.html'
      res.setHeader('Content-Type',({'.html':'text/html; charset=utf-8','.css':'text/css','.js':'text/javascript'})[extname(name)]??'application/octet-stream')
      try{res.end(readFileSync(resolve(dist,name)))}catch{res.writeHead(404).end()}
    })
    await new Promise((ok,fail)=>server.once('error',fail).listen(0,'127.0.0.1',ok))
    servers.push(server)
    batch[realm]='http://127.0.0.1:'+server.address().port
  }
  return {batch,close:()=>servers.forEach(s=>{s.close();s.closeAllConnections()})}
}
