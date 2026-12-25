<script setup lang="ts">
/**
 * 市场查询确认卡（`QueryConfirm`）。
 *
 * 付费/配额类外部查询必须先让用户看清「将外发什么」：平台、用途、时间窗、
 * 公开条件、预计消耗与上限。**勾选绑定到当前请求的规范签名**：请求参数一变，
 * 已勾选的确认立即作废（按钮回到禁用并说明原因），必须重新确认——
 * 防止用户确认的是 A 条件、发出去的是 B 条件。
 *
 * 「取消」只发 `cancel` 事件，绝不触发 `confirm`；会话提醒（`notify=true`）时
 * 文案明确写「沿原会话继续」，不自动续发。
 */
import { computed, ref, useId, watch } from 'vue'

import Button from '@/shared/ui/Button/Button.vue'
import type {
  MarketEstimatedCost,
  MarketQueryRequest,
  MarketSessionSummary,
} from '@/shared/api/types'

import {
  describeOutboundConditions,
  estimateCostLines,
  formatSessionCallCount,
  requestSignature,
  sessionNotice,
} from '../marketRules'

const props = withDefaults(
  defineProps<{
    request: MarketQueryRequest
    estimatedCost?: MarketEstimatedCost | null
    session?: MarketSessionSummary | null
    /** 不能确认的原因（如能力过期/参数校验未通过）；有值时勾选与按钮都禁用。 */
    disabledReason?: string | null
    loading?: boolean
    confirmLabel?: string
  }>(),
  {
    estimatedCost: null,
    session: null,
    disabledReason: null,
    loading: false,
  },
)

const emit = defineEmits<{
  confirm: [request: MarketQueryRequest]
  cancel: []
}>()

const ackId = useId()
/** 已勾选确认时的请求签名；签名变了即作废（下次必须重新勾选）。 */
const ackedSignature = ref<string | null>(null)

const signature = computed(() => requestSignature(props.request))
const lines = computed(() => describeOutboundConditions(props.request))
const cost = computed(() => estimateCostLines(props.estimatedCost))
const sessionLines = computed<string[]>(() => {
  const notice = sessionNotice(props.session)
  if (notice) {
    return notice.split('；')
  }
  return props.session ? [formatSessionCallCount(props.session)] : []
})
const continuing = computed(
  () => props.request.session_acknowledge === true || props.session?.notify === true,
)
const acked = computed(() => ackedSignature.value === signature.value)
const blockedReason = computed<string | null>(() => {
  if (props.disabledReason) {
    return props.disabledReason
  }
  if (!acked.value) {
    return '请先勾选确认上述公开条件'
  }
  return null
})
const confirmDisabled = computed(() => Boolean(blockedReason.value))
const resolvedConfirmLabel = computed(
  () => props.confirmLabel ?? (continuing.value ? '确认并继续查询（沿原会话）' : '确认并发起查询'),
)

watch(signature, () => {
  // 参数变更 → 上一次确认失效，必须重新确认
  ackedSignature.value = null
})

function onAckChange(event: Event): void {
  const target = event.target as HTMLInputElement | null
  ackedSignature.value = target?.checked ? signature.value : null
}

function onConfirm(): void {
  if (confirmDisabled.value) {
    return
  }
  emit('confirm', props.request)
}

function onCancel(): void {
  emit('cancel')
}
</script>

<template>
  <section class="query-confirm" aria-label="确认市场查询" :data-request-signature="signature">
    <h3 class="query-confirm__title">确认本次市场查询</h3>

    <ul class="query-confirm__lines">
      <li v-for="line in lines" :key="line">{{ line }}</li>
    </ul>

    <dl class="query-confirm__cost">
      <div>
        <dt>客户点数</dt>
        <dd>{{ cost.points }}</dd>
      </div>
      <div>
        <dt>供应商积分</dt>
        <dd>{{ cost.provider }}</dd>
      </div>
    </dl>

    <div v-if="sessionLines.length > 0" class="query-confirm__session" role="status">
      <p v-for="(line, index) in sessionLines" :key="`${index}-${line}`" class="query-confirm__session-line">
        {{ line }}
      </p>
    </div>

    <p v-if="props.disabledReason" class="query-confirm__blocked" role="status">
      暂不能发起：{{ props.disabledReason }}
    </p>

    <label class="query-confirm__ack" :for="ackId">
      <input
        :id="ackId"
        type="checkbox"
        :checked="acked"
        :disabled="Boolean(props.disabledReason)"
        @change="onAckChange"
      />
      <span>我已确认将上述公开条件发送给外部数据来源，并已知晓预计消耗</span>
    </label>

    <div class="query-confirm__actions">
      <Button
        variant="primary"
        :disabled="confirmDisabled"
        :disabled-reason="blockedReason ?? undefined"
        :loading="props.loading"
        @click="onConfirm"
      >
        {{ resolvedConfirmLabel }}
      </Button>
      <Button variant="default" @click="onCancel">取消</Button>
    </div>
  </section>
</template>

<style scoped>
.query-confirm {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3, 12px);
  padding: var(--sr-space-4, 16px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
  background: var(--sr-color-surface, #fff);
}

.query-confirm__title {
  margin: 0;
  font-size: 15px;
}

.query-confirm__lines {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
}

.query-confirm__cost {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--sr-space-2, 8px);
  margin: 0;
  font-size: 13px;
}

.query-confirm__cost div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.query-confirm__cost dt {
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.query-confirm__cost dd {
  margin: 0;
}

.query-confirm__session {
  padding: var(--sr-space-2, 8px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-sm, 6px);
  background: var(--sr-color-surface-weak, #f5f5fa);
}

.query-confirm__session-line {
  margin: 0;
  font-size: 13px;
}

.query-confirm__blocked {
  margin: 0;
  font-size: 13px;
  color: var(--sr-color-danger, #c0392b);
}

.query-confirm__ack {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 13px;
  cursor: pointer;
}

.query-confirm__ack input:focus-visible {
  outline: 2px solid var(--sr-color-primary, #6c4cf6);
  outline-offset: 2px;
}

.query-confirm__actions {
  display: flex;
  gap: var(--sr-space-2, 8px);
  align-items: flex-start;
}
</style>
