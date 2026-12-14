<script setup lang="ts">
/**
 * 报告证据（数字来源）：报告结论里引用的「哪份数据、哪个窗口」。
 *
 * 只做结构化展示，不画图：`evidence` 是 AI 回填的自由结构，
 * 字段名都不固定，硬画图表等于把未知数字包装成确定结论。
 */
import { computed } from 'vue'

import States from '@/shared/ui/States/States.vue'

import { toEvidenceEntries } from './reportRules'

const props = defineProps<{ evidence: unknown[] }>()

const entries = computed(() => toEvidenceEntries(props.evidence))
</script>

<template>
  <section class="evidence" aria-labelledby="evidence-title">
    <h2 id="evidence-title" class="sr-card__title">证据与数字来源</h2>

    <States
      v-if="entries.length === 0"
      kind="empty"
      title="没有证据条目"
      description="这份报告的 evidence 为空：可能是证据窗口内没有数据，或分析尚未回填。"
    />

    <ul v-else class="evidence__list">
      <li v-for="(entry, index) in entries" :key="index" class="evidence__item">
        <h3 class="evidence__title">{{ entry.title }}</h3>
        <dl class="sr-dl evidence__dl">
          <template v-for="field in entry.fields" :key="`${entry.title}-${field.label}`">
            <dt>{{ field.label }}</dt>
            <dd>{{ field.value }}</dd>
          </template>
        </dl>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.evidence__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.evidence__item {
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  padding: var(--sr-space-3);
}

.evidence__title {
  margin: 0 0 var(--sr-space-2);
  font-size: 13px;
  font-weight: 600;
}

.evidence__dl {
  font-size: 13px;
}
</style>
