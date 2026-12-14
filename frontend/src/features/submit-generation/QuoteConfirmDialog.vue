<script setup lang="ts">
/**
 * 报价确认对话框（`23` §5「提交生成先请求报价，展示点数/版本/输入摘要并确认」）。
 *
 * 三样东西必须同时出现，少一样就是让用户盲付：
 * 1. **点数** `cost_points`（服务端定价，前端不参与计算）
 * 2. **定价版本** `pricing_policy_id`（对账时能说清按哪版价格成交）
 * 3. **输入摘要**（哪个脚本版本、哪些素材、哪个模型）
 *
 * 失败文案按「原因」分，不按 HTTP 状态分：
 * - 定价未配置（E0011）→「该动作暂未开放」，**不能说成免费，也不能说成系统错误**
 * - 预算不足（E0005 + BUDGET_EXCEEDED）→「点数不足，请充值」
 * - 结果未知（网络/504）→「待核对」，并给「重新核对 / 同一幂等键重试」
 */
import { computed } from 'vue'
import { RouterLink } from 'vue-router'

import type { GenerationTaskSummary, PointsQuoteView } from '@/shared/api/types'
import { errorCodeWithRaw } from '@/shared/lib/errorLabels'
import Button from '@/shared/ui/Button/Button.vue'

import type { SummaryLine, SubmitFailure } from './generationRules'
import type { SubmitPhase } from './useSubmitGeneration'

const props = defineProps<{
  open: boolean
  quote: PointsQuoteView | null
  summary: SummaryLine[]
  phase: SubmitPhase
  failure: SubmitFailure | null
  errorMessage: string | null
  errorCode: string | null
  traceId: string | null
  reconciledTask: GenerationTaskSummary | null
  canRetry: boolean
  canClose: boolean
}>()

const emit = defineEmits<{ close: []; confirm: []; retry: []; recheck: [] }>()

const busy = computed(() => props.phase === 'submitting' || props.phase === 'reconciling')

const STATUS_TITLE: Record<SubmitPhase, string> = {
  idle: '',
  submitting: '已提交，等待受理…',
  reconciling: '网络中断：正在核对是否已创建任务（不重复提交）',
  unknown: '提交结果未知',
  accepted: '已受理',
  failed: '提交未完成',
}

const FAILURE_TITLE: Partial<Record<SubmitFailure, string>> = {
  budget: '点数不足，请充值',
  policy_missing: '该动作暂未开放（定价未配置）',
  permission: '当前角色没有生成能力（content_edit）',
  validation: '请求参数被服务端拒绝',
  key_mismatch: '幂等键与原请求内容不一致',
  revision_conflict: '数据已变化，请重新报价后再提交',
  other: '提交未完成',
}

const failureTitle = computed(() =>
  props.failure ? FAILURE_TITLE[props.failure] ?? '提交未完成' : null,
)
</script>

