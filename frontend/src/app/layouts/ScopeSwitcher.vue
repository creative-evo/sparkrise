<script setup lang="ts">
/**
 * 范围切换面板：租户 → 工作空间 → 素材库（`AC-05` / `AC-06`）。
 *
 * ## 它修的是什么缺陷
 *
 * 之前壳里的范围区只**只读展示**当前范围，全仓没有任何地方调用
 * `context.switchScope`，于是登录后 `workspace_id` / `library_id` 恒空：
 * `/assets` 停在「请先选择素材库」、`/brands` 每页 400、建计划报
 * 「会话未选中工作区」——用户**没有任何自助路径**能走出这个状态。
 *
 * ## 四条设计约束
 *
 * 1. **必须走 `context.switchScope`**，不自己写一套切换逻辑。
 *    切范围要先处理未保存草稿、取消在途请求、递增 `context_epoch`、清旧缓存
 *    （`23` §2）。绕过它就是在制造「数据串库」和「切完草稿没了」。
 * 2. **只有一个选项时自动选中它**。很多部署只有一个租户/一个库，如果只给
 *    下拉（或干脆不显示），用户仍然卡在「未选中」——这条是本缺陷的回归守卫。
 * 3. **零选项要说清楚原因**。「无可选项」和「加载失败」是两件事，不能都
 *    渲染成一片空白。
 * 4. **渲染期不写服务端状态**。候选工作空间只能由 `AC-05` 给出，而 `AC-05`
 *    会真的写会话（见 `features/switch-scope/api.ts` 文件头）。所以：
 *    - 候选集的权威来源是**每次真正切换**时 `switchScope` 回包里的
 *      `available`（`ingest()`）——免费、无副作用，切过一次就不再探测；
 *    - 只有「范围不完整」时才在挂载后探测一次（不探测就无从判断能否自动
 *      选中，用户会永远卡在未选中）；探测 body 带的是**会话当前完整三层值**，
 *      写回同值，是空操作；
 *    - 范围本来就完整（登录快照/恢复的会话已带 workspace+library）时
 *      **一次探测都不发**，等用户点「切换…」再加载候选。
 *
 * 层级语义：切租户会清空 workspace/library，切工作空间会清空 library
 * （旧库属于旧工作空间，留着只会 404），所以每次 POST 都带**完整**的三层选择。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { RouterLink } from 'vue-router'

import { useContextStore } from '@/app/providers/context'
import type { ScopeSelection } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import {
  listMyTenants,
  listSelectableLibraries,
  probeAvailableWorkspaces,
} from '@/features/switch-scope/api'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type {
  ContextSelectionResult,
  LibraryView,
  TenantSummary,
  WorkspaceBrief,
} from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'

const session = useSessionStore()
const context = useContextStore()
const queryClient = useQueryClient()

const tenants = ref<TenantSummary[]>([])
const workspaces = ref<WorkspaceBrief[]>([])
const libraries = ref<LibraryView[]>([])

/**
 * 候选集是否**已获知**（由权威来源：一次真实切换的 `available`，或用户显式
 * 要求的探测）。注意它表达的是「工作空间候选数量已是权威值」，**不是**
 * 「加载完成/正在加载」的中间态——按钮可见性一律按实际候选数量判断，
 * 不按本 ref 判断（否则会出现「点一下就消失」：`candidatesKnown` 变真、候选
 * 只有 1 个、下拉不满足 `>1`、按钮条件不再成立 → 三者全不渲染）。
 */
const candidatesKnown = ref(false)

const tenantsLoading = ref(false)
const probing = ref(false)
const librariesLoading = ref(false)

const tenantsError = ref<string | null>(null)
const workspacesError = ref<string | null>(null)
const librariesError = ref<string | null>(null)

/** 切换失败（脏草稿被取消不算失败，见 `applyScope`）。 */
const switchError = ref<string | null>(null)

