/**
 * 管理端 13 条路由（`23` §12 表格逐条对应 AD-001 ~ AD-013）。
 *
 * 13 条全部实装：login/tenants/operations/audit（FE-07C 第一批）、
 * operators/runtime（第 1 批）、policies/points（第 2 批）、
 * ai/content/assets/integrations/site（第 3 批，MG-14 目录驱动）。
 * `_NotReady` 仍保留为**未知路径**的兜底（语义是「没有这个页面」，不是「未实现」）。
 *
 * 未实现页面**不伪造内容**：占位页明确写「本页未实现」+ 后端已就绪的接口，
 * 不展示假数据，也不给没接线的按钮。
 */

import type { RouteRecordRaw } from 'vue-router'

import AdminShell from '@/app/layouts/AdminShell.vue'
import { ADMIN_CAPABILITY } from '@/shared/api/types'
import AdminLoginPage from '@/pages/login/AdminLoginPage.vue'
import TenantsPage from '@/pages/tenants/TenantsPage.vue'
import OperationsPage from '@/pages/operations/OperationsPage.vue'
import AuditPage from '@/pages/audit/AuditPage.vue'
import RuntimePage from '@/pages/runtime/RuntimePage.vue'
import OperatorsPage from '@/pages/operators/OperatorsPage.vue'
import PoliciesPage from '@/pages/policies/PoliciesPage.vue'
import PointsPage from '@/pages/points/PointsPage.vue'
import AiConfigPage from '@/pages/ai/AiConfigPage.vue'
import ContentConfigPage from '@/pages/content/ContentConfigPage.vue'
import AssetsConfigPage from '@/pages/assets/AssetsConfigPage.vue'
import IntegrationsConfigPage from '@/pages/integrations/IntegrationsConfigPage.vue'
import SiteConfigPage from '@/pages/site/SiteConfigPage.vue'
import NotReady from '@/pages/_NotReady.vue'

export interface AdminNavItem {
  name: string
  label: string
  /** 读取能力码（`27` §14.1 契约键）。**只用于隐藏入口**，服务端仍逐请求判定。 */
  capability?: string
  /** 路由 ID（`23` §12），便于与契约对照。 */
  routeId: string
}

/**
 * 导航清单：顺序与 `23` §12 表格一致。
 * /login 不进导航（它是登录页本身）；其余 12 条按 §12 顺序列出。
 */
export const ADMIN_NAV_ITEMS: readonly AdminNavItem[] = [
  { routeId: 'AD-002', name: 'tenants', label: '租户', capability: ADMIN_CAPABILITY.tenant },
  { routeId: 'AD-003', name: 'policies', label: '权益与价格', capability: ADMIN_CAPABILITY.policy },
  { routeId: 'AD-004', name: 'points', label: '点数与资金', capability: ADMIN_CAPABILITY.ledger },
  { routeId: 'AD-005', name: 'operations', label: '运维操作', capability: ADMIN_CAPABILITY.operation },
  { routeId: 'AD-006', name: 'operators', label: '平台人员', capability: ADMIN_CAPABILITY.operator },
  { routeId: 'AD-007', name: 'audit', label: '审计', capability: ADMIN_CAPABILITY.audit },
  { routeId: 'AD-008', name: 'runtime', label: '运行摘要', capability: ADMIN_CAPABILITY.runtime },
  { routeId: 'AD-009', name: 'models', label: '模型与 Prompt', capability: ADMIN_CAPABILITY.configuration },
  { routeId: 'AD-010', name: 'content', label: '内容默认值', capability: ADMIN_CAPABILITY.configuration },
  { routeId: 'AD-011', name: 'assets', label: '素材策略', capability: ADMIN_CAPABILITY.configuration },
  { routeId: 'AD-012', name: 'integrations', label: '平台集成', capability: ADMIN_CAPABILITY.configuration },
  { routeId: 'AD-013', name: 'site', label: '站点信息', capability: ADMIN_CAPABILITY.configuration },
]

