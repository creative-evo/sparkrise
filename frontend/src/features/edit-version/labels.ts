/**
 * 编辑页的文案映射：**后端枚举一律不许原样上屏**。
 *
 * 页面文本出现 `draft|ready|failed|queued|running|succeeded|confirmed`
 * 这类英文原始枚举，等于把服务端实现细节丢给用户看。这里把编辑版本状态、
 * run 状态、`kind` 统一成中文，并且在遇到没见过的取值时**保留原值**
 * （而不是编一个中文名）——宁可露出一个生词，也不要翻译成错的。
 */

import type { EditVersionView } from '@/shared/api/types'

/** 编辑版本状态（`production_edit_version.status`）。 */
const EDIT_STATUS_LABEL: Readonly<Record<string, string>> = {
  editing: '编辑中',
  rendering: '渲染中',
  rendered: '已出片',
  confirmed: '已确认',
  published: '已发布',
  failed: '失败',
  archived: '已归档',
}

export function editStatusLabel(status: string | null | undefined): string {
  if (!status) {
    return '未知'
  }
  return EDIT_STATUS_LABEL[status] ?? status
}

/**
 * 「已确认成品：是/否」。
 *
 * 只在**服务端已有确认痕迹**时说是：`PR-06` 成功即把状态打到 `rendering`
 * 并登记 `render_run_id`，出片后才有 `artifact_id`。
 *
 * 刻意**不看 `is_draft`**：确认动作不会把 `is_draft` 翻成 0（后端只在建版时
 * 写它），用它做闸门会让「已确认成品」永远是「否」——那才是假状态。
 */
export function isFinalConfirmed(view: EditVersionView | null): boolean {
  if (!view) {
    return false
  }
  if (view.artifact_id) {
    return true
  }
  return view.status === 'rendering' || view.status === 'confirmed' || view.status === 'published'
}

/** run / 任务状态（`common/workflow.py` + 业务态）。 */
const RUN_STATUS_LABEL: Readonly<Record<string, string>> = {
  queued: '排队中',
  running: '执行中',
  awaiting_approval: '等待审核',
  reconciling: '对账中',
  succeeded: '已成功',
  failed: '已失败',
  cancelled: '已取消',
  dead: '已终止',
  unknown: '状态未知',
  pending: '待处理',
  ready: '已就绪',
  editing: '编辑中',
  rendering: '渲染中',
  confirmed: '已确认',
}

export function runStatusLabel(status: string | null | undefined): string {
  if (!status) {
    return '未知'
  }
  return RUN_STATUS_LABEL[status] ?? status
}

/** `EditRunAccepted.run_type`。 */
const RUN_TYPE_LABEL: Readonly<Record<string, string>> = {
  'production.render_confirm': '渲染确认',
  'production.regen_shot': '镜头重生成',
  'production.audio_generate': '音频重生成',
}

export function runTypeLabel(runType: string | null | undefined): string {
  if (!runType) {
    return '子任务'
  }
  return RUN_TYPE_LABEL[runType] ?? runType
}

/** 原型「参数」页签的三个下拉（文案逐字照抄原型）。 */
export const VOICE_OPTIONS = ['自然女声', '沉稳男声'] as const
export const STYLE_OPTIONS = ['暖色调 · 生活感', '冷色调 · 科技感'] as const
export const SHOT_PARAM_OPTIONS = ['中近景 · 平稳运镜', '特写 · 快速切换'] as const

/** `style_params` 里的键名（后端是自由 dict，前端自己定契约）。 */
export const STYLE_PARAM_KEYS = {
  voice: 'voice', // 与 `production_edit_version.voice` 列同步，见页面注释
  style: 'visual_style',
  shot: 'shot_param',
  bgm: 'bgm',
} as const

export type EditorTab = 'params' | 'subtitle' | 'version' | 'regen'

export const EDITOR_TABS: ReadonlyArray<{ value: EditorTab; label: string }> = [
  { value: 'params', label: '参数' },
  { value: 'subtitle', label: '字幕' },
  { value: 'version', label: '版本' },
  { value: 'regen', label: '局部重生成' },
]
