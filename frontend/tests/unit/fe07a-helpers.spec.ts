/**
 * FE-07A 纯逻辑单测：`readInvitationToken` 与 `mergeMessages`。
 *
 * 这两个函数各自对应一个「猜错就出事」的判断：
 * - 误解 fragment 形状 → 拿坏 token 打接口，用户看到「邀请不存在」
 * - 合并消息时不去重 → `CH-07` 首批全量重放造成同一句回答出现两次
 */

import { describe, expect, it } from 'vitest'

import { readInvitationToken, validateNewPassword } from '@/features/claim-invitation/invitation'
import { isTerminalTurn, mergeMessages } from '@/features/agent-chat/agentChat'
import type { ConversationMessageView } from '@/shared/api/types'

function message(overrides: Partial<ConversationMessageView> = {}): ConversationMessageView {
  return {
    message_id: 'msg-1',
    turn_id: 'turn-1',
    seq: 1,
    role: 'assistant',
    status: 'completed',
    content_text: '内容',
    citations: [],
    redacted_at: null,
    created_at: '2026-12-11T00:00:00Z',
    ...overrides,
  }
}

describe('readInvitationToken', () => {
  it('认 key=value 与裸值两种形状', () => {
    expect(readInvitationToken('#token=abcdefghijklmnop')).toBe('abcdefghijklmnop')
    expect(readInvitationToken('#token=abcdefghijklmnop&other=1')).toBe('abcdefghijklmnop')
    expect(readInvitationToken('#abcdefghijklmnop')).toBe('abcdefghijklmnop')
  })

  it('空、过短、无法识别的参数串一律 null（不猜）', () => {
    expect(readInvitationToken('')).toBeNull()
    expect(readInvitationToken('#')).toBeNull()
    expect(readInvitationToken('#short')).toBeNull()
    expect(readInvitationToken('#foo=bar')).toBeNull()
  })
})

describe('validateNewPassword', () => {
  it('长度与二次输入都要过（下限与后端 password_service 一致：12）', () => {
    expect(validateNewPassword('12345678901', '12345678901')[0].field).toBe('password')
    expect(validateNewPassword('123456789012', '123456789013')[0].field).toBe('confirm')
    expect(validateNewPassword('123456789012', '123456789012')).toEqual([])
  })
})

describe('mergeMessages', () => {
  it('按 message_id 去重、按 seq 升序（重放不会出现两次）', () => {
    const merged = mergeMessages(
      [message({ message_id: 'msg-2', seq: 2 })],
      [
        message({ message_id: 'msg-1', seq: 1 }),
        message({ message_id: 'msg-2', seq: 2, content_text: '更新后的内容' }),
      ],
    )
    expect(merged.map((item) => item.message_id)).toEqual(['msg-1', 'msg-2'])
    // 同一 id 后到者覆盖前者（脱敏占位替换原文的场景）
    expect(merged[1].content_text).toBe('更新后的内容')
  })
})

describe('isTerminalTurn', () => {
  it('四个终态为真，进行中为假', () => {
    expect(isTerminalTurn('succeeded')).toBe(true)
    expect(isTerminalTurn('cancelled')).toBe(true)
    expect(isTerminalTurn('running')).toBe(false)
    expect(isTerminalTurn(null)).toBe(false)
  })
})
