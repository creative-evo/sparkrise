import test from 'node:test'
import assert from 'node:assert/strict'
import {passed} from '../reporters/coverage.mjs'
const row={actions:['act-open','act-menu','act-menu','act-query'],id:'UI16',retry:0,status:'passed',steps:['W1-scope','W1-summary','W1-audit']}
test('complete step evidence',()=>assert.ok(passed([row],'UI16')))
for(const [name,rows] of Object.entries({noClicks:[{...row,actions:[]}],empty:[],duplicate:[row,row],missing:[{...row,steps:['W1-scope']}],
  skipped:[{...row,status:'skipped'}],retry:[{...row,retry:1}],wrongCase:[{...row,id:'UI02'}]}))
  test('reject '+name,()=>assert.equal(passed(rows,'UI16'),false))
