<script setup lang="ts">
/**
 * 业务树（公司 → 品牌 → 产品）：`/assets` 左侧导航。
 *
 * 三条设计约束：
 * 1. **节点是导航，不是授权**。选中节点只决定 `?node_id=`，真正的范围
 *    与引用校验在后端逐请求做（`03` §1「选择不是授权」）。
 * 2. 数据来自 `AS-32` 全库节点（父为空即全库），一次拉完再本地归位——
 *    懒加载会让未展开层级在树上「不存在」，用户会以为节点丢了。
 * 3. 六态必备：加载 / 空 / 错误（带 trace_id）都要出现，空态给下一步动作。
 */
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError } from '@/shared/api/errors'
import type { BusinessNodeView } from '@/shared/api/types'
import States from '@/shared/ui/States/States.vue'
import Button from '@/shared/ui/Button/Button.vue'
import { listAllBusinessNodes } from './api'
import { buildTreeRows, nodeLabel } from './tree'

const props = withDefaults(
  defineProps<{
    /** 库范围（不传则用会话里的当前库；后端也会回落到当前范围） */
    libraryId?: string | null
    /** 当前选中节点，用于高亮 */
    activeNodeId?: string | null
    /** 点击是否跳 `/assets?node_id=`；嵌入只读视图时置 false */
    autoNavigate?: boolean
  }>(),
  { libraryId: null, activeNodeId: null, autoNavigate: true },
)

const emit = defineEmits<{ select: [node: BusinessNodeView] }>()

const router = useRouter()
const context = useContextStore()

const collapsed = ref<Set<string>>(new Set())

const nodesQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'asset', 'business-nodes', props.libraryId ?? '-'),
  ),
  queryFn: () => listAllBusinessNodes(props.libraryId),
})

const error = computed(() => {
  const value = nodesQuery.error.value
  return value instanceof ApiError ? value : null
})

const rows = computed(() => buildTreeRows(nodesQuery.data.value ?? [], collapsed.value))

/** 换了库就清空折叠状态：上一个库的 node_id 在新库没有意义。 */
watch(
  () => props.libraryId,
  () => {
    collapsed.value = new Set()
  },
)

function toggle(node: BusinessNodeView) {
  const next = new Set(collapsed.value)
  if (next.has(node.node_id)) {
    next.delete(node.node_id)
  } else {
    next.add(node.node_id)
  }
  collapsed.value = next
}

function select(node: BusinessNodeView) {
  emit('select', node)
  if (props.autoNavigate) {
    void router.push({ path: '/assets', query: { node_id: node.node_id } })
  }
}
</script>

<template>
  <nav class="biz-tree" aria-label="业务树">
    <h2 class="biz-tree__title">业务结构</h2>

    <States v-if="nodesQuery.isPending.value" kind="loading" title="加载业务树…" />

    <States
      v-else-if="error"
      kind="error"
      :title="error.message"
      :description="`error=${error.code}${error.reason ? ` / reason=${error.reason}` : ''}`"
      :trace-id="error.traceId"
      retryable
      @retry="nodesQuery.refetch()"
    />

    <template v-else-if="rows.length === 0">
      <States
        kind="empty"
        title="本库还没有业务节点"
        description="业务树由素材库初始化（库根节点），公司/品牌/产品节点在业务节点里建。"
      />
      <Button block @click="router.push('/libraries')">去素材库页选择或新建库</Button>
    </template>

    <ul v-else class="biz-tree__list" role="tree">
      <li
        v-for="row in rows"
        :key="row.node.node_id"
        class="biz-tree__item"
        role="treeitem"
        :aria-level="row.depth + 1"
        :aria-expanded="row.hasChildren ? !collapsed.has(row.node.node_id) : undefined"
        :aria-selected="row.node.node_id === props.activeNodeId"
      >
        <div class="biz-tree__row" :style="{ paddingLeft: `${row.depth * 12}px` }">
          <button
            v-if="row.hasChildren"
            type="button"
            class="biz-tree__toggle"
            :aria-label="collapsed.has(row.node.node_id) ? '展开' : '折叠'"
            @click.stop="toggle(row.node)"
          >
            {{ collapsed.has(row.node.node_id) ? '▸' : '▾' }}
          </button>
          <span v-else class="biz-tree__toggle biz-tree__toggle--empty" aria-hidden="true" />

          <button
            type="button"
            class="biz-tree__label"
            :class="{ 'is-active': row.node.node_id === props.activeNodeId }"
            @click="select(row.node)"
          >
            <span class="biz-tree__name">{{ nodeLabel(row.node) }}</span>
            <code class="biz-tree__type">{{ row.node.node_type_code }}</code>
          </button>
        </div>
      </li>
    </ul>
  </nav>
</template>

<style scoped>
.biz-tree {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.biz-tree__title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--sr-color-text-muted);
}

.biz-tree__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.biz-tree__row {
  display: flex;
  align-items: center;
  gap: 2px;
}

.biz-tree__toggle {
  width: 18px;
  height: 18px;
  flex: none;
  border: none;
  background: transparent;
  color: var(--sr-color-text-muted);
  cursor: pointer;
  font: inherit;
  line-height: 1;
}

.biz-tree__toggle--empty {
  cursor: default;
}

.biz-tree__label {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: var(--sr-space-2);
  padding: 2px var(--sr-space-2);
  border: none;
  border-radius: var(--sr-radius-sm);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.biz-tree__label:hover {
  background: var(--sr-color-surface-muted);
}

.biz-tree__label.is-active {
  background: var(--sr-color-primary-weak, var(--sr-color-surface-muted));
  color: var(--sr-color-primary);
  font-weight: 600;
}

.biz-tree__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.biz-tree__type {
  flex: none;
  font-size: 11px;
  color: var(--sr-color-text-muted);
}
</style>
