/**
 * 客户侧 27 条路由清单（`23` §3 表格，逐条对应）。
 *
 * 状态：FE-01 先列全清单（避免「补一条加一条」时漏掉别名重定向与 public 标记），
 * FE-02 ~ FE-07A 逐批把占位换成真实页面。**FE-07A 起 27 条全部有实现**，
 * `pages/_NotReady.vue` 不再被任何路由引用（保留为将来新路由的占位模板）。
 *
 * 未实现的路由**不伪造内容**：占位页明确写「本页未实现」，不返回假数据。
 */

import type { RouteRecordRaw } from 'vue-router'

import AppShell from '@/app/layouts/AppShell.vue'
import HomePage from '@/pages/home/HomePage.vue'
import LoginPage from '@/pages/login/LoginPage.vue'
import RegisterPage from '@/pages/login/RegisterPage.vue'
// FE-02A：品牌管理页 + 素材库管理页（业务树作为 features/manage-business-tree 供 /assets 引用）
import BrandsPage from '@/pages/brands/BrandsPage.vue'
import LibrariesPage from '@/pages/libraries/LibrariesPage.vue'
/**
 * FE-07A：邀请领取（公开）/ 设置 overlay / 私有对话 / 404 兜底。
 *
 * 四个都用**懒加载**：它们都不在首屏路径上（`/`、`/login`、`/home` 才是）。
 * 静态 import 会让 `AgentPage`（800 行）这类重页面进主包，首屏为它白付 ~9KB gzip
 * ——与 `AssetsPage`/`PlanningPage` 等已有写法保持一致。
 */
const InvitePage = () => import('@/pages/invite/InvitePage.vue')
const SettingsHostPage = () => import('@/pages/settings/SettingsHostPage.vue')
const AgentPage = () => import('@/pages/agent/AgentPage.vue')
const NotFoundPage = () => import('@/pages/public/NotFoundPage.vue')

/**
 * 导航可见性用能力码，不用角色名（`03` §1.1；`23` §2）。
 *
 * 顺序与图标**逐项对齐原型** `SparkRise(2).html:435-440` 的 `const NAV`，
 * 外加原型 `:1038` 的 `NAV.unshift({id:'brands',label:'品牌',icon:'brand'})`
 * ——所以实际是 9 项，**品牌在第一位**（原型 `:1039` `state.view='brands'`，
 * 落地页就是品牌）。文案也用原型文案：素材库/生产/剪辑/分发/爆款。
 */
export interface NavItem {
  /** 目标路径（用路径而不是路由名：单测里的桩路由只补了部分 name） */
  path: string
  name: string
  label: string
  /** `railIcons.ts` 的键 */
  icon: string
  capability?: string
  /** 原型 `.rail-item.hot`：固定橙红（爆款） */
  hot?: boolean
}

export const NAV_ITEMS: readonly NavItem[] = [
  { path: '/brands', name: 'brands', label: '品牌', icon: 'brand', capability: 'brand_profile' },
  { path: '/home', name: 'home', label: '首页', icon: 'home' },
  { path: '/assets', name: 'assets', label: '素材库', icon: 'assets', capability: 'asset_manage' },
  { path: '/plan', name: 'plan', label: '规划', icon: 'plan', capability: 'plan_manage' },
  { path: '/generate', name: 'generate', label: '生产', icon: 'produce', capability: 'content_edit' },
  { path: '/edit', name: 'edit', label: '剪辑', icon: 'edit', capability: 'content_edit' },
  { path: '/publish', name: 'publish', label: '分发', icon: 'publish', capability: 'publish' },
  { path: '/data', name: 'data', label: '数据', icon: 'data', capability: 'data_view_export' },
  {
    path: '/viral',
    name: 'viral',
    label: '爆款',
    icon: 'viral',
    capability: 'content_edit',
    hot: true,
  },
]

/** 公开路由（无需会话）：`/`、`/login`、`/register`、`/invite`。 */
export const PUBLIC_ROUTE_NAMES: readonly string[] = ['landing', 'login', 'register', 'invite']

