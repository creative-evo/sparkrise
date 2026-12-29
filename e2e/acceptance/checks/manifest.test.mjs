import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync,readdirSync} from 'node:fs'
import {resolve} from 'node:path'
import {root,pilot} from '../runner/policy.mjs'
const read=name=>readFileSync(resolve(root,name),'utf8')
const docs=resolve(root,'../../deliverables')
const doc=n=>read('../../deliverables/'+readdirSync(docs).find(s=>s.startsWith(n+'-')))
const source=read('manifests/sources.ts')
const ids=[...source.matchAll(/(Q\d\d): '([^']+)'/g)].flatMap(m=>m[2].split(' '))
test('467 unique sources and 26 owners agree with 68A and 69A',()=>{
  const originals=doc('68A').split('\n').filter(s=>s.includes('未执行')&&s.startsWith('| ')).map(s=>s.split(' ')[1])
  assert.equal(ids.length,467)
  assert.equal(new Set(ids).size,467)
  assert.deepEqual([...ids].sort(),originals.sort())
  const groups=doc('69A').split('\n').filter(s=>/^\| Q\d\d /.test(s))
  assert.equal(groups.length,26)
  for(const group of groups){
    const cells=group.split('|')
    const expected=cells.slice(2,6).flatMap(x=>x.trim().split('、')).filter(x=>x!=='—')
    const actual=source.match(new RegExp(cells[1].trim().slice(0,3)+": '([^']+)'"))[1].split(' ')
    assert.deepEqual(actual.sort(),expected.sort())
  }
})
test('41 route IDs preserve paths and realms',()=>{
  const actual=[...read('manifests/routes.ts').matchAll(/'((?:AD|P)-\d+)': '([^']+)'/g)].map(m=>m[1]+' '+m[2])
  const expected=[...doc('68A').matchAll(/^\| ((?:AD|P)-\d+ \/\S*) \|/gm)].map(m=>m[1])
  assert.equal(actual.length,41)
  assert.deepEqual(actual.sort(),expected.sort())
})
test('three pilot IDs only, no orphan mappings',()=>{
  const cases=read('manifests/cases.ts')
  assert.deepEqual([...cases.matchAll(/(UI\d+):/g)].map(m=>m[1]),pilot)
  for(const m of cases.matchAll(/ids:\[([^\]]+)\]/g)){
    for(const id of m[1].replaceAll("'","").split(','))assert.ok(ids.includes(id),id)
  }
})
test('original action inventory and section headings still agree',()=>{
  const html=read('../../docs/materials/SparkRise(2).html')
  const names=new Set([...html.matchAll(/data-action="([^"]+)"/g)].map(m=>m[1]))
  const rows=doc('69A').split('\n').filter(s=>s.startsWith('| ACT-'))
  assert.equal(rows.length,107)
  assert.equal(names.size,103)
  assert.deepEqual(new Set(rows.filter(s=>!s.includes('仅处理分支')).map(s=>s.split('|')[2].trim().slice(1,-1))),names)
  assert.equal(doc('69A').split('\n').filter(s=>/^\| V\d\./.test(s)).length,79)
})
test('69D contract keys: 181 ops unique, 157/23/1 realms, match 31 §3 and sources',()=>{
  const keys=doc('69D')
  const rows=keys.split('\n').filter(s=>s.startsWith('| ')&&s.includes('| `'))
  assert.equal(rows.length,181)
  const ops=rows.map(s=>s.split('|')[1].trim())
  assert.equal(new Set(ops).size,181)
  const realms={}
  for(const s of rows){const r=s.split('|')[4].trim();realms[r]=(realms[r]??0)+1}
  assert.deepEqual(realms,{customer:157,console:23,public:1})
  const t31=read('../../deliverables/31-接口DTO与内部事件实施合同.md')
  const sec=t31.split('## 3. 客户、管理与公开接口逐方法清单')[1].split('## 4.')[0]
  const ops31=[...sec.matchAll(/^\| ([A-Z]{2}-\d+_\w+) \|/gm)].map(m=>m[1])
  assert.equal(ops31.length,181)
  assert.deepEqual([...ops].sort(),[...ops31].sort())
  // 每个 op 必须在 68A 来源集内（69A 已分配）
  for(const op of ops)assert.ok(ids.includes(op),op)
})
