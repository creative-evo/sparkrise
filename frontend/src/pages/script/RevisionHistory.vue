<script setup lang="ts">
/**
 * 修订历史（`PL-04` 列表）。
 *
 * 列表接口**不返回指纹**（`RevisionSummary` 没有 hash 字段），所以指纹只在
 * 该版本被点开（`PL-07`）后才有值——这里如实显示「—」并给出说明，
 * 不在前端拼一个看起来像 hash 的假值。
 */
import { computed } from 'vue'

import type { RevisionSummary } from '@/shared/api/types'

import { formatDateTime, hashPrefix, isDraftRevision, revisionStatusLabel } from './scriptRules'

const props = defineProps<{
  revisions: readonly RevisionSummary[]
  selectedId: string | null
  currentRevisionId: string | null
  hashById: Record<string, string | null | undefined>
}>()

const emit = defineEmits<{ select: [string] }>()

const hasAnyHash = computed(() => Object.keys(props.hashById).length > 0)
</script>

<template>
  <section class="sr-card history" aria-labelledby="history-title">
    <h2 id="history-title" class="sr-card__title">修订历史</h2>

    <ol v-if="props.revisions.length" class="history__list">
      <li v-for="revision in props.revisions" :key="revision.script_revision_id">
        <button
          type="button"
          class="history__item"
          :class="{ 'history__item--active': revision.script_revision_id === props.selectedId }"
          :aria-current="revision.script_revision_id === props.selectedId ? 'true' : undefined"
          @click="emit('select', revision.script_revision_id)"
        >
          <span class="history__line">
            <strong>v{{ revision.version_no }}</strong>
            <span class="sr-tag">{{ revisionStatusLabel(revision.status) }}</span>
            <span v-if="isDraftRevision(revision)" class="history__draft">草稿</span>
            <span v-if="revision.script_revision_id === props.currentRevisionId" class="history__current">当前</span>
          </span>
          <span class="history__line history__meta">
            {{ formatDateTime(revision.created_at) }}
            <span aria-hidden="true">·</span>
            hash {{ hashPrefix(props.hashById[revision.script_revision_id]) }}
          </span>
          <span class="history__line history__title">{{ revision.title }}</span>
        </button>
      </li>
    </ol>

    <p v-else class="sr-muted">还没有任何修订版本。</p>

    <p v-if="!hasAnyHash" class="sr-muted history__hint">
      列表接口不返回指纹；点开某一版即可看到该版的内容指纹前缀。
    </p>
  </section>
</template>

<style scoped>
.history__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  max-height: 420px;
  overflow-y: auto;
}

.history__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  text-align: left;
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface);
  padding: var(--sr-space-2);
  font: inherit;
  cursor: pointer;
}

.history__item--active {
  border-color: var(--sr-color-primary);
  box-shadow: inset 0 0 0 1px var(--sr-color-primary);
}

.history__line {
  display: flex;
  align-items: center;
  gap: var(--sr-space-1);
  flex-wrap: wrap;
  font-size: 13px;
}

.history__meta,
.history__title {
  color: var(--sr-color-text-muted);
}

.history__title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history__draft {
  border: 1px solid var(--sr-color-warning-border, #f0c36d);
  border-radius: var(--sr-radius-sm);
  padding: 0 4px;
  font-size: 12px;
  color: var(--sr-color-warning-text, #8a5b00);
  background: var(--sr-color-warning-weak, #fff7e6);
}

.history__current {
  font-size: 12px;
  color: var(--sr-color-primary);
}

.history__hint {
  margin: var(--sr-space-2) 0 0;
  font-size: 12px;
}
</style>
