import { mkdirSync,writeFileSync,unlinkSync } from 'node:fs'
import { resolve } from 'node:path'
import { args,plan,launch } from './preflight.mjs'
import { assert,digest,work,validate } from './policy.mjs'
import { start } from '../checks/sample.mjs'
import { report } from '../reporters/coverage.mjs'

const lock=resolve(work,'active.lock')
let acquired=false,local,batch
try{
  batch=args()
  const b=plan(batch)
  if(batch==='G1-pilot')assert(process.env.SR_W1_CUSTOMER && process.env.SR_W1_CONSOLE,'MISSING_SESSIONS')
  const hash=digest()
  mkdirSync(resolve(work,'temp'),{recursive:true})
  writeFileSync(lock,batch,{flag:'wx'})
  acquired=true
  const dir=resolve(work,batch,Date.now().toString())
  mkdirSync(dir,{recursive:true})
  await launch(b,true,dir)
  if(batch==='LOCAL-sample')local=await start()
  const authorized=local?.batch??plan(batch)
  assert(digest()===hash && (local||JSON.stringify(authorized)===JSON.stringify(b)),'DRIFT')
  writeFileSync(resolve(dir,'run.json'),JSON.stringify({batch,hash,build:b.build,start:Date.now()}))
  console.log(batch,dir)
  try{await launch(validate(authorized),false,dir)}
  finally{report(dir,batch)}
}catch(e){
  console.error(batch==='LOCAL-sample'?e.message:'BATCH_BLOCKED_OR_FAILED')
  process.exitCode=1
}finally{
  local?.close()
  if(acquired)unlinkSync(lock)
}
