/**
 * 发布结果的判定规则（纯函数，可单测）。
 *
 * ## 为什么 `unknown` 不能被归到「成功」或「失败」
 *
 * `03` DS-* 与 `23` §5：`outcome_state=unknown` 表示「已提交，但平台回执丢了」。
 * 它两种误判都会造成事故：
 * - 当成功 → 用户以为发出去了，其实没发（少发，内容空窗）；
 * - 当失败 → 用户会重发，而平台侧可能**已经发出**，于是重复外发（平台删不掉）。
 * 所以这里只给「待确认」+ 两个安全动作（查单 / 转导出），不给结论。
 *
 * ## 为什么按平台分别汇总
 *
 * 一次外发是多条独立子任务（后端逐平台建 run）。把整批压成一个「成功/失败」
 * 会掩盖「已经发出去的那几个平台」——用户对着「失败」点重发，就把它们发了两遍。
 * 因此汇总语句永远是「X 成功 / Y 待确认 / Z 失败」，部分成功如实呈现。
 */

import type { PublishTaskView } from '@/shared/api/types'

import { platformLabel } from '@/features/connect-platform'

/** 平台结果的语义（只认后端这四种 `OUTCOME_STATES`）。 */
export type OutcomeTone = 'confirmed' | 'pending' | 'failed' | 'rejected'

export interface OutcomeView {
  /** 面向用户的说法（**不含**「已发布」以外的肯定表述） */
  label: string
  tone: OutcomeTone
  /** 能否走 DS-05 查单 */
  canReconcile: boolean
  /** 能否走 DS-06 转导出 */
  canExport: boolean
  /** 说明：为什么是这个结论 */
  explanation: string
}

/**
 * 单条子任务 → 展示语义（D3：按证据派生）。
 *
 * 优先用后端派生字段（`outbound_state` / `platform_state` / `progress_stage` /
 * `next_action` / `resend_allowed`）；旧响应没有派生字段时回退到
 * `outcome_state`，但 `confirmed` 也**不再称「已发布」**（平台已接收 ≠ 已公开），
 * `unknown` 只给查单、**不给转导出**（63 §C1.4：禁止引导手工补发）。
 *
 * 未识别的 `outcome_state` 一律按 `pending` 处理：宁可让用户多点一次「查单」，
 * 也不能把没见过的值当成成功。
 */
export function describeOutcome(task: PublishTaskView): OutcomeView {
  const outbound = task.outbound_state ?? null
  const platform = task.platform_state ?? null
  if (outbound === 'unknown') {
    return {
      label: '结果待核实，暂勿重复发布',
      tone: 'pending',
      canReconcile: true,
      canExport: false,
      explanation:
        '外发可能已发生但平台回执缺失：先按原命令查单核实，别重复发布，也不要引导手工补发。',
    }
  }
  if (outbound === 'submitted') {
    if (platform === 'public') {
      return {
        label: '已公开',
        tone: 'confirmed',
        canReconcile: false,
        canExport: false,
        explanation: '平台已核验公开（核验时间以平台回执为准）。',
      }
    }
    if (platform === 'under_review') {
      return {
        label: '审核中',
        tone: 'pending',
        canReconcile: false,
        canExport: false,
        explanation: '平台已接收，作品审核中；公开状态尚未核验。',
      }
    }
    if (platform === 'rejected') {
      return {
        label: '平台拒收',
        tone: 'rejected',
        canReconcile: false,
        canExport: true,
        explanation: '平台已接收但审核未通过：按平台原因修改后仅单目标处理，不自动重试。',
      }
    }
    return {
      label: '平台已接收，公开状态未核验',
      tone: 'confirmed',
      canReconcile: false,
      canExport: false,
      explanation:
        '平台已接收并返回回执，但不代表作品已公开可见；有审核证据才显示审核中或已公开。',
    }
  }
  if (outbound === 'rejected') {
    return {
      label: '平台拒收',
      tone: 'rejected',
      canReconcile: true,
      canExport: true,
      explanation: '平台以规则拒收（如内容违规）；改文案后仅单目标重试或转手动导出。',
    }
  }
  if (outbound === 'failed') {
    return {
      label: '发布失败（平台未创建）',
      tone: 'failed',
      canReconcile: true,
      canExport: true,
      explanation: '平台明确返回失败或未创建作品；可仅单目标重试，或转手动导出。',
    }
  }
  if (outbound === 'not_called') {
    const stage = task.progress_stage
    if (stage === 'cancelled') {
      return {
        label: '已取消',
        tone: 'pending',
        canReconcile: false,
        canExport: false,
        explanation: '任务已取消，未向平台发送任何内容。',
      }
    }
    if (stage === 'uploading' || stage === 'submitting') {
      return {
        label: '已受理、待排期或上传中',
        tone: 'pending',
        canReconcile: false,
        canExport: false,
        explanation: '正在上传/提交素材，尚未得到平台结论；此时不要重复提交。',
      }
    }
    const manual = task.next_action === 'download_or_verify'
    return {
      label: '已受理、待排期或上传中',
      tone: 'pending',
      canReconcile: false,
      canExport: manual,
      explanation: manual
        ? '该目标走导出/手机辅助：导出素材后到平台手动发布；导出不等于已发布。'
        : '已受理，尚未调用平台接口；入队不等于已发出，稍后刷新回执。',
    }
  }
  switch (task.outcome_state) {
    case 'confirmed':
      return {
        label: '平台已接收，公开状态未核验',
        tone: 'confirmed',
        canReconcile: false,
        canExport: false,
        explanation:
          '平台已接收并返回回执；公开状态尚未核验（旧「已发布」不追溯认定公开）。',
      }
    case 'unknown':
      return {
        label: '结果待核实，暂勿重复发布',
        tone: 'pending',
        canReconcile: true,
        canExport: false,
        explanation: '可能已发出，也可能没发出：先查单确认，别直接重发或引导手工补发。',
      }
    case 'failed':
      return {
        label: '发布失败',
        tone: 'failed',
        canReconcile: true,
        canExport: true,
        explanation: '平台明确返回失败；可查单复核，或转手动导出。',
      }
    case 'rejected':
      return {
        label: '平台拒收',
        tone: 'rejected',
        canReconcile: true,
        canExport: true,
        explanation: '平台以规则拒收（如内容违规）；改文案或转手动导出。',
      }
    default:
      return {
        label: `结果待核实（未识别结果）`,
        tone: 'pending',
        canReconcile: true,
        canExport: false,
        explanation: '结果值不在已知范围内，按「结果待核实」处理：先查单。',
      }
  }
}

