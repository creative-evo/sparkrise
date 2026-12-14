<script setup lang="ts">
/**
 * P-005 知识库（`03` AS-17 / AS-18）。
 *
 * 三条不可让步的业务规则，直接体现在界面上：
 * 1. **许可不是备注**：新建必须选许可状态，声明「有权使用」必须有证据对象。
 * 2. **退役不是删除**：`AS-18` 原文「阻断新检索/引用，不能清空历史脚本输入」，
 *    所以按钮写「退役」而不是「删除」，并明确说明历史输入保留。
 * 3. `source_revision` 由服务端递增，表单里没有这个字段。
 *
 * 列表正文为空串是**后端行为**（列表不查 LONGTEXT），不是内容丢了；
 * 改正文必须走 PATCH + `If-Match`。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { useInfiniteQuery, useMutation, useQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError, toApiError } from '@/shared/api/errors'
import type {
  BusinessNodeView,
  KnowledgeCreateRequest,
  KnowledgeRetiredView,
  KnowledgeView,
  Page,
} from '@/shared/api/types'
import { formatDateTime } from '@/shared/lib/dates'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import States from '@/shared/ui/States/States.vue'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import {
  emptyKnowledgeDraft,
  isKnowledgeDraftDirty,
  nextPageCursor,
  toKnowledgeCreateRequest,
  validateKnowledgeDraft,
} from './knowledgeRules'
import type { FieldErrors, KnowledgeDraft } from './knowledgeRules'

// 路径写在本页：`app/providers/http.ts` 里的 ENDPOINTS 是公共设施，
// 三个页面各自持有自己的路径，避免多人同时改一个常量对象。
const KNOWLEDGE_PATH = '/api/v1/asset/knowledge'
const BUSINESS_NODES_PATH = '/api/v1/asset/business-nodes'
const DIRTY_KEY = 'knowledge-draft'

const session = useSessionStore()
const context = useContextStore()

const libraryId = computed(() => session.libraryId)
const canManage = computed(() => session.hasCapability('asset_manage'))

const listQuery = useInfiniteQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'knowledge', libraryId.value)),
  queryFn: ({ pageParam }) =>
    api.get<Page<KnowledgeView>>(KNOWLEDGE_PATH, {
      query: { library_id: libraryId.value, cursor: pageParam, limit: 20 },
    }),
  initialPageParam: null as string | null,
  // next_cursor === null 就是没有下一页；返回 undefined 让 Vue Query 关掉 hasNextPage
  getNextPageParam: (lastPage) => nextPageCursor(lastPage),
  enabled: computed(() => Boolean(libraryId.value)),
})

const rows = computed(() => listQuery.data.value?.pages.flatMap((page) => page.items) ?? [])
const listError = computed(() => {
  const value = listQuery.error.value
  return value instanceof ApiError ? value : null
})

/** 建知识要选业务节点：节点列表只在表单打开时取，避免页面一进来就多打一个接口。 */
const createOpen = ref(false)
const draft = reactive<KnowledgeDraft>(emptyKnowledgeDraft())
const createErrors = ref<FieldErrors>({})
const createFailure = ref<ApiError | null>(null)
const notice = ref<string | null>(null)

const nodesQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'business-nodes', libraryId.value)),
  queryFn: () =>
    api.get<Page<BusinessNodeView>>(BUSINESS_NODES_PATH, {
      query: { library_id: libraryId.value, limit: 100 },
    }),
  enabled: computed(() => createOpen.value && Boolean(libraryId.value)),
})

const nodesError = computed(() => {
  const value = nodesQuery.error.value
  return value instanceof ApiError ? `${value.message}（${value.code}）` : null
})

const isDirty = computed(() => createOpen.value && isKnowledgeDraftDirty(draft))

// 两条离开保护：切范围（context store 会问）与路由离开（本页自己问）
onMounted(() => context.registerDirty(DIRTY_KEY, () => isDirty.value))
onBeforeUnmount(() => context.unregisterDirty(DIRTY_KEY))
onBeforeRouteLeave(() => {
  if (!isDirty.value) {
    return true
  }
  return window.confirm('知识新建表单还有未提交的内容，离开会丢失。继续吗？')
})

function openCreate() {
  Object.assign(draft, emptyKnowledgeDraft())
  createErrors.value = {}
  createFailure.value = null
  createOpen.value = true
}

function resetDraft() {
  Object.assign(draft, emptyKnowledgeDraft())
  createErrors.value = {}
}

