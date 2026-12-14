<script setup lang="ts">
/**
 * 按钮。禁用时必须给出**原因**（`23` §6：「按钮解释禁用原因」）。
 * 有原因时用 `title` + `aria-describedby` 同时表达，键盘用户也能读到。
 */
import { computed, useId } from 'vue'

const props = withDefaults(
  defineProps<{
    variant?: 'primary' | 'default' | 'danger' | 'ghost'
    type?: 'button' | 'submit' | 'reset'
    disabled?: boolean
    loading?: boolean
    /** 禁用原因（面向用户的短句） */
    disabledReason?: string
    block?: boolean
  }>(),
  { variant: 'default', type: 'button', disabled: false, loading: false, block: false },
)

const emit = defineEmits<{ click: [MouseEvent] }>()

const reasonId = useId()
const isDisabled = computed(() => props.disabled || props.loading)
const describedBy = computed(() =>
  isDisabled.value && props.disabledReason ? reasonId : undefined,
)

function onClick(event: MouseEvent) {
  if (isDisabled.value) {
    event.preventDefault()
    return
  }
  emit('click', event)
}
</script>

<template>
  <span class="sr-button-wrap">
    <button
      class="sr-button"
      :class="[`sr-button--${props.variant}`, { 'sr-button--block': props.block }]"
      :type="props.type"
      :disabled="isDisabled"
      :aria-busy="props.loading || undefined"
      :aria-describedby="describedBy"
      :title="isDisabled ? props.disabledReason : undefined"
      @click="onClick"
    >
      <span v-if="props.loading" class="sr-button__spinner" aria-hidden="true" />
      <slot />
    </button>
    <span v-if="describedBy" :id="reasonId" class="sr-button__reason">{{ props.disabledReason }}</span>
  </span>
</template>

<style scoped>
.sr-button-wrap {
  display: inline-flex;
  flex-direction: column;
  gap: 2px;
}

.sr-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: var(--sr-space-2);
  padding: var(--sr-space-2) var(--sr-space-4);
  border-radius: var(--sr-radius-sm);
  border: 1px solid var(--sr-color-border);
  background: var(--sr-color-surface);
  color: var(--sr-color-text);
  font: inherit;
  font-weight: 500;
  cursor: pointer;
}

.sr-button:hover:not(:disabled) {
  border-color: var(--sr-color-primary);
  color: var(--sr-color-primary);
}

.sr-button:disabled {
  cursor: not-allowed;
  opacity: 0.65;
}

.sr-button--primary {
  background: var(--sr-color-primary);
  border-color: var(--sr-color-primary);
  color: #fff;
}

.sr-button--primary:hover:not(:disabled) {
  background: #1f57d0;
  color: #fff;
}

.sr-button--danger {
  border-color: var(--sr-color-danger);
  color: var(--sr-color-danger);
  background: var(--sr-color-danger-weak);
}

.sr-button--ghost {
  border-color: transparent;
  background: transparent;
}

.sr-button--block {
  width: 100%;
}

.sr-button__reason {
  font-size: 12px;
  color: var(--sr-color-text-muted);
}

.sr-button__spinner {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  border: 2px solid currentcolor;
  border-right-color: transparent;
  animation: sr-spin 0.8s linear infinite;
}

@keyframes sr-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
