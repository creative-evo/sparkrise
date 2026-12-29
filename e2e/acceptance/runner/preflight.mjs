import {mkdirSync} from 'node:fs'
import {spawn} from 'node:child_process'
import {resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {assert,grant,pilot,root,work,validate} from './policy.mjs'
import {sample} from '../checks/sample.mjs'

export function args(list=false) {
  const argv=process.argv.slice(2)
  assert(argv.length===(list?3:2)&&argv[0]==='--batch'&&(!list||argv[2]==='--list'),'ARGUMENTS')
  assert(['G1-pilot','LOCAL-sample'].includes(argv[1]),'UNKNOWN_BATCH')
  return argv[1]
}
export function plan(name){
  if(name==='G1-pilot')return grant()
  assert(name==='LOCAL-sample','UNKNOWN_BATCH')
  return validate({...sample,customer:'http://127.0.0.1:1',console:'http://127.0.0.1:2',expires:Date.now()+60000})
}
export function launch(b,list,dir) {
  const tmp=resolve(work,'temp')
  mkdirSync(tmp,{recursive:true})
  const env={...process.env,SR_W1_PLAN:JSON.stringify(b),SR_W1_DIR:dir,
    TEMP:tmp,TMP:tmp,TMPDIR:tmp,PWTEST_CACHE_DIR:resolve(work,'compile'),DEBUG:'',PWDEBUG:'',PLAYWRIGHT_NO_COPY_PROMPT:'1'}
  if(list||b.batch==='LOCAL-sample') {
    delete env.SR_W1_CUSTOMER
    delete env.SR_W1_CONSOLE
  }
  return new Promise((ok,fail)=>{
    let out=''
    const proc=spawn(process.execPath,[resolve(root,'../node_modules/playwright/cli.js'),
      'test','--config',resolve(root,'playwright.g1.config.ts'),...(list?['--list']:[])],
      {cwd:root,windowsHide:true,env,stdio:['ignore','pipe','pipe']})
    for(const stream of [proc.stdout,proc.stderr])stream.on('data',s=>{out+=s.toString()})
    proc.once('error',fail)
    proc.once('exit',code=>{
      if(code!==0&&b.batch==='LOCAL-sample')console.error(out.slice(-1800))
      if(code!==0)return fail(new Error('PLAYWRIGHT_FAILED'))
      if(list && !out.split(/\r?\n/).includes('W1-LIST '+pilot.join(',')))return fail(new Error('UNEXPECTED_DISCOVERY'))
      ok()
    })
  })
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href){
  try {
    const b=plan(args(true))
    await launch(b,true,work)
    console.log(b.batch,pilot.join(','),'read only; cost=0')
  }catch{console.error('PREFLIGHT_BLOCKED');process.exitCode=1}
}
