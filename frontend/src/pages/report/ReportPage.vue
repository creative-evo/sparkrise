<script setup lang="ts">
/**
 * P-017 报告（`23` §3：「`type`/`id` 校验，单条/批次报告与建议」）。
 *
 * ## 缺参不猜
 *
 * `23` §2 原文「缺 ID 显示可恢复错误，不猜全局第一条」。所以 `type` 或 `id`
 * 缺失、`type` 不在后端枚举里时：**一个请求都不发**，直接给可恢复错误 +
 * 返回 `/data` 的链接。猜一份报告 = 让用户在别人的数据上下结论。
 *
 * ## 结论为空是真实状态
 *
 * `IN-05` 在证据窗口内没有观察记录时把 `evidence_status` 置为
 * `insufficient` 且 `conclusion` 留空。页面必须**如实显示「数据不足」**，
 * 而不是把空字符串渲染成一页看起来正常的报告。
 *
 * ## 建议从哪来
 *
 * 后端没有「列出报告建议」的接口（只有 `IN-07` 的采纳命令），所以这里只展示
 * 报告证据里明确带 `suggestion_id` 的条目，并允许按建议 ID 手工采纳；
 * 不虚构一个建议列表。
 *
 * ## 采纳 ≠ 已应用
 *
 * `IN-07` 只受理命令（202、`applied=false`），改计划的落地在 plan 模块。
 * 页面措辞固定为「已受理，等待计划确认」。
 */
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type { InsightReportView } from '@/shared/api/types'
import {
  EvidenceList,
  SuggestionApply,
  evidenceStatusLabel,
  extractSuggestions,
  parseReportQuery,
  reportTypeLabel,
} from '@/features/inspect-report'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const route = useRoute()
const session = useSessionStore()
const context = useContextStore()

const canView = computed(() => session.hasCapability(CAPABILITY.DATA_VIEW_EXPORT))
const canApply = computed(() => session.hasCapability(CAPABILITY.PLAN_MANAGE))

const parsed = computed(() => parseReportQuery(route.query as Record<string, unknown>))

const reportQuery = useQuery({
  queryKey: computed(() =>
    parsed.value.ok
      ? scopedQueryKey(context.scopeKey, 'insight', 'report', parsed.value.id)
      : scopedQueryKey(context.scopeKey, 'insight', 'report', 'invalid'),
  ),
  queryFn: ({ signal }) => {
    const id = parsed.value.ok ? parsed.value.id : ''
    return api.get<InsightReportView>(
      `/api/v1/insight/reports/${encodeURIComponent(id)}`,
      { signal },
    )
  },
  // 参数不合法时**一律 disabled**：零请求，避免用空 id 去打后端
  enabled: computed(() => parsed.value.ok && session.authenticated && canView.value),
})

const report = computed<InsightReportView | null>(() => reportQuery.data.value ?? null)

