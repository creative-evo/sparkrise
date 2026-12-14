<script setup lang="ts">
/**
 * 脚本面板（`03` PL-03/04/05/06、`23` §3「脚本编辑与日历同页」）。
 *
 * ## 为什么「编辑脚本」是 POST 新修订，不是 PATCH
 *
 * `content_item` 上**没有**脚本正文字段——正文只存在于 `plan_script_revision`。
 * `03` PL-03 原文「主脚本内容由修订表维护」，PL-04「POST 新增修订，确认前
 * 不可生产」。版本不可变正是「确认锁版本」能成立的前提：如果允许就地改
 * 现行版本的正文，`confirmed_hash` 就会和内容脱节，系统会拿一份旧确认去
 * 生产一份新内容——这是本模块最严重的业务事故。
 *
 * 所以 UI 上不存在「保存修改」这个动作，只有「保存为新修订」；历史版本
 * 永远只读。
 *
 * ## 确认为什么读后端 `content_hash`，而不是前端自算
 *
 * `PL-05` 的 `input_hash` 是**内容指纹**，服务端重算后比对，不一致就 409。
 * 前端曾复刻 Python `json.dumps` 自算，但浮点必然分叉（`3.0` → `"3.0"` vs
 * `"3"`，分镜里的时长就能踩到），含浮点分镜的脚本会永远确认失败。
 * 所以后端在 `PL-07` 里逐行现算 `content_hash`（`plan-hash-api`），前端只搬运。
 *
 * 代价是「所见即所签」不再天然成立：它现在取决于**读的是哪一条 revision**。
 * 所以 `confirmHash` 会显式校验 `script_revision_id` 与 `confirmTarget` 一致，
 * 并且只允许确认 `current_script_revision_id`（生产读的是它）。
 */
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { ApiError } from '@/shared/api/errors'
import type { ContentItemView, RevisionSummary } from '@/shared/api/types'
import {
  confirmScript,
  createScriptRevision,
  getScriptRevision,
  listScriptRevisions,
  requestReversion,
} from '@/features/plan-calendar/api'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

const props = defineProps<{
  content: ContentItemView
  canEdit: boolean
}>()

const emit = defineEmits<{ changed: []; 'dirty-change': [boolean] }>()

// ---------------------------------------------------------------------------
// 修订列表（PL-04）
// ---------------------------------------------------------------------------

const revisionsQuery = useQuery({
  queryKey: computed(() => ['plan', 'script-revisions', props.content.content_id]),
  queryFn: ({ signal }) => listScriptRevisions(props.content.content_id, signal),
})

const revisions = computed<RevisionSummary[]>(() => revisionsQuery.data.value ?? [])

/** 正在查看哪一版（默认跟随内容项的当前版本）。 */
const viewingId = ref<string | null>(null)

watch(
  () => props.content.current_script_revision_id,
  (current) => {
    if (current) {
      viewingId.value = current
    }
  },
  { immediate: true },
)

const viewingRevision = computed<RevisionSummary | null>(
  () =>
    revisions.value.find((r) => r.script_revision_id === viewingId.value) ??
    revisions.value[0] ??
    null,
)

/** PL-07：完整正文（只读，GET 不建版本）。 */
const detailQuery = useQuery({
  queryKey: computed(() => ['plan', 'script-revision', viewingId.value ?? 'none']),
  queryFn: ({ signal }) => getScriptRevision(viewingId.value as string, signal),
  enabled: computed(() => Boolean(viewingId.value)),
})

const detail = computed(() => detailQuery.data.value ?? null)

const revisionsError = computed(() => asError(revisionsQuery.error.value))
const detailError = computed(() => asError(detailQuery.error.value))

function asError(value: unknown): ApiError | null {
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
}

/**
 * `草稿（未确认）` 是这里最不能省的一个标记：未确认的修订不能进生产。
 *
 * ## 为什么不能只看 `revision.status`
 *
 * 后端确认（`PL-05`）推进的是**内容项**的 `confirmed_script_revision_id`
 * 指针，`plan_script_revision.status` 行本身不跟着改（实测：确认 200 之后
 * 三条修订行的 status 仍全是 `draft`）。只看 `revision.status` 会把一条
 * **已经确认**的版本标成「草稿（未确认）」——正好是这条标记最不该出的错。
 *
 * 所以判定用「内容项的已确认指针」这个服务端真值优先，`status` 只作兜底。
 */
