<script setup lang="ts">
/**
 * 未实现页面占位（AD-003/004/006/008~013）与 404 兜底共用。
 *
 * 为什么不复用「空白页 + 敬请期待」：`23` §12 明确「菜单隐藏不代替后端授权」，
 * 也明确不伪造内容。所以这里写清楚三件事：
 * 1. 哪个路由 ID 没有实装；
 * 2. 后端**已经可用**的接口是什么（避免读者以为整块都没做）；
 * 3. 现在能去哪里做（运维操作 / 审计）。
 */
import { useRouter } from 'vue-router'

import Button from '@/shared/ui/Button/Button.vue'

const props = withDefaults(
  defineProps<{
    routeId?: string
    title?: string
    hint?: string
  }>(),
  { routeId: '—', title: '本页未实现', hint: '' },
)

const router = useRouter()
</script>

<template>
  <section class="sr-card not-ready" :aria-labelledby="'nr-title'">
    <p class="not-ready__code">路由 {{ props.routeId }}</p>
    <h1 id="nr-title" class="not-ready__title">{{ props.title }}</h1>
    <p class="sr-muted">
      本页在 FE-07C 尚未实装。占位页不展示假数据，也不会给出没有接线的按钮。
    </p>
    <p v-if="props.hint" class="sr-muted">{{ props.hint }}</p>
    <div class="sr-row">
      <Button variant="primary" @click="router.push({ name: 'operations' })">去运维操作</Button>
      <Button @click="router.push({ name: 'audit' })">去审计</Button>
    </div>
  </section>
</template>

<style scoped>
.not-ready {
  max-width: 720px;
}

.not-ready__code {
  margin: 0 0 var(--sr-space-1);
  font-family: var(--sr-font-mono);
  font-size: 12px;
  letter-spacing: 0.08em;
  color: var(--sr-color-text-muted);
}

.not-ready__title {
  font-size: 20px;
  margin-bottom: var(--sr-space-2);
}
</style>
