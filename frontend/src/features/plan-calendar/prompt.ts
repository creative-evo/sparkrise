/**
 * 「营销目标 → 提示词脚本」的本地合成、必填校验、营销周期换算。
 *
 * ## 为什么脚本是**前端本地合成**，而不是调模型
 *
 * 后端没有「按计划生成提示词」的接口（`plan/api/routes/` 下只有
 * `generation-requests`（生成日历条目）与 `export-requests`（导出），
 * 全局搜 `prompt` 路由为空）。所以这个按钮**不发请求**：它按表单里
 * 已填的真实值拼一段可编辑的提示词，写完就落在 textarea 里由用户微调。
 *
 * 这件事必须对用户说得明白，不能包装成「AI 已生成」：右栏副标题写明
 * 「基于营销目标与所选素材自动生成」，脚下另有一行小字说明「脚本按上面的
 * 营销目标自动整理，可直接修改」。**不编造**任何模型输出、不假装调过接口。
 *
 * 反过来，凡是**有**接口的动作（生成日历条目 / 新增条目 / 确认 / 导出）
 * 一律真调接口，见 `PlanningPage.vue`。
 *
 * ## 周期换算为什么放在这里
 *
 * `plan_plan.plan_period` 是自由文本（历史数据里有 `2026-12-15..2026-12-31`
 * 与 `2026-12-01 ~ 2026-12-31` 两种写法，也有中文「至」），而日历要的是
 * 「第 N 天」→ 具体日期。解析不出来的就**明确置空**由调用方显示空态，
 * 绝不默认一个 30 天假装有周期。
 */

export interface PromptForm {
  /** 品牌名（拿不到真实值时为 null，合成时写「未命名品牌」）。 */
  brandName: string | null
  stageLabel: string
  audience: string
  scene: string
  sceneCustom: string
  selling: string
  style: string
  /** 营销周期（天）。空字符串表示没填。 */
  days: string
  price: string
  platforms: readonly string[]
  /** 已选素材的展示名（真实来自素材库）。 */
  assetNames: readonly string[]
  /** 3 视图 / 6 视图：挑前几张产品图进参考。 */
  views: '3' | '6'
}

/** 7 个必填字段：`key` 与页面 `v-model` 对应，`label` 逐字照抄原型。 */
export const REQUIRED_FIELDS = [
  { key: 'stage', label: '产品阶段' },
  { key: 'audience', label: '目标人群' },
  { key: 'scene', label: '消费场景' },
  { key: 'sceneCustom', label: '自定义场景' },
  { key: 'selling', label: '核心卖点' },
  { key: 'style', label: '内容风格' },
  { key: 'days', label: '营销周期' },
] as const

export type RequiredFieldKey = (typeof REQUIRED_FIELDS)[number]['key']

export interface RequiredValues {
  stage: string
  audience: string
  scene: string
  sceneCustom: string
  selling: string
  style: string
  /** `<input type="number">` 上的 `v-model` 会被 Vue 转成 number，所以两种类型都收 */
  days: string | number
}

/**
 * 缺哪几项（按原型顺序）。
 *
 * 「营销周期」除了非空还必须是正整数：`0` / `abc` 存进计划是脏数据，
 * 日历也画不出「第 0 天」。
 */
export function missingRequiredFields(values: RequiredValues): string[] {
  const missing: string[] = []
  for (const field of REQUIRED_FIELDS) {
    // 必须 `String(...)` 再 trim：营销周期是 `<input type="number">`，Vue 的 v-model
    // 会把它转成 number，直接 `.trim()` 会抛 TypeError，按钮点了没反应
    const raw = String(values[field.key] ?? '').trim()
    if (raw === '') {
      missing.push(field.label)
      continue
    }
    if (field.key === 'days') {
      const days = Number(raw)
      if (!Number.isInteger(days) || days <= 0) {
        missing.push(`${field.label}（需为正整数天）`)
      }
    }
  }
  return missing
}

/** 缺项提示语：把「缺什么」直接写出来，而不是笼统的「请完善信息」。 */
export function missingFieldsMessage(missing: readonly string[]): string {
  if (missing.length === 0) {
    return ''
  }
  return `还有 ${missing.length} 项必填未完成：${missing.join('、')}`
}

