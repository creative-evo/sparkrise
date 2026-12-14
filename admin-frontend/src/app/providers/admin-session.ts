/**
 * 后台会话状态（console realm，Pinia）。
 *
 * ## 为什么是独立 store，而不是复用客户端的 session
 *
 * `03` §9.1：「两入口共用 account 服务，**不能共用客户 session 或把 tenant admin
 * 当平台工作人员**」。两边的 Cookie（`__Host-sr_admin` vs `__Host-sr_customer`）、
 * 身份表（`account_platform_operator` vs `account_account`）、能力来源
 * （岗位表 vs role_capability 展开）全都不同。混用一个 store 只需要一次疏忽
 * 就会把客户 capabilities 带进 console 判断。
 *
 * ## 三条纪律
 *
 * 1. **CSRF 只存内存**：`csrfToken` 是 ref，不落 localStorage/sessionStorage。
 *    刷新页面后靠 MG-03 重新下发（后端 `903cafb` 把明文加密存在会话里，
 *    所以能补发）；解不出时是 `null` → `writeCredentialsMissing` 提示重新登录，
 *    **不假装能写**。
 * 2. **roles 只用于展示**：`role_codes` 是岗位码（A/O/F/R），不是权限结论。
 *    能不能审批一律看后端每条 operation 的 `actions`，能不能读页面看 `capabilities`。
 * 3. **登录态以服务端为准**：刷新先问 MG-03，不以本地 flag 为依据。
 */

import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { ApiError } from '@/shared/api/errors'
import type { AdminSessionView } from '@/shared/api/types'
import { api, ENDPOINTS } from './http'

export type AdminSessionStatus = 'idle' | 'loading' | 'authenticated' | 'anonymous'

/** 组件/store 消费的会话形状（比后端 view 少一些时间戳噪声）。 */
export interface AdminSessionState {
  authenticated: boolean
  operatorId?: string
  displayName?: string
  /** 平台岗位码（`role_codes`）。仅展示，不作为授权依据。 */
  roles: string[]
  /** 后端按岗位表展开的读取能力（`27` §14.1）。 */
  capabilities: string[]
  permissionVersion: number
  csrfToken?: string
  mfaWithinWindow: boolean
  idleExpiresAt?: string
  absoluteExpiresAt?: string
}

export const useAdminSessionStore = defineStore('adminSession', () => {
  const status = ref<AdminSessionStatus>('idle')

  const state = ref<AdminSessionState>({
    authenticated: false,
    roles: [],
    capabilities: [],
    permissionVersion: 0,
    mfaWithinWindow: false,
  })

  /**
   * 最近一次「客户会话被送到管理端」的提示。
   * 单独一个字段：它必须显示在登录页上，否则用户只会看到「请重新登录」
   * 然后拿着客户账号反复尝试。
   */
  const realmMismatch = ref(false)
  const lastError = ref<string | null>(null)

  const isAuthenticated = computed(() => state.value.authenticated)
  const csrfToken = computed(() => state.value.csrfToken ?? null)

  /**
   * 会话在、写凭据不在：读接口正常，写接口必然 403 AUTH_CSRF_INVALID。
   * UI 据此提示「重新登录以恢复写凭据」，而不是让用户点一次失败一次。
   */
  const writeCredentialsMissing = computed(
    () => state.value.authenticated && !state.value.csrfToken,
  )

  /** 能力判断入口：参数是后端契约里的能力码，不是角色名。 */
  function hasCapability(capability: string): boolean {
    return state.value.capabilities.includes(capability)
  }

  /** 岗位码只用于「显示你是什么岗位」；不要用它做授权判断。 */
  function hasRole(roleCode: string): boolean {
    return state.value.roles.includes(roleCode)
  }

  function reset(): void {
    state.value = {
      authenticated: false,
      roles: [],
      capabilities: [],
      permissionVersion: 0,
      mfaWithinWindow: false,
    }
    status.value = 'anonymous'
  }

  function applySessionView(view: AdminSessionView): void {
    state.value = {
      authenticated: true,
      operatorId: view.operator.operator_id,
      displayName: view.operator.display_name,
      roles: view.operator.role_codes ?? [],
      capabilities: view.operator.capabilities ?? [],
      permissionVersion: Number.parseInt(view.operator.permission_version, 10) || 0,
      // 旧会话解不出时后端给 null：保留原有内存值（若有），不要抹成 undefined
      csrfToken: view.csrf_token ?? state.value.csrfToken,
      mfaWithinWindow: view.mfa_within_window,
      idleExpiresAt: view.idle_expires_at,
      absoluteExpiresAt: view.absolute_expires_at,
    }
    status.value = 'authenticated'
    realmMismatch.value = false
    lastError.value = null
  }

  /**
   * MG-03：恢复/刷新会话。未登录时 401 是**正常分支**，不当作错误抛出。
   *
   * 并发保护：bootstrap 与路由守卫会同时要会话，共享同一个在途 Promise。
   * 否则会发两次请求，守卫还可能拿到「还没恢复完」的 false 把人踢去登录页。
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
      const view = await api.get<AdminSessionView>(ENDPOINTS.session)
      applySessionView(view)
      return true
    } catch (error) {
      reset()
      if (error instanceof ApiError && error.isUnauthenticated) {
        // 分流：客户会话 vs 管理端掉线，提示不同（见 errors.ts 的 isRealmMismatch）
        realmMismatch.value = error.isRealmMismatch
        lastError.value = error.isRealmMismatch
          ? '检测到客户会话：管理端不接受客户 Cookie，请使用平台工作人员身份登录'
          : null
        return false
      }
      lastError.value = error instanceof ApiError ? error.message : '会话恢复失败'
      throw error
    }
  }

  /**
   * MG-03 DELETE：注销（幂等）。需要 CSRF——若手上没有 token，本地清态即可，
   * 服务端 TTL 到期后自然失效；不能因为「注销失败」把用户卡在后台。
   */
  async function logout(): Promise<void> {
    try {
      await api.delete(ENDPOINTS.session)
    } catch {
      // 后端明确说「幂等」：会话已不存在也返回 200。真失败（网络/无 CSRF）
      // 也不该阻塞前端离开——Cookie 会在服务端过期。
    } finally {
      reset()
    }
  }

  /** 401 回调（由 bootstrap 注入）：只清内存态，跳转交给 router。 */
  function handleUnauthenticated(error: ApiError): void {
    if (error.kind === 'abort') {
      return
    }
    realmMismatch.value = error.isRealmMismatch
    reset()
  }

  function clearError(): void {
    lastError.value = null
  }

  return {
    // state
    status,
    state,
    realmMismatch,
    lastError,
    // getters
    isAuthenticated,
    csrfToken,
    writeCredentialsMissing,
    // actions
    hasCapability,
    hasRole,
    loadSession,
    logout,
    reset,
    handleUnauthenticated,
    clearError,
  }
})
