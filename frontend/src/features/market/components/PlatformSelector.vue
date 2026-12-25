<script setup lang="ts">
/**
 * 数据来源平台选择（`PlatformSelector`）。
 *
 * - 只有 1 个可用平台：不摆一个「只有一个选项」的控件，直接写「来源：抖音」；
 * - 多个平台：原生单选框组（键盘 Tab/方向键、焦点环都来自浏览器，不自己造轮子）；
 * - 没有平台 / 被禁用：把原因用文字写出来（不只靠颜色/置灰）。
 */
import { computed, useId } from 'vue'

import type { NormalizedPlatformCapability } from '../marketRules'

const props = withDefaults(
  defineProps<{
    platforms: readonly NormalizedPlatformCapability[]
    modelValue: string | null
    /** 禁用原因（面向用户的短句）；有值时整个选择器不可操作并展示原因。 */
    disabledReason?: string | null
  }>(),
  { disabledReason: null },
)

const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

const groupName = useId()
const reasonId = useId()

const single = computed(() => (props.platforms.length === 1 ? props.platforms[0] : null))
const disabled = computed(() => Boolean(props.disabledReason))
const describedBy = computed(() => (props.disabledReason ? reasonId : undefined))

function select(platform: string): void {
  emit('update:modelValue', platform)
}
</script>

<template>
  <div class="platform-selector" :aria-describedby="describedBy">
    <!-- 单平台：静态来源说明（不是可操作控件，键盘无需停留） -->
    <p v-if="single" class="platform-selector__single" data-testid="market-source-single">
      来源：{{ single.label }}
    </p>

    <!-- 多平台：单选框组 -->
    <fieldset v-else-if="props.platforms.length > 1" class="platform-selector__group">
      <legend class="platform-selector__legend">数据来源平台</legend>
      <label
        v-for="item in props.platforms"
        :key="item.platform"
        class="platform-selector__option"
        :class="{ 'platform-selector__option--active': props.modelValue === item.platform }"
      >
        <input
          type="radio"
          :name="groupName"
          :value="item.platform"
          :checked="props.modelValue === item.platform"
          :disabled="disabled"
          :aria-describedby="describedBy"
          @change="select(item.platform)"
        />
        <span>{{ item.label }}</span>
      </label>
    </fieldset>

    <!-- 无平台：明确空态，不渲染空控件 -->
    <p v-else class="platform-selector__empty" role="status">当前没有可用的数据来源平台</p>

    <p v-if="props.disabledReason" :id="reasonId" class="platform-selector__reason" role="status">
      {{ props.disabledReason }}
    </p>
  </div>
</template>

<style scoped>
.platform-selector {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
}

.platform-selector__single {
  margin: 0;
  font-weight: 600;
}

.platform-selector__group {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sr-space-2, 8px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
  padding: var(--sr-space-2, 8px) var(--sr-space-3, 12px);
  margin: 0;
}

.platform-selector__legend {
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
  padding: 0 4px;
}

.platform-selector__option {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  border-radius: var(--sr-radius-sm, 6px);
  cursor: pointer;
}

.platform-selector__option--active {
  outline: 2px solid var(--sr-color-primary, #6c4cf6);
  outline-offset: 1px;
}

.platform-selector__option input:focus-visible {
  outline: 2px solid var(--sr-color-primary, #6c4cf6);
  outline-offset: 2px;
}

.platform-selector__empty,
.platform-selector__reason {
  margin: 0;
  font-size: 13px;
  color: var(--sr-color-text-weak, #6b6b80);
}
</style>
