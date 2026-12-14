<script setup lang="ts">
/**
 * P-009 脚本详情（`PL-03` 内容项 / `PL-04` 修订 / `PL-05` 确认 / `PL-06` 回退
 * / `PL-07` 完整分镜）。
 *
 * ## 页面入口必须带 `content_id`
 *
 * `23` §3「content_id 必需」、§2「缺 ID 显示可恢复错误，不猜全局第一条」。
 * 所以缺 `content_id` 时既不请求列表也不回落到「列表第一条」——直接给一个
 * 可恢复错误 + 回规划页的链接。猜一条 = 让用户在一个他没选过的内容项上点确认。
 *
 * ## GET 不创建版本
 *
 * `03` PL-07「只读，不因 GET 创建版本」。本页所有读操作都是纯 GET；
 * 版本只由用户显式点「新建修订」时 POST 产生。
 *
 * ## 确认锁到具体版本 + hash
 *
 * `03` PL-05：确认的是 `script_revision_id` + `input_hash`（**内容**指纹）。
 * 后端会重算 `sha256(title|script|storyboard)` 与请求里的 `input_hash` 比对，
 * 不一致直接 409。这个指纹**由后端给**（`PL-07` 的 `content_hash`），前端原样回传：
 * `PL-07` 的 `input_hash` 是**生成输入**指纹（语义不同，抄过来必然 409），
 * 而前端自己复刻 Python 序列化无法保证逐字节一致（`3.0`/`1e16`/`1e-7` 实测分叉，
 * 见 `scriptRules.ts` 末尾说明）。前端只负责展示与「确认前必须看见版本 + 指纹 + 摘要」。
 *
 * ## 回退保护生产引用
 *
 * `03` PL-06：回退要带 `If-Match`，且**不复用旧批准**——后端会新建一个草稿
 * 修订并强制 `requires_reconfirmation=1`。UI 必须在回退前明确告诉用户
 * 「回退后还要再确认一次」，否则用户会以为回退完就能直接生产。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type {
  ConfirmationResult,
  ContentItemView,
  CreateRevisionRequest,
  RevisionCreated,
  RevisionSummary,
  ReversionAccepted,
  ScriptRevisionView,
} from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

import RevisionHistory from './RevisionHistory.vue'
import ScriptConfirmDialog from './ScriptConfirmDialog.vue'
import StoryboardView from './StoryboardView.vue'
import {
  formatDateTime,
  hashPrefix,
  isDraftRevision,
  revisionStatusLabel,
  scriptSummary,
  sortRevisionsDesc,
} from './scriptRules'

const route = useRoute()
const session = useSessionStore()
const context = useContextStore()

/** 所有写操作后端都要求 `content_edit`；`plan_manage` 只决定入口可见性。 */
const canEdit = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))

// ---------------------------------------------------------------------------
// 入口参数
// ---------------------------------------------------------------------------

const contentId = computed(() => {
  const raw = route.query.content_id
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' && value.trim() ? value.trim() : null
})

// ---------------------------------------------------------------------------
// 读：内容项 / 修订列表 / 单版正文
// ---------------------------------------------------------------------------

const contentQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'plan', 'content', contentId.value ?? 'none')),
  queryFn: ({ signal }) =>
    api.get<ContentItemView>(`/api/v1/plan/content-items/${contentId.value}`, { signal }),
  enabled: computed(() => Boolean(contentId.value) && session.authenticated && canEdit.value),
})

const revisionsQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'plan', 'script-revisions', contentId.value ?? 'none'),
  ),
  queryFn: ({ signal }) =>
    api.get<RevisionSummary[]>(
      `/api/v1/plan/content-items/${contentId.value}/script-revisions`,
      { signal },
    ),
  enabled: computed(() => Boolean(contentId.value) && session.authenticated && canEdit.value),
})

const content = computed<ContentItemView | null>(() => contentQuery.data.value ?? null)
const revisions = computed(() => sortRevisionsDesc(revisionsQuery.data.value ?? []))

const selectedId = ref<string | null>(null)

/** 没选过（或选中的已被刷新掉）时：当前版本优先，其次最新一版。 */
const effectiveRevisionId = computed<string | null>(() => {
  const known = revisions.value.some((item) => item.script_revision_id === selectedId.value)
  if (selectedId.value && known) {
    return selectedId.value
  }
  return content.value?.current_script_revision_id ?? revisions.value[0]?.script_revision_id ?? null
})

const viewingRevisionQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'plan', 'script-revision', effectiveRevisionId.value ?? 'none'),
  ),
  queryFn: ({ signal }) =>
    api.get<ScriptRevisionView>(`/api/v1/plan/script-revisions/${effectiveRevisionId.value}`, {
      signal,
    }),
  enabled: computed(() => Boolean(effectiveRevisionId.value) && session.authenticated && canEdit.value),
})

const viewingRevision = computed<ScriptRevisionView | null>(() => viewingRevisionQuery.data.value ?? null)

/** 已看过的各版本内容指纹（列表接口不返回 hash，只有点开的版本才有）。 */
const hashById = reactive<Record<string, string>>({})
watch(viewingRevision, (value) => {
  if (value) {
    hashById[value.script_revision_id] = value.content_hash
  }
})

const isCurrentVersion = computed(
  () => Boolean(viewingRevision.value) && content.value?.current_script_revision_id === viewingRevision.value?.script_revision_id,
)

const scripts = computed(() => viewingRevision.value?.script.split('\n').filter((line) => line.trim()) ?? [])

const contentError = computed(() => {
  const value = contentQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})
const revisionsError = computed(() => {
  const value = revisionsQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})
const viewingRevisionError = computed(() => {
  const value = viewingRevisionQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const isEmpty = computed(
  () => !revisionsQuery.isPending.value && !revisionsError.value && revisions.value.length === 0,
)

// ---------------------------------------------------------------------------
// 新建修订（草稿编辑区）
// ---------------------------------------------------------------------------

interface EditorState {
  open: boolean
  title: string
  script: string
  storyboardText: string
  error: string
}

const editor = reactive<EditorState>({ open: false, title: '', script: '', storyboardText: '', error: '' })
const editorBaseline = ref('')

function editorSignature(): string {
  return JSON.stringify([editor.title, editor.script, editor.storyboardText])
}

const editorDirty = computed(() => editor.open && editorSignature() !== editorBaseline.value)

function openEditor(): void {
  const source = viewingRevision.value
  editor.open = true
  editor.title = source?.title ?? content.value?.title ?? ''
  editor.script = source?.script ?? ''
  editor.storyboardText = source?.storyboard ? JSON.stringify(source.storyboard, null, 2) : ''
  editor.error = ''
  editorBaseline.value = editorSignature()
}

function closeEditor(): void {
  if (editorDirty.value && !window.confirm('放弃当前未提交的脚本草稿？')) {
    return
  }
  editor.open = false
  editor.error = ''
  editorBaseline.value = editorSignature()
}

// 切换版本前若有未提交草稿也要问一次（否则编辑内容会被静默丢掉）
function selectRevision(id: string): void {
  if (id === effectiveRevisionId.value) {
    return
  }
  if (editorDirty.value && !window.confirm('有未提交的脚本草稿，切换版本会丢弃它。继续吗？')) {
    return
  }
  editor.open = false
  editorBaseline.value = editorSignature()
  selectedId.value = id
}

// ---------------------------------------------------------------------------
// 写：新建修订 / 确认 / 回退
// ---------------------------------------------------------------------------

const busy = ref<'' | 'create' | 'confirm' | 'revert'>('')
const actionError = ref<string | null>(null)
const notice = ref<string | null>(null)

function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    const reason = error.reason ? `（reason=${error.reason}）` : ''
    return `${error.message}${reason}`
  }
  return '操作失败，请稍后重试'
}

async function refreshAll(): Promise<void> {
  await Promise.all([contentQuery.refetch(), revisionsQuery.refetch()])
  await viewingRevisionQuery.refetch()
}

