<script setup lang="ts">
/**
 * P-002 素材库管理页。
 *
 * **与品牌管理不重复**：库是命名空间容器（`03` §2「库是独立的命名空间
 * 容器，品牌不再是库的父级」），这里只做三件事——列出本租户的库、建库、
 * 改说明/停用。品牌档案字段一个都不出现在本页；要看档案去 `/brands`。
 *
 * 验收点：
 * - 六态（本页没有「品牌档案」表单，但建库/改库表单同样走脏守卫）
 * - 游标分页：`next_cursor === null` 才到底
 * - 脏守卫：`context.registerDirty` + 路由离开复用同一个确认函数
 */
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import { useInfiniteQuery, useQueryClient } from '@tanstack/vue-query'

import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type { LibraryCreatedView, LibraryView } from '@/shared/api/types'
import { formatDateTime } from '@/shared/lib/dates'
import States from '@/shared/ui/States/States.vue'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import { createLibrary, listLibraries, patchLibrary } from './api'

const session = useSessionStore()
const context = useContextStore()
const router = useRouter()
const queryClient = useQueryClient()

const canManage = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))
const writeBlocked = computed(() => session.writeCredentialsMissing)

// ---------------------------------------------------------------------------
// 列表：游标分页
// ---------------------------------------------------------------------------

const librariesQuery = useInfiniteQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'libraries', 'list')),
  queryFn: ({ pageParam }) => listLibraries({ cursor: pageParam }),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  enabled: canManage,
})

const libraries = computed(
  () => librariesQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)

/** 到底与否只看 `next_cursor`（后端不给 `has_more`/total）。 */
const nextCursor = computed(() => {
  const pages = librariesQuery.data.value?.pages ?? []
  return pages.length === 0 ? null : (pages[pages.length - 1]?.next_cursor ?? null)
})

const listError = computed(() => {
  const value = librariesQuery.error.value
  return value instanceof ApiError ? value : null
})

// ---------------------------------------------------------------------------
// 建库表单（脏草稿：默认只在内存，不落 localStorage）
// ---------------------------------------------------------------------------

const createForm = reactive({ library_name: '', description: '' })
const creating = ref(false)
const createError = ref<string | null>(null)
const created = ref<LibraryCreatedView | null>(null)

const createDirty = computed(
  () => createForm.library_name !== '' || createForm.description !== '',
)

// ---------------------------------------------------------------------------
// 改库表单
// ---------------------------------------------------------------------------

const editing = ref<LibraryView | null>(null)
const editForm = reactive({ description: '', status: 'enabled' })
const saveError = ref<string | null>(null)
const saving = ref(false)
const selectError = ref<string | null>(null)

/**
 * 选中一个库 = **切换范围**（`AC-05`）。
 *
 * 只打开编辑表单是不够的：`AS-11` 的素材列表、`PL-01` 的建计划都要
 * `library_id` 来自会话，不切范围的话页面仍是「请先选择素材库」。
 * 脏草稿确认、取消在途请求、`context_epoch` 递增都在 `switchScope` 里统一做，
 * 这里不重复实现——绕过它就是本缺陷的原始成因。
 */
async function selectLibrary(library: LibraryView) {
  const tenantId = session.tenantId
  const needsSwitch = Boolean(tenantId) && session.libraryId !== library.library_id

  if (needsSwitch) {
    selectError.value = null
    try {
      await context.switchScope({
        tenantId: tenantId as string,
        workspaceId: session.workspaceId,
        libraryId: library.library_id,
      })
      // 切完让所有范围化查询按新 key 重取（旧 key 已被 clear）
      await queryClient.invalidateQueries()
    } catch (error) {
      // 用户在「丢弃草稿？」上取消：正常分支，不报错也不打开表单
      if (!(error instanceof ApiError && error.kind === 'abort')) {
        selectError.value =
          error instanceof ApiError ? error.message : '切换素材库未完成，请稍后重试'
      }
      return
    }
  }

  editing.value = library
  editForm.description = library.description ?? ''
  editForm.status = library.status
  saveError.value = null
}

const editDirty = computed(() => {
  if (!editing.value) {
    return false
  }
  return (
    editForm.description !== (editing.value.description ?? '') ||
    editForm.status !== editing.value.status
  )
})

/**
 * 脏守卫：建库与改库共用一个 key。
 *
 * 为什么走 `context.registerDirty` 而不是自己加 `window.beforeunload`：
 * 切库（`context.switchScope`）必须先统一确认再递增 epoch，如果草稿检查
 * 分散在各页面，切库时就会漏掉别的页面的草稿，用户看到「切完库草稿没了」。
 */
const DIRTY_KEY = 'libraries-form'
context.registerDirty(DIRTY_KEY, () => createDirty.value || editDirty.value)
onBeforeUnmount(() => context.unregisterDirty(DIRTY_KEY))