function isConfirmedRevision(revision: RevisionSummary): boolean {
  return (
    revision.status === 'confirmed' ||
    (props.content.confirmed_script_revision_id !== null &&
      revision.script_revision_id === props.content.confirmed_script_revision_id)
  )
}

function isDraftStatus(revision: RevisionSummary): boolean {
  return !isConfirmedRevision(revision)
}

// ---------------------------------------------------------------------------
// 草稿编辑（新增修订）
// ---------------------------------------------------------------------------

const editing = ref(false)
const draftTitle = ref('')
const draftScript = ref('')
const saving = ref(false)
const saveError = ref<ApiError | null>(null)

const draftDirty = computed(
  () =>
    editing.value &&
    (draftTitle.value !== (detail.value?.title ?? '') ||
      draftScript.value !== (detail.value?.script ?? '')),
)

watch(draftDirty, (dirty) => emit('dirty-change', dirty))

function startEditing(): void {
  const base = detail.value
  draftTitle.value = base?.title ?? props.content.title ?? ''
  draftScript.value = base?.script ?? ''
  saveError.value = null
  editing.value = true
}

function cancelEditing(): void {
  editing.value = false
  draftTitle.value = ''
  draftScript.value = ''
  saveError.value = null
}

async function saveRevision(): Promise<void> {
  if (!draftTitle.value.trim() || !draftScript.value.trim()) {
    return
  }
  saving.value = true
  saveError.value = null
  try {
    await createScriptRevision(
      props.content.content_id,
      {
        title: draftTitle.value.trim(),
        script: draftScript.value,
        // 保留上一版的分镜：新增修订只改正文时，不该顺手把分镜清空
        storyboard: detail.value?.storyboard ?? null,
        bgm_suggestion: detail.value?.bgm_suggestion ?? null,
        cover_suggestion: detail.value?.cover_suggestion ?? null,
      },
      props.content.revision,
    )
    editing.value = false
    emit('dirty-change', false)
    await revisionsQuery.refetch()
    emit('changed')
  } catch (error) {
    saveError.value = asError(error)
  } finally {
    saving.value = false
  }
}

// ---------------------------------------------------------------------------
// 确认（PL-05）：锁到具体版本 + 内容指纹
// ---------------------------------------------------------------------------

const confirmOpen = ref(false)
const confirmTarget = ref<RevisionSummary | null>(null)
const confirming = ref(false)
const confirmError = ref<ApiError | null>(null)

/** 展示用短指纹（前 8 位）。只做展示，不参与任何比对。 */
function shortHash(hash: string | null | undefined): string {
  return hash ? hash.slice(0, 8) : '—'
}

/**
 * 本次确认要提交的指纹 = **正在查看的那一版**由后端算出的 `content_hash`。
 *
 * `03` PL-05 要的 `input_hash` 是内容指纹，服务端会重算比对。为什么不再自算：
 * 前端复刻 Python `json.dumps` 在浮点上必然分叉（`3.0` → `"3.0"` vs `"3"`），
 * 含浮点分镜的脚本会永远 409。所以后端在 PL-07 里逐行现算 `content_hash`，
 * 前端只做搬运。
 *
 * 「所见即所签」的锚点因此从「屏幕正文现算」变成「读的是哪一条 revision」，
 * 所以这里**显式校验 `script_revision_id` 对得上**，而不是盲取 `detail` 的
 * 字段——`detail` 与 `confirmTarget` 理论上可能短暂不同步（弹窗开着时切换了
 * 查看的版本），盲取就会确认 A 版却提交 B 版的指纹。
 */
const confirmHash = computed<string | null>(() => {
  const detailValue = detail.value
  const target = confirmTarget.value
  if (!detailValue || !target) {
    return null
  }
  return detailValue.script_revision_id === target.script_revision_id
    ? detailValue.content_hash
    : null
})

/**
 * 「正在看的是不是当前版本」——只有当前版本可以确认：
 * 生产读的是 `current_script_revision_id`，确认一个历史版本没有任何意义。
 */
