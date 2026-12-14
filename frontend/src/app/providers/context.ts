/**
 * 上下文（租户/工作空间/库范围）+ **context_epoch**（`23` §2 原文）：
 *
 * > 切换范围先处理未保存草稿 → 取消旧请求/订阅 → 递增 context_epoch →
 * > 清旧缓存 → 重新请求授权范围 → 重取数据；所有异步回调校验 epoch 和
 * > 资源 ID，防旧响应覆盖新库。
 *
 * ## 为什么 `context_epoch` 不是可选项
 *
 * 网络不保证先发先回。用户切到 B 库时，A 库的列表请求可能还在路上；
 * 如果它晚于 B 库的请求返回，页面就会用 A 的数据覆盖 B 的界面——而且
 * 这种错乱**很难复现、很难归因**，用户只看到「数据串了」。
 * epoch 是唯一能廉价区分「这次响应属于哪一代上下文」的标记：
 * 每次切范围 `epoch++`，回调发现 `epoch !== 发出时的值` 就直接丢弃。
 * 注意它是**与资源 ID 校验互补**的：epoch 挡「跨代」，资源 ID 挡
 * 「同代但对象已被切走」。
 *
 * ## 谁负责什么
 *
 * - 本 store：范围选择的**切换流程**、epoch、脏草稿登记、在途请求取消
 * - `session` store：服务端核验过的身份与能力（唯一真值来源）
 * - `query`：范围化缓存键（key 里带 epoch）
 */

import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { ApiError } from '@/shared/api/errors'
import type { ContextSelectionResult } from '@/shared/api/types'
import { api, ENDPOINTS } from './http'
import { queryClient } from './query'
import { useSessionStore } from './session'

/** 脏草稿检查器：返回 true 表示该功能有未保存内容。 */
export type DirtyChecker = () => boolean

export interface ScopeSelection {
  tenantId: string
  workspaceId?: string | null
  libraryId?: string | null
  businessNodeId?: string | null
}

export const useContextStore = defineStore('context', () => {
  const session = useSessionStore()

  /** 上下文代数。每次切范围/登录/退出都 +1。 */
  const epoch = ref(0)
  const switching = ref(false)
  const lastError = ref<string | null>(null)

  /** 当前这一代上下文绑定的在途请求控制器。 */
  let inflight: AbortController | null = null

  /** 各 feature 注册的脏草稿检查器（key 为功能名）。 */
  const dirtyCheckers = new Map<string, DirtyChecker>()

  /** 确认丢弃草稿；默认用浏览器原生确认，测试可替换。 */
  const confirmDiscard = ref<(labels: string[]) => boolean>((labels: string[]) =>
    window.confirm(`存在未保存的草稿：${labels.join('、')}。切换范围会丢弃它们，继续吗？`),
  )

  const selection = computed(() => ({
    tenantId: session.tenantId,
    workspaceId: session.workspaceId,
    libraryId: session.libraryId,
  }))

  /** 供 `scopedQueryKey` 使用的范围快照。 */
  const scopeKey = computed(() => ({
    realm: session.realm,
    accountId: session.accountId,
    tenantId: session.tenantId,
    workspaceId: session.workspaceId,
    libraryId: session.libraryId,
    epoch: epoch.value,
  }))

  function isCurrent(candidate: number): boolean {
    return candidate === epoch.value
  }

  /** 异步回调里用它确认「我还是当前这一代」；不是就抛，调用方直接 return。 */
  function assertCurrent(candidate: number, what = '响应'): void {
    if (!isCurrent(candidate)) {
      throw new ApiError({
        kind: 'abort',
        code: 'STALE_RESPONSE',
        message: `上下文已切换，丢弃过期${what}`,
      })
    }
  }

  function registerDirty(key: string, checker: DirtyChecker): void {
    dirtyCheckers.set(key, checker)
  }

  function unregisterDirty(key: string): void {
    dirtyCheckers.delete(key)
  }

  function currentSignal(): AbortSignal | undefined {
    return inflight?.signal
  }

  /** 取消这一代的在途请求。中止 HTTP **不等于**取消后台收费 run（`23` §5）。 */
  function cancelInflight(): void {
    inflight?.abort()
    inflight = null
  }

  function collectDirty(): string[] {
    const dirty: string[] = []
    for (const [key, checker] of dirtyCheckers) {
      try {
        if (checker()) {
          dirty.push(key)
        }
      } catch {
        // 检查器本身异常不应阻塞切换判断，保守视为脏
        dirty.push(key)
      }
    }
    return dirty
  }

  /** 进入新一代上下文：取消在途、epoch++、清缓存。**顺序不可颠倒**。 */
  function beginEpoch(): number {
    cancelInflight()
    epoch.value += 1
    queryClient.clear()
    return epoch.value
  }

  /**
   * 身份变化（登录/退出/改密）：旧会话的所有缓存与在途响应都必须作废。
   */
  function invalidate(): void {
    beginEpoch()
    inflight = null
    lastError.value = null
    switching.value = false
  }

  /**
   * 切范围（AC-05）。**选择不等于授权**：能力仍由服务端在 context 里返回，
   * 本函数不修改 capabilities。
   */
  async function switchScope(input: ScopeSelection): Promise<ContextSelectionResult> {
    // 1. 未保存草稿：先问用户，拒绝就整体中止（不半途切一半）
    const dirty = collectDirty()
    if (dirty.length > 0 && !confirmDiscard.value(dirty)) {
      throw new ApiError({
        kind: 'abort',
        code: 'DIRTY_DRAFT',
        message: '已取消切换：存在未保存的草稿',
      })
    }

    // 2. 取消旧请求 → 3. 递增 epoch → 4. 清旧缓存
    const myEpoch = beginEpoch()
    const controller = new AbortController()
    inflight = controller
    switching.value = true
    lastError.value = null

    try {
      const result = await api.post<ContextSelectionResult>(
        ENDPOINTS.contextSelections,
        {
          tenant_id: input.tenantId,
          workspace_id: input.workspaceId ?? null,
          library_id: input.libraryId ?? null,
          business_node_id: input.businessNodeId ?? null,
        },
        { signal: controller.signal, skipEpochGuard: true },
      )

      // 5. 只接受当前代的响应；旧代直接丢弃（不写 session、不写缓存）
      assertCurrent(myEpoch, '范围切换响应')
      session.applyContext(result)
      return result
    } catch (error) {
      if (isCurrent(myEpoch) && error instanceof ApiError) {
        lastError.value = error.message
      }
      throw error
    } finally {
      if (isCurrent(myEpoch)) {
        switching.value = false
        inflight = null
      }
    }
  }

  /** 用真实范围刷新 AC-04 并重取数据（切库后调用）。 */
  async function reloadContext(): Promise<void> {
    const myEpoch = epoch.value
    await session.refreshContext()
    assertCurrent(myEpoch, '上下文')
  }

  return {
    epoch,
    switching,
    lastError,
    selection,
    scopeKey,
    confirmDiscard,
    isCurrent,
    assertCurrent,
    registerDirty,
    unregisterDirty,
    currentSignal,
    cancelInflight,
    invalidate,
    switchScope,
    reloadContext,
  }
})
