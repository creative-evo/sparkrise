import type {Reporter,TestCase,TestResult,TestError} from '@playwright/test/reporter'
export default class W2 implements Reporter{
  onTestEnd(t:TestCase,r:TestResult){
    console.log(t.title,r.status,r.duration,r.status==='passed'?'':r.error?.message?.slice(0,300))
  }
  onError(e:TestError){console.log(e.message?.slice(0,160))}
}