async function submitRevision(): Promise<void> {
  const item = content.value
  if (!item || busy.value) {
    return
  }
  editor.error = ''
  const title = editor.title.trim()
  const scriptText = editor.script.trim()
  if (!title) {
    editor.error = '标题不能为空'
    return
  }
  if (!scriptText) {
    editor.error = '脚本正文不能为空'
    return
  }

  let storyboard: unknown = null
  const rawStoryboard = editor.storyboardText.trim()
  if (rawStoryboard) {
    try {
      storyboard = JSON.parse(rawStoryboard)
    } catch {
      editor.error = '分镜必须是合法 JSON（留空表示不分镜）'
      return
    }
  }

  busy.value = 'create'
  actionError.value = null
  try {
    const body: CreateRevisionRequest = {
      title,
      script: scriptText,
      storyboard: storyboard as CreateRevisionRequest['storyboard'],
    }
    // 新建修订也走 CAS：`If-Match` 是内容项的 revision，防止在别人刚改过之后追加版本
    const created = await api.post<RevisionCreated>(
      `/api/v1/plan/content-items/${item.content_id}/script-revisions`,
      body,
      { headers: { 'If-Match': String(item.revision) } },
    )
    editor.open = false
    editorBaseline.value = editorSignature()
    selectedId.value = created.script_revision_id
    // 新建就没必要再等一次 GET 才显示指纹：后端把这一版的内容指纹一起返回了
    hashById[created.script_revision_id] = created.content_hash
    notice.value = `已创建 v${created.version_no}：${created.note}`
    await refreshAll()
  } catch (error) {
    editor.error = describeError(error)
    actionError.value = editor.error
  } finally {
    busy.value = ''
  }
}

// ---- 确认 ----

const confirmOpen = ref(false)
const confirmError = ref<string | null>(null)

const canConfirm = computed(
  () => canEdit.value && Boolean(viewingRevision.value) && isCurrentVersion.value && Boolean(content.value),
)

/**
 * 确认前不需要做任何计算：指纹就是 `PL-07` 返回的 `content_hash`。
 * 这里只负责把对话框打开，让用户看见「版本号 + 指纹 + 正文摘要」。
 */
function openConfirm(): void {
  if (!viewingRevision.value) {
    return
  }
  confirmError.value = null
  confirmOpen.value = true
}

async function submitConfirm(): Promise<void> {
  const current = viewingRevision.value
  const item = content.value
  if (!current || !item || busy.value) {
    return
  }
  busy.value = 'confirm'
  confirmError.value = null
  try {
    const result = await api.post<ConfirmationResult>(
      `/api/v1/plan/content-items/${item.content_id}/confirmations`,
      {
        script_revision_id: current.script_revision_id,
        // 原样回传服务端算好的内容指纹：前端复刻 Python 序列化无法保证一致
        input_hash: current.content_hash,
      },
      { headers: { 'If-Match': String(item.revision) } },
    )
    confirmOpen.value = false
    notice.value = `已确认 v${current.version_no}，确认指纹 ${hashPrefix(result.confirmed_hash)}（${result.status}）`
    await refreshAll()
  } catch (error) {
    confirmError.value = describeError(error)
  } finally {
    busy.value = ''
  }
}

// ---- 回退 ----

const revertOpen = ref(false)
const revertReason = ref('')
const revertAcknowledged = ref(false)
const revertError = ref<string | null>(null)

const canRevert = computed(
  () =>
    canEdit.value &&
    Boolean(content.value?.confirmed_script_revision_id) &&
    content.value?.status !== 'in_production',
)

function openRevert(): void {
  revertReason.value = ''
  revertAcknowledged.value = false
  revertError.value = null
  revertOpen.value = true
}

async function submitRevert(): Promise<void> {
  const item = content.value
  // 二次确认：未勾选「我知道要重新确认」不发请求
  if (!item || !revertAcknowledged.value || busy.value) {
    return
  }
  busy.value = 'revert'
  revertError.value = null
  try {
    const result = await api.post<ReversionAccepted>(
      `/api/v1/plan/content-items/${item.content_id}/reversion-requests`,
      { reason: revertReason.value.trim() || null },
      { headers: { 'If-Match': String(item.revision) } },
    )
    revertOpen.value = false
    selectedId.value = result.script_revision_id
    notice.value = result.note
    await refreshAll()
  } catch (error) {
    revertError.value = describeError(error)
  } finally {
    busy.value = ''
  }
}

// ---------------------------------------------------------------------------
// 脏守卫：切范围 / 离开路由 / 关闭页面
// ---------------------------------------------------------------------------

const DIRTY_KEY = '脚本草稿（未提交的新修订）'

onMounted(() => context.registerDirty(DIRTY_KEY, () => editorDirty.value))
onBeforeUnmount(() => {
  context.unregisterDirty(DIRTY_KEY)
  window.removeEventListener('beforeunload', onBeforeUnload)
})

