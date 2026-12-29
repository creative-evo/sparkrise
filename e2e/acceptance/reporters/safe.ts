import {appendFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {pilot} from '../runner/policy.mjs'
import type {Reporter,FullConfig,Suite,TestCase,TestResult} from '@playwright/test/reporter'
export default class SafeReporter implements Reporter {
  onBegin(_config:FullConfig,suite:Suite){
    console.log('W1-LIST '+suite.allTests().map(t=>t.title).sort().join(','))
  }
  onTestEnd(t:TestCase,r:TestResult){
    if(!pilot.includes(t.title))throw Error('UNKNOWN_ID')
    const flatten=(steps:TestResult['steps']):TestResult['steps']=>steps.flatMap(s=>[s,...flatten(s.steps)])
    const steps=flatten(r.steps).filter(s=>s.category==='test.step'&&/^W1-[a-z0-9-]+$/.test(s.title)&&!s.error).map(s=>s.title)
    const actions=flatten(r.steps).filter(s=>s.category==='test.step'&&/^act-[a-z-]+$/.test(s.title)&&!s.error).map(s=>s.title)
    const row={actions,id:t.title,status:r.status,ms:r.duration,retry:r.retry,steps}
    appendFileSync(resolve(process.env.SR_W1_DIR!,'cases.jsonl'),JSON.stringify(row)+'\n')
    if(r.status!=='passed'&&JSON.parse(process.env.SR_W1_PLAN!).batch==='LOCAL-sample')
      console.log(t.title,r.errors.map(e=>e.message?.slice(0,520)))
  }
  onError(e:any){if(JSON.parse(process.env.SR_W1_PLAN!).batch==='LOCAL-sample')console.log(e.message?.slice(0,500))}
}
