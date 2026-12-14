<script setup lang="ts">
/**
 * 范围面板（侧栏内容本体）：租户 → 工作空间 → 素材库 + 重新核验。
 *
 * ## 为什么要单独抽出来
 *
 * 面板原先只挂在 `/home` 的 `WorkspaceShell` 里，而 `/libraries`、`/assets`、
 * `/plan` 等 20+ 条路由都是 `AppShell` 的直接子路由——于是：
 * 用户直接打开 `/assets`（刷新/书签）时，页面上写着「请先在左上角的范围面板
 * 选择素材库」，**而那个页面根本没有范围面板**。这是死路：选不了库就建不了库，
 * 建不了库就永远选不了库。
 *
 * 修法不是给每条路由各挂一次壳（漏一条就复发），而是把「面板」变成
 * **登录后外壳 `AppShell` 的一部分**：进了带 chrome 的页面就一定有面板。
 * 抽取成组件是为了让 `WorkspaceShell`（历史布局，测试直接挂载它）与
 * `AppShell` 共用同一份实现，不至于两处文案/行为漂移。
 *
 * 面板显示的是 **AC-04 返回的已核验范围**，不是前端记忆的选择：
 * 「选择不是授权」（`03` §1），所以界面上写的是「当前已核验范围」。
 * 切换一律走 `context.switchScope`（脏草稿确认、在途取消、epoch 递增都在那里）。
 */
import { ref } from 'vue'

import { useContextStore } from '@/app/providers/context'
import Button from '@/shared/ui/Button/Button.vue'

import ScopeSwitcher from './ScopeSwitcher.vue'

const context = useContextStore()

const reloading = ref(false)
const reloadError = ref<string | null>(null)

async function reload() {
  reloading.value = true
  reloadError.value = null
  try {
    await context.reloadContext()
  } catch (error) {
    reloadError.value = error instanceof Error ? error.message : '刷新失败'
  } finally {
    reloading.value = false
  }
}
</script>

<template>
  <div class="sr-workspace__panel" data-testid="scope-panel">
    <h2 class="sr-card__title">当前已核验范围</h2>

    <ScopeSwitcher />

    <div class="sr-row" style="margin-top: var(--sr-space-4)">
      <Button :loading="reloading" @click="reload">重新核验上下文</Button>
    </div>
    <p v-if="reloadError" class="sr-field__error">{{ reloadError }}</p>
  </div>
</template>
