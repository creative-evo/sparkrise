import {expect,type Page} from '@playwright/test'
export async function menu(page:Page,path:string){
  const nav=page.getByRole('navigation',{name:/^(主导航|管理导航)$/})
  await nav.locator('a[href="'+path+'"]').click()
  await expect(page).toHaveURL(u=>u.pathname===path&&!u.searchParams.has('denied'))
}