onBeforeRouteLeave(() => {
  if (!editorDirty.value) {
    return true
  }
  return window.confirm('有未提交的脚本草稿，离开本页会丢弃它。继续吗？')
})

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (!editorDirty.value) {
    return
  }
  event.preventDefault()
}

onMounted(() => window.addEventListener('beforeunload', onBeforeUnload))

// 切范围时清掉页内选中项，避免把上一个库的版本 ID 带过去
watch(
  () => context.epoch,
  () => {
    selectedId.value = null
    editor.open = false
    confirmOpen.value = false
    revertOpen.value = false
  },
)

</script>

<template>
  <div class="sr-page sr-stack">
    <!-- 1) 缺 content_id：可恢复错误，绝不猜「第一条」 -->
    <template v-if="!contentId">
      <States
        kind="error"
        title="缺少 content_id，无法打开脚本"
        description="脚本页必须绑定到一个具体内容项。请回到规划页选中一条内容后进入，本页不会替你猜测是哪一个。"
      />
      <div class="sr-row">
        <RouterLink to="/plan">返回规划页选择内容项</RouterLink>
      </div>
    </template>

    <!-- 2) 无 content_edit：只读说明（后端所有接口都要求该能力） -->
    <States
      v-else-if="!canEdit"
      kind="permission"
      title="当前角色没有内容编辑能力"
      description="查看脚本与修订需要 content_edit 能力。请联系租户管理员调整授权后再试。"
    />

    <!-- 3) 三层空态之一：加载 -->
    <States v-else-if="contentQuery.isPending.value" kind="loading" />

    <!-- 4) 三层空态之二：错误（带 trace_id） -->
    <States
      v-else-if="contentError"
      kind="error"
      :title="contentError.message"
      :description="`error=${contentError.code}${contentError.reason ? ` / reason=${contentError.reason}` : ''}`"
      :trace-id="contentError.traceId"
      retryable
      @retry="contentQuery.refetch()"
    />

    <template v-else>
      <header class="script__head">
        <div class="script__head-main">
          <h1>{{ content?.title || viewingRevision?.title || '未命名内容项' }}</h1>
          <p class="sr-muted">
            排期 <code>{{ content?.schedule_date ?? '—' }}</code> ·
            类型 {{ content?.content_type ?? '—' }} ·
            内容项状态 {{ content?.status ?? '—' }}
            <template v-if="viewingRevision">
              · 正在查看 <strong>v{{ viewingRevision.version_no }}</strong>
              （{{ revisionStatusLabel(viewingRevision.status) }}）
            </template>
          </p>
        </div>
        <div class="sr-row">
          <RouterLink to="/plan">返回规划页</RouterLink>
        </div>
      </header>

      <p v-if="content?.requires_reconfirmation" class="script__banner">
        内容与上次确认不一致：生产前必须重新确认当前版本。
      </p>
      <p v-if="notice" class="script__notice" role="status">{{ notice }}</p>
      <p v-if="actionError && !editor.open" class="script__error" role="alert">{{ actionError }}</p>

      <!-- 新建修订：inline 编辑区（脏守卫挂在它身上） -->
      <section v-if="editor.open" class="sr-card script__editor" aria-labelledby="editor-title">
        <h2 id="editor-title" class="sr-card__title">新建修订（提交后才成为新版本）</h2>
        <label class="sr-field">
          <span class="sr-field__label">标题</span>
          <input v-model="editor.title" class="sr-input" type="text" maxlength="512" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">脚本正文（按行分段）</span>
          <textarea v-model="editor.script" class="sr-input script__textarea" rows="10" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">分镜（JSON，可留空；留空表示这一版不分镜）</span>
          <textarea v-model="editor.storyboardText" class="sr-input script__textarea" rows="6" />
        </label>
        <p v-if="editor.error" class="script__error" role="alert">{{ editor.error }}</p>
        <div class="sr-row">
          <Button variant="primary" :loading="busy === 'create'" @click="submitRevision">提交为新修订</Button>
          <Button @click="closeEditor">取消</Button>
          <span v-if="editorDirty" class="sr-muted">有未提交的修改（离开前会提醒）</span>
        </div>
      </section>

      <div class="script__layout">
        <main class="script__main">
          <States v-if="revisionsQuery.isPending.value || viewingRevisionQuery.isPending.value" kind="loading" />

          <States
            v-else-if="revisionsError"
            kind="error"
            :title="revisionsError.message"
            :description="`error=${revisionsError.code}${revisionsError.reason ? ` / reason=${revisionsError.reason}` : ''}`"
            :trace-id="revisionsError.traceId"
            retryable
            @retry="revisionsQuery.refetch()"
          />

          <States
            v-else-if="viewingRevisionError"
            kind="error"
            :title="viewingRevisionError.message"
            :description="`完整分镜读取失败：error=${viewingRevisionError.code}`"
            :trace-id="viewingRevisionError.traceId"
            retryable
            @retry="viewingRevisionQuery.refetch()"
          />

          <!-- 三层空态之三：还没有任何脚本修订 -->
          <div v-else-if="isEmpty" class="script__empty">
            <States
              kind="empty"
              title="这个内容项还没有脚本修订"
              description="脚本正文只存在于修订版本里（内容项本身不存正文）。新建第一版后就能确认与生产。"
            />
            <div class="sr-row">
              <Button variant="primary" :loading="busy === 'create'" @click="openEditor">
                新建第一版修订
              </Button>
            </div>
          </div>

          <template v-else-if="viewingRevision">
            <section class="sr-card" aria-labelledby="script-title">
              <h2 id="script-title" class="sr-card__title">
                v{{ viewingRevision.version_no }} 完整脚本
                <span v-if="isDraftRevision(viewingRevision)" class="script__draft">草稿</span>
                <span v-if="isCurrentVersion" class="script__current">当前版本</span>
                <span v-else class="sr-muted script__stale">非当前版本（只读查看）</span>
              </h2>
              <p class="sr-muted script__hash">
                内容项当前指针 <code>{{ content?.current_script_revision_id ?? '—' }}</code> ·
                本版内容指纹 <code>{{ hashPrefix(viewingRevision.content_hash) }}</code> ·
                生成输入指纹 <code>{{ hashPrefix(viewingRevision.input_hash) }}</code> ·
                更新于 {{ formatDateTime(viewingRevision.updated_at) }}
              </p>
              <div class="script__body">
                <p v-for="(line, index) in scripts" :key="index">{{ line }}</p>
                <p v-if="!scripts.length" class="sr-muted">（这一版正文为空）</p>
              </div>
              <p class="sr-muted script__summary">摘要：{{ scriptSummary(viewingRevision.script) || '—' }}</p>
              <dl class="sr-dl script__suggestions">
                <dt>BGM 建议</dt>
                <dd>{{ viewingRevision.bgm_suggestion || '—' }}</dd>
                <dt>封面建议</dt>
                <dd>{{ viewingRevision.cover_suggestion || '—' }}</dd>
              </dl>
            </section>

            <section class="sr-card" aria-labelledby="storyboard-title">
              <h2 id="storyboard-title" class="sr-card__title">完整分镜</h2>
              <StoryboardView :storyboard="viewingRevision.storyboard" />
            </section>
          </template>
        </main>

        <aside class="script__aside sr-stack">
          <RevisionHistory
            :revisions="revisions"
            :selected-id="effectiveRevisionId"
            :current-revision-id="content?.current_script_revision_id ?? null"
            :hash-by-id="hashById"
            @select="selectRevision"
          />

          <section class="sr-card" aria-labelledby="actions-title">
            <h2 id="actions-title" class="sr-card__title">操作</h2>
            <div class="sr-stack script__actions">
              <Button
                :disabled="!canEdit"
                :disabled-reason="canEdit ? undefined : '需要 content_edit 能力'"
                @click="openEditor"
              >
                新建修订
              </Button>
              <Button
                variant="primary"
                :disabled="!canConfirm"
                :disabled-reason="
                  canConfirm
                    ? undefined
                    : !viewingRevision
                      ? '先选中一个版本'
                      : '只能确认当前版本；请刷新后再确认'
                "
                @click="openConfirm"
              >
                确认当前版本
              </Button>
              <Button
                variant="danger"
                :disabled="!canRevert"
                :disabled-reason="
                  canRevert
                    ? undefined
                    : content?.status === 'in_production'
                      ? '该条目正在生产，先结束生产再回退'
                      : '没有已确认版本可回退'
                "
                @click="openRevert"
              >
                回退到已确认版本
              </Button>
              <p class="sr-muted script__hint">
                回退会新建一个草稿版本，并把「需重新确认」置位——旧批准不会顺延到这一版。
              </p>
            </div>
          </section>
        </aside>
      </div>
    </template>

    <ScriptConfirmDialog
      :open="confirmOpen"
      :revision="viewingRevision"
      :busy="busy === 'confirm'"
      :error="confirmError"
      @close="confirmOpen = false"
      @confirm="submitConfirm"
    />

    <!-- 回退：说明 + 必须勾选「我知道要重新确认」= 二次确认 -->
    <div v-if="revertOpen" class="script__revert" role="dialog" aria-modal="true" aria-labelledby="revert-title">
      <div class="script__revert-panel">
        <h2 id="revert-title">回退到已确认版本</h2>
        <p class="sr-muted">
          回退会把已确认内容复制成<strong>新的草稿版本</strong>，并要求<strong>重新确认</strong>后才能生产。
          正在生产中的条目不能回退。
        </p>
        <label class="sr-field">
          <span class="sr-field__label">回退原因（可选）</span>
          <input v-model="revertReason" class="sr-input" type="text" maxlength="512" />
        </label>
        <label class="script__check">
          <input v-model="revertAcknowledged" type="checkbox" />
          <span>我知道回退后需要重新确认，旧批准不会顺延</span>
        </label>
        <p v-if="revertError" class="script__error" role="alert">{{ revertError }}</p>
        <div class="sr-row">
          <Button
            variant="danger"
            :disabled="!revertAcknowledged"
            :disabled-reason="revertAcknowledged ? undefined : '请先勾选上方确认项'"
            :loading="busy === 'revert'"
            @click="submitRevert"
          >
            确认回退
          </Button>
          <Button @click="revertOpen = false">取消</Button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.script__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
}

