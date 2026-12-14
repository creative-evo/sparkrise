<script setup lang="ts">
/**
 * 未实现页面占位（24 条路由共用）。
 *
 * 为什么不做「假装能用」的页面：`23` §4 明确「后端未实现/未接通的目标接口
 * 不得用生产 mock 假装已接通」。占位页写清批次归属，比一个点不动的假表格诚实。
 */
import { computed } from 'vue'
import { useRoute } from 'vue-router'

import States from '@/shared/ui/States/States.vue'

const route = useRoute()
const title = computed(() => (typeof route.meta.title === 'string' ? route.meta.title : '此页面'))
const isNotFound = computed(() => route.name === 'not-found')
</script>

<template>
  <div class="sr-page">
    <States
      v-if="isNotFound"
      kind="error"
      title="页面不存在"
      description="链接可能已失效，可以返回主页继续操作。"
    />
    <States
      v-else
      kind="disabled"
      :title="`${title} 尚未实现`"
      description="该路由已在 router 中登记（FE-01 只做骨架），页面按 FE-02 ~ FE-06 分批交付。"
    />
  </div>
</template>