/** 自动选中正在推进：防止 watch 与手动点击叠成两次切换。 */
const autoSelecting = ref(false)

const canManageLibraries = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))

/** 三层里还有没定的：只有这种状态才值得为「自动选中」付出一次探测。 */
const scopeIncomplete = computed(
  () => !session.tenantId || !session.workspaceId || !session.libraryId,
)

interface ScopeOption {
  id: string
  label: string
}

const tenantOptions = computed<ScopeOption[]>(() =>
  tenants.value.map((tenant) => ({ id: tenant.tenant_id, label: tenant.name })),
)
const workspaceOptions = computed<ScopeOption[]>(() =>
  workspaces.value.map((workspace) => ({ id: workspace.workspace_id, label: workspace.name })),
)
const libraryOptions = computed<ScopeOption[]>(() =>
  libraries.value.map((library) => ({
    id: library.library_id,
    label: library.status === 'enabled' ? library.library_name : `${library.library_name}（停用）`,
  })),
)

/**
 * 工作空间候选的**实际数量**——按钮可见性/禁用态的唯一依据。
 *
 * 之前的判据是 `candidatesLoaded`（「候选集加载完成没有」）：点击后它变真，
 * 而本租户候选只有 1 个、下拉要求 `> 1`，于是下拉不渲染、按钮条件也不成立，
 * 整个工作空间行只剩一行文案——用户点了「切换…」按钮直接消失，无从判断
 * 是否切换成功（P0，已真浏览器复现）。用真实数量判断就不会有这个中间态。
 */
const workspaceCandidateCount = computed(() => workspaceOptions.value.length)

/** 候选集已获知且不足 2 个：没有可切换项，按钮保持可见但禁用并说明原因。 */
const workspaceSwitchLocked = computed(
  () => candidatesKnown.value && workspaceCandidateCount.value < 2,
)

/**
 * 禁用原因（`Button` 会用 `title` + 可见小字 + `aria-describedby` 三条通道
 * 表达）。「按钮解释禁用原因」见 `23` §6，不允许出现「点了没事发生」。
 */
const workspaceSwitchReason = computed<string | null>(() => {
  if (!session.tenantId) {
    return '先选定租户'
  }
  if (!workspaceSwitchLocked.value) {
    return null
  }
  return workspaceCandidateCount.value === 1
    ? '当前仅 1 个工作空间，无需切换'
    : '该租户下没有可切换的工作空间'
})

function labelOf(options: ScopeOption[], id: string | null): string | null {
  if (!id) {
    return null
  }
  return options.find((option) => option.id === id)?.label ?? null
}

const currentTenantLabel = computed(
  () => session.tenantName ?? labelOf(tenantOptions.value, session.tenantId),
)
const currentWorkspaceLabel = computed(
  () => session.workspaceName ?? labelOf(workspaceOptions.value, session.workspaceId),
)
/** 库名不在 `AC-04` 里（account 不查 asset 表），只能从候选集里认。 */
const currentLibraryLabel = computed(() => labelOf(libraryOptions.value, session.libraryId))

function messageOf(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback
}

function isCancelled(error: unknown): boolean {
  return error instanceof ApiError && error.kind === 'abort'
}

// ---------------------------------------------------------------------------
// 候选集
// ---------------------------------------------------------------------------

/**
 * 把一次 `AC-05` 的候选集收进来。
 *
 * 只有 `switchScope` 的回包与用户显式要求的探测会走到这里；前者权威且
 * 无副作用，所以「切换过一次」之后本面板就不再写会话。
 */
function ingest(result: ContextSelectionResult): void {
  if (result.available.tenants.length > 0) {
    tenants.value = result.available.tenants
  }
  workspaces.value = result.available.workspaces
  candidatesKnown.value = true
}