/** 公开路由：`/login` 是 console preauth，唯一不需要后台会话的页面。 */
export const PUBLIC_ROUTE_NAMES: readonly string[] = ['admin-login']

export const routes: RouteRecordRaw[] = [
  {
    path: '/',
    component: AdminShell,
    children: [
      // AD-001 公开：OIDC 跳转起点（不自研口令表单）
      {
        path: 'login',
        name: 'admin-login',
        component: AdminLoginPage,
        meta: { public: true, chrome: false, title: '平台登录', routeId: 'AD-001' },
      },
      // AD-002 已实装
      {
        path: 'tenants',
        name: 'tenants',
        component: TenantsPage,
        meta: { title: '租户', capability: ADMIN_CAPABILITY.tenant, routeId: 'AD-002' },
      },
      // AD-003 已实装（只读版本 + 草稿/激活申请）
      {
        path: 'policies',
        name: 'policies',
        component: PoliciesPage,
        meta: { title: '权益与价格', capability: ADMIN_CAPABILITY.policy, routeId: 'AD-003' },
      },
      // AD-004 已实装（三页签只读 + 五类申请）
      {
        path: 'points',
        name: 'points',
        component: PointsPage,
        meta: { title: '点数与资金', capability: ADMIN_CAPABILITY.ledger, routeId: 'AD-004' },
      },
      // AD-005 已实装
      {
        path: 'operations',
        name: 'operations',
        component: OperationsPage,
        meta: { title: '运维操作', capability: ADMIN_CAPABILITY.operation, routeId: 'AD-005' },
      },
      // AD-006 已实装（只读目录）
      {
        path: 'operators',
        name: 'operators',
        component: OperatorsPage,
        meta: { title: '平台人员', capability: ADMIN_CAPABILITY.operator, routeId: 'AD-006' },
      },
      // AD-008 已实装（只读安全摘要）
      {
        path: 'runtime',
        name: 'runtime',
        component: RuntimePage,
        meta: { title: '运行摘要', capability: ADMIN_CAPABILITY.runtime, routeId: 'AD-008' },
      },
      // AD-007 已实装
      {
        path: 'audit',
        name: 'audit',
        component: AuditPage,
        meta: { title: '审计', capability: ADMIN_CAPABILITY.audit, routeId: 'AD-007' },
      },
      // AD-009~013 已实装（MG-14 目录驱动，共用 ConfigurationDomain）
      {
        path: 'models',
        name: 'models',
        component: AiConfigPage,
        meta: { title: '模型与 Prompt', capability: ADMIN_CAPABILITY.configuration, routeId: 'AD-009' },
      },
      {
        path: 'content',
        name: 'content',
        component: ContentConfigPage,
        meta: { title: '内容默认值', capability: ADMIN_CAPABILITY.configuration, routeId: 'AD-010' },
      },
      {
        path: 'assets',
        name: 'assets',
        component: AssetsConfigPage,
        meta: { title: '素材策略', capability: ADMIN_CAPABILITY.configuration, routeId: 'AD-011' },
      },
      {
        path: 'integrations',
        name: 'integrations',
        component: IntegrationsConfigPage,
        meta: { title: '平台集成', capability: ADMIN_CAPABILITY.configuration, routeId: 'AD-012' },
      },
      {
        path: 'site',
        name: 'site',
        component: SiteConfigPage,
        meta: { title: '站点信息', capability: ADMIN_CAPABILITY.configuration, routeId: 'AD-013' },
      },
    ],
  },
  // 首页落到租户列表：运营第一件事就是看租户，而不是空白工作台
  { path: '/', redirect: { name: 'tenants' } },
  // 未知路径：可恢复错误，不静默跳首页（跳走会让坏链接无从查起）
  {
    path: '/:pathMatch(.*)*',
    name: 'admin-not-found',
    component: NotReady,
    props: { routeId: '—', title: '页面不存在', hint: '该地址没有登记任何管理页面。' },
    meta: { public: true, chrome: false, title: '页面不存在' },
  },
]
