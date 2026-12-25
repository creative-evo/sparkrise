/**
 * 规划页的中文化映射 + 素材展示名（纯函数，无请求、无 Vue）。
 *
 * ## 为什么必须集中在这里
 *
 * 后端把枚举当**裸 str** 返回（`plan_plan.status`、`content_item.status`、
 * `asset_type`、`platform` 都是 `str`，不是 Python Enum），页面上任何一处
 * 直接 `{{ item.status }}` 都会把 `draft` / `confirmed` 漏到界面上。
 * 原型 `SparkRise(2).html` 只出现中文（草稿 / 已确认 / 抖音），所以
 * 展示层统一走这里的 `xxxLabel()`。
 *
 * ## 未知值怎么办
 *
 * **不回显原值**（那正是要避免的英文枚举），也不猜一个近义中文
 * （会把「生产失败」显示成「已确认」这种静默错误）。统一落到
 * `未识别状态`，并在需要排查的地方（按钮禁用原因、错误提示）附上原值。
 * 后端新增枚举时页面不会崩，只是这个词需要补映射。
 *
 * ## 素材展示名为什么不复用 `pages/assets/display.ts`
 *
 * 依赖方向是 app → pages → features → shared（`23` §1），**page 不能 import
 * page**。素材卡的展示名规则（`assetName`）只有几行，照同一套规则在
 * feature 层重写一份，比让两个页面互相 import 干净。
 */
import type { AssetView } from '@/shared/api/types'
import { isTerminalStatus } from '@/shared/lib/statusLabels'
import { platformDisplayName, platformMeta } from '@/shared/platforms/meta'

const UNKNOWN = '未识别状态'

function pick(map: Record<string, string>, raw: string): string {
  return map[raw] ?? UNKNOWN
}

// ---------------------------------------------------------------------------
// 计划 / 内容项
// ---------------------------------------------------------------------------

/** `plan_plan.product_stage` 白名单（`plan/infrastructure/.../repositories.py: PRODUCT_STAGES`）。 */
export const PRODUCT_STAGE_OPTIONS: readonly { value: string; label: string }[] = [
  { value: 'launch', label: '上市期' },
  { value: 'growth', label: '成长期' },
  { value: 'mature', label: '成熟期' },
  { value: 'decline', label: '衰退期' },
]

export function productStageLabel(raw: string): string {
  const found = PRODUCT_STAGE_OPTIONS.find((option) => option.value === raw)
  return found ? found.label : UNKNOWN
}

/** `content_item.content_type` 白名单（`CONTENT_TYPES`）。 */
export const CONTENT_TYPE_OPTIONS: readonly { value: string; label: string }[] = [
  { value: 'video', label: '短视频' },
  { value: 'image', label: '图文' },
  { value: 'article', label: '文章' },
  { value: 'audio', label: '音频' },
  { value: 'live', label: '直播' },
  { value: 'other', label: '其他' },
]

export function contentTypeLabel(raw: string): string {
  const found = CONTENT_TYPE_OPTIONS.find((option) => option.value === raw)
  return found ? found.label : UNKNOWN
}

/** `content_item.status`：`draft` 建条目、`confirmed` 确认后写入。 */
const ITEM_STATUS: Record<string, string> = {
  draft: '草稿',
  confirmed: '已确认',
  in_production: '生产中',
  producing: '生产中',
  published: '已发布',
  archived: '已归档',
  failed: '生成失败',
}

export function itemStatusLabel(raw: string): string {
  return pick(ITEM_STATUS, raw)
}

/** `plan_plan.status`（用户目标态，与 run 态分开）。 */
const PLAN_STATUS: Record<string, string> = {
  draft: '草稿',
  generating: '生成中',
  ready: '待确认',
  confirmed: '已确认',
  failed: '生成失败',
  archived: '已归档',
}

export function planStatusLabel(raw: string): string {
  return pick(PLAN_STATUS, raw)
}

/** `plan_workflow_run.status`（执行态）。 */
/**
 * `common/workflow.py:263-288` 的 `RUN_TRANSITIONS` 键集 —— **13 个，一个不少**。
 *
 * 为什么必须全量：漏一个就会渲染成「未识别状态」。实测真库里 `dead` 有 7 条
 * （重试耗尽后的死信态），而本表原来没有它——界面上就出现了「未识别状态」，
 * 用户看不出「这个任务已经彻底失败了，得重新建一个」。
 *
 * 维护方式：**加状态时同步改这里与后端 `RUN_TRANSITIONS`**，不要只改一边。
 */
