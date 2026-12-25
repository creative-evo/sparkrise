/**
 * 市场能力加载与缓存（`IN-11`，只读配置/授权，不外呼）。
 *
 * ## 缓存键为什么要带 scope / 身份 / 权限版本
 *
 * 能力矩阵是按「当前租户 + 账号 + 角色能力 + 试点白名单」裁剪出来的：
 * - 切租户/工作空间/库（`context.scopeKey` 里的 epoch 与各级 ID）后，旧能力立即失效；
 * - 换账号（`scopedQueryKey` 的 accountId）不能复用上一个人的授权视图；
 * - 管理员改了角色能力矩阵（`permissionVersion` 变）后，旧裁剪结果不再可信。
 * 三者任一变化都必须重新取，否则界面会承诺一个后端会 403 的入口。
 *
 * ## 失败为什么只影响「新入口」
 *
 * 能力只决定「能不能发起新查询 / 控件可选项」。加载失败（403/429/超时）时
 * 本 composable **不抛错、不清已有查询结果**，只是把 `available` 置 false 并把
 * `platforms` 收敛为空，让发起入口显示降级原因；页面上已经拿到的查询详情
 * （`useMarketQuery`）不受影响。
 */

import { computed, toValue } from 'vue'
import type { MaybeRefOrGetter } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import {
  MARKET_PURPOSE,
  type MarketCapabilitiesView,
  type MarketPurpose,
} from '@/shared/api/types'

import { getMarketCapabilities } from './api'
import {
  marketCapabilitiesErrorText,
  resolveCapabilities,
  type CapabilitySnapshot,
} from './marketRules'

export interface UseMarketCapabilitiesOptions {
  /** 可注入假时钟（测试过期判定）；默认 `Date.now`。 */
  now?: () => number
}

export function useMarketCapabilities(
  purpose: MaybeRefOrGetter<MarketPurpose> = MARKET_PURPOSE.DISCOVERY,
  options: UseMarketCapabilitiesOptions = {},
) {
  const session = useSessionStore()
  const context = useContextStore()
  const now = options.now ?? (() => Date.now())

  const purposeRef = computed<MarketPurpose>(() => toValue(purpose))

  const query = useQuery({
    queryKey: computed(() =>
      scopedQueryKey(
        context.scopeKey,
        'insight',
        'market-capabilities',
        purposeRef.value,
        `perm:${session.permissionVersion}`,
      ),
    ),
    queryFn: ({ signal }) => getMarketCapabilities(purposeRef.value, signal),
    enabled: computed(() => session.authenticated),
    // 能力矩阵是配置投影：短缓存即可；切范围/权限变化时键变化会立即重取
    staleTime: 60_000,
    gcTime: 5 * 60_000,
  })

  /** 失败（403/429/超时/5xx）：只降级新入口，不抛错。 */
  const degraded = computed(() => {
    const error = query.error.value
    return error instanceof ApiError && error.kind !== 'abort'
  })

  const errorText = computed(() => (degraded.value ? marketCapabilitiesErrorText(query.error.value) : ''))

  const snapshot = computed<CapabilitySnapshot>(() => resolveCapabilities(query.data.value ?? null, now()))

  /**
   * 可用平台：降级时收敛为空（不拿旧能力当仍然有效），但不清查询结果。
   */
  const platforms = computed(() => (degraded.value ? [] : snapshot.value.platforms))

  const available = computed(() => !degraded.value && snapshot.value.available)

  /** 不可用/降级原因（按钮禁用说明）；可用时为 null。 */
  const unavailableReason = computed(() => {
    if (degraded.value) {
      return errorText.value || '市场能力加载未完成，暂不能发起新的市场查询'
    }
    return snapshot.value.reason
  })

  function refresh(): Promise<unknown> {
    return query.refetch()
  }

  return {
    query,
    purpose: purposeRef,
    snapshot,
    platforms,
    available,
    degraded,
    errorText,
    unavailableReason,
    refresh,
    /** 原始响应（供需要版本/时间的调用方读取）。 */
    raw: computed<MarketCapabilitiesView | null>(() => query.data.value ?? null),
  }
}
