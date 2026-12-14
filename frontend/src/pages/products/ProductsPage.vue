<script setup lang="ts">
/**
 * P-012 成品列表（`23` §3 `/products`）：成品的**版本 / 归档 / 导出**。
 *
 * ## 「成品」到底是哪个接口
 *
 * 成品 = 生产任务产出的产物（artifact）。列表数据取自
 * `GET /production/generation-tasks`——它是唯一**游标分页**、且带
 * `artifact_id` / `has_output` 的投影。为什么不用 `GET /asset/artifacts`：
 * 那个接口强制要求 `business_node_id`（不按节点查就是全库扫描）且只返回
 * **裸数组**（没有 cursor），无法支撑「加载更多」；它还要求 `asset_manage`，
 * 而查看成品只需要本域范围（`23` §3 P-012）。产物详情（AS-26）只在
 * 归档前现取一次，用来拿 `revision`（If-Match）。
 *
 * ## 能力分三摊，不共用一把钥匙
 *
 * P-012 原文把四件事分开写：查看（本域范围）、导出（`data_view_export`）、
 * 归档/软删（`asset_manage`）、进入编辑（`content_edit`）。所以这里**没有**
 * 「缺 content_edit 就整页全灰」——每个动作各自判断、各自给禁用原因。
 *
 * ## 下载为什么每次都重新签
 *
 * `03` AS-27 原文「每次重新授权和许可校验后签名，URL 不写业务表」。
 * 短签名会过期，而且服务端**不存**它——一旦前端把 URL 缓存进 localStorage，
 * 就等于把「五分钟的临时凭据」变成了长期凭据（XSS 直接可读）。所以每次点
 * 下载都发一次 `POST /asset/download-grants`，过期就再点一次。
 *
 * ## 导出只能是「导出中」
 *
 * `POST /asset/export-requests` 返回 202 + `status='pending'`，且**没有**
 * 状态查询接口。所以提交后只显示「导出中」+ 记录号，绝不显示「已导出」。
 */
import { computed, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { parseIso } from '@/shared/lib/dates'
import { statusLabel } from '@/shared/lib/statusLabels'
import { CAPABILITY } from '@/shared/api/types'
import type {
  ArtifactView,
  DownloadGrantView,
  ExportAcceptedView,
  GenerationTaskListResponse,
  GenerationTaskSummary,
} from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

import ProductCard from './ProductCard.vue'
import ExportDialog from './ExportDialog.vue'
import VersionsDialog from './VersionsDialog.vue'

/** 本次会话提交的导出记录（卡片只展示，不查询）。 */
interface ExportRecordView {
  recordId: string
  status: string
  formats: string[]
}

const session = useSessionStore()
const context = useContextStore()
const router = useRouter()

/** 三个能力各自独立：导出、归档、编辑互不包含（`23` §3 P-012）。 */
const canExport = computed(() => session.hasCapability(CAPABILITY.DATA_VIEW_EXPORT))
const canManage = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))
const canEdit = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))

// ---------------------------------------------------------------------------
// 筛选
// ---------------------------------------------------------------------------

/**
 * `status` 由后端过滤（服务端支持该参数）；`mode`/时间范围只能对**已加载**
 * 的页做前端过滤——后端列表没有这两个查询参数。所以后者如实标注
 * 「仅当前已加载」，不冒充全量筛选结果。
 */
const filters = reactive({ status: '', mode: '', rangeDays: '0', onlyFinished: true })

const filtersActive = computed(
  () =>
    Boolean(filters.status || filters.mode) ||
    filters.rangeDays !== '0' ||
    !filters.onlyFinished,
)

function resetFilters(): void {
  filters.status = ''
  filters.mode = ''
  filters.rangeDays = '0'
  filters.onlyFinished = true
}

// ---------------------------------------------------------------------------
// 列表（游标分页）
// ---------------------------------------------------------------------------

const listQuery = useInfiniteQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'production', 'product-tasks', filters.status),
  ),
  queryFn: ({ pageParam, signal }) =>
    api.get<GenerationTaskListResponse>('/api/v1/production/generation-tasks', {
      query: { cursor: pageParam, limit: 24, status: filters.status || undefined },
      signal,
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => lastPage.next_cursor,
  enabled: computed(() => session.authenticated),
})

const tasks = computed<GenerationTaskSummary[]>(
  () => listQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)

/** 状态取值由后端定义，前端不写死枚举：选项来自实际加载到的数据。 */
const statusOptions = computed(() => {
  const seen = new Set<string>()
  for (const task of tasks.value) {
    seen.add(task.status)
  }
  if (filters.status) {
    seen.add(filters.status)
  }
  return [...seen].sort()
})

