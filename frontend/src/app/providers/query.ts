/**
 * Vue Query 配置与 queryKey 规范（`23` §2）。
 *
 * > Pinia 只保存当前选择、草稿/选中项、编辑撤销栈及本地 UI；
 * > Vue Query 是服务端资源/快照/账单/分页缓存。
 * > queryKey 包含 realm/account_id/owner/tenant/workspace/library/
 * > business_node_id/query_mode/tree_revision/authz_revision/资源ID/过滤/版本。
 *
 * 重试策略只在**这一处**实施（`03` §19 结尾）：
 * - query 默认 `retry: 0`
 * - 仅「已登记的纯读」+ E0007/瞬时网络故障最多一次受控重取
 * - 401/403/409/422 不重试；mutation 一律 `retry: false`
 */

import { QueryClient } from '@tanstack/vue-query'

import { isRetryableReadError } from '@/shared/api/errors'

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // 网络抖动/瞬时连接重置：纯读最多重试 3 次（500ms 起步指数退避，总窗口约 5s）。
      // 401/403/409/422 等仍不重试（isRetryableReadError 只放行 network 与 E0007）。
      retry: (failureCount, error) => failureCount < 3 && isRetryableReadError(error),
      retryDelay: (attempt) => Math.min(500 * 2 ** attempt, 3000),
      refetchOnWindowFocus: false,
      staleTime: 30_000,
      gcTime: 5 * 60_000,
    },
    mutations: {
      // 写/收费类请求绝不自动重试：超时后必须先查原单（`03` §19）
      retry: false,
    },
  },
})

export interface ScopeKeyParts {
  realm: string
  accountId: string | null
  tenantId: string | null
  workspaceId: string | null
  libraryId: string | null
  /** 上下文代数：切范围后旧缓存立即不命中。 */
  epoch: number
}

/**
 * 生成带范围前缀的 queryKey。
 *
 * 把 `epoch` 放进 key 是切范围后「旧数据不会命中」的第二道保险
 * （第一道是 `queryClient.clear()`，第三道是回包时的 epoch 校验）。
 */
export function scopedQueryKey(scope: ScopeKeyParts, ...rest: readonly unknown[]): readonly unknown[] {
  return [
    'scope',
    scope.realm,
    scope.accountId ?? '-',
    scope.tenantId ?? '-',
    scope.workspaceId ?? '-',
    scope.libraryId ?? '-',
    `epoch:${scope.epoch}`,
    ...rest,
  ] as const
}