const RUN_STATUS: Record<string, string> = {
  // ---- 未开始 ----
  created: '已创建',
  awaiting_reservation: '等待配额',
  queued: '排队中',
  // ---- 执行中 ----
  running: '执行中',
  retrying: '重试中',
  finalizing: '收尾中',
  // ---- 等待人工 ----
  waiting_approval: '等待确认',
  cancel_requested: '已请求取消',
  // ---- 结果未知（**不是失败**，要人工查证）----
  unknown: '结果未知',
  reconciling: '对账中',
  // ---- 终态 ----
  succeeded: '已完成',
  failed: '执行失败',
  cancelled: '已取消',
  canceled: '已取消',
  dead: '已终止（重试耗尽）',
  timeout: '已超时',
  // ---- 兼容：早期接口用过的同义词 ----
  pending: '排队中',
  accepted: '已受理',
}

export function runStatusLabel(raw: string): string {
  return pick(RUN_STATUS, raw)
}

/** 只有终态才停止轮询。 */
/**
 * 是否终态（终态就停止轮询）。
 *
 * **委托给 `shared/lib/statusLabels.ts: isTerminalStatus`**——同一个概念原本
 * 有两份实现（这里一份、那里一份），而且两份的成员还不一样：这里漏了 `dead`
 * 与 `timeout`，`dead` 是重试耗尽后的死信态（`workflow.py:288` 无出边），
 * 漏掉会导致**对已经死掉的 run 无限轮询**。合并成一份，只保留一个事实源。
 */
export function runIsTerminal(raw: string): boolean {
  return isTerminalStatus(raw)
}

// ---------------------------------------------------------------------------
// 平台
// ---------------------------------------------------------------------------

/**
 * 平台码 ↔ 中文（原型 5 个 + 后端白名单里多出的 2 个）。
 *
 * 编码与名称取自 `shared/platforms/meta.ts`（全仓唯一来源）；本文件只保留
 * 规划页自己的**选项顺序与支持集合**（原型只给 5 个 chip：dropdown 里
 * 快手在 B 站前，顺序与 meta 的规范顺序不同，不能直接照抄 `PLATFORM_CODES`）。
 * 后端白名单见 `distribution/infrastructure/persistence/repositories.py:105`
 * （`douyin/xiaohongshu/shipinhao/bilibili/kuaishou/weibo/youtube`）；未进 chip
 * 行的 weibo/youtube 在列表里有值时仍显示中文。
 */
const PLAN_PLATFORM_CODES = ['douyin', 'xiaohongshu', 'shipinhao', 'kuaishou', 'bilibili'] as const

export const PLATFORM_OPTIONS: readonly { value: string; label: string }[] = PLAN_PLATFORM_CODES.map(
  (code) => ({ value: code, label: platformDisplayName(code) }),
)

export function platformLabel(raw: string): string {
  return platformMeta(raw)?.label ?? UNKNOWN
}

export function platformsLabel(list: readonly string[]): string {
  return list.length === 0 ? '未选择' : list.map(platformLabel).join('、')
}

// ---------------------------------------------------------------------------
// 素材
// ---------------------------------------------------------------------------

const ASSET_TYPE: Record<string, string> = {
  image: '图片',
  video: '视频',
  audio: '音频',
  logo: 'LOGO',
  model3d: '3D展示',
  '3d': '3D展示',
  avatar: '数字人',
  document: '文档',
}

export function assetTypeLabel(raw: string): string {
  return ASSET_TYPE[raw] ?? '素材'
}

/**
 * 素材展示名：与 `pages/assets/display.ts: assetName` 同规则。
 *
 * `file_key` 的 basename 若是一串十六进制（上传器用内容指纹当对象键），
 * 显示指纹等于给用户看乱码，所以退回「类型素材 · 首个标签」。
 */
export function assetDisplayName(asset: AssetView): string {
  const key = asset.file_key ?? ''
  const clean = key.split('?')[0] ?? ''
  const base = clean.split('/').filter(Boolean).pop() ?? ''
  const stem = base.replace(/\.[^.]+$/, '')
  const hashed = /^[0-9a-f]{16,}$/i.test(stem)
  const type = assetTypeLabel(asset.asset_type)
  if (base !== '' && !hashed) {
    return base
  }
  const firstTag = asset.ai_tags[0] ?? asset.tags[0]
  return firstTag ? `${type}素材 · ${firstTag}` : `${type}素材`
}

/** 取引擎可用的图片素材（3 视图 / 6 视图要的是「产品图片」）。 */
export function isImageAsset(asset: AssetView): boolean {
  return asset.asset_type === 'image'
}
