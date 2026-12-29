import {test} from '@playwright/test'

// Count real UI actions before execution; log stable codes, never locator text or user data.
export type Act = <T>(label:string, action:()=>Promise<T>)=>Promise<T>
export function actions(max:number,expires:number):Act {
  let remaining=max
  return (label,action)=>{
    if (--remaining<0 || Date.now()>=expires || !/^[a-z-]+$/.test(label)) throw Error('ACTION_LIMIT')
    return test.step('act-'+label,action)
  }
}