function confirmLeave(): boolean {
  if (!createDirty.value && !editDirty.value) {
    return true
  }
  return context.confirmDiscard(['素材库表单'])
}

onBeforeRouteLeave(() => confirmLeave())

// ---------------------------------------------------------------------------
// 写操作
// ---------------------------------------------------------------------------

async function submitCreate() {
  if (createForm.library_name.trim() === '') {
    createError.value = '请填写库名称'
    return
  }
  creating.value = true
  createError.value = null
  try {
    const result = await createLibrary({
      library_name: createForm.library_name.trim(),
      description: createForm.description.trim() || null,
    })
    created.value = result
    createForm.library_name = ''
    createForm.description = ''
    await librariesQuery.refetch()
    await queryClient.invalidateQueries({ queryKey: ['scope'] })
  } catch (error) {
    createError.value = error instanceof ApiError ? error.message : '建库未完成，请稍后重试'
  } finally {
    creating.value = false
  }
}

async function submitEdit() {
  const target = editing.value
  if (!target) {
    return
  }
  saving.value = true
  saveError.value = null
  try {
    const updated = await patchLibrary(
      target.library_id,
      {
        // 「没传」与「传 null」不是一回事（后端按 model_fields_set 区分），
        // 所以只在真的改过时才把字段放进 body
        ...(editForm.description !== (target.description ?? '')
          ? { description: editForm.description.trim() || null }
          : {}),
        ...(editForm.status !== target.status ? { status: editForm.status as 'enabled' | 'disabled' } : {}),
      },
      target.revision,
    )
    editing.value = updated
    editForm.description = updated.description ?? ''
    editForm.status = updated.status
    await librariesQuery.refetch()
  } catch (error) {
    saveError.value = error instanceof ApiError ? error.message : '保存未完成，请稍后重试'
  } finally {
    saving.value = false
  }
}

const createDialogOpen = ref(false)
</script>

