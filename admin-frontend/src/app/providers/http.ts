/**
 * API 客户端装配点（app 层唯一的请求出口）。
 *
 * 为什么分两层：`shared/api/client.ts` 靠**注入**拿 CSRF 与 401 回调，
 * 自己不认识 Pinia/router（`23` §1 依赖方向）。本文件把注入接到
 * `admin-session` store 上，由 `app/bootstrap.ts` 显式调用一次。
 */

import { createApiClient } from '@/shared/api/client'
import type { ApiClient, ApiClientDeps } from '@/shared/api/client'

/** 默认注入：无会话。真值由 bootstrap 覆盖。 */
let deps: ApiClientDeps = {
  getCsrfToken: () => null,
}

export function configureApiClient(next: ApiClientDeps): void {
  deps = next
}

export const api: ApiClient = createApiClient({
  getCsrfToken: () => deps.getCsrfToken(),
  onUnauthenticated: (error) => deps.onUnauthenticated?.(error),
  onError: (error) => deps.onError?.(error),
})

/**
 * console 路径常量（相对 `/admin-api/v1`）。
 * 集中一份，改契约时只改这里；页面里不手写路径字符串。
 */
export const ENDPOINTS = {
  /** MG-01 起点：当前未接线 IdP，返回 503 E0007 NOT_IMPLEMENTED */
  oidcStart: '/auth/oidc/start',
  /** MG-03 当前会话（含 csrf_token 补发） */
  session: '/sessions/current',
  /** MG-05 */
  tenants: '/tenants',
  /** MG-09 列表 / 创建 */
  operations: '/operations',
  /** MG-10 详情 */
  operation: (id: string) => `/operations/${encodeURIComponent(id)}`,
  /** MG-11 审批 */
  operationApprovals: (id: string) => `/operations/${encodeURIComponent(id)}/approvals`,
  /** MG-12 执行请求（当前 503，保持 approved） */
  operationExecution: (id: string) => `/operations/${encodeURIComponent(id)}/execution-requests`,
  /** MG-07 */
  auditEvents: '/audit-events',
  /** MG-04 平台工作人员目录（operator.read，仅 A/R） */
  operators: '/operators',
  /** MG-13 运行安全摘要（runtime.read，A/O/R；返回 Page 但只有一条） */
  runtimeSummary: '/runtime-summary',
  /** MG-06 策略版本（只读；草稿/激活走 MG-09） */
  policyVersions: '/policy-versions',
  /** MG-15 配置/策略实体（`document` 仅当前生效版本、按岗位投影） */
  configuration: (configKey: string) => `/configurations/${encodeURIComponent(configKey)}`,
  /** MG-08 点数账单（只读，必须带 tenant_id + points_account_id） */
  pointsLedger: '/points-ledger',
  /** MG-14 配置目录（静态注册的 31 项 CFG） */
  configurationCatalog: '/configuration-catalog',
  /** MG-16 记录低风险草稿并路由 owner 草稿动作（未接线 owner → 503） */
  configurationDrafts: '/configuration-drafts',
  /** MG-17 十分钟预览/风险/影响（返回 preview_token） */
  configurationPreviews: '/configuration-previews',
  /** MG-18 变更历史（安全 diff，无正文） */
  configurationChanges: '/configuration-changes',
  /** MG-21 单账户只读摘要（CAS 版本号的唯一可信来源） */
  pointsAccount: (pointsAccountId: string) =>
    `/points-accounts/${encodeURIComponent(pointsAccountId)}`,
  /** MG-19 充值订单（只读） */
  rechargeOrders: '/recharge-orders',
  /** MG-20 不可变资金账（只读） */
  cashLedger: '/cash-ledger',
} as const
