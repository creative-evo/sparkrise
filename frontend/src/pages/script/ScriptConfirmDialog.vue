<script setup lang="ts">
/**
 * 确认对话框（`PL-05`）：把「我正要确认的是哪一版」摆在用户面前。
 *
 * 三样东西必须出现（少一样就等于让用户盲签）：
 * 1. **版本号**——历史里有多个 v，说错版本就是签错内容
 * 2. **内容指纹前缀**——服务端会重算并比对，不一致直接 409
 * 3. **内容摘要**——肉眼可核对的最后一道
 *
 * 这里没有用 `shared/ui/Dialog`（原生 `<dialog>.showModal`）：本组件刻意
 * 保持「纯 DOM 可控」，jsdom 里没有 `showModal`，测试要能真的看到这段文案。
 */
import { computed } from 'vue'

import type { ScriptRevisionView } from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'

import { scriptSummary } from './scriptRules'

const props = defineProps<{
  open: boolean
  revision: ScriptRevisionView | null
  busy?: boolean
  error?: string | null
}>()

const emit = defineEmits<{ close: []; confirm: [] }>()

/**
 * 指纹直接取服务端返回值（`PL-07` 的 `content_hash`），前端不算。
 *
 * 一旦这里回退成「自己算一份」，含浮点分镜的脚本就会被 409 拒确认——
 * 后端 docstring 已写明必须原样回传。
 */
const contentHash = computed(() => props.revision?.content_hash ?? '')
</script>

<template>
  <div v-if="props.open && props.revision" class="cd" role="dialog" aria-modal="true" aria-labelledby="cd-title">
    <div class="cd__panel">
      <header class="cd__header">
        <h2 id="cd-title" class="cd__title">确认版本 v{{ props.revision.version_no }}</h2>
        <button type="button" class="cd__close" aria-label="关闭" @click="emit('close')">×</button>
      </header>

      <div class="cd__body sr-stack">
        <p class="cd__lead">
          你正在确认<strong> v{{ props.revision.version_no }} </strong>（版本 ID
          <code>{{ props.revision.script_revision_id }}</code>）。确认后生产只会使用这一版。
        </p>

        <dl class="sr-dl cd__facts">
          <dt>内容指纹</dt>
          <dd>
            <code>{{ contentHash || '服务端未返回（契约违约）' }}</code>
          </dd>
          <dt>生成输入指纹</dt>
          <dd>
            <code>{{ props.revision.input_hash ?? '—' }}</code>
          </dd>
          <dt>内容摘要</dt>
          <dd>{{ scriptSummary(props.revision.script) || '（正文为空）' }}</dd>
        </dl>

        <p class="sr-muted cd__note">
          内容指纹取自服务端（与本版落库内容同源，前端不自行计算）。它证明你看到的就是将要生产的那一版。
        </p>
        <p class="sr-muted cd__note">
          若这一版在你看完之后又被改动，服务端会拒绝本次确认（409），需要刷新后重新确认。
        </p>

        <p v-if="props.error" class="cd__error" role="alert">{{ props.error }}</p>
      </div>

      <footer class="cd__footer">
        <Button @click="emit('close')">取消</Button>
        <Button variant="primary" :loading="props.busy" @click="emit('confirm')">
          确认 v{{ props.revision.version_no }}
        </Button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.cd {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sr-space-4);
  background: rgb(16 24 40 / 45%);
}

.cd__panel {
  width: min(620px, 100%);
  max-height: calc(100vh - 64px);
  overflow-y: auto;
  background: var(--sr-color-surface);
  border-radius: var(--sr-radius-md);
  padding: var(--sr-space-4);
  box-shadow: 0 12px 32px rgb(16 24 40 / 18%);
}

.cd__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-3);
}

.cd__title {
  margin: 0;
  font-size: 16px;
}

.cd__close {
  border: none;
  background: transparent;
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
  color: var(--sr-color-text-muted);
}

.cd__body {
  margin-top: var(--sr-space-3);
}

.cd__lead,
.cd__note {
  margin: 0;
  font-size: 13px;
}

.cd__facts {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--sr-space-1) var(--sr-space-3);
  font-size: 13px;
  margin: 0;
}

.cd__facts dt {
  color: var(--sr-color-text-muted);
  white-space: nowrap;
}

.cd__facts dd {
  margin: 0;
  word-break: break-all;
}

.cd__error {
  margin: 0;
  color: var(--sr-color-danger-text, #b42318);
  font-size: 13px;
}

.cd__footer {
  margin-top: var(--sr-space-4);
  display: flex;
  justify-content: flex-end;
  gap: var(--sr-space-2);
}
</style>
