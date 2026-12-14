/**
 * Vue Query 配置（管理端）。
 *
 * 重试策略只在这里实施（`03` §19 结尾）：
 * - query 默认 `retry: 0`，仅「已登记纯读」+ E0007/瞬时网络故障最多一次；
 * - 401/403/409/422 不重试；mutation 一律 `retry: false`
 *   （管理端 mutation 是审批/执行类，重试等于重复决策）。
 */

import { QueryClient } from '@tanstack/vue-query'

import { isRetryableReadError } from '@/shared/api/errors'

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (failureCount, error) => failureCount < 1 && isRetryableReadError(error),
      retryDelay: 300,
      refetchOnWindowFocus: false,
      staleTime: 15_000,
      gcTime: 5 * 60_000,
    },
    mutations: {
      retry: false,
    },
  },
})

/**
 * 管理端 queryKey：前缀带 realm 与 operator。
 *
 * 为什么带 operator：切换平台工作人员后（同一浏览器重新登录），旧人的
 * 操作列表不能命中缓存——列表按行级可见范围过滤，串号会看到别人的操作。
 */
export function adminQueryKey(
  operatorId: string | null | undefined,
  ...rest: readonly unknown[]
): readonly unknown[] {
  return ['admin', operatorId ?? 'anonymous', ...rest] as const
}