.script__head-main h1 {
  margin: 0 0 var(--sr-space-1);
  font-size: 20px;
}

.script__banner {
  margin: 0;
  padding: var(--sr-space-2) var(--sr-space-3);
  border: 1px solid #f0c36d;
  border-radius: var(--sr-radius-md);
  background: #fff7e6;
  font-size: 13px;
}

.script__notice {
  margin: 0;
  padding: var(--sr-space-2) var(--sr-space-3);
  border: 1px solid #b7e0c4;
  border-radius: var(--sr-radius-md);
  background: #f0faf3;
  font-size: 13px;
}

.script__error {
  margin: 0;
  color: #b42318;
  font-size: 13px;
}

.script__layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(300px, 380px);
  gap: var(--sr-space-4);
  align-items: start;
}

.script__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.script__body {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  line-height: 1.7;
  white-space: pre-wrap;
}

.script__body p {
  margin: 0;
}

.script__draft {
  margin-left: var(--sr-space-2);
  font-size: 12px;
  padding: 0 4px;
  border: 1px solid #f0c36d;
  border-radius: var(--sr-radius-sm);
  background: #fff7e6;
  color: #8a5b00;
}

.script__current {
  margin-left: var(--sr-space-2);
  font-size: 12px;
  color: var(--sr-color-primary);
}

