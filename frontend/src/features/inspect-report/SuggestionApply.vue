<script setup lang="ts">
/**
 * 采纳建议（`IN-07`）：202 受理 ≠ 已应用。
 *
 * 后端只在路由里受理跨域命令并返回 `applied=false`——真正改计划的是 plan 模块，
 * 它确认后才会回写 `applied=1`。所以这里的措辞只能是「已受理，等待计划确认」，
 * 不能点亮「已应用」（`03` IN-07 原文：「未确认不报已应用」）。
 */
import { computed, ref, watch } from 'vue'

import { api } from '@/app/providers/http'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { parseRevisionOrNull } from '@/shared/api/revision'
import type { SuggestionApplyView } from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'

const props = defineProps<{
  /** 采纳需要 `plan_manage` + 目标计划授权（服务端再验）。 */
  canApply: boolean
  /** 从证据里认出的建议 ID（可预填）。 */
  presetSuggestionId?: string
}>()

const suggestionId = ref(props.presetSuggestionId ?? '')
const targetPlanId = ref('')
const targetPlanRevision = ref('1')
const confirmed = ref(false)

// 一条业务意图一个幂等键：网络失败重试复用同一个键，成功后换新键
let applyCommandKey = newIdempotencyKey()

const submitting = ref(false)
const error = ref<string | null>(null)
const traceId = ref<string | null>(null)
const result = ref<SuggestionApplyView | null>(null)

watch(
  () => props.presetSuggestionId,
  (value) => {
    if (value) {
      suggestionId.value = value
      result.value = null
    }
  },
)

const disabledReason = computed(() =>
  props.canApply ? undefined : '采纳建议需要 plan_manage 与目标计划授权',
)

async function submit(): Promise<void> {
  error.value = null
  traceId.value = null
  result.value = null
  if (disabledReason.value) {
    return
  }
  if (!suggestionId.value.trim() || !targetPlanId.value.trim()) {
    error.value = '建议 ID 与目标计划 ID 都是必填'
    return
  }
  // 正十进制字符串（不 Number() 丢精度；31 §1 / 31:27），校验通过后原样提交
  const revisionText = parseRevisionOrNull(targetPlanRevision.value.trim())
  if (revisionText === null) {
    error.value = '目标计划版本必须是 ≥ 1 的正十进制整数'
    return
  }
  if (!confirmed.value) {
    error.value = '请先确认要把该建议应用到目标计划'
    return
  }
  submitting.value = true
  try {
    // 合同 `31:149`：body 仅 target_plan_id / target_plan_revision / confirmed；
    // 幂等键放 Idempotency-Key 头（client 负责写入该 header）。
    const view = await api.post<SuggestionApplyView>(
      `/api/v1/insight/suggestions/${encodeURIComponent(suggestionId.value.trim())}/application-requests`,
      {
        target_plan_id: targetPlanId.value.trim(),
        target_plan_revision: revisionText,
        confirmed: true,
      },
      { idempotencyKey: applyCommandKey },
    )
    result.value = view
    applyCommandKey = newIdempotencyKey()
  } catch (caught) {
    error.value = caught instanceof ApiError ? caught.message : '采纳请求未提交'
    if (caught instanceof ApiError) {
      traceId.value = caught.traceId || null
    }
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <section class="apply" aria-labelledby="apply-title">
    <h2 id="apply-title" class="sr-card__title">采纳建议</h2>
    <p class="sr-muted apply__hint">
      后端未提供「列出报告建议」的接口，建议 ID 需从证据或上游给出。
      采纳只受理命令（202），<strong>计划模块确认后才算已应用</strong>。
    </p>

    <div class="apply__grid">
      <label class="sr-field">
        <span class="sr-field__label">建议 ID</span>
        <input v-model="suggestionId" class="sr-input" type="text" placeholder="sug_..." />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">目标计划 ID</span>
        <input v-model="targetPlanId" class="sr-input" type="text" placeholder="plan_..." />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">目标计划当前版本</span>
        <input
          v-model="targetPlanRevision"
          class="sr-input"
          type="text"
          inputmode="numeric"
          pattern="[1-9][0-9]*"
          placeholder="1"
        />
      </label>
    </div>

    <label class="apply__confirm">
      <input v-model="confirmed" type="checkbox" />
      <span>我确认把该建议应用到目标计划（plan 模块确认后才算已应用）</span>
    </label>

    <Button
      variant="primary"
      :loading="submitting"
      :disabled="Boolean(disabledReason) || !confirmed"
      :disabled-reason="disabledReason"
      @click="submit()"
    >
      采纳到计划
    </Button>

    <p v-if="error" class="sr-banner sr-banner--danger">
      {{ error }}
    </p>

    <p v-if="result" class="sr-banner" :class="result.applied ? 'sr-banner--success' : 'sr-banner'">
      <template v-if="result.applied">该建议此前已应用（未重复提交）。</template>
      <template v-else>已受理（未标记已应用）。</template>
      状态 <strong>{{ result.status }}</strong>。{{ result.note }}
    </p>
  </section>
</template>

<style scoped>
.apply {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sr-space-3);
}

.apply__hint {
  margin: 0;
  font-size: 12px;
}

.apply__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--sr-space-3);
  width: 100%;
}

.apply__confirm {
  display: inline-flex;
  align-items: flex-start;
  gap: var(--sr-space-2);
  font-size: 13px;
}
</style>
