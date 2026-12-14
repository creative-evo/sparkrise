<script setup lang="ts">
/**
 * 分镜渲染（`PL-07` 的 `storyboard` 字段）。
 *
 * 后端类型是 `list[Any] | dict[str, Any] | None`——结构自由但**结构一定存在**
 * 某种组织方式。所以这里按「镜号 + 字段」渲染成卡片列表，而不是把 JSON
 * 直接贴在 `<pre>` 里：用户要看的是镜头，不是数据格式。
 */
import { computed } from 'vue'

import { normalizeStoryboard } from './scriptRules'

const props = defineProps<{ storyboard: unknown }>()

const model = computed(() => normalizeStoryboard(props.storyboard))
</script>

<template>
  <div class="sb">
    <p v-if="model.kind === 'none'" class="sr-muted sb__none">这一版没有分镜数据。</p>

    <template v-else>
      <ul v-if="model.meta.length && model.blocks.length" class="sb__meta">
        <li v-for="field in model.meta" :key="field.label">
          <span class="sb__meta-label">{{ field.label }}</span>
          <span>{{ field.value }}</span>
        </li>
      </ul>

      <ol class="sb__blocks">
        <li v-for="block in model.blocks" :key="block.heading" class="sb__block">
          <h3 class="sb__heading">{{ block.heading }}</h3>
          <dl class="sr-dl sb__fields">
            <template v-for="field in block.fields" :key="field.label">
              <dt>{{ field.label }}</dt>
              <dd>{{ field.value }}</dd>
            </template>
          </dl>
        </li>
      </ol>
    </template>
  </div>
</template>

<style scoped>
.sb {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.sb__none {
  margin: 0;
}

.sb__meta {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: var(--sr-space-2) var(--sr-space-4);
  font-size: 13px;
}

.sb__meta-label {
  color: var(--sr-color-text-muted);
  margin-right: var(--sr-space-1);
}

.sb__blocks {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: var(--sr-space-3);
  counter-reset: shot;
}

.sb__block {
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-md);
  padding: var(--sr-space-3);
  background: var(--sr-color-surface);
}

.sb__heading {
  margin: 0 0 var(--sr-space-2);
  font-size: 14px;
  font-weight: 600;
}

.sb__fields {
  margin: 0;
  font-size: 13px;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--sr-space-1) var(--sr-space-2);
}

.sb__fields dt {
  color: var(--sr-color-text-muted);
  white-space: nowrap;
}

.sb__fields dd {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
