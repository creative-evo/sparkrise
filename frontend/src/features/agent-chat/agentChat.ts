/**
 * 私有对话的纯逻辑（合并消息 / 状态文案）。单独放这里是为了能直接单测。
 *
 * ## 为什么消息合并要按 `message_id` 去重、按 `seq` 排序
 *
 * `CH-07` 首批（无 `Last-Event-ID`）会把已提交历史**全量重放一遍**
 * （后端注释原文），而页面在订阅前又刚拉过 `CH-03`。两份数据里同一个
 * `message_id` 必然重复。如果直接 `messages.push(...)`，用户会看到同一句
 * 回答出现两次——比「少一条」更让人不信任这个界面。
 *
 * 而 `seq` 是服务端分配的单会话单调序号，所以最终顺序只能按它排，
 * 不能按「到达顺序」：重连重放、两路并行（快照 + 事件）都会打乱到达顺序。
 */

import { compareRevision } from '@/shared/api/revision'
import type { ConversationMessageView } from '@/shared/api/types'

/**
 * 合并两批消息：按 `message_id` 去重（后者覆盖前者）、按 `seq` 升序。
 *
 * 覆盖而不是保留：同一 id 后到的版本更新（例如脱敏后占位文本替换原文）。
 */
export function mergeMessages(
  current: readonly ConversationMessageView[],
  incoming: readonly ConversationMessageView[],
): ConversationMessageView[] {
  const byId = new Map<string, ConversationMessageView>()
  for (const item of current) {
    byId.set(item.message_id, item)
  }
  for (const item of incoming) {
    const previous = byId.get(item.message_id)
    if (
      !previous ||
      compareRevision(
        item.message_revision ?? item.revision ?? '0',
        previous.message_revision ?? previous.revision ?? '0',
      ) >= 0
    ) {
      byId.set(item.message_id, item)
    }
  }
  return [...byId.values()].sort((a, b) => BigInt(a.seq) < BigInt(b.seq) ? -1 : BigInt(a.seq) > BigInt(b.seq) ? 1 : 0)
}

/** 轮次终态（`common/contracts/run_refs.py: TERMINAL_STATUSES` 的会话子集）。 */
const TERMINAL_TURN_STATUS: ReadonlySet<string> = new Set([
  'succeeded',
  'failed',
  'cancelled',
  'purged',
])

export function isTerminalTurn(status: string | null | undefined): boolean {
  return typeof status === 'string' && TERMINAL_TURN_STATUS.has(status)
}

const TURN_LABEL: Record<string, string> = {
  accepted: '已受理，等待模型',
  queued: '排队中',
  running: '生成中',
  succeeded: '已完成',
  failed: '已失败',
  cancelled: '已停止',
  purged: '会话已删除，流已终止',
}

export function turnStatusLabel(status: string | null | undefined): string {
  if (!status) {
    return ''
  }
  return TURN_LABEL[status] ?? status
}

const CONVERSATION_LABEL: Record<string, string> = {
  active: '进行中',
  archived: '已归档',
}

export function conversationStatusLabel(status: string): string {
  return CONVERSATION_LABEL[status] ?? status
}

/** 展示用的本地时间串；解析不出来就留空，不显示 `Invalid Date`。 */
export function formatMessageTime(createdAt: string): string {
  if (!createdAt) {
    return ''
  }
  const date = new Date(createdAt)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  return date.toLocaleString('zh-CN', { hour12: false })
}
