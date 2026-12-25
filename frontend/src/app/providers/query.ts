/**
 * Vue Query 配置与 queryKey 规范（`23` §2）。
 *
 * > Pinia 只保存当前选择、草稿/选中项、编辑撤销栈及本地 UI；
 * > Vue Query 是服务端资源/快照/账单/分页缓存。
 * > queryKey 包含 realm/account_id/owner/tenant/workspace/library/
 * > business_node_id/query_mode/tree_revision/authz_revision/资源ID/过滤/版本。
 *
 * 重试策略只有**一个入口**：`shared/api/readRetry.ts` 的 `sendReadWithRetry`
 * （`03` §19，本轮授权预算：纯读清单 + 最多 4 次发送 / 等待 500-1000-2000ms /
 * 总墙钟 ≤ 6s；401/403/409/422/429、abort、STALE_RESPONSE 不重试）。
 * - query 默认 `retry: 0`：Vue Query 不再叠加重试，否则与 readRetry 相乘会放大请求次数
 * - mutation 一律 `retry: false`：写/收费类请求绝不自动重试
 */

import { QueryClient } from '@tanstack/vue-query'

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // 重试已下沉到 api 客户端单入口（仅 GET + 纯读清单）；这里必须为 0，防止叠加
      retry: 0,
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