/**
 * 合成提示词脚本（字段与措辞对齐原型 `buildPromptScript`，`SparkRise(2).html:1448-1461`）。
 *
 * 这段文字是**给投放 / 运营同学直接看懂并修改**的，所以只保留原型那几行：
 * 品牌 / 目标 / 产品素材 / 价格优惠 / 消费场景 / 核心卖点 / 投放平台 / 输出要求。
 * 原型里没有「钩子」「绝对化用语」「每天 1 条」这类模型侧行话，也不写任何内部
 * 字段名（`custom_fields` / `run` 之类）——用户看不懂，被问了也答不上来。
 *
 * 纯函数、无随机、无时间戳：同样的输入永远得到同样的文本——
 * 这样「重新生成」不会因为看不见的抖动把用户手改过的版本覆盖成另一段。
 */
export function composePromptScript(form: PromptForm): string {
  const brand = form.brandName?.trim() || '未命名品牌'
  const stage = form.stageLabel.trim()
  const audience = form.audience.trim()
  const style = form.style.trim()
  const selling = form.selling.trim()
  const price = form.price.trim() || '待补充'
  const sceneLine = [form.scene.trim(), form.sceneCustom.trim()].filter(Boolean).join(' / ')
  // 素材名取自素材库（不一定带类型后缀），所以只列名字 + 视图数，不假装知道类型
  const assetLine =
    form.assetNames.length === 0
      ? `品牌主视觉 / 产品图 · ${form.views} 视图`
      : `${form.assetNames.join('、')} · ${form.views} 视图`
  const platformLine = form.platforms.length === 0 ? '抖音' : form.platforms.join(' / ')
  const days = String(form.days ?? '').trim()

  return [
    `【品牌】${brand}`,
    `【目标】${stage} · 面向 ${audience} · 风格 ${style}`,
    `【产品素材】${assetLine}`,
    `【价格/优惠】${price}`,
    `【消费场景】${sceneLine || '通勤 / 日常'}`,
    `【核心卖点】${selling}`,
    `【投放平台】${platformLine}`,
    ...(days ? [`【营销周期】${days} 天`] : []),
    '【输出要求】30 秒竖屏 9:16 短视频分镜脚本 + 各平台标题与口播文案。',
  ].join('\n')
}

/**
 * 营销周期 → 日历起点/总天数。
 *
 * 优先用后端的 `period_start`/`period_end`（结构化字段）；缺失时按原型
 * 数据里的两种 `plan_period` 写法解析。都拿不到就返回 `null`，
 * 由页面显示「未设置周期」，不编一个 30 天。
 */
export function resolveCycle(
  periodStart: string | null,
  periodEnd: string | null,
  planPeriod: string | null,
): { start: string; end: string; totalDays: number } | null {
  const isoDate = /^\d{4}-\d{2}-\d{2}$/

  if (periodStart && isoDate.test(periodStart)) {
    const end = periodEnd && isoDate.test(periodEnd) ? periodEnd : periodStart
    const totalDays = dayDiff(periodStart, end)
    return totalDays > 0 ? { start: periodStart, end, totalDays } : { start: periodStart, end, totalDays: 1 }
  }

  const text = planPeriod ?? ''
  // `2026-12-15..2026-12-31` / `2026-12-01 ~ 2026-12-31` / `2026-12-01至2026-12-31`
  const match = /(\d{4}-\d{2}-\d{2})\D+(\d{4}-\d{2}-\d{2})/.exec(text)
  if (!match) {
    return null
  }
  const start = match[1] as string
  const end = match[2] as string
  const totalDays = dayDiff(start, end)
  if (totalDays <= 0) {
    return null
  }
  return { start, end, totalDays }
}

/** `YYYY-MM-DD` 相差天数（含首尾：同一天 = 1）。本地日期，不经 UTC。 */
function dayDiff(from: string, to: string): number {
  const a = parseDateKey(from)
  const b = parseDateKey(to)
  const ms = b.getTime() - a.getTime()
  return Math.floor(ms / 86_400_000) + 1
}

function parseDateKey(key: string): Date {
  const [y, m, d] = key.split('-').map(Number)
  return new Date(y ?? 1970, (m ?? 1) - 1, d ?? 1)
}

/** 周期内第 `offset` 天（`offset` 从 0 开始）；越界返回 null。 */
export function dayAtOffset(
  cycle: { start: string; totalDays: number },
  offset: number,
): string | null {
  if (offset < 0 || offset >= cycle.totalDays) {
    return null
  }
  const base = parseDateKey(cycle.start)
  const target = new Date(base.getFullYear(), base.getMonth(), base.getDate() + offset)
  const pad = (n: number): string => String(n).padStart(2, '0')
  return `${target.getFullYear()}-${pad(target.getMonth() + 1)}-${pad(target.getDate())}`
}
