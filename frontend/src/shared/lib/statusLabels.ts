/**
 * 后端状态字面值 → 中文（**唯一一份**，任何页面都不要直接渲染原始枚举）。
 *
 * 为什么需要它：后端把状态当裸 `str` 回传（`insight_data_import.status`、
 * `insight_sync_task.status`、`insight_workflow_run.status` 都是 `str`），
 * 模板里写 `{{ row.status }}` 就会把 `parsing` / `retrying` 这种英文枚举
 * 漏到界面上。原型 `SparkRise(2).html` 的界面里**只有中文**。
 *
 * 未知值统一落到「未识别状态」，**不回显原值**（那正是要避免的），
 * 也不猜一个近义中文（会把「执行失败」显示成「已完成」）。需要排查时
 * 把原值放进 `data-status` 属性或提示语里，而不是当成正文。
 */

/** 洞察/导入/同步/run 四类状态共用一张表：字面值互不冲突。 */
const STATUS_LABELS: Record<string, string> = {
  // ---- run 执行态（`insight_workflow_run.status`）----
  queued: '排队中',
  pending: '排队中',
  accepted: '已受理',
  applying: '应用中',
  retrying: '重试中',
  running: '执行中',
  succeeded: '已完成',
  completed: '已完成',
  failed: '执行失败',
  dead: '已终止',
  cancelled: '已取消',
  canceled: '已取消',

  // ---- 导入批次（`insight_data_import.status`）----
  parsing: '解析中',
  parsed: '已解析',
  importing: '写入中',

  // ---- 建议（`insight_iteration_suggestion.status`）----
  draft: '草稿',
  ready: '可应用',
  dismissed: '已忽略',

  // ---- 报告证据（`evidence_status`）----
  sufficient: '证据充足',
  insufficient: '数据不足',
}

export const UNKNOWN_STATUS_LABEL = '未识别状态'

/** 状态中文化。未知值返回「未识别状态」，绝不回显英文枚举。 */
export function statusLabel(raw: string | null | undefined): string {
  if (!raw) {
    return UNKNOWN_STATUS_LABEL
  }
  return STATUS_LABELS[raw] ?? UNKNOWN_STATUS_LABEL
}

/**
 * 是否终态（终态就停止轮询）。
 *
 * 与后端 `common/contracts/run_refs.py: TERMINAL_STATUSES` 对齐，并补上
 * `timeout`（本仓 run 状态机里也是一个不再变化的终态）。
 *
 * **这是全仓唯一的终态判定**——`features/plan-calendar/labels.ts: runIsTerminal`
 * 已改为委托到这里。同一个概念两份实现时，两份的成员必然漂移（曾经一份漏了
 * `dead`，导致对死信 run 无限轮询）。
 */
export function isTerminalStatus(raw: string | null | undefined): boolean {
  return raw === 'succeeded' || raw === 'completed' || raw === 'failed' || raw === 'cancelled'
    || raw === 'canceled' || raw === 'dead' || raw === 'timeout'
}