<template>
  <div class="sr-page sr-stack">
    <header>
      <h1>素材库</h1>
      <p class="sr-muted">
        库是素材、业务树、规划的命名空间容器，一个租户可以有多个库。
        品牌档案不在这里维护——去「品牌」页（库与品牌互不隶属）。
      </p>
    </header>

    <States
      v-if="!canManage"
      kind="permission"
      title="没有管理素材库的权限"
      :description="`需要 ${CAPABILITY.ASSET_MANAGE} 能力；能力由租户管理员配置。`"
    />

    <template v-else>
      <p v-if="writeBlocked" class="sr-banner sr-banner--warning" role="status">
        会话已恢复但写凭证缺失：可以浏览，建库/改库会失败，需要重新登录。
      </p>

      <div class="libs">
        <!-- 列表 -->
        <section class="sr-card" aria-labelledby="libs-list-title">
          <div class="libs__head">
            <h2 id="libs-list-title" class="sr-card__title">库列表</h2>
            <Button
              variant="primary"
              :disabled="writeBlocked"
              :disabled-reason="writeBlocked ? '写凭证缺失，请重新登录' : undefined"
              @click="createDialogOpen = true"
            >
              新建素材库
            </Button>
          </div>

          <States v-if="librariesQuery.isPending.value" kind="loading" title="加载素材库…" />

          <States
            v-else-if="listError"
            kind="error"
            :title="listError.message"
            :description="`error=${listError.code}${listError.reason ? ` / reason=${listError.reason}` : ''}`"
            :trace-id="listError.traceId"
            retryable
            @retry="librariesQuery.refetch()"
          />

          <!-- 空态给动作，不留白 -->
          <template v-else-if="libraries.length === 0">
            <States
              kind="empty"
              title="还没有素材库"
              description="建库会同时建出唯一根节点与层级容器，之后才能在业务树里加公司/品牌/产品节点。"
            />
            <div class="libs__actions">
              <Button
                variant="primary"
                :disabled="writeBlocked"
                :disabled-reason="writeBlocked ? '写凭证缺失，请重新登录' : undefined"
                @click="createDialogOpen = true"
              >
                创建第一个素材库
              </Button>
            </div>
          </template>

          <ul v-else class="libs__items">
            <li v-for="library in libraries" :key="library.library_id">
              <button
                type="button"
                class="libs__item"
                :class="{
                  'is-active': editing?.library_id === library.library_id,
                  'is-current': session.libraryId === library.library_id,
                }"
                :aria-pressed="editing?.library_id === library.library_id"
                @click="selectLibrary(library)"
              >
                <span class="libs__item-name">{{ library.library_name }}</span>
                <span
                  class="sr-tag"
                  :class="{ 'sr-tag--granted': library.status === 'enabled' }"
                >
                  {{ library.status === 'enabled' ? '启用' : '停用' }}
                </span>
                <span v-if="session.libraryId === library.library_id" class="sr-tag sr-tag--granted">
                  当前库
                </span>
                <span class="libs__item-meta sr-muted">
                  rev {{ library.revision }} · {{ formatDateTime(library.created_at) }}
                </span>
              </button>
            </li>
          </ul>

          <!-- 「加载更多」只在还有下一页时出现 -->
          <p v-if="selectError" class="sr-field__error" role="alert">{{ selectError }}</p>

          <div v-if="nextCursor !== null" class="libs__actions">
            <Button
              :loading="librariesQuery.isFetchingNextPage.value"
              @click="librariesQuery.fetchNextPage()"
            >
              加载更多
            </Button>
          </div>
        </section>

        <!-- 详情 / 编辑 -->
        <section class="sr-card" aria-labelledby="libs-detail-title">
          <h2 id="libs-detail-title" class="sr-card__title">库设置</h2>

          <States
            v-if="editing === null"
            kind="empty"
            title="未选择素材库"
            description="从左侧选一个库，可以改说明或停用；库名不可改（它是唯一键来源）。"
          />

          <template v-else>
            <dl class="sr-dl">
              <dt>库</dt>
              <dd>{{ editing.library_name }} <code>{{ editing.library_id }}</code></dd>
              <dt>状态</dt>
              <dd><code>{{ editing.status }}</code></dd>
              <dt>revision</dt>
              <dd><code>{{ editing.revision }}</code>（保存时作为 If-Match）</dd>
              <dt>更新时间</dt>
              <dd>{{ formatDateTime(editing.updated_at) }}</dd>
            </dl>

            <label class="sr-field">
              <span class="sr-field__label">说明</span>
              <textarea v-model="editForm.description" class="sr-input" rows="3" maxlength="2000" />
            </label>

            <label class="sr-field">
              <span class="sr-field__label">状态</span>
              <select v-model="editForm.status" class="sr-input">
                <option value="enabled">启用</option>
                <option value="disabled">停用（历史保留，不可新增素材）</option>
              </select>
            </label>

            <p class="sr-muted">
              停用 ≠ 删除：停用保留历史且可恢复；删除会释放同名唯一键。本页只做停用。
            </p>

            <p v-if="saveError" class="sr-field__error" role="alert">{{ saveError }}</p>

            <div class="sr-row">
              <Button
                variant="primary"
                :loading="saving"
                :disabled="!editDirty || writeBlocked"
                :disabled-reason="writeBlocked ? '写凭证缺失，请重新登录' : '没有改动'"
                @click="submitEdit()"
              >
                保存
              </Button>
              <Button @click="router.push('/assets')">在业务树里查看</Button>
            </div>
          </template>

          <States
            v-if="created"
            kind="success"
            title="素材库已建立"
            :description="`根节点 ${created.root_node_id}，树版本 ${created.tree_revision}。接下来去业务树建公司/品牌/产品节点。`"
          />
        </section>
      </div>

      <!-- 建库 -->
      <Dialog v-model:open="createDialogOpen" title="新建素材库">
        <label class="sr-field">
          <span class="sr-field__label">库名称（建立后不可改）</span>
          <input id="library-name" v-model="createForm.library_name" class="sr-input" maxlength="255" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">说明</span>
          <textarea v-model="createForm.description" class="sr-input" rows="3" maxlength="2000" />
        </label>
        <p class="sr-muted">
          建库会同时建出唯一根节点与层级容器；同名库会被后端拦成冲突（E0001）。
        </p>
        <p v-if="createError" class="sr-field__error" role="alert">{{ createError }}</p>
        <div class="sr-row">
          <Button variant="primary" :loading="creating" @click="submitCreate()">创建</Button>
          <Button @click="createDialogOpen = false">取消</Button>
        </div>
      </Dialog>
    </template>
  </div>
</template>

<style scoped>
.libs {
  display: grid;
  grid-template-columns: minmax(260px, 360px) 1fr;
  gap: var(--sr-space-4);
  align-items: start;
}

.libs__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-2);
}

.libs__items {
  list-style: none;
  margin: var(--sr-space-2) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.libs__item {
  width: 100%;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sr-space-2);
  padding: var(--sr-space-2);
  border: 1px solid transparent;
  border-radius: var(--sr-radius-sm);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.libs__item:hover {
  background: var(--sr-color-surface-muted);
}

.libs__item.is-active {
  border-color: var(--sr-color-primary);
  color: var(--sr-color-primary);
}

.libs__item.is-current {
  background: var(--sr-color-surface-muted);
}

.libs__item-name {
  font-weight: 500;
}

.libs__item-meta {
  font-size: 12px;
}

.libs__actions {
  margin-top: var(--sr-space-3);
}

@media (max-width: 900px) {
  .libs {
    grid-template-columns: 1fr;
  }
}
</style>