const isCurrentRevision = computed(
  () =>
    viewingRevision.value?.script_revision_id != null &&
    viewingRevision.value.script_revision_id === props.content.current_script_revision_id,
)

/**
 * 「确认」为什么点不了——分两种情形说，不用一句万能话糊过去。
 *
 * 一条**还没建过修订**的内容项（PL-09 建的就是这种）说「只能确认当前版本」
 * 等于没说：它连版本都没有。这种情况下真正要做的动作是「先新建修订」。
 */
const confirmDisabledReason = computed<string | undefined>(() => {
  if (!props.canEdit) {
    return '当前角色没有 content_edit 能力'
  }
  if (revisions.value.length === 0) {
    return '这一条还没有脚本：先点「编辑（新增修订）」写第一版'
  }
  if (!isCurrentRevision.value) {
    return '只能确认当前版本（生产读的是它）'
  }
  return undefined
})

/** 弹窗里锁定的那一版是否仍是当前版本（弹窗打开期间内容项可能被别人改过）。 */
const targetIsCurrent = computed(
  () =>
    confirmTarget.value?.script_revision_id != null &&
    confirmTarget.value.script_revision_id === props.content.current_script_revision_id,
)

const confirmSnippet = computed(() => {
  const script = detail.value?.script ?? ''
  const flat = script.replace(/\s+/g, ' ').trim()
  return flat.length > 60 ? `${flat.slice(0, 60)}…` : flat || '（正文为空）'
})

function openConfirm(): void {
  const target = viewingRevision.value
  if (!target) {
    return
  }
  confirmTarget.value = target
  confirmError.value = null
  confirmOpen.value = true
}

async function submitConfirm(): Promise<void> {
  const target = confirmTarget.value
  if (!target) {
    return
  }
  confirming.value = true
  confirmError.value = null
  try {
    await confirmScript(
      props.content.content_id,
      {
        script_revision_id: target.script_revision_id,
        input_hash: confirmHash.value,
      },
      props.content.revision,
    )
    confirmOpen.value = false
    await revisionsQuery.refetch()
    emit('changed')
  } catch (error) {
    confirmError.value = asError(error)
  } finally {
    confirming.value = false
  }
}

// ---------------------------------------------------------------------------
// 回退（PL-06）：新建草稿 + 必须重新确认
// ---------------------------------------------------------------------------

const revertOpen = ref(false)
const revertReason = ref('')
const reverting = ref(false)
const revertError = ref<ApiError | null>(null)

const canRevert = computed(
  () => Boolean(props.content.confirmed_script_revision_id) && !draftDirty.value,
)

function openRevert(): void {
  revertReason.value = ''
  revertError.value = null
  revertOpen.value = true
}

async function submitRevert(): Promise<void> {
  reverting.value = true
  revertError.value = null
  try {
    await requestReversion(
      props.content.content_id,
      { reason: revertReason.value.trim() || null },
      props.content.revision,
    )
    revertOpen.value = false
    await revisionsQuery.refetch()
    emit('changed')
  } catch (error) {
    revertError.value = asError(error)
  } finally {
    reverting.value = false
  }
}
</script>