const createMutation = useMutation({
  mutationFn: (body: KnowledgeCreateRequest) =>
    api.post<KnowledgeView>(KNOWLEDGE_PATH, body, {
      query: { library_id: libraryId.value },
      idempotencyKey: true,
    }),
  onSuccess: async () => {
    notice.value = '已创建知识条目；解析与索引由服务端异步推进。'
    createOpen.value = false
    resetDraft()
    createFailure.value = null
    await listQuery.refetch()
  },
  onError: (error) => {
    createFailure.value = toApiError(error)
  },
})

function submitCreate() {
  const errors = validateKnowledgeDraft(draft)
  createErrors.value = errors
  if (Object.keys(errors).length > 0) {
    return
  }
  createMutation.mutate(toKnowledgeCreateRequest(draft))
}

/** 改正文：只能改 content，且必须带 If-Match（否则两个编辑者互相覆盖）。 */
const editTarget = ref<KnowledgeView | null>(null)
const editContent = ref('')
const editFailure = ref<ApiError | null>(null)

function openEdit(row: KnowledgeView) {
  editTarget.value = row
  editContent.value = ''
  editFailure.value = null
}

const editMutation = useMutation({
  mutationFn: (payload: { knowledge_id: string; content: string; revision: number }) =>
    api.patch<KnowledgeView>(
      KNOWLEDGE_PATH,
      { knowledge_id: payload.knowledge_id, content: payload.content },
      { headers: { 'If-Match': String(payload.revision) }, idempotencyKey: true },
    ),
  onSuccess: async () => {
    notice.value = '正文已更新：source_revision 已递增，索引状态重置为 pending。'
    editTarget.value = null
    await listQuery.refetch()
  },
  onError: (error) => {
    editFailure.value = toApiError(error)
  },
})

function submitEdit() {
  const target = editTarget.value
  if (!target || !editContent.value.trim()) {
    return
  }
  editMutation.mutate({
    knowledge_id: target.knowledge_id,
    content: editContent.value,
    revision: target.revision,
  })
}

/** 退役：409（仍被活跃引用）需要用户显式确认后重发，不是静默强制。 */
const retireTarget = ref<KnowledgeView | null>(null)
const retireFailure = ref<string | null>(null)
const retireBlocked = ref(false)

function openRetire(row: KnowledgeView) {
  retireTarget.value = row
  retireFailure.value = null
  retireBlocked.value = false
}

const retireMutation = useMutation({
  mutationFn: (payload: { knowledge_id: string; confirm: boolean }) =>
    api.post<KnowledgeRetiredView>(
      `${KNOWLEDGE_PATH}/${payload.knowledge_id}/retirement-requests`,
      { confirm: payload.confirm },
      { idempotencyKey: true },
    ),
  onSuccess: async (result) => {
    notice.value = `已退役：${result.note}`
    retireTarget.value = null
    await listQuery.refetch()
  },
  onError: (error) => {
    const apiError = toApiError(error)
    // 只看 reason 分支，不解析 message 文案
    retireBlocked.value = apiError.reason === 'HIER_ACTIVE_REFERENCE'
    retireFailure.value = apiError.message
  },
})

function submitRetire(confirm = false) {
  const target = retireTarget.value
  if (!target) {
    return
  }
  retireMutation.mutate({ knowledge_id: target.knowledge_id, confirm })
}

const RIGHTS_LABEL: Record<string, string> = {
  cleared: '已确认有权使用',
  restricted: '受限使用',
  expired: '授权已失效',
  unknown: '未确认许可',
}

function rightsLabel(status: string): string {
  return RIGHTS_LABEL[status] ?? status
}
</script>

