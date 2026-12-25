<script setup lang="ts">
/**
 * 市场查询筛选器（`MarketFilters`）。
 *
 * 只渲染能力矩阵**声明过**的筛选键与排序（未声明的不出现，避免填了也被后端拒）；
 * 校验在 `marketRules.validateMarketFilterDraft`，这里只负责呈现字段级错误
 * （`role="alert"` + `aria-invalid` + `aria-describedby`，不只靠红框）。
 * 复位是显式按钮：清空草稿并通知上层重新校验。
 */
import { computed, useId } from 'vue'

import {
  DURATION_BANDS,
  FOLLOWER_BANDS,
  durationBandLabel,
  emptyMarketFilterDraft,
  filterLabel,
  followerBandLabel,
  sortLabel,
  type MarketFilterDraft,
  type MarketFilterErrors,
  type MarketFilterKey,
} from '../marketRules'
import type { MarketSortKey } from '@/shared/api/types'

const props = withDefaults(
  defineProps<{
    filters: readonly MarketFilterKey[]
    sorts: readonly MarketSortKey[]
    modelValue: MarketFilterDraft
    /** 由 `validateMarketFilterDraft` 产出的字段级错误。 */
    errors?: MarketFilterErrors
    disabled?: boolean
    disabledReason?: string | null
  }>(),
  { errors: () => ({}), disabled: false, disabledReason: null },
)

const emit = defineEmits<{
  'update:modelValue': [value: MarketFilterDraft]
  reset: []
}>()

const baseId = useId()
const ids = {
  keyword: `${baseId}-keyword`,
  category: `${baseId}-category`,
  windowStart: `${baseId}-window-start`,
  windowEnd: `${baseId}-window-end`,
  content: `${baseId}-content`,
  followerCount: `${baseId}-follower-count`,
  digg: `${baseId}-digg`,
  durations: `${baseId}-durations`,
  followerBand: `${baseId}-follower-band`,
  sort: `${baseId}-sort`,
} as const

const errorIds = computed(() => ({
  keyword: `${ids.keyword}-error`,
  category: `${ids.category}-error`,
  windowStart: `${ids.windowStart}-error`,
  windowEnd: `${ids.windowEnd}-error`,
  content: `${ids.content}-error`,
  followerCount: `${ids.followerCount}-error`,
  digg: `${ids.digg}-error`,
  durations: `${ids.durations}-error`,
  followerBand: `${ids.followerBand}-error`,
  sort: `${ids.sort}-error`,
}))

const showKeyword = computed(() => props.filters.includes('keyword'))
const showCategory = computed(() => props.filters.includes('category_id'))
const showWindow = computed(() => props.filters.includes('window'))
const showContent = computed(() => props.filters.includes('content_id'))
const showFollowerCount = computed(() => props.filters.includes('follower_count'))
const showDigg = computed(() => props.filters.includes('digg'))
const showDurations = computed(() => props.filters.includes('durations'))
const showFollowerBand = computed(() => props.filters.includes('follower_band'))
const showSort = computed(() => props.sorts.length > 0)
const hasAnyControl = computed(() => props.filters.length > 0 || props.sorts.length > 0)

function update<K extends keyof MarketFilterDraft>(key: K, value: string): void {
  emit('update:modelValue', { ...props.modelValue, [key]: value })
}

function onInput<K extends keyof MarketFilterDraft>(key: K, event: Event): void {
  const target = event.target as HTMLInputElement | HTMLSelectElement | null
  update(key, target?.value ?? '')
}

function onReset(): void {
  emit('update:modelValue', emptyMarketFilterDraft())
  emit('reset')
}
</script>

