<script setup lang="ts">
/**
 * 404 兜底（`/:pathMatch(.*)*`）。
 *
 * `23` §2 原文：「缺 ID 显示**可恢复错误**，不猜全局第一条」。同一条原则
 * 推广到「路径不存在」：**不静默跳首页**。
 *
 * 为什么不能自动 `router.replace('/')`：
 * 1. 用户会以为「点了链接就到了」，实际看到的却是完全不同的页面，
 *    于是把「链接坏了」误判成「这个功能长这样」；
 * 2. 地址栏被改写后，用户没机会把坏链接复制给我们排查（追踪问题只剩口述）；
 * 3. 对分享出去的深链是**隐性数据损失**——收件人永远不知道该联系谁重发。
 *
 * 所以这里明确写出「哪个路径不存在」，并给两条可恢复出口：回首页 / 回上一页。
 * 语义上与 `_NotReady.vue`（功能未实现）不同，因此不复用那个组件。
 */
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import Button from '@/shared/ui/Button/Button.vue'

const route = useRoute()
const router = useRouter()

/** 把用户实际访问到的地址原样显示：这是排查的唯一定位信息。 */
const missingPath = computed(() => {
  const matched = route.params.pathMatch
  if (typeof matched === 'string' && matched) {
    return `/${matched}`
  }
  return route.path || '/'
})

const canGoBack = computed(() => {
  const back = (window.history.state as { back?: unknown } | null)?.back
  return typeof back === 'string' && back.length > 0
})

function goHome(): void {
  void router.push('/')
}

function goBack(): void {
  router.back()
}
</script>

<template>
  <div class="not-found">
    <div class="not-found__card sr-card">
      <p class="not-found__code">404</p>
      <h1 class="not-found__title">页面不存在：<code>{{ missingPath }}</code></h1>
      <p class="sr-muted">
        这个地址没有任何页面登记。可能是链接拼错、页面已下线，或复制时被截断。
        本页不会自动跳转——跳走会让坏链接无从查起。
      </p>
      <div class="sr-row">
        <Button variant="primary" @click="goHome">回首页</Button>
        <Button v-if="canGoBack" @click="goBack">返回上一页</Button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.not-found {
  display: flex;
  justify-content: center;
  padding: var(--sr-space-10) var(--sr-space-4);
}

.not-found__card {
  width: min(560px, 100%);
}

.not-found__code {
  margin: 0;
  font-size: 12px;
  letter-spacing: 0.2em;
  color: var(--sr-color-text-muted);
}

.not-found__title {
  font-size: 20px;
  margin: var(--sr-space-1) 0 var(--sr-space-2);
  word-break: break-all;
}
</style>
