<script setup lang="ts">
/**
 * 配置域页面主体：**一次写出，五个页面复用**。
 *
 * AD-009~013 的差别只有「本域包含哪些 CFG 键」，交互完全相同
 * （MG-14 目录 → MG-15 版本 → MG-16 草稿 → MG-17 预检 → MG-09 发布）。
 * 五个页面各写一份，等于把 `wired`、作用域与 `tenant_id` 的取舍、JSON 校验这几条
 * 逐份复制，改一处漏四处。
 *
 * ## 目录驱动，不硬编码 31 项
 *
 * 页面只持有「本域有哪些 key」，元数据（owner/object_kind/scope/审批/字段/
 * wired）全部来自 MG-14。后端新增或调整注册项时，前端不需要跟着改常量。
 *
 * ## 目录里缺 key 要说明
 *
 * MG-14 只返回**当前岗位可见**的 key。若本域声明的 key 不在返回里，
 * 页面必须说「目录未返回（可能无权限/未注册）」，而不是静默少一块——
 * 少一块会让运营以为「这个域就这么点东西」。
 */
import { computed } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import { fetchCatalog } from '@/features/manage-configuration/api'
import type { ConfigurationCatalogItem } from '@/shared/api/types'
import ConfigurationKeyCard from '@/features/manage-configuration/ConfigurationKeyCard.vue'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const props = defineProps<{ configKeys: readonly string[] }>()

const session = useAdminSessionStore()

const catalogQuery = useInfiniteQuery({
  queryKey: computed(() => adminQueryKey(session.state.operatorId, 'configuration-catalog')),
  queryFn: ({ pageParam }) => fetchCatalog(pageParam),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(() => session.isAuthenticated),
})

const allItems = computed(() =>
  (catalogQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)

/** 本域的条目，按 §28 的 key 顺序（props 顺序）稳定排列。 */
const items = computed<ConfigurationCatalogItem[]>(() => {
  const byKey = new Map(allItems.value.map((item) => [item.config_key, item]))
  return props.configKeys
    .map((key) => byKey.get(key))
    .filter((item): item is ConfigurationCatalogItem => item !== undefined)
})

const missingKeys = computed(() => {
  const present = new Set(items.value.map((item) => item.config_key))
  return props.configKeys.filter((key) => !present.has(key))
})

const error = computed(() => {
  const value = catalogQuery.error.value
  return value instanceof ApiError ? value : null
})

const wiredCount = computed(() => items.value.filter((item) => item.wired).length)
</script>

<template>
  <div class="sr-stack">
    <div class="sr-toolbar">
      <Button :loading="catalogQuery.isFetching.value" @click="catalogQuery.refetch()">
        刷新目录
      </Button>
      <span class="sr-muted">
        本域 {{ items.length }} 项，其中 adapter 已接线 {{ wiredCount }} 项
      </span>
    </div>

    <States v-if="catalogQuery.isPending.value" kind="loading" title="正在加载配置目录…" />

    <States
      v-else-if="error"
      kind="error"
      :title="describeAdminError(error)"
      :description="`error=${error.code}${error.reason ? ` / reason=${error.reason}` : ''}`"
      :trace-id="error.traceId"
      retryable
      @retry="catalogQuery.refetch()"
    />

    <States
      v-else-if="items.length === 0"
      kind="empty"
      title="目录里没有本域的配置键"
      description="可能当前岗位看不到这些 key（configuration.read 有岗位差异），或目录尚未注册。"
    />

    <template v-else>
      <p v-if="missingKeys.length" class="sr-banner sr-banner--warning" role="status">
        以下 key 未被 MG-14 返回（可能无权限或未注册），本页不展示其内容：
        <code>{{ missingKeys.join('、') }}</code>
      </p>

      <ConfigurationKeyCard v-for="item in items" :key="item.config_key" :item="item" />

      <div v-if="catalogQuery.hasNextPage.value" class="sr-row">
        <Button
          :loading="catalogQuery.isFetchingNextPage.value"
          @click="catalogQuery.fetchNextPage()"
        >
          加载更多目录项
        </Button>
      </div>
    </template>
  </div>
</template>