async function loadTenants(): Promise<void> {
  tenantsLoading.value = true
  tenantsError.value = null
  try {
    tenants.value = (await listMyTenants()).items
  } catch (error) {
    tenantsError.value = messageOf(error, '租户列表加载失败')
  } finally {
    tenantsLoading.value = false
  }
  await maybeAutoSelect()
}

/**
 * 探测候选工作空间（**会写一次会话，值是会话当前完整三层值**）。
 *
 * 三个调用时机，都不是「渲染期顺手拿数据」：
 * 1. 挂载后且范围不完整（不探测就无从判断能否自动选中，用户会永远卡住）
 * 2. 换租户后且范围不完整（旧的候选集属于旧租户，不能用）
 * 3. 用户点「切换…」（范围已完整，用户显式要求列出可切换项）
 */
async function probeCandidates(): Promise<void> {
  const tenantId = session.tenantId
  workspacesError.value = null
  if (!tenantId) {
    workspaces.value = []
    candidatesKnown.value = false
    return
  }
  if (candidatesKnown.value || probing.value || context.switching) {
    return
  }

  const epochAtStart = context.epoch
  probing.value = true
  try {
    const result = await probeAvailableWorkspaces({
      tenantId,
      // 原样带会话当前值：绝不用 null 顶替，否则会清空用户已选的工作空间/库
      workspaceId: session.workspaceId,
      libraryId: session.libraryId,
    })
    // 期间切了范围：这份候选集属于旧代，丢掉（`23` §2）
    if (context.isCurrent(epochAtStart)) {
      ingest(result)
    }
  } catch (error) {
    if (!isCancelled(error)) {
      workspacesError.value = messageOf(error, '工作空间加载失败')
    }
  } finally {
    probing.value = false
  }
  await maybeAutoSelect()
}

async function loadLibraries(): Promise<void> {
  librariesError.value = null
  if (!session.tenantId) {
    libraries.value = []
    return
  }
  if (!canManageLibraries.value) {
    libraries.value = []
    // 403 是「没能力」不是「没有库」，说清楚，别让用户以为库被删了
    librariesError.value = `当前账号没有 ${CAPABILITY.ASSET_MANAGE} 能力，无法列出素材库`
    return
  }
  librariesLoading.value = true
  try {
    libraries.value = await listSelectableLibraries()
  } catch (error) {
    if (!isCancelled(error)) {
      librariesError.value = messageOf(error, '素材库加载失败')
    }
  } finally {
    librariesLoading.value = false
  }
  await maybeAutoSelect()
}

/** 用户点「切换…」：显式要求加载候选集。 */
function openCandidates(): void {
  void probeCandidates()
}

// ---------------------------------------------------------------------------
// 切换
// ---------------------------------------------------------------------------

/**
 * 唯一的切换入口：草稿确认 / 取消在途 / epoch++ / 清缓存全在 `switchScope` 里。
 */
async function applyScope(input: ScopeSelection): Promise<boolean> {
  switchError.value = null
  try {
    const result = await context.switchScope(input)
    // 回包自带候选集：免费的权威来源，之后不再探测（见文件头第 4 条）
    ingest(result)
    /**
     * 切完必须让页面重取数据：`beginEpoch()` 已经 `clear()` 了缓存，但挂在
     * 旧 key 上的观察者不会自己恢复；invalidate 一次让存活的查询按新 key 重取。
     */
    await queryClient.invalidateQueries()
    return true
  } catch (error) {
    // 用户在「丢弃草稿？」上点了取消：这是正常分支，不是错误
    if (!isCancelled(error)) {
      switchError.value = messageOf(error, '切换范围未完成，请稍后重试')
    }
    return false
  }
}

/**
 * 「下一层该自动选什么」。
 *
 * 逐层推进（租户 → 工作空间 → 素材库）：切工作空间会清空 library，
 * 所以「自动选库」必须等 workspace 落定后再判断。已有值的层直接跳过，
 * 因此不会来回切换；返回 `null` 表示没有可自动选的了（0 个或多个候选）。
 */
