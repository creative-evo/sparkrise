import {readFileSync,writeFileSync,readdirSync} from 'node:fs'
import {resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {assert,pilot,work} from '../runner/policy.mjs'
const required={UI01:['scope','video','plan','viral'],UI02:['scope','filter','search','detail','restore'],UI16:['scope','summary','audit']}
const inputs={
  UI01:['open','menu','tab','enter','menu','tab','enter','menu','tab','enter','menu'],
  UI02:['open','menu','filter','search','detail','clear','filter'],
  UI16:['open','menu','menu','query']
}
export function passed(rows,id){
  const found=rows.filter(r=>r.id===id)
  const r=found[0]
  return found.length===1 && r.status==='passed' && r.retry===0 &&
    JSON.stringify(r.actions)===JSON.stringify(inputs[id].map(a=>'act-'+a)) &&
    required[id].every(s=>r.steps?.includes('W1-'+s))
}
export function report(dir,batch){
  const rows=readFileSync(resolve(dir,'cases.jsonl'),'utf8').trim().split('\n').map(x=>JSON.parse(x))
  const meta=JSON.parse(readFileSync(resolve(dir,'run.json'),'utf8'))
  assert(meta.batch===batch,'MISMATCH')
  const missing=pilot.filter(id=>!passed(rows,id))
  const title=batch==='LOCAL-sample'?'本机前端＋合成数据，非 G1':'G1 隔离环境，待独立复核'
  const summary=title+'\n'+pilot.map(id=>id+' '+(passed(rows,id)?'断言通过':'未通过或缺证')).join('\n')
  writeFileSync(resolve(dir,'coverage.md'),summary+'\n')
  writeFileSync(resolve(dir,'gaps.md'),'试点未通过或缺证：'+(missing.join(',')||'无')+'。仅统计三个试点，不折算全站覆盖率。\n')
  writeFileSync(resolve(dir,'cleanup.md'),'W1 只读，禁止业务清理。复核异常记录和未决请求后清理批次临时文件。\n')
  console.log(summary)
  assert(!missing.length&&rows.length===pilot.length,'GATE_FAILED')
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href){
  const [arg,batch]=process.argv.slice(2)
  assert(arg==='--batch'&&['G1-pilot','LOCAL-sample'].includes(batch),'ARGUMENTS')
  const base=resolve(work,batch)
  const latest=readdirSync(base).filter(n=>/^\d{13}$/.test(n)).sort().at(-1)
  assert(latest,'NO_RECORD')
  report(resolve(base,latest),batch)
}