export interface OutcomeSummary {
  total: number
  confirmed: number
  unknown: number
  failed: number
  rejected: number
  /** 如「2 成功 / 1 待确认」——不折叠成单一结论 */
  text: string
  /** 至少一个已确认、且至少一个未确认/失败 */
  partial: boolean
}

export function summarizeOutcomes(tasks: PublishTaskView[]): OutcomeSummary {
  let confirmed = 0
  let unknown = 0
  let failed = 0
  let rejected = 0
  for (const task of tasks) {
    switch (task.outcome_state) {
      case 'confirmed':
        confirmed += 1
        break
      case 'failed':
        failed += 1
        break
      case 'rejected':
        rejected += 1
        break
      default:
        unknown += 1
    }
  }
  const parts = [`${confirmed} 平台已接收`]
  if (unknown > 0) {
    parts.push(`${unknown} 待确认`)
  }
  if (failed > 0) {
    parts.push(`${failed} 失败`)
  }
  if (rejected > 0) {
    parts.push(`${rejected} 被拒收`)
  }
  return {
    total: tasks.length,
    confirmed,
    unknown,
    failed,
    rejected,
    text: parts.join(' / '),
    partial: confirmed > 0 && unknown + failed + rejected > 0,
  }
}

/** 一行任务摘要：平台名 + 冻结版本。 */
export function describeTask(task: PublishTaskView): string {
  return `${platformLabel(task.platform)} · ${task.artifact_id} rev ${task.artifact_revision}`
}

/**
 * 批准指纹（`approved_hash`）。
 *
 * `03` DS-03 要求「批准时的输入指纹，用于证明外发内容与批准内容一致」。
 * 服务端**只把它写进 `source_snapshot`，不重算**（`publishing.py`），
 * 而生成/编辑链路目前也没对外暴露内容级哈希，所以这里退化为
 * 「冻结版本标识指纹」：同一产物版本永远得到同一串，能用于事后核对
 * 「这条外发到底基于哪一版」，但**不等于**内容哈希——UI 上照此说明，
 * 不冒充「内容一致证明」。
 */
export function approvalFingerprint(parts: string[]): string {
  // FNV-1a（32 位，按两轮不同偏移拼成 64 位长度）：确定性、无依赖、足够做标识
  let h1 = 0x811c9dc5
  let h2 = 0x01000193
  const input = parts.join('|')
  for (let index = 0; index < input.length; index += 1) {
    const code = input.charCodeAt(index)
    h1 = (h1 ^ code) >>> 0
    h1 = Math.imul(h1, 0x01000193) >>> 0
    h2 = (h2 ^ (code + index)) >>> 0
    h2 = Math.imul(h2, 0x85ebca6b) >>> 0
  }
  const hex = (value: number) => value.toString(16).padStart(8, '0')
  return `${hex(h1)}${hex(h2)}`
}

/** 批次号：一次「确认外发」一个批次，便于按批查看各平台结果。 */
export function newBatchId(): string {
  const rand = Math.random().toString(36).slice(2, 10)
  return `pb_${Date.now().toString(36)}_${rand}`
}