function nextAutoSelection(): ScopeSelection | null {
  if (!session.tenantId) {
    return tenants.value.length === 1 ? { tenantId: tenants.value[0]!.tenant_id } : null
  }
  const tenantId = session.tenantId

  if (!session.workspaceId) {
    return workspaces.value.length === 1
      ? { tenantId, workspaceId: workspaces.value[0]!.workspace_id }
      : null
  }

  // 没有 asset_manage 就拿不到候选集，不能瞎选
  if (!session.libraryId && canManageLibraries.value && libraries.value.length === 1) {
    return {
      tenantId,
      workspaceId: session.workspaceId,
      libraryId: libraries.value[0]!.library_id,
    }
  }
  return null
}

/**
 * 只有一个候选时自动选中它。
 *
 * 这条是「登录后只签了 tenant」这个缺陷的**主要修复**：很多部署只有一个
 * 租户/一个库，只做下拉的话用户依旧卡在「未选中」。用有限步循环而不是
 * 递归，避免层级变化把自动选择变成来回切换。
 */
async function maybeAutoSelect(): Promise<void> {
  if (autoSelecting.value || context.switching || probing.value) {
    return
  }
  autoSelecting.value = true
  try {
    for (let step = 0; step < 3; step += 1) {
      const next = nextAutoSelection()
      if (!next) {
        return
      }
      if (!(await applyScope(next))) {
        return
      }
    }
  } finally {
    autoSelecting.value = false
  }
}

// ---------------------------------------------------------------------------
// 下拉事件（原生 select：键盘/读屏行为由浏览器保证，不自己造组合框）
// ---------------------------------------------------------------------------

async function onTenantChange(event: Event): Promise<void> {
  const tenantId = (event.target as HTMLSelectElement).value
  if (!tenantId || tenantId === session.tenantId) {
    return
  }
  // 切租户：工作面与库都属于旧租户，一并清空
  if (await applyScope({ tenantId })) {
    await loadLibraries()
    await probeCandidates()
  }
}

async function onWorkspaceChange(event: Event): Promise<void> {
  const tenantId = session.tenantId
  const workspaceId = (event.target as HTMLSelectElement).value
  if (!tenantId || !workspaceId || workspaceId === session.workspaceId) {
    return
  }
  // 切工作空间：旧库属于旧工作空间，库选择必须一起清空
  await applyScope({ tenantId, workspaceId })
}

async function onLibraryChange(event: Event): Promise<void> {
  const tenantId = session.tenantId
  const workspaceId = session.workspaceId
  const libraryId = (event.target as HTMLSelectElement).value
  if (!tenantId || !libraryId || libraryId === session.libraryId) {
    return
  }
  await applyScope({ tenantId, workspaceId, libraryId })
}

// ---------------------------------------------------------------------------
// 加载时机
// ---------------------------------------------------------------------------

onMounted(async () => {
  await loadTenants()
  await loadLibraries()
  /**
   * 只有「范围不完整」才在挂载后探测：此时没有候选集就无从自动选中，
   * 用户会永远停在「未选中」。范围已完整时一次都不发（见文件头第 4 条）。
   */
  if (!candidatesKnown.value && scopeIncomplete.value) {
    await probeCandidates()
  }
})

/** 换租户：候选集整批换人（工作空间 + 素材库都属于租户），旧候选必须丢掉。 */
watch(
  () => session.tenantId,
  (next, previous) => {
    if (next === previous) {
      return
    }
    candidatesKnown.value = false
    workspaces.value = []
    libraries.value = []
    void loadLibraries()
    void probeCandidates()
  },
)

/** 范围代数变了（本面板或其他页面切了范围）：库列表可能已经不同，重取一次。 */
watch(
  () => context.epoch,
  () => {
    void loadLibraries()
  },
)
</script>

