import type {BrowserContext} from '@playwright/test'
import {installBoundary} from './boundary.mjs'
export async function guard(context:BrowserContext,b:any,realm:string){
  const issues=new Set<string>()
  const note=(s:string)=>issues.add(s)
  await installBoundary(context,b,realm,note)
  context.on('page',page=>{
    if(context.pages().length>1){note('POPUP');void page.close()}
    page.on('pageerror',e=>{note('PAGE_ERROR');if(b.batch==='LOCAL-sample')console.log(e.message.slice(0,100))})
    page.on('download',d=>{note('DOWNLOAD');void d.cancel()})
    page.on('dialog',d=>{note('DIALOG');void d.dismiss()})
  })
  context.on('response',r=>{
    if(r.status()>=300 && r.status()!==304)note('HTTP')
  })
  return ()=>{if(issues.size)throw Error([...issues].join(','))}
}