const reportError = computed(() => {
  const value = reportQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const suggestions = computed(() => (report.value ? extractSuggestions(report.value.evidence) : []))

/** 点「采纳」时把建议 ID 送进下方表单（不直接提交：目标计划要用户选）。 */
const presetSuggestionId = ref<string | undefined>(undefined)

function pickSuggestion(suggestionId: string): void {
  presetSuggestionId.value = suggestionId
  if (typeof document !== 'undefined') {
    document.getElementById('suggestion-apply')?.scrollIntoView?.({ behavior: 'smooth' })
  }
}

/** 地址栏 `type` 与报告真实类型不一致时如实提示，不替用户「纠正」地址。 */
const typeMismatch = computed(() => {
  if (!parsed.value.ok || !report.value) {
    return null
  }
  return report.value.report_type === parsed.value.type
    ? null
    : `地址栏 type=${parsed.value.type}，报告实际类型是 ${report.value.report_type}`
})
</script>

<template>
  <div class="sr-page report">
    <!-- 缺参 / 非法 type：可恢复错误，且没有任何请求 -->
    <template v-if="!parsed.ok">
      <States
        kind="error"
        title="报告地址不完整"
        :description="`${parsed.problem.message}。请从数据页选择一份报告进入。`"
      />
      <p class="report__recover">
        <RouterLink to="/data">返回数据页</RouterLink>
        <span class="sr-muted">
          正确的地址形如 <code>/report?type=content_performance&amp;id=rep_...</code>
        </span>
      </p>
    </template>

    <template v-else>
      <header class="report__head">
        <div>
          <h1>报告</h1>
          <p class="sr-muted">
            {{ reportTypeLabel(parsed.type) }} ·
            <code>{{ parsed.id }}</code>
          </p>
        </div>
        <div class="sr-row">
          <RouterLink to="/data">返回数据页</RouterLink>
          <Button :loading="reportQuery.isFetching.value" @click="reportQuery.refetch()">
            刷新
          </Button>
        </div>
      </header>

      <States
        v-if="reportQuery.isPending.value"
        kind="loading"
        title="正在读取报告…"
      />

      <States
        v-else-if="reportError"
        kind="error"
        title="报告读取失败"
        :description="reportError.message"
        :trace-id="reportError.traceId || undefined"
        retryable
        @retry="reportQuery.refetch()"
      />

      <template v-else-if="report">
        <p v-if="typeMismatch" class="sr-banner sr-banner--warning">
          {{ typeMismatch }}：以报告本身的类型为准，请回到数据页重新进入。
        </p>

        <section class="sr-card report__body" aria-labelledby="report-body-title">
          <h2 id="report-body-title" class="sr-card__title">报告正文</h2>
          <dl class="sr-dl report__meta">
            <dt>报告 ID</dt>
            <dd><code>{{ report.report_id }}</code></dd>
            <dt>类型</dt>
            <dd>{{ reportTypeLabel(report.report_type) }}</dd>
            <dt>目标</dt>
            <dd><code>{{ report.target_id }}</code></dd>
            <dt>证据状态</dt>
            <dd>{{ evidenceStatusLabel(report.evidence_status) }}</dd>
            <dt>数据指纹</dt>
            <dd><code>{{ report.data_hash || '—' }}</code></dd>
            <dt>结论版本</dt>
            <dd>revision {{ report.revision }} · {{ report.result_schema_version }}</dd>
          </dl>

          <States
            v-if="!report.conclusion"
            kind="empty"
            title="数据不足，未生成结论"
            description="证据窗口内没有指标数据，后端按规则留空结论，不编造效果。请回到数据页导入指标后重新生成报告。"
          />
          <p v-else class="report__conclusion">{{ report.conclusion }}</p>
        </section>

        <section class="sr-card report__evidence" aria-labelledby="report-evidence-title">
          <h2 id="report-evidence-title" class="sr-card__title">证据</h2>
          <EvidenceList :evidence="report.evidence" />
        </section>

        <section class="sr-card report__suggestions" aria-labelledby="report-suggestions-title">
          <h2 id="report-suggestions-title" class="sr-card__title">建议</h2>

          <States
            v-if="suggestions.length === 0"
            kind="empty"
            title="这份报告没有可采纳的建议条目"
            description="后端未提供「列出报告建议」的查询接口，只有采纳命令；如手上有建议 ID，可在下方直接采纳。"
          />

          <ul v-else class="report__suggestion-list">
            <li v-for="item in suggestions" :key="item.suggestionId" class="report__suggestion">
              <div>
                <p class="report__suggestion-text">{{ item.text }}</p>
                <p class="sr-muted report__suggestion-meta">
                  建议 <code>{{ item.suggestionId }}</code>
                  <template v-if="item.status"> · 状态 {{ item.status }}</template>
                  <template v-if="item.applied"> · 已应用</template>
                </p>
              </div>
              <Button :disabled="item.applied" :disabled-reason="item.applied ? '该建议已应用' : undefined" @click="pickSuggestion(item.suggestionId)">
                采纳
              </Button>
            </li>
          </ul>

          <div id="suggestion-apply" class="report__apply">
            <SuggestionApply :can-apply="canApply" :preset-suggestion-id="presetSuggestionId" />
          </div>
        </section>
      </template>
    </template>
  </div>
</template>

<style scoped>
.report {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-4);
}

.report__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
}

.report__recover {
  display: flex;
  align-items: center;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
  margin: 0;
}

.report__body,
.report__evidence,
.report__suggestions {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.report__meta {
  font-size: 13px;
}

.report__conclusion {
  margin: 0;
  white-space: pre-wrap;
  line-height: 1.7;
}

.report__suggestion-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
}

.report__suggestion {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  padding: var(--sr-space-3);
}

.report__suggestion-text {
  margin: 0 0 var(--sr-space-1);
}

.report__suggestion-meta {
  margin: 0;
  font-size: 12px;
}

.report__apply {
  border-top: 1px dashed var(--sr-color-border);
  padding-top: var(--sr-space-3);
}
</style>
