/**
 * 客户侧 27 条路由清单（E2E 用）。
 *
 * **清单来源**：`frontend/src/app/router/routes.ts`，人工逐条对应，不含自造路由。
 * 改前端路由表时这里必须同步——`e2e/tests/routes.spec.ts` 会把每条都打开一遍，
 * 少一条不会报错，所以对照时以 `routes.ts` 为准。
 */

export interface RouteCase {
  /** vue-router 的 name（与 routes.ts 一致，便于反查） */
  name: string
  /** 实际访问的路径（带参数的用占位值） */
  path: string
  /** 在 routes.ts 里的定位依据，方便同步时检索 */
  source: string
}

export const ROUTES: RouteCase[] = [
  { name: 'landing', path: '/', source: "path: '' (name: landing)" },
  { name: 'login', path: '/login', source: "path: 'login'" },
  { name: 'invite', path: '/invite', source: "path: 'invite'" },
  { name: 'home', path: '/home', source: "path: 'home'" },
  { name: 'libraries', path: '/libraries', source: "path: 'libraries'" },
  { name: 'assets', path: '/assets', source: "path: 'assets'" },
  { name: 'knowledge', path: '/knowledge', source: "path: 'knowledge'" },
  { name: 'avatars', path: '/avatars', source: "path: 'avatars'" },
  { name: 'models', path: '/models', source: "path: 'models'" },
  { name: 'plan', path: '/plan', source: "path: 'plan'" },
  { name: 'script', path: '/script', source: "path: 'script'" },
  { name: 'generate', path: '/generate', source: "path: 'generate'" },
  { name: 'preview', path: '/preview', source: "path: 'preview'" },
  { name: 'products', path: '/products', source: "path: 'products'" },
  { name: 'edit', path: '/edit', source: "path: 'edit'" },
  { name: 'publish', path: '/publish', source: "path: 'publish'" },
  { name: 'authorization', path: '/auth', source: "path: 'auth'" },
  { name: 'data', path: '/data', source: "path: 'data'" },
  { name: 'report', path: '/report', source: "path: 'report'" },
  { name: 'viral', path: '/viral', source: "path: 'viral'" },
  { name: 'viral-report', path: '/viral/report', source: "path: 'viral/report'" },
  { name: 'viral-result', path: '/viral/result', source: "path: 'viral/result'" },
  { name: 'settings', path: '/settings', source: "path: 'settings'" },
  { name: 'brands', path: '/brands', source: "path: 'brands'" },
  { name: 'agent', path: '/agent', source: "path: 'agent'" },
  {
    name: 'agent-conversation',
    path: '/agent/e2e-placeholder-conversation',
    source: "path: 'agent/:conversationId'",
  },
  { name: 'brand-legacy', path: '/brand', source: "path: '/brand' → redirect /assets?tab=brand" },
]