<template>
  <div v-if="props.open && props.quote" class="qd" role="dialog" aria-modal="true" aria-labelledby="qd-title">
    <div class="qd__panel">
      <header class="qd__header">
        <h2 id="qd-title" class="qd__title">确认生成</h2>
        <button
          type="button"
          class="qd__close"
          aria-label="关闭"
          :disabled="!props.canClose"
          :title="props.canClose ? undefined : '提交结果待核对，请先核对或用同一幂等键重试'"
          @click="emit('close')"
        >
          ×
        </button>
      </header>

      <div class="qd__body sr-stack">
        <p class="qd__lead">
          本次生成将冻结 <strong>{{ props.quote.cost_points }}</strong> 点（成功结算、失败释放）。
          确认提交前请核对下面的输入摘要——它不是装饰，是你唯一能核对「按什么生成」的地方。
        </p>

        <dl class="sr-dl qd__facts">
          <dt>点数</dt>
          <dd><strong data-test="quote-points">{{ props.quote.cost_points }}</strong> 点</dd>
          <dt>定价版本</dt>
          <dd><code>{{ props.quote.pricing_policy_id }}</code></dd>
          <dt>报价单号</dt>
          <dd><code>{{ props.quote.quote_id }}</code></dd>
          <dt>报价有效期至</dt>
          <dd><code>{{ props.quote.expires_at }}</code></dd>
        </dl>

        <h3 class="qd__subtitle">输入摘要</h3>
        <dl class="sr-dl qd__facts">
          <template v-for="line in props.summary" :key="line.label">
            <dt>{{ line.label }}</dt>
            <dd>{{ line.value }}</dd>
          </template>
        </dl>

        <!-- 进行中 -->
        <p v-if="busy" class="qd__status" role="status">{{ STATUS_TITLE[props.phase] }}</p>

        <!-- 结果未知：先查单，不盲重发 -->
        <div v-else-if="props.phase === 'unknown'" class="qd__unknown" role="alert">
          <p class="qd__status">{{ STATUS_TITLE.unknown }}</p>
          <p class="qd__note">
            请求可能已经到达服务端（只是响应没回来）。已按本内容查过任务列表，暂未发现新任务。
            请不要用新键重提：换键会再建一个任务、再冻结点数。可以「重新核对」，或用
            <strong>同一个幂等键</strong>重试。
          </p>
          <div class="sr-row">
            <Button @click="emit('recheck')">重新核对</Button>
            <Button v-if="props.canRetry" variant="primary" @click="emit('retry')">
              用同一幂等键重试
            </Button>
          </div>
        </div>

        <!-- 明确失败 -->
        <div v-else-if="props.phase === 'failed'" class="qd__error" role="alert">
          <p class="qd__status">{{ failureTitle }}</p>
          <p v-if="props.errorMessage" class="qd__note">{{ props.errorMessage }}</p>
          <p v-if="props.failure === 'budget'" class="qd__note">
            点数不足不是系统错误：账户余额（扣除已冻结）小于本次报价。充值或调额后再提交。
            <RouterLink class="qd__link" to="/settings?tab=points">前往充值 / 调整额度</RouterLink>
          </p>
          <p v-else-if="props.failure === 'policy_missing'" class="qd__note">
            平台尚未为该动作配置定价策略，因此不受理——属功能未开通，请管理员配置后再试。
          </p>
          <p v-else-if="props.failure === 'key_mismatch'" class="qd__note">
            同一幂等键已用于不同内容。关闭对话框重新报价会生成新的键；旧键对应的记录仍然保留。
          </p>
          <p
            v-if="props.errorCode"
            class="qd__note"
            :title="'原码 ' + props.errorCode"
          >
            {{ props.errorMessage ? '原因见上方提示' : errorCodeWithRaw(props.errorCode) }}
            <template v-if="props.traceId"> · 追踪编号 <code>{{ props.traceId }}</code></template>
          </p>
          <div v-if="props.canRetry" class="sr-row">
            <Button variant="primary" @click="emit('retry')">用同一幂等键重试</Button>
          </div>
        </div>

        <!-- 已受理（含超时查单命中） -->
        <div v-else-if="props.phase === 'accepted' && props.reconciledTask" class="qd__ok" role="status">
          <p class="qd__status">已查到本内容在提交后创建的任务，未重复提交</p>
          <p class="qd__note">
            任务 <code>{{ props.reconciledTask.task_id }}</code> · 状态
            <code>{{ props.reconciledTask.status }}</code> · 进度
            {{ props.reconciledTask.progress }}%。请到预览页继续观察，不要再次提交。
          </p>
        </div>

        <p class="qd__note">
          提交使用幂等键：从你点「确认生成」到出现明确结果之间，所有重试都是同一个键，
          服务端不会建出两个任务。
        </p>
      </div>

      <footer class="qd__footer">
        <Button :disabled="!props.canClose" :disabled-reason="props.canClose ? undefined : '提交结果待核对，不能关闭'" @click="emit('close')">
          取消
        </Button>
        <Button
          v-if="props.phase === 'idle'"
          variant="primary"
          :loading="busy"
          @click="emit('confirm')"
        >
          确认生成（{{ props.quote.cost_points }} 点）
        </Button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.qd {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sr-space-4);
  background: rgb(16 24 40 / 45%);
}

.qd__panel {
  width: min(640px, 100%);
  max-height: calc(100vh - 64px);
  overflow-y: auto;
  background: var(--sr-color-surface);
  border-radius: var(--sr-radius-md);
  padding: var(--sr-space-4);
  box-shadow: 0 12px 32px rgb(16 24 40 / 18%);
}

.qd__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-3);
}

.qd__title,
.qd__subtitle {
  margin: 0;
  font-size: 16px;
}

.qd__subtitle {
  font-size: 14px;
  margin-top: var(--sr-space-2);
}

.qd__close {
  border: none;
  background: none;
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
}

.qd__close:disabled {
  cursor: not-allowed;
  opacity: 0.4;
}

.qd__lead,
.qd__status,
.qd__note {
  margin: 0;
  font-size: 13px;
}

.qd__status {
  font-weight: 600;
}

.qd__note {
  color: var(--sr-color-text-muted);
}

.qd__unknown,
.qd__error,
.qd__ok {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  padding: var(--sr-space-3);
  border-radius: var(--sr-radius-sm);
  border: 1px solid var(--sr-color-border);
}

.qd__error {
  border-color: #f2b9b9;
  background: var(--sr-color-danger-weak);
}

.qd__ok {
  border-color: #b7e0c4;
  background: var(--sr-color-success-weak);
}

.qd__link {
  color: var(--sr-color-primary);
}

.qd__footer {
  display: flex;
  justify-content: flex-end;
  gap: var(--sr-space-3);
  margin-top: var(--sr-space-4);
}
</style>
