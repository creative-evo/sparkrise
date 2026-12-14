<script setup lang="ts">
/**
 * 工作区外壳：左侧范围面板 + 右侧内容。
 *
 * 面板本体已抽到 `ScopePanel.vue`（原因见那个文件头：范围面板是**登录后外壳**的
 * 职责，不是某一条路由的职责）。这里保留布局本身：
 * - 不传默认插槽时渲染 `<RouterView>`（历史用法，路由表已不再这样嵌套）
 * - 传了默认插槽就渲染插槽内容（`AppShell` 用它把「顶栏下的整块内容」包起来）
 *
 * 这样「谁有面板」只有一个答案：**进了带 chrome 的登录后页面就有**。
 */
import { RouterView } from 'vue-router'

import ScopePanel from './ScopePanel.vue'
</script>

<template>
  <div class="sr-workspace">
    <aside class="sr-workspace__aside" aria-label="当前范围">
      <ScopePanel />
    </aside>

    <div class="sr-workspace__content">
      <slot>
        <RouterView />
      </slot>
    </div>
  </div>
</template>