export const routes: RouteRecordRaw[] = [
  {
    path: '/',
    component: AppShell,
    children: [
      // ---- 公开页面（AppShell 在 meta.chrome === false 时只渲染 RouterView）----
      /**
       * `/` = **未登录首页**，渲染的就是登录后的那张工作台首页（`HomePage`），
       * 以 `visitor` 形态：不请求客户数据、右上角给「登录 / 注册」。
       * 用户要求「访问 IP 或域名看到的首页就是这张截图」——所以不另写一份
       * 营销页（`LandingPage.vue` 已删除），避免两套首页分叉。
       */
      {
        path: '',
        name: 'landing',
        component: HomePage,
        props: { visitor: true },
        meta: { public: true, chrome: false, title: 'SparkRise' },
      },
      {
        path: 'login',
        name: 'login',
        component: LoginPage,
        meta: { public: true, chrome: false, title: '登录' },
      },
      {
        // 自助注册（与邀请链接并存）：注册成功不发会话，跳 `/login` 登录一次
        path: 'register',
        name: 'register',
        component: RegisterPage,
        meta: { public: true, chrome: false, title: '注册' },
      },
      {
        // P-025：一次性邀请领取；token 只从 fragment 读，读完立刻清地址（`23` §12）
        path: 'invite',
        name: 'invite',
        component: InvitePage,
        meta: { public: true, chrome: false, title: '邀请领取' },
      },

      // ---- 登录后页面 ----
      /**
       * 范围面板**不再由路由挂载**：`AppShell` 对每个 `chrome !== false` 的
       * 页面都会渲染 `WorkspaceShell`（左侧范围面板）。以前只有 `/home` 套壳，
       * 于是直接打开 `/assets` 的用户看到的是一句「请先在左上角的范围面板…」
       * 而页面上并没有面板——死路。这里保留一条扁平清单即可。
       */
      { path: 'home', name: 'home', component: HomePage, meta: { title: '主页' } },
      // P-002 素材库管理
      { path: 'libraries', name: 'libraries', component: LibrariesPage, meta: { title: '素材库', capability: 'asset_manage' } },
      // P-004 素材（含品牌 tab）；FE-02B 实装：私有直传 + 游标分页 + 版本/许可
      {
        path: 'assets',
        name: 'assets',
        component: () => import('@/pages/assets/AssetsPage.vue'),
        meta: { title: '素材', capability: 'asset_manage' },
      },
      // P-005 知识来源
      { path: 'knowledge', name: 'knowledge', component: () => import('@/pages/knowledge/KnowledgePage.vue'), meta: { title: '知识库', capability: 'asset_manage' } },
      // P-006 数字人
      { path: 'avatars', name: 'avatars', component: () => import('@/pages/avatars/AvatarsPage.vue'), meta: { title: '数字人', capability: 'asset_manage' } },
      // P-007 模型目录
      { path: 'models', name: 'models', component: () => import('@/pages/models/ModelsPage.vue'), meta: { title: '模型', capability: 'asset_manage' } },
      // P-008 规划（大日历 + 脚本同页）；FE-03A 实装：月/周视图 + 同页修订编辑
      {
        path: 'plan',
        name: 'plan',
        component: () => import('@/pages/planning/PlanningPage.vue'),
        meta: { title: '规划', capability: 'plan_manage' },
      },
      // P-009 脚本（content_id 必需）；FE-03B 实装：完整分镜 + 修订历史 + 确认/回退
      {
        path: 'script',
        name: 'script',
        component: () => import('@/pages/script/ScriptPage.vue'),
        meta: { title: '脚本', capability: 'plan_manage' },
      },
      // P-010 生成；FE-04A 实装：报价确认 + 幂等提交 + 超时查单
      {
        path: 'generate',
        name: 'generate',
        component: () => import('@/pages/generation/GenerationPage.vue'),
        meta: { title: '生成', capability: 'content_edit' },
      },
      // P-011 预览（`23` §3 `/preview`）；FE-04B 实装：先快照再 SSE + 断线重放
      { path: 'preview', name: 'preview', component: () => import('@/pages/preview/PreviewPage.vue'), meta: { title: '预览', capability: 'content_edit' } },
      // P-012 成品；FE-05B 实装：版本 / 能力分离 / 短签名下载 / 异步导出
      {
        path: 'products',
        name: 'products',
        component: () => import('@/pages/products/ProductsPage.vue'),
        meta: { title: '成品', capability: 'content_edit' },
      },
      // P-013 编辑（`task_id` 必需、`edit_id` 可选）；FE-05A 实装：
      // 时间轴/版本/局部再生/409 对比/显式建稿（GET 不建版本）
      {
        path: 'edit',
        name: 'edit',
        component: () => import('@/pages/editing/EditingPage.vue'),
        meta: { title: '编辑', capability: 'content_edit' },
      },
      // P-014 发布；FE-06A 实装：每平台独立提交 / unknown 查单 / 部分成功 / 授权 dialog 共用
      {
        path: 'publish',
        name: 'publish',
        component: () => import('@/pages/publishing/PublishingPage.vue'),
        meta: { title: '发布', capability: 'publish' },
      },
      // P-015 平台授权宿主（与 /publish?auth=1 共用同一个 Dialog）
      {
        path: 'auth',
        name: 'authorization',
        component: () => import('@/pages/publishing/AuthorizationHostPage.vue'),
        meta: { title: '平台授权', capability: 'publish' },
      },
      // P-016 数据洞察；FE-06B 实装：导入错误行 / 0 分母 / 重复窗口 / 报告入口
      {
        path: 'data',
        name: 'data',
        component: () => import('@/pages/insight/InsightPage.vue'),
        meta: { title: '数据', capability: 'data_view_export' },
      },
      // P-017 报告；FE-06B 实装：type/id 校验（缺参零请求）+ 结论/证据/建议采纳
      {
        path: 'report',
        name: 'report',
        component: () => import('@/pages/report/ReportPage.vue'),
        meta: { title: '报告', capability: 'data_view_export' },
      },
      // P-018 爆款导入；FE-06C 实装：链接/文本/文件 + 授权声明 + 游标历史
      {
        path: 'viral',
        name: 'viral',
        component: () => import('@/pages/viral/ViralPage.vue'),
        meta: { title: '爆款拆解', capability: 'content_edit' },
      },
      // P-019 爆款报告；FE-06C 实装：证据（结构/钩子/降级）+ 仿写设置
      {
        path: 'viral/report',
        name: 'viral-report',
        component: () => import('@/pages/viral-report/ViralReportPage.vue'),
        meta: { title: '爆款报告', capability: 'content_edit' },
      },
      // P-020 爆款改写结果；FE-06C 实装：多版本 + 确认锁版本 + 交接已提交
      {
        path: 'viral/result',
        name: 'viral-result',
        component: () => import('@/pages/viral-result/ViralResultPage.vue'),
        meta: { title: '爆款改写', capability: 'content_edit' },
      },
      // P-021 设置（可深链 overlay；关闭回来源路径 —— 见 SettingsHostPage 注释）
      { path: 'settings', name: 'settings', component: SettingsHostPage, meta: { title: '设置' } },
      // P-023 当前库内品牌 profile 列表
      { path: 'brands', name: 'brands', component: BrandsPage, meta: { title: '品牌', capability: 'brand_profile' } },
      // P-026 本人会话列表（新建/列表；后端按账号隔离，不展示团队会话）
      { path: 'agent', name: 'agent', component: AgentPage, meta: { title: 'AI 对话', capability: 'conversation_use' } },
      // P-027 单条会话（同一组件按 conversationId 恢复消息/本轮 run/SSE）
      { path: 'agent/:conversationId', name: 'agent-conversation', component: AgentPage, meta: { title: 'AI 对话', capability: 'conversation_use' } },
    ],
  },

  // P-003 `/brand` 不是页面，是到 `/assets?tab=brand` 的别名重定向（保留合法 query）
  {
    path: '/brand',
    name: 'brand-legacy',
    redirect: (to) => ({
      path: '/assets',
      query: { ...to.query, tab: 'brand' },
    }),
  },

  // 未知路径：可恢复错误，不静默跳首页（语义不同于 `_NotReady` 的「未实现」）
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: NotFoundPage,
    meta: { public: true, chrome: false, title: '页面不存在' },
  },
]
