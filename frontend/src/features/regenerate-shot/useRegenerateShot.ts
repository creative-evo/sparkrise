/**
 * 镜头局部再生：报价 → 绑定父 revision → 幂等提交。
 *
 * ## 为什么父 revision 必须在这里钉死
 *
 * `PR-07` 把 `parent_edit_revision` 写进 run 输入，worker 应用结果前与当前
 * `revision` 比对。如果前端在提交时才「读一下当前 revision」，用户在报价与
 * 提交之间保存了草稿，就会把一个**看过旧画面**的报价绑到一个**新版本**上——
 * 结果被直接采纳，用户看到的画面被悄悄换掉。
 *
 * 所以：报价成功那一刻记下 `boundRevision`；提交时若当前 revision 已不是它，
 * **拒绝提交并提示重新报价**，而不是悄悄换成新 revision。
 *
 * ## 为什么没有报价就不能提交
 *
 * 后端 `_require_priced` 对缺 `pricing_policy_id` / `quoted_points<=0` 直接
 * 503 `E0011`（「未配置动作定价不发供应商请求」）。前端先拦一次，用户看到的
 * 是「该动作暂未开放」，而不是一个像系统故障的 503。
 */

import { computed, ref } from 'vue'

import { toApiError } from '@/shared/api/errors'
import type { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import type { EditRunAccepted, PointsQuoteView, Revision } from '@/shared/api/types'

import { requestShotRegeneration, requestShotRegenQuote } from '@/features/edit-timeline/api'

export type ShotRegenFailure =
  | 'policy_missing' // E0011：动作定价未配置，功能整体不可用
  | 'revision_conflict' // 父版本已变（409）
  | 'budget' // 积分不足
  | 'other'

export function classifyShotRegenError(error: ApiError): ShotRegenFailure {
  const reason = error.reason
  if (error.code === 'E0011' || reason === 'POLICY_MISSING') {
    return 'policy_missing'
  }
  if (reason === 'BUDGET_EXCEEDED') {
    return 'budget'
  }
  if (error.httpStatus === 409 || error.code === 'E0009' || reason === 'REVISION_CONFLICT') {
    return 'revision_conflict'
  }
  return 'other'
}

export type ShotRegenPhase = 'idle' | 'quoting' | 'quoted' | 'submitting' | 'accepted' | 'failed'

export interface UseRegenerateShotDeps {
  /** 当前编辑版本（可能还没选版本）。 */
  editId: () => string | null
  /** 当前展示的 revision（`EditVersionView.revision`）。 */
  revision: () => Revision | null
}

export function useRegenerateShot(deps: UseRegenerateShotDeps) {
  const shotId = ref('')
  const regenPrompt = ref('')

  const quote = ref<PointsQuoteView | null>(null)
  /** 报价时看到的 revision：提交必须与它一致（见文件头）。 */
  const boundRevision = ref<Revision | null>(null)
  const phase = ref<ShotRegenPhase>('idle')
  const error = ref<ApiError | null>(null)
  const accepted = ref<EditRunAccepted | null>(null)
  const idempotencyKey = ref<string | null>(null)

  const failure = computed<ShotRegenFailure | null>(() =>
    error.value ? classifyShotRegenError(error.value) : null,
  )
  const busy = computed(() => phase.value === 'quoting' || phase.value === 'submitting')
  const policyMissing = computed(() => failure.value === 'policy_missing')

  // `production.regen_shot` 执行器在 `RUN_EXECUTOR_DEFERRED`：本仓没有镜头重生成
  // 处理器。恒不可提交，避免「202 受理但什么都不发生」的假成功（与 IN-07 同理）。
  const canSubmit = computed(() => false)
  const submitBlockedReason = computed(
    () => '后端尚未实现：镜头重生成处理器未落地（PR-07 无执行器），功能暂不可用',
  )

  async function requestQuote(): Promise<void> {
    const editId = deps.editId()
    const revision = deps.revision()
    if (!editId || revision === null || !shotId.value.trim() || busy.value) {
      return
    }
    phase.value = 'quoting'
    error.value = null
    accepted.value = null
    try {
      // input_hash 参与签名：换了镜头/父版本就是另一份报价
      const result = await requestShotRegenQuote(`${editId}:${revision}:${shotId.value.trim()}`)
      // 点数功能关闭（默认）时 AC-12 报价固定 0 点，pricing_policy_id 为
      // 'points-disabled'：此时 0 点是合法的「未收费」报价，不能当「定价未配置」拒掉。
      const pointsDisabled = result.pricing_policy_id === 'points-disabled'
      if (!result.pricing_policy_id || (result.cost_points <= 0 && !pointsDisabled)) {
        // 后端已拒；这里再兜一层，避免「0 点」被当成免费
        error.value = toApiError(new Error('定价未配置'))
        phase.value = 'failed'
        return
      }
      quote.value = result as unknown as PointsQuoteView
      boundRevision.value = revision
      // 一次业务意图一个键：从报价到提交（含重试）复用
      idempotencyKey.value = newIdempotencyKey()
      phase.value = 'quoted'
    } catch (cause) {
      const apiError = toApiError(cause)
      error.value = apiError.kind === 'abort' ? null : apiError
      phase.value = error.value ? 'failed' : 'idle'
    }
  }

  async function submit(): Promise<void> {
    const editId = deps.editId()
    const currentQuote = quote.value
    const key = idempotencyKey.value
    const bound = boundRevision.value
    if (!editId || !currentQuote || !key || !canSubmit.value || bound === null) {
      return
    }
    phase.value = 'submitting'
    error.value = null
    try {
      accepted.value = await requestShotRegeneration(
        editId,
        {
          shot_id: shotId.value.trim(),
          // 关键：报价时看到的那个 revision，不是「现在的」
          parent_edit_revision: bound,
          regen_prompt: regenPrompt.value.trim() || null,
          pricing_policy_id: currentQuote.pricing_policy_id,
          quoted_points: currentQuote.cost_points,
        },
        key,
      )
      phase.value = 'accepted'
    } catch (cause) {
      const apiError = toApiError(cause)
      if (apiError.kind === 'abort') {
        phase.value = 'quoted'
        return
      }
      error.value = apiError
      phase.value = 'failed'
    }
  }

  /** 重新报价：清掉旧绑定（父 revision 可能已经变了）。 */
  function reset(): void {
    quote.value = null
    boundRevision.value = null
    idempotencyKey.value = null
    accepted.value = null
    error.value = null
    phase.value = 'idle'
  }

  return {
    shotId,
    regenPrompt,
    quote,
    boundRevision,
    phase,
    error,
    failure,
    accepted,
    busy,
    canSubmit,
    submitBlockedReason,
    policyMissing,
    requestQuote,
    submit,
    reset,
  }
}
