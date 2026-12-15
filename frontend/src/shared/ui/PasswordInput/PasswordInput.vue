<script setup lang="ts">
/**
 * 口令输入框：右侧「小眼睛」切换明文 / 掩码。
 *
 * 默认掩码（`type="password"`）：默认隐藏是为了防肩窥，明文必须是用户主动点的动作。
 * 每个实例只持有自己的 `visible`，同页多个口令框互不影响。
 *
 * 注册页与邀请页各两个口令框共用，避免每处重复一遍 a11y 接线。
 */
import { ref } from 'vue'

// 属性要落在 <input> 上（`name`/`autocomplete`/`aria-invalid`/`class`），不能落在根 span
defineOptions({ inheritAttrs: false })

const model = defineModel<string>({ required: true })

defineProps<{
  /** 同时用于 `<label for>`、`aria-controls` 的目标 id */
  id: string
  disabled?: boolean
}>()

const visible = ref(false)
</script>

<template>
  <span class="pw">
    <input
      v-bind="$attrs"
      :id="id"
      v-model="model"
      :type="visible ? 'text' : 'password'"
      :disabled="disabled"
      class="pw__input"
    />
    <button
      type="button"
      class="pw__toggle"
      :aria-label="visible ? '隐藏口令' : '显示口令'"
      :aria-controls="id"
      :aria-pressed="visible"
      :disabled="disabled"
      @click="visible = !visible"
    >
      <!-- 眼睛轮廓 + 瞳孔；掩码态再叠一条斜杠，两态共用同一图形，切换不跳动 -->
      <svg class="pw__icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M12 5.5c4.4 0 8.1 2.8 9.7 6.5-1.6 3.7-5.3 6.5-9.7 6.5S3.9 15.7 2.3 12C3.9 8.3 7.6 5.5 12 5.5z" />
        <circle cx="12" cy="12" r="2.9" />
        <path v-if="!visible" d="M4 4l16 16" />
      </svg>
    </button>
  </span>
</template>

<style scoped>
.pw {
  position: relative;
  display: block;
}

/* 右侧留出图标位，长口令不会被小眼睛压住 */
.pw__input {
  width: 100%;
  padding-right: 40px;
}

.pw__toggle {
  position: absolute;
  top: 50%;
  right: 4px;
  transform: translateY(-50%);
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  padding: 0;
  border: 0;
  border-radius: var(--sr-radius-sm);
  background: none;
  color: var(--sr-color-text-muted);
  cursor: pointer;
}

.pw__toggle:hover:not(:disabled) {
  color: var(--sr-color-text);
  background: var(--sr-color-surface-muted);
}

.pw__toggle:focus-visible {
  outline: 2px solid var(--sr-color-primary);
  outline-offset: 1px;
}

.pw__toggle:disabled {
  color: var(--sr-color-text-subtle);
  cursor: not-allowed;
}

.pw__icon {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentcolor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}
</style>
