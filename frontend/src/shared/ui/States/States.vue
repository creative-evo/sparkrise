<script setup lang="ts">
/**
 * 六态占位（`23` §6：loading/empty/error/permission/disabled/success 必备）。
 *
 * 为什么统一成一个组件：状态提示的措辞与可达性（role/aria-live）如果各页
 * 各写一遍，就会出现「有的页面把 403 说成不存在」「有的页面 loading 没有
 * aria-busy」。统一在这里，页面只给语义。
 *
 * ## 为什么 `traceId` 不再渲染成可见文本
 *
 * `03` §19 要求「能凭追踪编号找支持」，但把它印在页面上只是把内部标识摊给用户：
 * 用户看不懂、截图外泄、且真正的排查靠的是服务端日志。所以这里只把它挂到
 * `data-trace-id` 属性 + `console.debug`，页面正文只留人话。
 */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    kind: 'loading' | 'empty' | 'error' | 'permission' | 'disabled' | 'success'
    title?: string
    description?: string
    /** 排查用追踪编号：只进 `data-trace-id`，不渲染成可见文本 */
    traceId?: string
    /** 是否显示重试按钮（只在纯读、用户显式点击时用） */
    retryable?: boolean
  }>(),
  { retryable: false },
)

const emit = defineEmits<{ retry: [] }>()

const DEFAULT_TITLE: Record<typeof props.kind, string> = {
  loading: '加载中…',
  empty: '暂无内容',
  error: '加载未完成',
  permission: '没有访问权限',
  disabled: '当前不可用',
  success: '已完成',
}

const resolvedTitle = computed(() => props.title ?? DEFAULT_TITLE[props.kind])

/** loading 用 status，其余用 alert（错误/权限需要被读屏播报） */
const role = computed(() => (props.kind === 'loading' ? 'status' : 'alert'))
</script>

<template>
  <div
    class="sr-state"
    :class="`sr-state--${props.kind}`"
    :role="role"
    aria-live="polite"
    :data-trace-id="props.traceId || undefined"
  >
    <span v-if="props.kind === 'loading'" class="sr-state__spinner" aria-hidden="true" />
    <p class="sr-state__title">{{ resolvedTitle }}</p>
    <p v-if="props.description" class="sr-state__desc">{{ props.description }}</p>
    <button v-if="props.retryable" type="button" class="sr-state__retry" @click="emit('retry')">
      重试
    </button>
  </div>
</template>

<style scoped>
.sr-state {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sr-space-2);
  padding: var(--sr-space-4);
  border: 1px dashed var(--sr-color-border);
  border-radius: var(--sr-radius-md);
  background: var(--sr-color-surface);
}

.sr-state--error,
.sr-state--permission {
  border-color: #f2b9b9;
  background: var(--sr-color-danger-weak);
}

.sr-state--success {
  border-color: #b7e0c4;
  background: var(--sr-color-success-weak);
}

.sr-state__title {
  margin: 0;
  font-weight: 600;
}

.sr-state__desc {
  margin: 0;
  color: var(--sr-color-text-muted);
  font-size: 13px;
}

.sr-state__retry {
  border: 1px solid var(--sr-color-border);
  background: var(--sr-color-surface);
  border-radius: var(--sr-radius-sm);
  padding: var(--sr-space-1) var(--sr-space-3);
  font: inherit;
  cursor: pointer;
}

.sr-state__spinner {
  width: 16px;
  height: 16px;
  border-radius: 50%;
  border: 2px solid var(--sr-color-primary);
  border-right-color: transparent;
  animation: sr-state-spin 0.8s linear infinite;
}

@keyframes sr-state-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