.script__stale {
  margin-left: var(--sr-space-2);
  font-size: 12px;
}

.script__hash,
.script__summary {
  margin: var(--sr-space-2) 0;
  font-size: 12px;
}

.script__suggestions {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--sr-space-1) var(--sr-space-3);
  margin: var(--sr-space-2) 0 0;
  font-size: 13px;
}

.script__suggestions dt {
  color: var(--sr-color-text-muted);
}

.script__suggestions dd {
  margin: 0;
}

.script__editor .sr-field {
  margin-bottom: var(--sr-space-2);
}

.script__textarea {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  resize: vertical;
}

.script__empty {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.script__actions {
  gap: var(--sr-space-2);
}

.script__hint {
  margin: 0;
  font-size: 12px;
}

.script__revert {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sr-space-4);
  background: rgb(16 24 40 / 45%);
}

.script__revert-panel {
  width: min(560px, 100%);
  background: var(--sr-color-surface);
  border-radius: var(--sr-radius-md);
  padding: var(--sr-space-4);
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
  box-shadow: 0 12px 32px rgb(16 24 40 / 18%);
}

.script__revert-panel h2 {
  margin: 0;
  font-size: 16px;
}

.script__check {
  display: flex;
  align-items: flex-start;
  gap: var(--sr-space-2);
  font-size: 13px;
}

@media (max-width: 1100px) {
  .script__layout {
    grid-template-columns: 1fr;
  }
}
</style>
