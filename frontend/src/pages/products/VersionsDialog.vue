<script setup lang="ts">
/**
 * 单个任务的**编辑版本**列表（PR-09，游标分页）。
 *
 * 为什么版本挂在任务下而不是独立一页：后端的 `GET /production/edit-versions`
 * 要求 `task_id` 或 `artifact_id` 至少给一个（不给就是全租户扫描），所以
 * 「版本」天然是某个成品的历史，不能做成全局列表。`next_cursor === null`
 * 即到底，不画「加载更多」。
 */
import { computed } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError } from '@/shared/api/errors'
import { formatDateTime } from '@/shared/lib/dates'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'
import type { EditVersionListResponse, GenerationTaskSummary } from '@/shared/api/types'

const props = defineProps<{
  open: boolean
  task: GenerationTaskSummary | null
  canEdit: boolean
}>()

const emit = defineEmits<{
  'update:open': [boolean]
  edit: [editId: string]
}>()

const context = useContextStore()

const versionsQuery = useInfiniteQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'production', 'edit-versions', props.task?.task_id ?? 'none'),
  ),
  queryFn: ({ pageParam, signal }) =>
    api.get<EditVersionListResponse>('/api/v1/production/edit-versions', {
      query: { task_id: props.task?.task_id ?? '', cursor: pageParam, limit: 20 },
      signal,
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => lastPage.next_cursor,
  enabled: computed(() => props.open && Boolean(props.task?.task_id) && props.canEdit),
})

const versions = computed(
  () => versionsQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)

const loadError = computed(() => {
  const value = versionsQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const isEmpty = computed(
  () => !versionsQuery.isPending.value && !loadError.value && versions.value.length === 0,
)

const editReason = computed(() =>
  props.canEdit ? undefined : '当前角色没有内容编辑能力（content_edit）',
)
</script>

<template>
  <Dialog :open="props.open" title="编辑版本" @update:open="emit('update:open', $event)">
    <p class="sr-muted versions__hint">
      任务 {{ props.task?.task_id }} 的编辑版本（按时间倒序）。标记「当前成品」的那一版就是本卡片的产物。
    </p>

    <States v-if="versionsQuery.isPending.value" kind="loading" />

    <States
      v-else-if="loadError"
      kind="error"
      :title="loadError.message"
      :description="`error=${loadError.code}${loadError.reason ? ` / reason=${loadError.reason}` : ''}`"
      :trace-id="loadError.traceId"
      retryable
      @retry="versionsQuery.refetch()"
    />

    <States
      v-else-if="isEmpty"
      kind="empty"
      title="这个任务还没有编辑版本"
      description="版本在进入编辑并保存后才会出现；草稿版本不产出成品。"
    />

    <template v-else>
      <ul class="versions">
        <li v-for="version in versions" :key="version.edit_id" class="versions__row">
          <div>
            <p class="versions__title">
              v{{ version.version_no }}
              <span v-if="version.is_draft" class="sr-tag">草稿</span>
              <span v-if="version.artifact_id === props.task?.artifact_id" class="sr-tag sr-tag--granted">
                当前成品
              </span>
            </p>
            <p class="sr-muted versions__meta">
              状态 {{ version.status }} · {{ formatDateTime(version.created_at) }} · 版本
              {{ version.edit_id.slice(0, 8) }}
            </p>
          </div>
          <Button
            :disabled="!props.canEdit"
            :disabled-reason="editReason"
            @click="emit('edit', version.edit_id)"
          >
            进入编辑
          </Button>
        </li>
      </ul>

      <!-- next_cursor 是「还有没有下一页」的唯一真值 -->
      <div v-if="versionsQuery.hasNextPage.value" class="sr-row versions__more">
        <Button
          :loading="versionsQuery.isFetchingNextPage.value"
          @click="versionsQuery.fetchNextPage()"
        >
          加载更多版本
        </Button>
      </div>
    </template>

    <template #footer>
      <Button @click="emit('update:open', false)">关闭</Button>
    </template>
  </Dialog>
</template>

<style scoped>
.versions {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  max-height: 50vh;
  overflow: auto;
}

.versions__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-3);
  border-bottom: 1px solid var(--sr-color-border);
  padding-bottom: var(--sr-space-2);
}

.versions__title {
  margin: 0;
  display: flex;
  align-items: center;
  gap: var(--sr-space-2);
  font-weight: 600;
}

.versions__meta,
.versions__hint {
  margin: 0;
  font-size: 12px;
}

.versions__more {
  margin-top: var(--sr-space-3);
}
</style>
