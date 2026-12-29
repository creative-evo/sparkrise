import {test,expect} from '../fixtures/session'
import {menu} from '../components/shell'
import {homeEntries} from '../manifests/controls'

test('UI01',async({pilot:{page,check,act}})=>{
  for(const [i,[label,button,path,title]] of homeEntries.entries()){
    await test.step('W1-'+['video','plan','viral'][i],async()=>{
      await act('menu',()=>menu(page,'/home'))
      await expect(page.getByRole('region',{name:'工作台'})).toBeVisible()
      const tab=page.getByRole('tablist',{name:'首页分区'}).getByRole('tab',{name:label})
      await act('tab',()=>tab.click())
      await expect(tab).toHaveAttribute('aria-selected','true')
      await act('enter',()=>page.getByRole('button',{name:button,exact:true}).click())
      await expect(page).toHaveURL((u:URL)=>u.pathname===path&&!u.searchParams.has('denied'))
      await expect(page.getByRole('heading',{name:title,exact:true})).toBeVisible()
      check()
    })
  }
  await act('menu',()=>menu(page,'/home'))
})
