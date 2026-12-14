<script setup lang="ts">
/**
 * 导入批次的**失败行**（`IN-02`）：可展开、游标分页、只说哪一行哪一列错。
 *
 * 为什么不显示「导入成功/失败」一句话：`03` IN-01 的导入是异步批处理，
 * 一部分行成功、一部分行失败是常态。只给一个笼统失败，用户不知道改哪一行；
 * 而 `safe_detail` 是后端保证**不含原始数据值**的说明（防 PII 外泄），
 * 所以这里如实展示它，不试图「还原」那一行的内容。
 */
import { computed } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type { MetricRowErrorList } from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const props = defineProps<{
  importId: string
  /** 展开时才发请求（收起状态零请求）。 */
  open: boolean
}>()

const session = useSessionStore()
const context = useContextStore()

const errorsQuery = useInfiniteQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'insight', 'row-errors', props.importId),
  ),
  queryFn: ({ pageParam, signal }) =>
    api.get<MetricRowErrorList>(
      `/api/v1/insight/metric-imports/${encodeURIComponent(props.importId)}/row-errors`,
      { query: { cursor: pageParam, limit: 50 }, signal },
    ),
  initialPageParam: null as number | null,
  getNextPageParam: (last: MetricRowErrorList) => last.next_cursor,
  enabled: computed(
    () => props.open && Boolean(props.importId) && session.authenticated,
  ),
})

const rows = computed(() => errorsQuery.data.value?.pages.flatMap((page) => page.items) ?? [])

const error = computed(() => {
  const value = errorsQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const isEmpty = computed(
  () => !errorsQuery.isPending.value && !error.value && rows.value.length === 0,
)
</script>

<template>
  <section v-if="props.open" class="row-errors" aria-label="导入失败行">
    <States v-if="errorsQuery.isPending.value" kind="loading" title="正在读取失败行…" />

    <States
      v-else-if="error"
      kind="error"
      title="失败行读取失败"
      :description="error.message"
      :trace-id="error.traceId || undefined"
      retryable
      @retry="errorsQuery.refetch()"
    />

    <States
      v-else-if="isEmpty"
      kind="success"
      title="没有失败行"
      description="该批次当前没有待处理的错误行（也可能是解析还没跑完，稍后再展开一次）。"
    />

    <template v-else>
      <p class="row-errors__summary">
        已加载 <strong>{{ rows.length }}</strong> 条失败行
        <span v-if="errorsQuery.hasNextPage.value">（还有更多，可继续加载）</span>
      </p>
      <table class="row-errors__table">
        <caption class="row-errors__caption">
          失败行明细：行号 / 列名 / 错误码（排查用）/ 安全说明（不含原始数据值）
        </caption>
        <thead>
          <tr>
            <th scope="col">行号</th>
            <th scope="col">列名</th>
            <th scope="col">错误码（排查用）</th>
            <th scope="col">说明</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.row_error_id">
            <td>{{ row.row_no }}</td>
            <td>{{ row.column_name }}</td>
            <td><code>{{ row.error_code }}</code></td>
            <td>{{ row.safe_detail }}</td>
          </tr>
        </tbody>
      </table>
      <div v-if="errorsQuery.hasNextPage.value" class="row-errors__more">
        <Button
          :loading="errorsQuery.isFetchingNextPage.value"
          @click="errorsQuery.fetchNextPage()"
        >
          加载更多失败行
        </Button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.row-errors {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  margin-top: var(--sr-space-3);
}

.row-errors__summary {
  margin: 0;
  font-size: 13px;
}

.row-errors__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.row-errors__caption {
  text-align: left;
  color: var(--sr-color-text-muted);
  font-size: 12px;
  padding-bottom: var(--sr-space-1);
}

.row-errors__table th,
.row-errors__table td {
  border-bottom: 1px solid var(--sr-color-border);
  padding: var(--sr-space-1) var(--sr-space-2);
  text-align: left;
  vertical-align: top;
}

.row-errors__table th {
  color: var(--sr-color-text-muted);
  font-weight: 500;
}
</style>