<template>
  <div class="scope">
    <dl class="sr-dl scope__dl">
      <!-- 租户：AC-06 是只读接口，永远可以直接列 -->
      <dt>租户</dt>
      <dd data-testid="scope-slot-tenant">
        <template v-if="tenantOptions.length > 1">
          <select
            class="sr-input scope__select"
            data-testid="scope-select-tenant"
            aria-label="切换租户"
            :value="session.tenantId ?? ''"
            :disabled="context.switching"
            @change="onTenantChange"
          >
            <option value="" disabled>请选择租户</option>
            <option v-for="option in tenantOptions" :key="option.id" :value="option.id">
              {{ option.label }}
            </option>
          </select>
        </template>
        <span v-else-if="currentTenantLabel" class="scope__name">{{ currentTenantLabel }}</span>
        <span v-else-if="tenantsLoading" class="sr-muted">加载中…</span>
        <span v-else class="sr-muted">未选择（无可选租户，请联系管理员开通）</span>
        <code class="scope__id" :title="session.tenantId ?? undefined">
          {{ session.tenantId || '—' }}
        </code>
      </dd>

      <!-- 工作空间：多值走下拉（行为与之前一致），单值/未知时保留按钮 + 说明 -->
      <dt>工作空间</dt>
      <dd data-testid="scope-slot-workspace">
        <template v-if="workspaceCandidateCount > 1">
          <select
            class="sr-input scope__select"
            data-testid="scope-select-workspace"
            aria-label="切换工作空间"
            :value="session.workspaceId ?? ''"
            :disabled="context.switching || probing"
            @change="onWorkspaceChange"
          >
            <option value="" disabled>请选择工作空间</option>
            <option v-for="option in workspaceOptions" :key="option.id" :value="option.id">
              {{ option.label }}
            </option>
          </select>
        </template>
        <span v-else-if="currentWorkspaceLabel" class="scope__name">
          {{ currentWorkspaceLabel }}
        </span>
        <span v-else-if="probing" class="sr-muted">加载中…</span>
        <span v-else-if="!session.tenantId" class="sr-muted">先选定租户</span>
        <span v-else-if="candidatesKnown" class="sr-muted">
          未选择（该租户下没有可用工作空间）
        </span>
        <span v-else class="sr-muted">未选择</span>

        <!--
          按钮**在任何候选数量下都保持可见**（只有「多值下拉」会取代它，那是
          原有交互，不动）：
          - 候选未获知：可点，显式触发一次探测（不在渲染期写会话）
          - 候选恰好 1 个：仍是这个按钮，但禁用并写明「无需切换」，
            避免「点一下就消失 / 点了没事发生」
          - 探测中：按钮自身 loading，不消失
        -->
        <Button
          v-if="workspaceCandidateCount <= 1"
          data-testid="scope-load-workspaces"
          :loading="probing"
          :disabled="!session.tenantId || workspaceSwitchLocked"
          :disabled-reason="workspaceSwitchReason ?? undefined"
          @click="openCandidates()"
        >
          切换…
        </Button>
        <code class="scope__id" :title="session.workspaceId ?? undefined">
          {{ session.workspaceId || '—' }}
        </code>
      </dd>

      <!-- 素材库：AS-04 是只读列表，可以独立加载 -->
      <dt>素材库</dt>
      <dd data-testid="scope-slot-library">
        <template v-if="libraryOptions.length > 1">
          <select
            class="sr-input scope__select"
            data-testid="scope-select-library"
            aria-label="切换素材库"
            :value="session.libraryId ?? ''"
            :disabled="context.switching || probing"
            @change="onLibraryChange"
          >
            <option value="" disabled>请选择素材库</option>
            <option v-for="option in libraryOptions" :key="option.id" :value="option.id">
              {{ option.label }}
            </option>
          </select>
        </template>
        <span v-else-if="currentLibraryLabel" class="scope__name">{{ currentLibraryLabel }}</span>
        <span v-else-if="librariesLoading" class="sr-muted">加载中…</span>
        <span v-else-if="!session.workspaceId" class="sr-muted">先选定工作空间</span>
        <span v-else class="sr-muted">
          <template v-if="canManageLibraries">
            未选择（没有可用的素材库：
            <RouterLink to="/libraries">去素材库页新建</RouterLink>，再回来选）
          </template>
          <!-- 无 asset_manage 的角色不该被指引去一个守卫会把他弹回主页的页面，
               那只会让人以为「点了没反应」。直接说明需要管理员操作。 -->
          <template v-else>
            未选择（没有可用的素材库；请联系租户管理员为你开通素材库）
          </template>
        </span>
        <code class="scope__id" :title="session.libraryId ?? undefined">
          {{ session.libraryId || '—' }}
        </code>
      </dd>

      <dt>上下文代数</dt>
      <dd><code>epoch {{ context.epoch }}</code></dd>
    </dl>

    <!-- 三层的加载/权限失败各自说清楚，不合并成一句「加载失败」 -->
    <p v-if="tenantsError" class="sr-field__error" role="alert">{{ tenantsError }}</p>
    <p v-if="workspacesError" class="sr-field__error" role="alert">{{ workspacesError }}</p>
    <p v-if="librariesError" class="sr-field__error" role="alert">{{ librariesError }}</p>
    <p v-if="switchError" class="sr-field__error" role="alert">{{ switchError }}</p>
    <p v-if="context.switching" class="sr-muted" role="status">正在切换范围…</p>
  </div>