const visibleTasks = computed(() =>
  tasks.value.filter((task) => {
    if (filters.onlyFinished && !task.has_output) {
      return false
    }
    if (filters.mode && !task.mode.toLowerCase().includes(filters.mode.trim().toLowerCase())) {
      return false
    }
    if (filters.rangeDays !== '0') {
      const created = parseIso(task.created_at)
      const days = Number(filters.rangeDays)
      if (!created || Date.now() - created.getTime() > days * 86_400_000) {
        return false
      }
    }
    return true
  }),
)

/** 还在跑/刚失败的任务数：空态里要能说清「不是没数据，是还没出片」。 */
const inProgressCount = computed(
  () => tasks.value.filter((task) => !task.has_output && !task.error_code).length,
)

const listError = computed(() => {
  const value = listQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const isEmpty = computed(
  () => !listQuery.isPending.value && !listError.value && visibleTasks.value.length === 0,
)

// ---------------------------------------------------------------------------
// 操作
// ---------------------------------------------------------------------------

const notice = ref<string | null>(null)
const actionError = ref<ApiError | null>(null)
const busy = reactive({ download: '' })

function asApiError(error: unknown): ApiError {
  return error instanceof ApiError
    ? error
    : new ApiError({ kind: 'network', message: '请求未完成，请稍后重试', cause: error })
}

/** 打开签名地址：用 <a> 而不是 window.open，后者常被拦成弹窗。 */
function openSignedUrl(url: string): void {
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.target = '_blank'
  anchor.rel = 'noopener noreferrer'
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
}

/**
 * 归档 / 导出都需要产物详情里的字段（`revision` 与 `business_node_id`）。
 * 失败就返回 null（403 说明没有 `asset_manage`），由调用方决定降级方式。
 */
async function resolveArtifact(artifactId: string): Promise<ArtifactView | null> {
  if (!canManage.value) {
    return null
  }
  try {
    return await api.get<ArtifactView>(`/api/v1/asset/artifacts/${artifactId}`)
  } catch {
    return null
  }
}

/** 下载：每次点击都现签一次，不缓存（AS-27 的短签名本来就该过期）。 */
async function download(task: GenerationTaskSummary): Promise<void> {
  if (!canExport.value || !task.artifact_id) {
    return
  }
  actionError.value = null
  notice.value = null
  busy.download = task.task_id
  try {
    const grant = await api.post<DownloadGrantView>(
      '/api/v1/asset/download-grants',
      { artifact_id: task.artifact_id, purpose: 'download' },
      // 每签一次就是一个新意图，所以每次都用新键（复用会拿到旧 URL）
      { idempotencyKey: newIdempotencyKey() },
    )
    openSignedUrl(grant.download_url)
    notice.value = '已打开短签名下载地址；链接会过期，需要再下载请重新点击。'
  } catch (error) {
    actionError.value = asApiError(error)
  } finally {
    busy.download = ''
  }
}

function goEdit(taskId: string, editId?: string): void {
  void router.push({
    path: '/edit',
    query: { task_id: taskId, ...(editId ? { edit_id: editId } : {}) },
  })
}

// ---- 版本 ----
const versionsOpen = ref(false)
const versionsTask = ref<GenerationTaskSummary | null>(null)

function openVersions(task: GenerationTaskSummary): void {
  versionsTask.value = task
  versionsOpen.value = true
}

// ---- 导出（异步） ----
const exportOpen = ref(false)
const exportTarget = ref<GenerationTaskSummary | null>(null)
const exportBusinessNodeId = ref('')
const exportResolving = ref(false)
const exportSubmitting = ref(false)
const exportError = ref<string | null>(null)
const exportSourceRevision = ref(1)
/** 本次会话提交的导出记录（进程内内存，不落 localStorage）。 */
const exportRecords = reactive<Record<string, ExportRecordView>>({})
/** 一次业务意图一个幂等键：在打开对话框时生成，重试复用同一个。 */
let exportCommandId = newIdempotencyKey()

async function openExport(task: GenerationTaskSummary): Promise<void> {
  if (!canExport.value || !task.artifact_id) {
    return
  }
  exportTarget.value = task
  exportBusinessNodeId.value = ''
  exportSourceRevision.value = 1
  exportError.value = null
  exportCommandId = newIdempotencyKey()
  exportOpen.value = true
  if (!canManage.value) {
    return
  }
  exportResolving.value = true
  const artifact = await resolveArtifact(task.artifact_id)
  exportResolving.value = false
  if (artifact && exportTarget.value?.task_id === task.task_id) {
    exportBusinessNodeId.value = artifact.business_node_id
    exportSourceRevision.value = artifact.revision
  }
}

async function submitExport(payload: {
  businessNodeId: string
  formats: string[]
}): Promise<void> {
  const task = exportTarget.value
  if (!task || !task.artifact_id) {
    return
  }
  exportSubmitting.value = true
  exportError.value = null
  try {
    const accepted = await api.post<ExportAcceptedView>(
      '/api/v1/asset/export-requests',
      {
        business_node_id: payload.businessNodeId,
        source_service: 'production',
        artifact_id: task.artifact_id,
        content_id: task.content_id,
        source_revision: exportSourceRevision.value,
        formats: payload.formats,
      },
      { idempotencyKey: exportCommandId, query: { library_id: session.libraryId } },
    )
    // 只记录「导出中」：202 只代表受理，没有查询接口就不承诺完成
    exportRecords[task.task_id] = {
      recordId: accepted.record_id,
      status: accepted.status,
      formats: accepted.formats,
    }
    exportOpen.value = false
  } catch (error) {
    exportError.value = asApiError(error).message
  } finally {
    exportSubmitting.value = false
  }
}

// ---- 归档（软删元数据，需显式确认） ----
const archiveTarget = ref<GenerationTaskSummary | null>(null)
const archiveSubmitting = ref(false)
const archiveError = ref<string | null>(null)
let archiveCommandId = newIdempotencyKey()

function openArchive(task: GenerationTaskSummary): void {
  if (!canManage.value || !task.artifact_id) {
    return
  }
  archiveTarget.value = task
  archiveError.value = null
  archiveCommandId = newIdempotencyKey()
}

async function confirmArchive(): Promise<void> {
  const task = archiveTarget.value
  if (!task?.artifact_id) {
    return
  }
  archiveSubmitting.value = true
  archiveError.value = null
  try {
    // If-Match 用**现取**的 revision：列表里那份是打开页面时的值，
    // 并发下已经变了，拿旧值去写只会换回 409
    const artifact = await api.get<ArtifactView>(`/api/v1/asset/artifacts/${task.artifact_id}`)
    await api.patch<ArtifactView>(
      `/api/v1/asset/artifacts/${task.artifact_id}`,
      { archived: true },
      { headers: { 'If-Match': String(artifact.revision) }, idempotencyKey: archiveCommandId },
    )
    archiveTarget.value = null
    notice.value = '产物已归档：进入回收站，可在保留期内恢复。'
    await listQuery.refetch()
  } catch (error) {
    archiveError.value = asApiError(error).message
  } finally {
    archiveSubmitting.value = false
  }
}
</script>

<template>
  <div class="sr-page products">
    <header class="products__head">
      <div>
        <h1>成品</h1>
        <p class="sr-muted">
          成品的编辑版本、归档与导出。查看需本域范围；导出需 data_view_export，归档需 asset_manage，
          编辑需 content_edit。
        </p>
      </div>
      <div class="sr-row">
        <Button :loading="listQuery.isFetching.value" @click="listQuery.refetch()">刷新</Button>
      </div>
    </header>

    <p v-if="notice" class="sr-banner sr-banner--success">{{ notice }}</p>
    <p v-if="actionError" class="sr-banner sr-banner--danger">
      {{ actionError.message }}
      <template v-if="actionError.traceId">（追踪编号 {{ actionError.traceId }}）</template>
    </p>

    <section class="sr-card products__filters" aria-labelledby="products-filters">
      <h2 id="products-filters" class="sr-card__title">筛选</h2>
      <div class="products__filter-grid">
        <label class="sr-field">
          <span class="sr-field__label">状态（服务端过滤）</span>
          <select v-model="filters.status" class="sr-input">
            <option value="">全部状态</option>
            <option v-for="status in statusOptions" :key="status" :value="status">{{ statusLabel(status) }}</option>
          </select>
        </label>
        <label class="sr-field">
          <span class="sr-field__label">任务模式（仅当前已加载）</span>
          <input v-model="filters.mode" class="sr-input" type="text" placeholder="如 video" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">创建时间（仅当前已加载）</span>
          <select v-model="filters.rangeDays" class="sr-input">
            <option value="0">全部时间</option>
            <option value="1">最近 24 小时</option>
            <option value="7">最近 7 天</option>
            <option value="30">最近 30 天</option>
          </select>
        </label>
        <label class="sr-field products__check">
          <input v-model="filters.onlyFinished" type="checkbox" />
          <span class="sr-field__label">仅看已出片（成品）</span>
        </label>
      </div>
      <div class="sr-row">
        <Button
          :disabled="!filtersActive"
          :disabled-reason="filtersActive ? undefined : '没有启用任何筛选'"
          @click="resetFilters"
        >
          清除筛选
        </Button>
        <span class="sr-muted">已加载 {{ tasks.length }} 个任务 · 当前显示 {{ visibleTasks.length }} 个</span>
      </div>
    </section>

    <States v-if="listQuery.isPending.value" kind="loading" />

    <States
      v-else-if="listError"
      kind="error"
      :title="listError.message"
      :description="`error=${listError.code}${listError.reason ? ` / reason=${listError.reason}` : ''}`"
      :trace-id="listError.traceId"
      retryable
      @retry="listQuery.refetch()"
    />

    <States
      v-else-if="isEmpty && filtersActive"
      kind="empty"
      title="没有匹配当前筛选的成品"
      description="状态由服务端过滤，模式与时间只作用于当前已加载的页；试着放宽其中一个条件。"
    />

    <div v-else-if="isEmpty" class="products__empty">
      <States
        kind="empty"
        title="还没有成品"
        description="成品来自一次已完成出片的生成任务。先到生成页提交一次生成，出片后会自动出现在这里。"
      />
      <p v-if="inProgressCount" class="sr-muted">
        当前已加载的任务里有 {{ inProgressCount }} 个还在生成中——它们还没出片，所以不算成品。
      </p>
      <div class="sr-row">
        <Button variant="primary" @click="router.push('/generate')">去生成页</Button>
        <Button
          v-if="inProgressCount"
          @click="filters.onlyFinished = false"
        >
          查看全部任务
        </Button>
      </div>
    </div>

    <template v-else>
      <ul class="products__grid">
        <li v-for="task in visibleTasks" :key="task.task_id">
          <ProductCard
            :task="task"
            :can-edit="canEdit"
            :can-export="canExport"
            :can-manage="canManage"
            :downloading="busy.download === task.task_id"
            :export-record="exportRecords[task.task_id] ?? null"
            @edit="goEdit(task.task_id)"
            @versions="openVersions"
            @download="download"
            @export="openExport"
            @archive="openArchive"
          />
        </li>
      </ul>

      <!-- next_cursor 为 null 时不渲染按钮：它是「还有没有下一页」的唯一真值 -->
      <div v-if="listQuery.hasNextPage.value" class="sr-row products__more">
        <Button
          :loading="listQuery.isFetchingNextPage.value"
          @click="listQuery.fetchNextPage()"
        >
          加载更多
        </Button>
      </div>
      <p v-else class="sr-muted products__end">已到本列表末尾（{{ visibleTasks.length }} 个）。</p>
    </template>

    <VersionsDialog
      v-model:open="versionsOpen"
      :task="versionsTask"
      :can-edit="canEdit"
      @edit="(editId) => versionsTask && goEdit(versionsTask.task_id, editId)"
    />

    <ExportDialog
      :open="exportOpen"
      :artifact-label="exportTarget?.artifact_id ?? ''"
      :default-business-node-id="exportBusinessNodeId"
      :resolving="exportResolving"
      :submitting="exportSubmitting"
      :error="exportError"
      @update:open="exportOpen = $event"
      @submit="submitExport"
    />

    <!-- 归档是高风险清理：必须显式确认，且说明可恢复窗口（03 AS-13） -->
    <Dialog
      :open="archiveTarget !== null"
      title="归档这个产物？"
      @update:open="archiveTarget = $event ? archiveTarget : null"
    >
      <p>
        产物 <code>{{ archiveTarget?.artifact_id }}</code> 会被归档（软删元数据），
        之后不再出现在成品列表里。
      </p>
      <p class="sr-muted">
        它不会立刻消失：进入回收站，可在保留期内恢复；保留期结束后的物理清理由后台异步执行。
      </p>
      <p v-if="archiveError" class="sr-field__error">{{ archiveError }}</p>
      <template #footer>
        <Button @click="archiveTarget = null">取消</Button>
        <Button variant="danger" :loading="archiveSubmitting" @click="confirmArchive">
          确认归档
        </Button>
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.products__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
}

.products__filter-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--sr-space-3);
  margin-bottom: var(--sr-space-3);
}

.products__check {
  align-self: end;
  flex-direction: row;
  align-items: center;
  gap: var(--sr-space-2);
}

.products__grid {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: var(--sr-space-3);
}

.products__empty {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.products__more,
.products__end {
  font-size: 13px;
}
</style>
