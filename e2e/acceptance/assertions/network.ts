import type {Page} from '@playwright/test'
export async function response(page:Page,path:string,match:(url:URL)=>boolean=()=>true){
  const r=await page.waitForResponse(r=>{
    const u=new URL(r.url())
    return u.pathname===path && match(u) && r.request().method()==='GET'
  },{timeout:9000})
  if(r.status()!==200)throw Error('READ_FAILED')
  return r.json()
}
