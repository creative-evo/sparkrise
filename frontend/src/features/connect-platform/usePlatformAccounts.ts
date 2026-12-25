/**
 * 平台账号查询（**两个页面共用同一份缓存**）。
 *
 * `/publish` 与 `/auth` 都要账号列表：queryKey 一致，所以两边拿的是同一个
 * 服务端快照，不会出现「发布页说已授权、授权页说未授权」。绑定/撤权后
 * 用 `refetch()` 而不是本地改数组——授权状态是后台异步校验的结果，
 * 前端无权在本地宣布「已授权」。
 */

import { computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type { PlatformAccountView } from '@/shared/api/types'

import { listPlatformAccounts } from './api'
import { accountsByPlatform } from './rules'

export function usePlatformAccounts() {
  const session = useSessionStore()
  const context = useContextStore()

  const query = useQuery({
    queryKey: computed(() => scopedQueryKey(context.scopeKey, 'distribution', 'platform-accounts')),
    queryFn: ({ signal }) => listPlatformAccounts(signal),
    enabled: computed(() => session.authenticated),
  })

  const accounts = computed<PlatformAccountView[]>(() => query.data.value?.items ?? [])
  /** 按平台分组的**全部**账号（同平台多账号都保留，按 `pa_id` 定位）。 */
  const byPlatform = computed(() => accountsByPlatform(accounts.value))

  const error = computed(() => {
    const value = query.error.value
    return value instanceof ApiError && value.kind !== 'abort' ? value : null
  })

  return { query, accounts, byPlatform, error }
}
