<script setup lang="ts">
/**
 * 生成报告（`IN-05`）：202 受理后跳到 `/report?type=&id=`。
 *
 * 两件必须如实说的事：
 * 1. 证据窗口内没有观察记录时，后端直接 `evidence_status=insufficient` 且
 *    **结论留空**。页面要在提交前就提示「可能没有结论」，而不是等生成完
 *    才发现报告是空的。
 * 2. 202 只是受理：结论是后台 run 写的，本页不承诺「已生成」。
 */
import { computed, reactive, ref, watch } from 'vue'

import { api } from '@/app/providers/http'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { REPORT_TYPE_LABEL, REPORT_TYPE_VALUES } from '@/shared/api/types'
import type { InsightReportCreatedView, ReportType } from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'

const props = defineProps<{
  /** 生成报告是付费动作：需 data_view_export + plan_manage。 */
  canCreate: boolean
  /** 沿用顶部选择的口径版本（可为空，空的表示后端默认）。 */
  defaultCaliber: string
}>()

const emit = defineEmits<{
  created: [payload: { reportId: string; reportType: ReportType; evidenceStatus: string }]
}>()

const form = reactive({
  reportType: 'content_performance' as ReportType,
  targetId: '',
  contentId: '',
  dateFrom: '',
  dateTo: '',
  caliberVersion: props.defaultCaliber,
})

/**
 * 旧通用报告表单只保留旧 6 类：`industry_benchmark` 走 31:148 新字段
 * （`target_ids/window_start/window_end/quote/cohort_ref`），旧表单提交
 * `target_id/date_from/date_to` 会被后端 422 拒绝，所以这里过滤掉。
 * 行业对标入口在数据页「行业对标」独立区（`BenchmarkPanel`）。
 */
const LEGACY_REPORT_TYPES = REPORT_TYPE_VALUES.filter((type) => type !== 'industry_benchmark')

const submitting = ref(false)
const error = ref<string | null>(null)
const traceId = ref<string | null>(null)
const created = ref<InsightReportCreatedView | null>(null)

// 顶部口径改了，表单跟着走（用户没手改过的情况下不覆盖他的输入）
watch(
  () => props.defaultCaliber,
  (value) => {
    form.caliberVersion = value
  },
)

const disabledReason = computed(() =>
  props.canCreate ? undefined : '生成报告需要 data_view_export + plan_manage',
)

const windowInvalid = computed(
  () => Boolean(form.dateFrom && form.dateTo && form.dateTo < form.dateFrom),
)

async function submit(): Promise<void> {
  error.value = null
  traceId.value = null
  created.value = null
  if (disabledReason.value) {
    return
  }
  if (!form.targetId.trim()) {
    error.value = 'target_id 必填：报告要指向具体内容或账号'
    return
  }
  if (!form.dateFrom || !form.dateTo) {
    error.value = '证据窗口的开始与结束日期都是必填'
    return
  }
  if (windowInvalid.value) {
    error.value = '证据窗口非法：结束日期早于开始日期'
    return
  }
  submitting.value = true
  const commandId = newIdempotencyKey()
  try {
    const view = await api.post<InsightReportCreatedView>(
      '/api/v1/insight/report-requests',
      {
        report_type: form.reportType,
        target_id: form.targetId.trim(),
        content_id: form.contentId.trim() || null,
        date_from: form.dateFrom,
        date_to: form.dateTo,
        caliber_version: form.caliberVersion.trim() || null,
        command_id: commandId,
      },
      { idempotencyKey: commandId },
    )
    created.value = view
    emit('created', {
      reportId: view.report_id,
      reportType: form.reportType,
      evidenceStatus: view.evidence_status,
    })
  } catch (caught) {
    error.value = caught instanceof ApiError ? caught.message : '报告请求未提交'
    if (caught instanceof ApiError) {
      traceId.value = caught.traceId || null
    }
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <section class="report-form" aria-labelledby="report-form-title">
    <h2 id="report-form-title" class="sr-card__title">生成报告</h2>

    <div class="report-form__grid">
      <label class="sr-field">
        <span class="sr-field__label">报告类型</span>
        <select v-model="form.reportType" class="sr-input">
          <option v-for="type in LEGACY_REPORT_TYPES" :key="type" :value="type">
            {{ REPORT_TYPE_LABEL[type] }}（{{ type }}）
          </option>
        </select>
      </label>
      <label class="sr-field">
        <span class="sr-field__label">目标 ID（target_id）</span>
        <input v-model="form.targetId" class="sr-input" type="text" placeholder="内容或账号 ID" />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">内容 ID（可选）</span>
        <input v-model="form.contentId" class="sr-input" type="text" />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">证据窗口开始</span>
        <input v-model="form.dateFrom" class="sr-input" type="date" />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">证据窗口结束</span>
        <input v-model="form.dateTo" class="sr-input" type="date" />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">口径版本（可选）</span>
        <input v-model="form.caliberVersion" class="sr-input" type="text" />
      </label>
    </div>

    <p v-if="windowInvalid" class="sr-banner sr-banner--danger">
      证据窗口非法：结束日期早于开始日期（后端会拒绝）。
    </p>

    <Button
      variant="primary"
      :loading="submitting"
      :disabled="Boolean(disabledReason)"
      :disabled-reason="disabledReason"
      @click="submit()"
    >
      生成报告
    </Button>

    <p v-if="error" class="sr-banner sr-banner--danger">
      {{ error }}
    </p>

    <p v-if="created" class="sr-banner" :class="created.evidence_status === 'sufficient' ? 'sr-banner--success' : 'sr-banner--warning'">
      已受理报告 <code>{{ created.report_id }}</code>（状态 {{ created.status }}，
      证据：{{ created.evidence_status }}）。{{ created.note }}
    </p>
  </section>
</template>

<style scoped>
.report-form {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sr-space-3);
}

.report-form__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--sr-space-3);
  width: 100%;
}
</style>
