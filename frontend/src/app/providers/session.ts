/**
 * 会话状态（Pinia）。
 *
 * 依据 `23` §2：
 * > account/context 返回已核验 tenant/workspace/library/business_node_id/
 * > capabilities/permission_version；**前端不硬编码角色判断**。
 *
 * 三条不可让步的规则：
 * 1. **凭据只存内存**。`csrfToken` 放在本 store 的 ref 里，不写
 *    `localStorage`/`sessionStorage`：那里会被 XSS 直接读走，且刷新后
 *    仍残留「看起来已登录」的假象。会话本身是 HttpOnly Cookie，
 *    JS 本来就读不到——这正是它的价值。
 * 2. **不做角色判断**。`roles` 只用于展示；任何显隐/可用性判断一律
 *    `hasCapability('asset_manage')`。`03` §1.1 的能力矩阵由租户管理员
 *    在服务端配置，写死 `role === 'admin'` 会在客户改矩阵后立刻错。
 * 3. **登录态以服务端为准**。刷新时先 `loadSession()` 问后端，不以
 *    本地 flag 为依据。
 */

import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { ApiError } from '@/shared/api/errors'
import type { AuthorizedContext, LoginResponse, Realm } from '@/shared/api/types'
import { api, ENDPOINTS } from './http'

export type SessionStatus = 'idle' | 'loading' | 'authenticated' | 'anonymous'

