import {test,expect} from '../fixtures/session'
import {response} from '../assertions/network'
import {menu} from '../components/shell'
import {assetControls} from '../manifests/controls'

test('UI02',async({pilot:{page,b,check,act}})=>{
  const select=page.getByLabel(assetControls.filter,{exact:true})
  const cards=page.locator('.asset-grid button.asset')
  const all=[b.target,b.other,b.failed]
  async function visible(ids:string[]){
    await expect(cards).toHaveCount(ids.length)
    for(const id of ids)await expect(cards.filter({hasText:id+'.png'})).toHaveCount(1)
    await expect(page.locator('.grid-foot')).toContainText('（'+ids.length+' 个）')
  }
  await test.step('W1-filter',async()=>{
    await act('menu',()=>menu(page,'/assets'))
    await visible(all)
    await expect(page.getByRole('group',{name:'素材状态筛选'}).locator('.sv')).toHaveText(['3','2','0','1'])
    const [result]=await Promise.all([response(page,'/api/v1/asset/assets',u=>u.searchParams.get('status')==='ready'),
      act('filter',()=>select.selectOption({label:'成功'}))])
    expect(result.items.map((a:any)=>a.asset_id).sort()).toEqual([b.target,b.other].sort())
    expect(result.items.every((a:any)=>a.library_id===b.library&&a.status==='ready')).toBe(true)
    await visible([b.target,b.other])
  })
  await test.step('W1-search',async()=>{
    await act('search',()=>page.getByLabel(assetControls.search,{exact:true}).fill(b.target+'.png'))
    await visible([b.target])
  })
  await test.step('W1-detail',async()=>{
    const [detail]=await Promise.all([response(page,'/api/v1/asset/assets/'+b.target),
      act('detail',()=>cards.filter({hasText:b.target+'.png'}).click())])
    expect(detail.asset_id).toBe(b.target)
    expect(detail.library_id).toBe(b.library)
    expect(detail.status).toBe('ready')
    await expect(page.locator('.inspector-sticky').getByText(b.target+'.png',{exact:true})).toBeVisible()
  })
  await test.step('W1-restore',async()=>{
    await act('clear',()=>page.getByRole('button',{name:assetControls.clear}).click())
    await visible([b.target,b.other])
    await act('filter',()=>select.selectOption({label:'全部状态'}))
    await visible(all)
    check()
  })
})