<template>
  <div class="sr-page sr-stack">
    <header class="knowledge__head">
      <div>
        <h1>知识库</h1>
        <p class="sr-muted">
          知识来源 = 来源文本 / 已验证对象 / 许可。退役只阻断新检索与引用，
          已发生的脚本输入快照保留。
        </p>
      </div>
      <Button
        variant="primary"
        :disabled="!canManage || !libraryId"
        :disabled-reason="!libraryId ? '请先在左侧「当前已核验范围」面板选择素材库' : '需要素材管理能力'"
        @click="openCreate"
      >
        新建知识
      </Button>
    </header>

    <p v-if="notice" class="sr-banner sr-banner--success" role="status">{{ notice }}</p>

    <States
      v-if="!libraryId"
      kind="empty"
      title="还没有选择素材库"
      description="知识条目按素材库隔离。请在左侧切换到具体素材库后再查看。"
    />

    <States v-else-if="listQuery.isPending.value" kind="loading" />

    <States
      v-else-if="listError"
      kind="error"
      :title="listError.message"
      :description="`error=${listError.code}${listError.reason ? ` / reason=${listError.reason}` : ''}`"
      :trace-id="listError.traceId"
      retryable
      @retry="listQuery.refetch()"
    />

    <template v-else-if="rows.length === 0">
      <States
        kind="empty"
        title="当前库还没有知识条目"
        description="知识条目是生成脚本的检索输入。先新建一条，填入来源正文与许可信息。"
      />
      <div class="sr-row">
        <Button
          v-if="canManage"
          variant="primary"
          @click="openCreate"
        >
          新建第一条知识
        </Button>
      </div>
    </template>

    <template v-else>
      <table class="knowledge__table">
        <thead>
          <tr>
            <th scope="col">标题</th>
            <th scope="col">许可</th>
            <th scope="col">解析 / 索引</th>
            <th scope="col">版本</th>
            <th scope="col">更新时间</th>
            <th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.knowledge_id">
            <td>
              <span class="knowledge__title">{{ row.title }}</span>
              <span class="knowledge__meta">
                {{ row.source_type }} · <code>{{ row.knowledge_id }}</code>
              </span>
              <ul v-if="row.tags.length" class="sr-tags knowledge__tags">
                <li v-for="tag in row.tags" :key="tag" class="sr-tag">{{ tag }}</li>
              </ul>
            </td>
            <td>
              <span class="sr-tag" :class="{ 'sr-tag--warn': row.rights_status !== 'cleared' }">
                {{ rightsLabel(row.rights_status) }}
              </span>
              <span v-if="row.license_evidence_object_id" class="knowledge__meta">
                证据：<code>{{ row.license_evidence_object_id }}</code>
              </span>
            </td>
            <td>
              <span class="knowledge__meta">
                解析 {{ row.parse_status }} / 索引 {{ row.index_status }}
              </span>
              <span
                v-if="row.error_code"
                class="sr-field__error"
                :title="'原码 ' + row.error_code"
              >{{ errorCodeLabel(row.error_code) }}</span>
            </td>
            <td>
              <span class="knowledge__meta">
                source_revision {{ row.source_revision }} · revision {{ row.revision }}
              </span>
            </td>
            <td class="knowledge__meta">{{ formatDateTime(row.updated_at) }}</td>
            <td>
              <div class="sr-row">
                <Button
                  :disabled="!canManage"
                  disabled-reason="需要素材管理能力"
                  @click="openEdit(row)"
                >
                  改正文
                </Button>
                <Button
                  variant="danger"
                  :disabled="!canManage"
                  disabled-reason="需要素材管理能力"
                  @click="openRetire(row)"
                >
                  退役
                </Button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>

      <div class="sr-row">
        <Button
          :loading="listQuery.isFetchingNextPage.value"
          :disabled="!listQuery.hasNextPage.value"
          :disabled-reason="listQuery.hasNextPage.value ? undefined : '已经到最后一页'"
          @click="listQuery.fetchNextPage()"
        >
          加载更多
        </Button>
        <span class="sr-muted">已显示 {{ rows.length }} 条</span>
      </div>
    </template>

    <!-- 新建 -->
    <Dialog v-model:open="createOpen" title="新建知识条目">
      <form class="knowledge__form" @submit.prevent="submitCreate">
        <label class="sr-field">
          <span class="sr-field__label">所属业务节点</span>
          <select v-model="draft.business_node_id" class="sr-input" :disabled="nodesQuery.isPending.value">
            <option value="">请选择</option>
            <option v-for="node in nodesQuery.data.value?.items ?? []" :key="node.node_id" :value="node.node_id">
              {{ node.display_name || node.node_id }}（{{ node.node_type_code }}）
            </option>
          </select>
          <span v-if="createErrors.business_node_id" class="sr-field__error">{{ createErrors.business_node_id }}</span>
          <span v-else-if="nodesError" class="sr-field__error">业务节点加载失败：{{ nodesError }}</span>
          <span v-else-if="(nodesQuery.data.value?.items ?? []).length === 0" class="sr-field__error">
            当前库还没有业务节点，请先在素材树中创建节点。
          </span>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">标题</span>
          <input v-model="draft.title" class="sr-input" type="text" maxlength="255" />
          <span v-if="createErrors.title" class="sr-field__error">{{ createErrors.title }}</span>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">来源正文</span>
          <textarea v-model="draft.content" class="sr-input" rows="6" />
          <span v-if="createErrors.content" class="sr-field__error">{{ createErrors.content }}</span>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">许可状态（必填）</span>
          <select v-model="draft.rights_status" class="sr-input">
            <option value="">请选择</option>
            <option value="cleared">已确认有权使用</option>
            <option value="restricted">受限使用</option>
            <option value="expired">授权已失效</option>
          </select>
          <span v-if="createErrors.rights_status" class="sr-field__error">{{ createErrors.rights_status }}</span>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">许可证据对象 ID</span>
          <input v-model="draft.license_evidence_object_id" class="sr-input" type="text" maxlength="150" />
          <span v-if="createErrors.license_evidence_object_id" class="sr-field__error">
            {{ createErrors.license_evidence_object_id }}
          </span>
          <span v-else class="sr-muted">声明「有权使用」时必填——版权声明需要可核验的证据。</span>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">标签（逗号分隔）</span>
          <input v-model="draft.tagsText" class="sr-input" type="text" />
        </label>

        <States
          v-if="createFailure"
          kind="error"
          :title="createFailure.message"
          :description="`error=${createFailure.code}`"
          :trace-id="createFailure.traceId"
        />
      </form>
      <template #footer>
        <Button variant="ghost" @click="createOpen = false">取消</Button>
        <Button variant="primary" :loading="createMutation.isPending.value" @click="submitCreate">
          创建
        </Button>
      </template>
    </Dialog>

    <!-- 改正文 -->
    <Dialog :open="editTarget !== null" title="修改正文" @update:open="editTarget = null">
      <form class="knowledge__form" @submit.prevent="submitEdit">
        <p class="sr-muted">
          修改正文会重算 source_hash、source_revision +1 并把索引重置为 pending。
          当前 revision：<code>{{ editTarget?.revision }}</code>
        </p>
        <label class="sr-field">
          <span class="sr-field__label">新正文</span>
          <textarea v-model="editContent" class="sr-input" rows="8" />
        </label>
        <States
          v-if="editFailure"
          kind="error"
          :title="editFailure.message"
          :description="`error=${editFailure.code}${editFailure.reason ? ` / reason=${editFailure.reason}` : ''}`"
          :trace-id="editFailure.traceId"
        />
      </form>
      <template #footer>
        <Button variant="ghost" @click="editTarget = null">取消</Button>
        <Button
          variant="primary"
          :loading="editMutation.isPending.value"
          :disabled="!editContent.trim()"
          disabled-reason="请填写新正文"
          @click="submitEdit"
        >
          保存
        </Button>
      </template>
    </Dialog>

    <!-- 退役 -->
    <Dialog :open="retireTarget !== null" title="退役知识条目" @update:open="retireTarget = null">
      <p>
        「{{ retireTarget?.title }}」退役后将<strong>阻断新的检索与引用</strong>，
        但历史脚本输入快照与已发生的检索记录<strong>不会被清空</strong>——退役是软删，不是物理删除。
      </p>
      <p v-if="retireFailure" class="sr-banner sr-banner--danger">{{ retireFailure }}</p>
      <p v-if="retireBlocked" class="sr-muted">
        该条目仍被活跃引用。确认强制退役意味着引用它的产物下次重跑会找不到输入。
      </p>
      <template #footer>
        <Button variant="ghost" @click="retireTarget = null">取消</Button>
        <Button
          v-if="retireBlocked"
          variant="danger"
          :loading="retireMutation.isPending.value"
          @click="submitRetire(true)"
        >
          仍要退役
        </Button>
        <Button
          v-else
          variant="danger"
          :loading="retireMutation.isPending.value"
          @click="submitRetire(false)"
        >
          确认退役
        </Button>
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.knowledge__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-4);
}

.knowledge__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.knowledge__table th,
.knowledge__table td {
  text-align: left;
  vertical-align: top;
  padding: var(--sr-space-2);
  border-bottom: 1px solid var(--sr-color-border);
}

.knowledge__title {
  display: block;
  font-weight: 600;
}

.knowledge__meta {
  display: block;
  color: var(--sr-color-text-muted);
  font-size: 12px;
}

.knowledge__tags {
  margin-top: var(--sr-space-1);
}

.knowledge__form {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.sr-tag--warn {
  border-color: #f0d79a;
  background: var(--sr-color-warning-weak);
  color: var(--sr-color-warning);
  font-family: var(--sr-font-sans);
}
</style>