</template>

<style scoped>
/**
 * 范围面板的栅格（只作用于本面板，不动全局 `.sr-dl`）。
 *
 * `.sr-dl` 的全局定义是 `minmax(120px, max-content) 1fr` 两列，在 240px 侧栏里
 * 减去左右 padding（32px）与列间距（16px）后，值列只剩 **71px**：
 * 「E2E 演示租户」折 3 行、「切换…」按钮被压成 3 行单字、`e2e-workspace-0001`
 * 在词内断开（`1280/1440/1920` 三视口实测一致）。
 *
 * 改成**单列**：标签独占一行，值拿整行宽度（240 - 32 = 208px，容得下约
 * 14 个中文字符 / 28 个 ASCII 字符），常见值不再折行；超长值用省略号而不是
 * 词内断字。
 */
.scope__dl {
  grid-template-columns: 1fr;
  row-gap: var(--sr-space-1);
  column-gap: 0;
}

.scope__dl dt {
  font-size: 12px;
  line-height: 1.4;
}

/* 组与组之间留一口气（单列后标签紧跟上一组的值，容易糊成一片） */
.scope__dl dt:not(:first-of-type) {
  margin-top: var(--sr-space-1);
}

/* 全局 `.sr-dl dd` 是 `word-break: break-all`（会把 ID 从中间劈开），本面板改回来 */
.scope__dl dd {
  min-width: 0;
  word-break: normal;
  overflow-wrap: normal;
}

.scope__select {
  max-width: 100%;
  margin-bottom: 2px;
}

/** 值：单行优先，放不下就省略号（`title` 里有完整值），绝不在词内断开 */
.scope__name {
  display: block;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.scope__id {
  display: block;
  min-width: 0;
  max-width: 100%;
  font-size: 12px;
  color: var(--sr-color-text-muted, #6b7280);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 「切换…」按钮必须单行：宽度不够时让按钮自己收缩，而不是把文字折行 */
.scope :deep(.sr-button-wrap) {
  max-width: 100%;
}

.scope :deep(.sr-button) {
  max-width: 100%;
  white-space: nowrap;
}

.scope :deep(.sr-button__reason) {
  display: block;
  font-size: 12px;
  line-height: 1.4;
  color: var(--sr-color-text-muted, #6b7280);
}
</style>