<template>
  <section class="script" aria-label="脚本修订">
    <header class="script__head">
      <h3 class="script__title">脚本修订</h3>
      <span class="script__count">{{ revisions.length }} 个版本</span>
    </header>

    <States v-if="revisionsQuery.isPending.value" kind="loading" />
    <States
      v-else-if="revisionsError"
      kind="error"
      :title="revisionsError.message"
      :trace-id="revisionsError.traceId"
      retryable
      @retry="revisionsQuery.refetch()"
    />
    <States
      v-else-if="revisions.length === 0"
      kind="empty"
      title="这一条还没有脚本"
      description="脚本以修订形式保存；新建第一版后它会处于「草稿（未确认）」，确认前不能进入生产。"
    />

    <template v-else>
      <ul class="script__list">
        <li v-for="revision in revisions" :key="revision.script_revision_id">
          <button
            type="button"
            class="script__row"
            :class="{ 'script__row--active': revision.script_revision_id === viewingId }"
            :data-revision-id="revision.script_revision_id"
            @click="viewingId = revision.script_revision_id"
          >
            <span class="script__version">v{{ revision.version_no }}</span>
            <span class="script__row-title">{{ revision.title }}</span>
            <span
              v-if="isDraftStatus(revision)"
              class="script__badge script__badge--draft"
            >草稿（未确认）</span>
            <span v-else class="script__badge script__badge--ok">已确认</span>
          </button>
        </li>
      </ul>

      <div class="script__viewer">
        <States v-if="detailQuery.isPending.value" kind="loading" />
        <States
          v-else-if="detailError"
          kind="error"
          :title="detailError.message"
          :trace-id="detailError.traceId"
          retryable
          @retry="detailQuery.refetch()"
        />
        <template v-else-if="detail">
          <p class="script__meta">
            v{{ detail.version_no }} · {{ detail.title }}
            <span v-if="detail.input_hash" class="script__hash">
              生成输入指纹 {{ shortHash(detail.input_hash) }}
            </span>
          </p>
          <pre class="script__body">{{ detail.script }}</pre>
        </template>
      </div>
    </template>

    <!--
      编辑区与操作行**在「没有历史修订」时也必须出现**：一条刚建的内容项
      （PL-09 建的是 draft）根本没有 revision，如果把这段关在 `v-else` 里，
      用户就永远建不出第一版——「编辑脚本入口消失」正是这个后果。
      加载中/出错时不显示操作行：此时还没拿到当前版本，确认按钮的意义不明。
    -->
    <template v-if="!revisionsQuery.isPending.value && !revisionsError">
      <!-- 编辑中：正文写进 textarea，脏状态由 draftDirty 上报给页面守卫 -->
      <div v-if="editing" class="script__editor">
        <label class="sr-field">
          <span class="sr-field__label">标题</span>
          <input v-model="draftTitle" class="sr-input" type="text" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">正文（保存后会成为新版本，旧版本不动）</span>
          <textarea v-model="draftScript" class="sr-input script__textarea" rows="12" />
        </label>
        <p
          v-if="saveError"
          class="script__error"
          :title="saveError.code ? '原码 ' + saveError.code : undefined"
        >
          {{ saveError.message }}
          <span v-if="saveError.traceId">追踪编号 {{ saveError.traceId }}</span>
        </p>
        <div class="sr-row">
          <Button variant="primary" :loading="saving" :disabled="!draftTitle.trim() || !draftScript.trim()"
            :disabled-reason="!draftTitle.trim() || !draftScript.trim() ? '标题与正文都不能为空' : undefined"
            @click="saveRevision">
            保存为新修订
          </Button>
          <Button @click="cancelEditing">放弃草稿</Button>
        </div>
      </div>

      <div v-else class="sr-row script__actions">
        <Button :disabled="!canEdit" :disabled-reason="canEdit ? undefined : '当前角色没有 content_edit 能力'" @click="startEditing">
          编辑（新增修订）
        </Button>
        <Button
          variant="primary"
          :disabled="!canEdit || !isCurrentRevision"
          :disabled-reason="confirmDisabledReason"
          @click="openConfirm"
        >
          确认这一版
        </Button>
        <Button
          variant="danger"
          :disabled="!canEdit || !canRevert"
          :disabled-reason="!canEdit ? '当前角色没有 content_edit 能力' : !canRevert ? '没有已确认版本可回退，或草稿尚未处理' : undefined"
          @click="openRevert"
        >
          回退到已确认版本
        </Button>
      </div>
    </template>

    <!-- 确认对话框：版本号 + 指纹 + 摘要，三样缺一不可 -->
    <Dialog v-model:open="confirmOpen" title="确认脚本版本">
      <div class="script__confirm">
        <p class="script__confirm-line">
          正在确认
          <strong>v{{ confirmTarget?.version_no }}</strong>
          ·《{{ confirmTarget?.title }}》
        </p>
        <p class="script__confirm-line">
          内容指纹（本次提交）
          <code>{{ shortHash(confirmHash) }}</code>
          <span v-if="!confirmHash" class="script__warn">
            没拿到该版本的指纹（或正查看的版本已变化），本次不带指纹提交——请先刷新再看一遍。
          </span>
        </p>
        <p v-if="detail?.input_hash" class="script__confirm-line">
          生成输入指纹 <code>{{ shortHash(detail.input_hash) }}</code>（仅参考，不是本次提交的指纹）
        </p>
        <p class="script__confirm-snippet">摘要：{{ confirmSnippet }}</p>
        <p class="script__warn">
          确认只对这一版生效。若内容在此期间被改动，服务端会拒绝并要求重新查看。
        </p>
        <p
          v-if="confirmError"
          class="script__error"
          :title="confirmError.code ? '原码 ' + confirmError.code : undefined"
        >
          {{ confirmError.message }}
        </p>
        <div class="sr-row">
          <Button variant="primary" :loading="confirming" :disabled="!targetIsCurrent"
            :disabled-reason="targetIsCurrent ? undefined : '该版本已不是当前版本，请刷新后重试'" @click="submitConfirm">
            确认 v{{ confirmTarget?.version_no }}
          </Button>
          <Button @click="confirmOpen = false">取消</Button>
        </div>
      </div>
    </Dialog>

    <Dialog v-model:open="revertOpen" title="回退到已确认版本">
      <div class="script__confirm">
        <p class="script__confirm-line">
          回退会以已确认版本的内容<strong>新建一条草稿</strong>，并强制要求重新确认。
        </p>
        <p class="script__warn">
          不会复用旧的批准：回退是一次新的内容变更，需要重新确认后才能进入生产。
          若该条目正在生产，回退会被拒绝——请先结束生产。
        </p>
        <label class="sr-field">
          <span class="sr-field__label">回退原因（可选）</span>
          <input v-model="revertReason" class="sr-input" type="text" maxlength="512" />
        </label>
        <p
          v-if="revertError"
          class="script__error"
          :title="revertError.code ? '原码 ' + revertError.code : undefined"
        >
          {{ revertError.message }}
        </p>
        <div class="sr-row">
          <Button variant="danger" :loading="reverting" @click="submitRevert">确认回退</Button>
          <Button @click="revertOpen = false">取消</Button>
        </div>
      </div>
    </Dialog>
  </section>
