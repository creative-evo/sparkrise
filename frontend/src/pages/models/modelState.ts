/**
 * 模型页的纯函数：把 `/model-options` 的失败分类成「未配置 / 未接入 / 真故障」。
 *
 * 为什么必须分：「没有可用模型」有三种完全不同的成因，混成一句「系统故障」
 * 会让用户以为平台坏了，实际只是管理员没配策略。
 *
 * 1. `E0011` + `POLICY_MISSING` —— 准入策略未配置（`03` §19 的 E0011 语义）
 * 2. `E0007` —— 依赖未就绪（DB 未就绪 / 跨模块端口未装配）。**不看 reason**：
 *    本接口的 E0007 只可能来自「端口/DB 没起来」，与「策略没配」是两回事，
 *    混在一起会让人去配策略而实际该去查进程装配。
 *    **注意**：「目录里没有模型」「策略没交集」都是 `200 + items: []`，
 *    不走这里——它们不是故障，见 `AS-21` 的 `ModelOptions{...}` 响应。
 * 3. 其他 —— 真故障，要能把 `trace_id` 交给支持
 */

import { ApiError } from '@/shared/api/errors'
import type { Page } from '@/shared/api/types'

/**
 * 阶段名默认值。`stage` 是**自由字符串**（≤32 字符，如 `production`），
 * 不是枚举——后端 `ModelAccessPolicyRepository` 的注释与 `default_stage`
 * 说明都用 `production` 举例，所以取它作默认，同时允许用户改。
 */
export const DEFAULT_STAGE = 'production'

export type ModelOptionsFailure = 'policy_missing' | 'catalog_unavailable' | 'fault'

export function classifyModelOptionsError(error: unknown): ModelOptionsFailure | null {
  if (!error) {
    return null
  }
  if (error instanceof ApiError) {
    // E0007 优先判：它的 reason 可能是 DEPENDENCY_TIMEOUT，也可能被别的上游
    // 标成 POLICY_MISSING，但「目录取不到」这个事实一致，提示应统一
    if (error.code === 'E0007') {
      return 'catalog_unavailable'
    }
    if (error.code === 'E0011' || error.reason === 'POLICY_MISSING') {
      return 'policy_missing'
    }
  }
  return 'fault'
}

/** 分类 → 面向用户的说法（「未配置」不是故障，措辞必须区分）。 */
export const MODEL_OPTIONS_MESSAGE: Record<ModelOptionsFailure, { title: string; description: string }> = {
  policy_missing: {
    title: '模型准入策略未配置（不是系统故障）',
    description:
      '这不是系统故障。请管理员在「模型准入策略」里为当前素材库启用模型后再查看；配置前不会返回任何可选模型。',
  },
  catalog_unavailable: {
    title: '模型目录暂不可用',
    description:
      '这不是「没有模型」：服务端依赖未就绪（数据库/跨模块端口），此刻取不到目录就无法算交集。依赖恢复后重试即可，本页会直接显示可用模型。',
  },
  fault: {
    title: '模型选项未能加载',
    description: '可用下方追踪编号联系支持；请勿据此认为「没有可用模型」。',
  },
}

/** `next_cursor === null` 就是没有下一页。 */
export function nextPageCursor(page: Page<unknown>): string | undefined {
  return page.next_cursor ?? undefined
}