<template>
  <div class="market-filters">
    <p v-if="!hasAnyControl" class="market-filters__empty" role="status">当前条件下没有可用的筛选器</p>

    <template v-else>
      <div v-if="showKeyword" class="market-filters__field">
        <label :for="ids.keyword">{{ filterLabel('keyword') }}</label>
        <input
          :id="ids.keyword"
          :value="props.modelValue.keyword"
          type="text"
          maxlength="100"
          autocomplete="off"
          :disabled="props.disabled"
          :aria-invalid="Boolean(props.errors.keyword) || undefined"
          :aria-describedby="props.errors.keyword ? errorIds.keyword : undefined"
          @input="onInput('keyword', $event)"
        />
        <p v-if="props.errors.keyword" :id="errorIds.keyword" class="market-filters__error" role="alert">
          {{ props.errors.keyword }}
        </p>
      </div>

      <div v-if="showCategory" class="market-filters__field">
        <label :for="ids.category">{{ filterLabel('category_id') }}</label>
        <input
          :id="ids.category"
          :value="props.modelValue.categoryId"
          type="text"
          maxlength="64"
          autocomplete="off"
          :disabled="props.disabled"
          :aria-invalid="Boolean(props.errors.categoryId) || undefined"
          :aria-describedby="props.errors.categoryId ? errorIds.category : undefined"
          @input="onInput('categoryId', $event)"
        />
        <p v-if="props.errors.categoryId" :id="errorIds.category" class="market-filters__error" role="alert">
          {{ props.errors.categoryId }}
        </p>
      </div>

      <fieldset v-if="showWindow" class="market-filters__window">
        <legend>{{ filterLabel('window') }}（可选）</legend>
        <div class="market-filters__field">
          <label :for="ids.windowStart">开始日期</label>
          <input
            :id="ids.windowStart"
            :value="props.modelValue.windowStart"
            type="date"
            :disabled="props.disabled"
            :aria-invalid="Boolean(props.errors.windowStart) || undefined"
            :aria-describedby="props.errors.windowStart ? errorIds.windowStart : undefined"
            @input="onInput('windowStart', $event)"
          />
          <p
            v-if="props.errors.windowStart"
            :id="errorIds.windowStart"
            class="market-filters__error"
            role="alert"
          >
            {{ props.errors.windowStart }}
          </p>
        </div>
        <div class="market-filters__field">
          <label :for="ids.windowEnd">结束日期</label>
          <input
            :id="ids.windowEnd"
            :value="props.modelValue.windowEnd"
            type="date"
            :disabled="props.disabled"
            :aria-invalid="Boolean(props.errors.windowEnd) || undefined"
            :aria-describedby="props.errors.windowEnd ? errorIds.windowEnd : undefined"
            @input="onInput('windowEnd', $event)"
          />
          <p
            v-if="props.errors.windowEnd"
            :id="errorIds.windowEnd"
            class="market-filters__error"
            role="alert"
          >
            {{ props.errors.windowEnd }}
          </p>
        </div>
      </fieldset>

      <div v-if="showContent" class="market-filters__field">
        <label :for="ids.content">{{ filterLabel('content_id') }}</label>
        <input
          :id="ids.content"
          :value="props.modelValue.contentId"
          type="text"
          maxlength="150"
          autocomplete="off"
          :disabled="props.disabled"
          :aria-invalid="Boolean(props.errors.contentId) || undefined"
          :aria-describedby="props.errors.contentId ? errorIds.content : undefined"
          @input="onInput('contentId', $event)"
        />
        <p v-if="props.errors.contentId" :id="errorIds.content" class="market-filters__error" role="alert">
          {{ props.errors.contentId }}
        </p>
      </div>

      <div v-if="showFollowerCount" class="market-filters__field">
        <label :for="ids.followerCount">{{ filterLabel('follower_count') }}</label>
        <input
          :id="ids.followerCount"
          :value="props.modelValue.followerCount"
          type="text"
          maxlength="25"
          autocomplete="off"
          placeholder="最小值-最大值，如 1000-50000"
          :disabled="props.disabled"
          :aria-invalid="Boolean(props.errors.followerCount) || undefined"
          :aria-describedby="props.errors.followerCount ? errorIds.followerCount : undefined"
          @input="onInput('followerCount', $event)"
        />
        <p
          v-if="props.errors.followerCount"
          :id="errorIds.followerCount"
          class="market-filters__error"
          role="alert"
        >
          {{ props.errors.followerCount }}
        </p>
      </div>

      <div v-if="showDigg" class="market-filters__field">
        <label :for="ids.digg">{{ filterLabel('digg') }}</label>
        <input
          :id="ids.digg"
          :value="props.modelValue.digg"
          type="text"
          maxlength="25"
          autocomplete="off"
          placeholder="最小值-最大值，如 0-10000"
          :disabled="props.disabled"
          :aria-invalid="Boolean(props.errors.digg) || undefined"
          :aria-describedby="props.errors.digg ? errorIds.digg : undefined"
          @input="onInput('digg', $event)"
        />
        <p v-if="props.errors.digg" :id="errorIds.digg" class="market-filters__error" role="alert">
          {{ props.errors.digg }}
        </p>
      </div>

      <div v-if="showDurations" class="market-filters__field">
        <label :for="ids.durations">{{ filterLabel('durations') }}</label>
        <select
          :id="ids.durations"
          :value="props.modelValue.durations"
          :disabled="props.disabled"
          :aria-invalid="Boolean(props.errors.durations) || undefined"
          :aria-describedby="props.errors.durations ? errorIds.durations : undefined"
          @change="onInput('durations', $event)"
        >
          <option value="">不限时长</option>
          <option v-for="key in DURATION_BANDS" :key="key" :value="key">{{ durationBandLabel(key) }}</option>
        </select>
        <p v-if="props.errors.durations" :id="errorIds.durations" class="market-filters__error" role="alert">
          {{ props.errors.durations }}
        </p>
      </div>

      <div v-if="showFollowerBand" class="market-filters__field">
        <label :for="ids.followerBand">{{ filterLabel('follower_band') }}</label>
        <select
          :id="ids.followerBand"
          :value="props.modelValue.followerBand"
          :disabled="props.disabled"
          :aria-invalid="Boolean(props.errors.followerBand) || undefined"
          :aria-describedby="props.errors.followerBand ? errorIds.followerBand : undefined"
          @change="onInput('followerBand', $event)"
        >
          <option value="">不限粉丝档</option>
          <option v-for="key in FOLLOWER_BANDS" :key="key" :value="key">{{ followerBandLabel(key) }}</option>
        </select>
        <p
          v-if="props.errors.followerBand"
          :id="errorIds.followerBand"
          class="market-filters__error"
          role="alert"
        >
          {{ props.errors.followerBand }}
        </p>
      </div>

      <div v-if="showSort" class="market-filters__field">
        <label :for="ids.sort">排序方式</label>
        <select
          :id="ids.sort"
          :value="props.modelValue.sort"
          :disabled="props.disabled"
          :aria-invalid="Boolean(props.errors.sort) || undefined"
          :aria-describedby="props.errors.sort ? errorIds.sort : undefined"
          @change="onInput('sort', $event)"
        >
          <option value="">默认排序</option>
          <option v-for="key in props.sorts" :key="key" :value="key">{{ sortLabel(key) }}</option>
        </select>
        <p v-if="props.errors.sort" :id="errorIds.sort" class="market-filters__error" role="alert">
          {{ props.errors.sort }}
        </p>
      </div>

      <div class="market-filters__actions">
        <button
          type="button"
          class="market-filters__reset"
          :disabled="props.disabled"
          :title="props.disabled ? (props.disabledReason ?? undefined) : undefined"
          @click="onReset"
        >
          复位
        </button>
        <span v-if="props.disabled && props.disabledReason" class="market-filters__reason">
          {{ props.disabledReason }}
        </span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.market-filters {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3, 12px);
}

.market-filters__field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.market-filters__field label {
  font-size: 13px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.market-filters__field input,
.market-filters__field select {
  padding: 6px 8px;
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-sm, 6px);
  background: var(--sr-color-surface, #fff);
}

.market-filters__field input:focus-visible,
.market-filters__field select:focus-visible,
.market-filters__reset:focus-visible {
  outline: 2px solid var(--sr-color-primary, #6c4cf6);
  outline-offset: 1px;
}

.market-filters__window {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sr-space-2, 8px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
  padding: var(--sr-space-2, 8px) var(--sr-space-3, 12px);
  margin: 0;
}

.market-filters__window legend {
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
  padding: 0 4px;
}

.market-filters__error {
  margin: 0;
  font-size: 12px;
  color: var(--sr-color-danger, #c0392b);
}

.market-filters__empty,
.market-filters__hint,
.market-filters__reason {
  margin: 0;
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.market-filters__actions {
  display: flex;
  align-items: center;
  gap: var(--sr-space-2, 8px);
}

.market-filters__reset {
  padding: 4px 12px;
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-sm, 6px);
  background: var(--sr-color-surface, #fff);
  cursor: pointer;
}
</style>
