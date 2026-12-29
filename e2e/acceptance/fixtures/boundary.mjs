import {allowed,assert} from '../runner/policy.mjs'

export function verifyIdentity(b,realm,s,c){
  if(realm==='console'){
    assert(s?.operator?.operator_id===b.operator && ['runtime.read','audit.read'].every(v=>s.operator.capabilities.includes(v)),'OPERATOR')
  }else{
    assert(realm==='customer' && s?.authenticated===true && s.account?.account_id===b.account,'ACCOUNT')
    assert(c?.library_id===b.library && c.tenant_id===b.tenant && c.workspace_id===b.workspace,'SCOPE')
    assert(['asset_manage','content_edit','plan_manage'].every(v=>c.capabilities.includes(v)),'ROLE')
  }
}

// Stop redirects before a browser can follow them. Do not synthesize successful responses.
export async function installBoundary(context,b,realm,note){
  await context.route('**/*',async route=>{
    const req=route.request()
    if(!allowed(b,realm,req.method(),req.url())){
      note('DENIED')
      return route.abort()
    }
    if(req.isNavigationRequest() && req.frame().parentFrame()){
      note('FRAME')
      return route.abort()
    }
    try {
      const result=await route.fetch({maxRedirects:0,maxRetries:0,timeout:9000})
      if(result.status()>=300 && result.status()<400){
        note('REDIRECT')
        return route.abort()
      }
      return route.fulfill({response:result})
    }catch{
      if(!req.frame().page().isClosed())note('FETCH_FAILED')
      await route.abort().catch(()=>{})
    }
  })
  await context.routeWebSocket('**/*',socket=>{note('SOCKET');return socket.close()})
}
