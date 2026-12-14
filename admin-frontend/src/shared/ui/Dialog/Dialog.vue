<script setup lang="ts">
/**
 * 轻量对话框：基于原生 `<dialog>`。
 *
 * 为什么用原生元素：它自带「初始焦点、Esc 关闭、焦点回到触发元素」，
 * 手写 focus trap 很容易漏（`23` §6 要求 Dialog 初始焦点/陷阱/归还/Esc）。
 * 这里只补三件事：受控的 `open`、关闭时把焦点还给触发者，以及把标题
 * 用 `aria-labelledby` 关联到 dialog 上（原生 `<dialog>` 不会自动做这件事，
 * 读屏进入对话框时读不到名字——`23` §6 要求 Dialog 可被正确宣告）。
 */
import { onBeforeUnmount, ref, useId, watch } from 'vue'

const props = defineProps<{
  open: boolean
  title: string
  /** 关闭后把焦点还给哪个元素（可选） */
  returnFocusTo?: HTMLElement | null
}>()

const emit = defineEmits<{ 'update:open': [boolean] }>()

const dialogRef = ref<HTMLDialogElement | null>(null)
const titleId = useId()

/** 正文里可聚焦的元素（不含右上角关闭按钮，见 focusInitial） */
const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/**
 * 初始焦点。
 *
 * 原生 `<dialog>` 只把焦点给「文档序第一个可聚焦元素」，在这里永远是右上角的
 * 关闭按钮——用户 Tab 一下先回到内容开头，等于多绕一圈。所以改成：优先
 * 显式标记的 `[data-autofocus]`，其次正文里首个可聚焦元素，最后才落到对话框本身。
 * 焦点陷阱与 Esc 仍由原生 modal 提供，不在这里手写。
 */
function focusInitial() {
  const el = dialogRef.value
  if (!el) {
    return
  }
  const explicit = el.querySelector<HTMLElement>('[data-autofocus]')
  const body = el.querySelector<HTMLElement>('.sr-dialog__body')
  const inBody = body?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR) ?? null
  ;(explicit ?? inBody ?? el).focus()
}

watch(
  () => props.open,
  (open) => {
    const el = dialogRef.value
    if (!el) {
      return
    }
    if (open && !el.open) {
      // 老浏览器 / jsdom 没有原生 dialog 方法时不能因为「增强」而炸掉整个页面
      el.showModal?.()
      focusInitial()
    } else if (!open && el.open) {
      el.close?.()
    }
  },
  // 正文可能是 `v-if="open"`：等 DOM 更新完再聚焦，否则首个可聚焦元素还不存在
  { immediate: true, flush: 'post' },
)

function close() {
  emit('update:open', false)
}

function onNativeClose() {
  // Esc / 原生关闭都要同步回受控状态
  if (props.open) {
    emit('update:open', false)
  }
  props.returnFocusTo?.focus?.()
}

onBeforeUnmount(() => {
  dialogRef.value?.close?.()
})
</script>

<template>
  <dialog
    ref="dialogRef"
    class="sr-dialog"
    tabindex="-1"
    aria-modal="true"
    :aria-labelledby="titleId"
    @close="onNativeClose"
  >
    <form method="dialog" class="sr-dialog__inner">
      <header class="sr-dialog__header">
        <h2 :id="titleId" class="sr-dialog__title">{{ props.title }}</h2>
        <button type="button" class="sr-dialog__close" aria-label="关闭对话框" @click="close">
          ×
        </button>
      </header>
      <div class="sr-dialog__body">
        <slot />
      </div>
      <footer v-if="$slots.footer" class="sr-dialog__footer">
        <slot name="footer" />
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
.sr-dialog {
  border: none;
  border-radius: var(--sr-radius-md);
  padding: 0;
  width: min(560px, calc(100vw - 32px));
  box-shadow: 0 12px 32px rgb(16 24 40 / 18%);
}

.sr-dialog::backdrop {
  background: rgb(16 24 40 / 45%);
}

.sr-dialog__inner {
  padding: var(--sr-space-4);
}

.sr-dialog__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-3);
}

.sr-dialog__title {
  font-size: 16px;
  margin: 0;
}

.sr-dialog__close {
  border: none;
  background: transparent;
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
  color: var(--sr-color-text-muted);
}

.sr-dialog__body {
  margin-top: var(--sr-space-3);
}

.sr-dialog__footer {
  margin-top: var(--sr-space-4);
  display: flex;
  justify-content: flex-end;
  gap: var(--sr-space-2);
}
</style>