</template>

<style scoped>
.script {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
}

.script__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sr-space-2);
}

.script__title {
  margin: 0;
  font-size: 14px;
}

.script__count,
.script__meta,
.script__hash {
  font-size: 12px;
  color: var(--sr-color-text-muted);
}

.script__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 180px;
  overflow-y: auto;
}

.script__row {
  display: flex;
  align-items: center;
  gap: var(--sr-space-2);
  width: 100%;
  padding: 4px 6px;
  border: 1px solid transparent;
  border-radius: var(--sr-radius-sm);
  background: transparent;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.script__row--active {
  border-color: var(--sr-color-primary);
}

.script__version {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  font-size: 12px;
}

.script__row-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
}

.script__badge {
  font-size: 11px;
  border-radius: 999px;
  padding: 0 6px;
  border: 1px solid var(--sr-color-border);
  white-space: nowrap;
}

.script__badge--draft {
  border-color: var(--sr-color-warning, #d69e2e);
  color: var(--sr-color-warning, #b7791f);
}

.script__badge--ok {
  border-color: var(--sr-color-success, #38a169);
  color: var(--sr-color-success, #2f855a);
}

.script__body {
  margin: 0;
  max-height: 240px;
  overflow: auto;
  padding: var(--sr-space-2);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface-weak, rgba(0, 0, 0, 0.03));
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12px;
  line-height: 1.6;
}

.script__editor {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
}

.script__textarea {
  font-family: inherit;
  resize: vertical;
}

.script__confirm {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
}

.script__confirm-line {
  margin: 0;
  font-size: 13px;
}

.script__confirm-snippet {
  margin: 0;
  font-size: 12px;
  color: var(--sr-color-text-muted);
}

.script__warn {
  margin: 0;
  font-size: 12px;
  color: var(--sr-color-warning, #b7791f);
}

.script__error {
  margin: 0;
  font-size: 12px;
  color: var(--sr-color-danger, #c53030);
}

.script__actions {
  flex-wrap: wrap;
}
</style>