export const useSessionStore = defineStore('session', () => {
  // ---- 身份 ----
  const realm = ref<Realm>('customer')
  const status = ref<SessionStatus>('idle')
  const authenticated = ref(false)
  const accountId = ref<string | null>(null)
  const accountName = ref<string | null>(null)
  const displayName = ref<string | null>(null)

  // ---- 已核验范围（来自 AC-04，不来自客户端记忆）----
  const tenantId = ref<string | null>(null)
  const tenantName = ref<string | null>(null)
  const workspaceId = ref<string | null>(null)
  const workspaceName = ref<string | null>(null)
  const libraryId = ref<string | null>(null)

  // ---- 能力与版本号 ----
  const roles = ref<string[]>([])
  const capabilities = ref<string[]>([])
  const permissionVersion = ref(0)
  const credentialVersion = ref(0)

  // ---- 凭据（内存）----
  const csrfToken = ref<string | null>(null)
  const sessionExpiresAt = ref<string | null>(null)

  // ---- UI 提示 ----
  const lastError = ref<string | null>(null)
  const notice = ref<string | null>(null)

  /**
   * 有意诚实暴露的缺口：CSRF 明文只在登录响应里出现一次（AC-02 恒为 null），
   * 所以「刷新页面后」会话还在、CSRF 没了。此时读接口正常，写接口必然被
   * 后端以 AUTH_CSRF_INVALID 拒绝。UI 据此提示「重新登录」，而不是假装能写。
   */
  const writeCredentialsMissing = computed(() => authenticated.value && !csrfToken.value)

  const isAuthenticated = computed(() => authenticated.value)
  const hasTenant = computed(() => Boolean(tenantId.value))

  /** 能力判断的**唯一**入口。参数用能力码，不用角色名。 */
  function hasCapability(capability: string): boolean {
    return capabilities.value.includes(capability)
  }

  function clearIdentity(): void {
    authenticated.value = false
    accountId.value = null
    accountName.value = null
    displayName.value = null
    tenantId.value = null
    tenantName.value = null
    workspaceId.value = null
    workspaceName.value = null
    libraryId.value = null
    roles.value = []
    capabilities.value = []
    permissionVersion.value = 0
    credentialVersion.value = 0
    csrfToken.value = null
    sessionExpiresAt.value = null
  }

  function reset(): void {
    clearIdentity()
    status.value = 'anonymous'
    lastError.value = null
    notice.value = null
  }

  /** 用登录响应填充（登录与改密轮换都走这里，后者的 csrf_token 是新的）。 */
  function applyLoginResponse(payload: LoginResponse): void {
    realm.value = payload.realm ?? 'customer'
    authenticated.value = true
    status.value = 'authenticated'
    accountId.value = payload.account_id
    accountName.value = payload.account_name
    displayName.value = payload.display_name
    tenantId.value = payload.tenant_id
    tenantName.value = payload.tenant_name
    workspaceId.value = payload.workspace_id
    libraryId.value = payload.library_id
    roles.value = payload.roles ?? []
    capabilities.value = payload.capabilities ?? []
    csrfToken.value = payload.csrf_token || null
    sessionExpiresAt.value = payload.idle_expires_at ?? payload.absolute_expires_at ?? null
  }

  /** AC-04 的结果覆盖范围与能力：**服务端核验值优先于登录快照**。 */
  function applyContext(ctx: AuthorizedContext): void {
    if (ctx.credential_version !== 0 && credentialVersion.value !== 0) {
      // 版本变了说明口令被改过（AC-18），旧会话在服务端已失效；
      // 这里只标记，是否跳登录由路由守卫下一次 401 决定，不在这里擅自清态。
      credentialVersion.value = ctx.credential_version
    } else if (ctx.credential_version !== 0) {
      credentialVersion.value = ctx.credential_version
    }
    tenantId.value = ctx.tenant_id ?? tenantId.value
    tenantName.value = ctx.tenant_name ?? tenantName.value
    workspaceId.value = ctx.workspace_id
    workspaceName.value = ctx.workspace_name
    libraryId.value = ctx.library_id
    capabilities.value = ctx.capabilities ?? []
    permissionVersion.value = ctx.permission_version
  }

  /** AC-01：登录。失败时把后端 message 原样留给 UI（受审模板）。 */
  async function login(input: { accountName: string; password: string; tenantId?: string }): Promise<void> {
    status.value = 'loading'
    lastError.value = null
    try {
      const challenge = await api.get<{ nonce: string; csrf_token: string }>(
        ENDPOINTS.login, { skipEpochGuard: true },
      )
      const payload = await api.post<LoginResponse>(
        ENDPOINTS.login,
        {
          account_name: input.accountName,
          password: input.password,
          nonce: challenge.nonce,
          ...(input.tenantId ? { tenant_id: input.tenantId } : {}),
        },
        { skipEpochGuard: true, headers: { 'X-CSRF-Token': challenge.csrf_token } },
      )
      applyLoginResponse(payload)
    } catch (error) {
      status.value = 'anonymous'
      clearIdentity()
      lastError.value = error instanceof ApiError ? error.message : '登录未完成，请稍后重试'
      throw error
    }
  }

  /**
   * AC-02：刷新页面后恢复会话。
   * 未登录时后端 401，这不是错误，是正常分支——不抛给 UI。
   *
   * 并发保护：bootstrap 与路由守卫会同时想要会话，必须共享同一个在途
   * Promise，否则会发出两次请求，且守卫可能拿到「还没恢复完」的 false
   * 而把人踢回登录页。
   */
  let probe: Promise<boolean> | null = null

  async function loadSession(force = false): Promise<boolean> {
    if (!force && probe) {
      return probe
    }
    probe = doLoadSession()
    try {
      return await probe
    } finally {
      probe = null
    }
  }

  async function doLoadSession(): Promise<boolean> {
    status.value = 'loading'
    try {
      const payload = await api.get<{
        kind: 'customer' | 'anonymous'
        authenticated: boolean
        account?: { account_id: string; account_name?: string | null; display_name: string | null } | null
        session_expires_at?: string | null
        csrf_token?: string | null
        notice?: string | null
      }>(ENDPOINTS.currentSession, { skipEpochGuard: true })

      if (!payload.authenticated) {
        clearIdentity()
        status.value = 'anonymous'
        return false
      }
      authenticated.value = true
      status.value = 'authenticated'
      accountId.value = payload.account?.account_id ?? null
      // AC-02 响应现在带 account_name；刷新后顶栏用它，不再把 account_id 当名字显示
      accountName.value = payload.account?.account_name ?? null
      displayName.value = payload.account?.display_name ?? null
      sessionExpiresAt.value = payload.session_expires_at ?? null
      // 后端只在登录/改密时给明文；刷新后通常为 null（见 writeCredentialsMissing）
      csrfToken.value = payload.csrf_token || csrfToken.value
      notice.value = payload.notice ?? null

      /**
       * **会话恢复后必须补齐 `AC-04`**。
       *
       * `AC-02`（`currentSession`）只回 account 与 display_name，**不回**
       * `tenant_id` / `capabilities`。不补这一步的话，刷新一次页面就等于
       * 「登录了但什么都不能做」：`hasTenant` 恒假、导航只剩主页、业务页全被
       * 打回 `/home?denied=…`，且因为 `refreshContext` 原先要求已有 tenant
       * 而永远转不出来（自锁，已在 refreshContext 的注释里说明）。
       *
       * **失败不能把已认证状态打回匿名**：context 拉取失败是「范围未知」，
       * 不是「未登录」。此时保留 `authenticated`，让页面走 error 态并给出重试
       * 入口；直接 `clearIdentity()` 会让一次网络抖动变成强制重新登录。
       * 但 401 例外——那说明会话确实失效了，由外层 catch 统一处理。
       */
      try {
        await refreshContext()
      } catch (ctxError) {
        if (ctxError instanceof ApiError && ctxError.isUnauthenticated) {
          throw ctxError
        }
        // 非 401：范围暂时未知，保持已认证，交给 UI 呈现并允许重试
        lastError.value =
          ctxError instanceof ApiError ? ctxError.message : '上下文加载失败，请重试'
      }
      return true
    } catch (error) {
      clearIdentity()
      status.value = 'anonymous'
      if (error instanceof ApiError && error.isUnauthenticated) {
        return false
      }
      throw error
    }
  }

  /** AC-04：重新取已核验上下文。未选租户时后端 401，跳过即可。 */
  /**
   * `AC-04`：拉取服务端核验过的范围与能力。
   *
   * ## 为什么不能要求「已有 tenant_id」才发这个请求
   *
   * 原来的守卫是 `if (!authenticated || !tenantId) return null`。但刷新页面后
   * `tenantId` 必然为空——`AC-02`（`currentSession`）的响应里**没有**
   * `tenant_id`/`capabilities`，只有 account 与 display_name。于是：
   *
   *   `tenantId === null` → 本函数直接 return → context 永不拉取
   *   → `tenantId` 永远为 null → `HomePage` 的 `enabled = hasTenant` 恒假
   *
   * 这是一个**自锁**：要拿到 tenant 才去请求 tenant，永远转不出来。
   * 用户按 F5 之后，导航只剩「主页」，所有业务页被守卫打回
   * `/home?denied=<capability>`，且没有任何自助恢复路径——只能重新登录。
   *
   * 正确的前置条件只有一个：**已认证**。``/context`` 是从会话 Cookie 推导
   * 当前范围的，不需要客户端先自报 tenant（`AC-04` 原文「不信客户端自报角色」）。
   */
  async function refreshContext(): Promise<AuthorizedContext | null> {
    if (!authenticated.value) {
      return null
    }
    const ctx = await api.get<AuthorizedContext>(ENDPOINTS.context)
    applyContext(ctx)
    return ctx
  }

  /** 退出：AC-03（幂等，未登录也返回 anonymous）。 */
  async function logout(): Promise<void> {
    try {
      await api.post(ENDPOINTS.logout, undefined, { skipEpochGuard: true })
    } finally {
      reset()
    }
  }

  /** 收到 401 时由 http 装配点回调：清内存态，不在这里跳路由。 */
  function handleUnauthenticated(error: ApiError): void {
    if (error.kind === 'abort') {
      return
    }
    reset()
  }

  function clearError(): void {
    lastError.value = null
  }

  return {
    // state
    realm,
    status,
    authenticated,
    accountId,
    accountName,
    displayName,
    tenantId,
    tenantName,
    workspaceId,
    workspaceName,
    libraryId,
    roles,
    capabilities,
    permissionVersion,
    credentialVersion,
    csrfToken,
    sessionExpiresAt,
    lastError,
    notice,
    // getters
    isAuthenticated,
    hasTenant,
    writeCredentialsMissing,
    // actions
    hasCapability,
    login,
    loadSession,
    refreshContext,
    logout,
    reset,
    applyContext,
    handleUnauthenticated,
    clearError,
  }
})
