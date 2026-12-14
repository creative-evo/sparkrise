<script setup lang="ts">
/**
 * P-014 分发页 —— 按原型 `docs/materials/SparkRise(2).html` 的
 * `renderPublish`（约 :1596）整页重做。
 *
 * ## 八个区块，顺序与文案照原型
 *
 * 1. pageHead：「内容分发」/「一条内容多平台适配；MVP 以素材导出为主，一键 API 发布属 V1.0」
 *    → 右「返回剪辑台」（跳 `/edit`）+「导出全部素材」
 * 2. 内容状态提示条：`内容状态：<chip> · 请先到剪辑台确认成品。` + `一键发布 V1.0`
 * 3. 左栏「选择发布内容」：真实条目选择器 + `.detail-head`（色块 + 标题 + `#内容号 · 确认态`）
 * 4. 左栏「发布平台账号」：平台卡片（未授权的卡片不可选 + 引导授权）
 * 5. 左栏「各平台文案适配」：平台 chips 切换 + 标题/标签/简介分开保存
 * 6. 右栏「发布设置」：立即/定时 + 定时时间 + 已选平台数 + 提交/导出
 * 7. 右栏「素材导出（MVP 主交付）」：MP4 / 封面 / 文案脚本三个导出入口
 * 8. 底部「发布历史」：6 列表格，按子任务逐行给动作
 *
 * ## 与原型**故意不同**的四处（原型是演示脚本，照抄就是假实现）
 *
 * | 原型 | 本页 | 原因 |
 * | --- | --- | --- |
 * | 「模拟一键发布」按钮，点了直接 toast 成功 | 改成「提交外发」，真调 `DS-03`；提交前弹确认框（写明「将向 N 个平台外发」+ 不可撤回勾选） | 外发有外部副作用且平台侧删不掉，原型那一段是假动作 |
 * | 平台状态用写死的 `p.status` | 读 `DS-01` 的 `auth_status` + `auth_expire`，未授权/已过期卡片不可选并给「去授权」 | 授权是后台校验结果，前端无权在本地宣布「已授权」 |
 * | 发布历史用 `state.publishTasks` 假数据 | 读 `DS-04`（逐子任务）+ 每个子任务的 run 快照 | 必须显示 run 的真实状态与 `error_code` |
 * | 失败行「重试」= 整批重发 | 只重试**这一条**子任务；`unknown` 行不给重试，只给「查单」（`DS-05` 只对账不重发） | `DS-04` 禁止整批重发成功项；`unknown` 重发 = 重复外发 |
 *
 * ## 当前环境会看到什么（如实呈现，不美化）
 *
 * `distribution.publish` 端口在本环境**未注册**（平台凭据/`llm_*` 都为空），
 * 所以真实提交后：任务停在「排队中/待确认」，run 变成
 * 「执行失败（已终止）」+ `error_code=PortNotConfiguredError`。页面照实显示，
 * **没有任何「发布成功」文案**。同理，导出只登记 `AS-28` 记录（`pending`），
 * 本仓 asset 侧没有导出执行器，文件不会自动生成。
 */
import { computed, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'

import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { errorCodeWithRaw } from '@/shared/lib/errorLabels'
import { CAPABILITY } from '@/shared/api/types'
import type {
  ArtifactView,
  ContentItemView,
  PlatformAccountView,
  PublishTaskView,
  RunSnapshot,
} from '@/shared/api/types'
import {
  AuthorizationDialog,
  accountSelectability,
  authStatusLabel,
  platformLabel,
  usePlatformAccounts,
} from '@/features/connect-platform'
import { approvalFingerprint, newBatchId } from '@/features/schedule-publish'
import {
  PLATFORM_ORDER,
  createPublishTasks,
  errorCodeHint,
  formatTime,
  getPublishRun,
  getRootNodeId,
  isContentConfirmed,
  isPartialSuccess,
  listArtifacts,
  listPublishableContents,
  listPublishTasks,
  pickUsableArtifact,
  platformSkin,
  presentTask,
  publishReadiness,
  requestAssetExport,
  requestManualExport,
  requestReconciliation,
  runStatusLabel,
  scheduleToIso,
  shortErrorHint,
  summarize,
  taskStatusLabel,
} from '@/features/publish'
import type { ContentCandidate } from '@/features/publish'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const context = useContextStore()

/** `DS-03` 后端 `scope.require("publish", "plan_manage")`：两个能力都要。 */
const canPublish = computed(() => session.hasCapability(CAPABILITY.PUBLISH))
const canPlanManage = computed(() => session.hasCapability(CAPABILITY.PLAN_MANAGE))
/** `DS-04` / `DS-06` / `AS-28` 都要 `data_view_export`。 */
const canExport = computed(() => session.hasCapability(CAPABILITY.DATA_VIEW_EXPORT))
/**
 * `AS-25`（成品）与 `AS-32`（业务节点）都要求 `asset_manage`。
 * 没有这个能力就**解析不到成品**，外发必须禁用并写明原因，不能假装能发。
 */
const canReadArtifacts = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))

function asApiError(error: unknown): ApiError {
  return error instanceof ApiError
    ? error
    : new ApiError({ kind: 'network', message: '请求未完成，请稍后重试', cause: error })
}

const notice = ref<string | null>(null)
const actionError = ref<string | null>(null)

function flash(message: string): void {
  notice.value = message
  actionError.value = null
}

function fail(error: unknown): void {
  const apiError = asApiError(error)
  actionError.value = apiError.traceId
    ? `${apiError.message}（追踪编号 ${apiError.traceId}）`
    : apiError.message
}

// ---------------------------------------------------------------------------
// 1. 选择发布内容（真实条目 + 真实成品）
// ---------------------------------------------------------------------------

const contentsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'publish', 'contents')),
  queryFn: ({ signal }) => listPublishableContents(signal),
  enabled: computed(() => session.authenticated && canPublish.value),
})

const candidates = computed<ContentCandidate[]>(() => {
  const list = [...(contentsQuery.data.value ?? [])]
  // 已确认的排前面：用户来分发，多半是发已经确认过的那几条
  list.sort((a, b) => {
    const byConfirmed =
      Number(isContentConfirmed(b.content)) - Number(isContentConfirmed(a.content))
    if (byConfirmed !== 0) {
      return byConfirmed
    }
    return a.content.schedule_date < b.content.schedule_date ? 1 : -1
  })
  return list
})

const selectedContentId = ref('')
const selectedContent = computed<ContentItemView | null>(() => {
  const hit = candidates.value.find((item) => item.content.content_id === selectedContentId.value)
  return hit?.content ?? null
})

// ---------------------------------------------------------------------------
// 深链：`?content_id=` 精确联动（剪辑页「去分发 →」带过来的那一条）
// ---------------------------------------------------------------------------

/**
 * 剪辑页跳过来时带的 `content_id`（`GenerationTaskDetail.content_id`，真实字段）。
 *
 * 为什么必须精确选中：用户刚在剪辑台确认的是 **这一条**，如果分发页按
 * 「第一条已确认的」自己再挑一次，他看到的可能是另一条内容，而页面还不说。
 * 这和「`?edit_id=` 被静默换成另一版」是同一类问题——内容看得见，但看的是别的。
 */
const requestedContentId = computed(() => {
  const raw = route.query.content_id
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
})

/** `?content_id=` 只在第一页数据到达时决定一次，之后用户改选不再被覆盖。 */
const requestedResolved = ref(false)

/** 深链指向的内容不在可发布列表里 → 必须说出来，不能装成选中了别的。 */
const requestNotice = ref<string | null>(null)

// 默认选中第一条已确认的，少一次点击；用户改选后不再覆盖
watch(candidates, (list) => {
  if (list.length === 0) {
    return
  }
  const requested = requestedContentId.value
  if (requested && !requestedResolved.value) {
    requestedResolved.value = true
    const hit = list.find((item) => item.content.content_id === requested)
    if (hit) {
      selectedContentId.value = requested
      return
    }
    requestNotice.value =
      `?content_id=${requested} 指向的内容不在本库可发布列表中` +
      '（可能未确认成品，或该内容不在当前素材库）。可按下方列表改选。'
  }
  if (selectedContentId.value) {
    return
  }
  selectedContentId.value =
    (list.find((item) => isContentConfirmed(item.content)) ?? list[0]).content.content_id
})

/** `AS-25` 只能按节点查：先解析出素材库的根业务节点（`AS-32`）。 */
const rootNodeQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'publish', 'root-node', session.libraryId ?? '')),
  queryFn: ({ signal }) => getRootNodeId(session.libraryId ?? '', signal),
  enabled: computed(() => session.authenticated && canReadArtifacts.value && Boolean(session.libraryId)),
})

const businessNodeId = computed(() => rootNodeQuery.data.value ?? '')

const artifactBlocker = computed<string | null>(() => {
  if (!canReadArtifacts.value) {
    return '解析成品需要 asset_manage 能力（AS-25/AS-32 的权限要求），当前会话没有'
  }
  if (!session.libraryId) {
    return '当前会话没有素材库上下文，无法解析成品'
  }
  if (rootNodeQuery.isPending.value) {
    return '正在解析业务节点…'
  }
  if (!businessNodeId.value) {
    return '取不到当前素材库的根业务节点（AS-32 无根节点），无法解析成品'
  }
  return null
})

/** 成品按内容过滤：`AS-25` 只能按节点列，`content_id` 在这里匹配。 */
const artifactsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'publish', 'artifacts', businessNodeId.value)),
  queryFn: ({ signal }) => listArtifacts(businessNodeId.value, signal),
  enabled: computed(() =>
    session.authenticated && canPublish.value && Boolean(businessNodeId.value),
  ),
})

const artifactsOfContent = computed<ArtifactView[]>(() => {
  const all = artifactsQuery.data.value ?? []
  const contentId = selectedContent?.value?.content_id
  if (!contentId) {
    return []
  }
  return all.filter((item) => item.content_id === contentId)
})

const artifact = computed<ArtifactView | null>(() => pickUsableArtifact(artifactsOfContent.value))
const contentConfirmed = computed(() => isContentConfirmed(selectedContent.value))

/** 「内容状态」chip：内容确认 + 有可用成品才算「已就绪」。 */
const contentReady = computed(() => contentConfirmed.value && artifact.value !== null)

/**
 * 深链带过来、也真的选中了，但**这条没有成片产物**。
 *
 * 这一条必须单独说：用户是按「我刚确认的成品」跳过来的，如果只靠外发按钮
 * 的 disabled 提示，他很容易以为是自己没选平台。所以要一条可见横幅，
 * 明确「已经选中这一条，但它没有产物」，**绝不落回另一条内容装作联动成功**。
 */
const requestedWithoutArtifact = computed(() => {
  if (!requestedContentId.value || requestedContentId.value !== selectedContentId.value) {
    return false
  }
  // 成品还在路上：此刻不下「没有产物」的结论
  if (artifactsQuery.isPending.value || rootNodeQuery.isPending.value) {
    return false
  }
  return artifact.value === null
})

// ---------------------------------------------------------------------------
// 2. 平台账号（未授权/过期一律拦截并引导授权）
// ---------------------------------------------------------------------------

const accountsQuery = usePlatformAccounts()
const accounts = computed<PlatformAccountView[]>(() => accountsQuery.accounts.value)

/**
 * 平台卡片：**按平台目录列全部平台**（原型 `.plats` 的语义），而不是只列
 * 「已有账号的平台」。
 *
 * 只列有账号的平台会让「未授权的平台」从界面上消失——用户看不到它、也就
 * 得不到「去授权」的引导，只能靠记忆知道「我们本来还该发小红书」。
 * 没账号的卡片显示「未授权 · 去授权」且不可选（点击直接跳 `/auth`）。
 */
const platformCards = computed(() => {
  const byPlatform = new Map<string, PlatformAccountView>()
  for (const account of accounts.value) {
    if (!byPlatform.has(account.platform)) {
      byPlatform.set(account.platform, account)
    }
  }
  const extra = [...byPlatform.keys()].filter((platform) => !PLATFORM_ORDER.includes(platform))
  return [...PLATFORM_ORDER, ...extra].map((platform) => ({
    platform,
    account: byPlatform.get(platform) ?? null,
    skin: platformSkin(platform, platformLabel(platform)),
  }))
})

function selectabilityOf(platform: string): { selectable: boolean; reason: string | null } {
  const card = platformCards.value.find((item) => item.platform === platform)
  if (!card?.account) {
    return { selectable: false, reason: '该平台还没有授权账号：先去授权' }
  }
  return accountSelectability(card.account)
}

const selectedPaIds = ref<string[]>([])
const selectedAccounts = computed<PlatformAccountView[]>(() =>
  selectedPaIds.value
    .map((id) => accounts.value.find((account) => account.pa_id === id))
    .filter((account): account is PlatformAccountView => Boolean(account)),
)

/** 账号列表刷新后剔除已不可发布的账号（授权过期/撤销）。 */
watch(accounts, (list) => {
  const usable = new Set(
    list.filter((account) => accountSelectability(account).selectable).map((account) => account.pa_id),
  )
  selectedPaIds.value = selectedPaIds.value.filter((id) => usable.has(id))
})

function togglePlatform(platform: string): void {
  const card = platformCards.value.find((item) => item.platform === platform)
  if (!card?.account) {
    void router.push({ path: '/auth', query: { platform } })
    return
  }
  const state = accountSelectability(card.account)
  if (!state.selectable) {
    void router.push({ path: '/auth', query: { platform } })
    return
  }
  const id = card.account.pa_id
  selectedPaIds.value = selectedPaIds.value.includes(id)
    ? selectedPaIds.value.filter((value) => value !== id)
    : [...selectedPaIds.value, id]
}

const authOpen = ref(false)
const authPlatform = ref('')

// `/publish?auth=1` 深链打开共享授权对话框（`23` §3：/auth 与 /publish 同一个 Dialog）
if (route.query.auth === '1') {
  authOpen.value = true
  authPlatform.value = typeof route.query.platform === 'string' ? route.query.platform : ''
}

// ---------------------------------------------------------------------------
// 3. 各平台文案适配（按账号分别保存；会话内草稿）
// ---------------------------------------------------------------------------

interface CaptionDraft {
  title: string
  tags: string
  description: string
}

const captions = reactive<Record<string, CaptionDraft>>({})
const captionPlatform = ref('')

function captionOf(paId: string): CaptionDraft {
  if (!captions[paId]) {
    captions[paId] = { title: '', tags: '', description: '' }
  }
  return captions[paId]
}

const activeCaptionAccount = computed<PlatformAccountView | null>(() => {
  if (captionPlatform.value) {
    return selectedAccounts.value.find((account) => account.platform === captionPlatform.value) ?? null
  }
  return selectedAccounts.value[0] ?? null
})

watch(selectedAccounts, (list) => {
  if (!list.some((account) => account.platform === captionPlatform.value)) {
    captionPlatform.value = list[0]?.platform ?? ''
  }
})

// ---------------------------------------------------------------------------
// 4. 发布设置（空值＝立即发布）
// ---------------------------------------------------------------------------

const scheduleMode = ref<'now' | 'time'>('now')
const scheduleAt = ref('')

const ratio = '9:16'

// ---------------------------------------------------------------------------
// 5. 提交外发（逐平台独立；DS-03 要求 confirmed=true）
// ---------------------------------------------------------------------------

const readiness = computed(() =>
  publishReadiness({
    content: selectedContent.value,
    artifacts: artifactsOfContent.value,
    platformCount: selectedAccounts.value.length,
    canPublish: canPublish.value,
    canPlanManage: canPlanManage.value,
    artifactBlocker: artifactBlocker.value,
  }),
)

const confirmOpen = ref(false)
const confirmKind = ref<'batch' | 'retry'>('batch')
const retryTarget = ref<PublishTaskView | null>(null)
const ackIrreversible = ref(false)
const submitting = ref(false)

const submitTargets = computed<string[]>(() => {
  if (confirmKind.value === 'retry') {
    return retryTarget.value ? [platformLabel(retryTarget.value.platform)] : []
  }
  return selectedAccounts.value.map(
    (account) => `${platformLabel(account.platform)} · ${account.external_account_id}`,
  )
})

function openSubmit(): void {
  if (!readiness.value.ready) {
    return
  }
  confirmKind.value = 'batch'
  retryTarget.value = null
  ackIrreversible.value = false
  confirmOpen.value = true
}

function openRetry(task: PublishTaskView): void {
  if (!canPublish.value || !canPlanManage.value) {
    return
  }
  confirmKind.value = 'retry'
  retryTarget.value = task
  ackIrreversible.value = false
  confirmOpen.value = true
}

interface SubmitOutcome {
  ok: boolean
  message: string
}

/**
 * 一次确认 → **每个平台一条独立请求**。
 *
 * 为什么不是「一个请求带 N 个 target」：后端在同一事务里循环，任一账号不可
 * 发布就整批回滚（`publishing.py`），一个坏账号会连累其它平台。分开发送后
 * 各平台独立留痕、独立重试。
 */
async function submitOne(
  account: PlatformAccountView,
  contentId: string,
  frozen: ArtifactView,
  batchId: string,
  index: number,
): Promise<SubmitOutcome> {
  const draft = captionOf(account.pa_id)
  const schedule = scheduleMode.value === 'time' ? scheduleToIso(scheduleAt.value) : null
  const commandId = `${batchId}:${index}:${account.platform}`
  try {
    const batch = await createPublishTasks(
      {
        content_id: contentId,
        batch_id: batchId,
        batch_input_hash: approvalFingerprint([contentId, frozen.artifact_id, String(frozen.revision)]),
        // DS-03 硬线：必须显式确认，后端 confirmed=false 直接 422
        confirmed: true,
        command_id: commandId,
        targets: [
          {
            platform_account_id: account.pa_id,
            artifact_id: frozen.artifact_id,
            artifact_revision: frozen.revision,
            title: draft.title.trim() || null,
            description: draft.description.trim() || null,
            tags: draft.tags
              .split(/[,，\s]+/)
              .map((tag) => tag.trim())
              .filter((tag) => tag.length > 0),
            ratio,
            schedule_time: schedule,
            schedule_tz: account.timezone || 'Asia/Shanghai',
            approved_hash: approvalFingerprint([
              frozen.artifact_id,
              String(frozen.revision),
              contentId,
              account.platform,
              account.pa_id,
            ]),
          },
        ],
      },
      commandId,
    )
    const task = batch.tasks[0]
    return {
      ok: batch.accepted,
      message: task
        ? `已受理（${task.publish_id}）`
        : `已受理（${batch.note}）`,
    }
  } catch (error) {
    return { ok: false, message: asApiError(error).message }
  }
}

async function confirmSubmit(): Promise<void> {
  if (!ackIrreversible.value) {
    return
  }
  submitting.value = true
  notice.value = null
  actionError.value = null
  try {
    if (confirmKind.value === 'retry' && retryTarget.value) {
      await retrySingle(retryTarget.value)
    } else {
      await submitBatch()
    }
    confirmOpen.value = false
  } finally {
    submitting.value = false
  }
}

async function submitBatch(): Promise<void> {
  const content = selectedContent.value
  const frozen = artifact.value
  if (!content || !frozen) {
    return
  }
  const batchId = newBatchId()
  const outcomes: string[] = []
  let ok = 0
  for (const [index, account] of selectedAccounts.value.entries()) {
    const result = await submitOne(account, content.content_id, frozen, batchId, index)
    if (result.ok) {
      ok += 1
    }
    outcomes.push(`${platformLabel(account.platform)}：${result.message}`)
  }
  flash(
    `已向 ${ok}/${selectedAccounts.value.length} 个平台提交外发请求（批次 ${batchId}）。` +
      '入队不等于已发出：真实结果见下方「发布历史」的 run 状态与错误码。' +
      (outcomes.length ? ` ${outcomes.join('；')}` : ''),
  )
  await tasksQuery.refetch()
}

/** 只重试失败的那一条：重新提交同一个冻结版本，目标只有一个平台。 */
async function retrySingle(task: PublishTaskView): Promise<void> {
  const account = accounts.value.find((item) => item.pa_id === task.platform_account_id)
  if (!account) {
    actionError.value = '该平台的账号已不在当前范围，无法重试'
    return
  }
  const batchId = newBatchId()
  const commandId = `${batchId}:0:retry`
  try {
    const batch = await createPublishTasks(
      {
        content_id: task.content_id,
        batch_id: batchId,
        batch_input_hash: approvalFingerprint([task.content_id, task.artifact_id, String(task.artifact_revision)]),
        confirmed: true,
        command_id: commandId,
        targets: [
          {
            platform_account_id: task.platform_account_id,
            artifact_id: task.artifact_id,
            artifact_revision: task.artifact_revision,
            title: task.title,
            ratio,
            schedule_tz: account.timezone || 'Asia/Shanghai',
            approved_hash: approvalFingerprint([
              task.artifact_id,
              String(task.artifact_revision),
              task.content_id,
              task.platform,
              task.platform_account_id,
            ]),
          },
        ],
      },
      commandId,
    )
    flash(`已重新提交该平台（${batch.tasks[0]?.publish_id ?? batch.batch_id}），只针对这一条子任务。`)
    await tasksQuery.refetch()
  } catch (error) {
    fail(error)
  }
}

// ---------------------------------------------------------------------------
// 6. 发布历史（DS-04 逐子任务 + run 真实状态）
// ---------------------------------------------------------------------------

const PAGE_LIMIT = 50

const tasksQuery = useInfiniteQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'publish', 'tasks')),
  queryFn: ({ pageParam, signal }) =>
    listPublishTasks({ cursor: pageParam, limit: PAGE_LIMIT }, signal),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => lastPage.next_cursor,
  enabled: computed(() => session.authenticated && canExport.value),
})

const tasks = computed<PublishTaskView[]>(
  () => tasksQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)

const tasksError = computed(() => {
  const value = tasksQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const partial = computed(() => isPartialSuccess(tasks.value))

/**
 * 每个子任务的 run 快照（一次批量取，避免每行一个 query）。
 *
 * 轮询条件：存在**未终结**的 run。全部终结就停，避免页面无限打请求。
 */
const runsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'publish', 'runs', tasks.value.map((t) => t.workflow_run_id).join(','))),
  queryFn: async ({ signal }) => {
    const entries = await Promise.all(
      tasks.value.map(async (task) => {
        try {
          const snapshot = await getPublishRun(task.workflow_run_id, signal)
          return [task.publish_id, snapshot] as const
        } catch {
          // 单个 run 取不到不影响别的行：这一行的「说明」退回任务自身字段
          return [task.publish_id, null] as const
        }
      }),
    )
    return Object.fromEntries(entries) as Record<string, RunSnapshot | null>
  },
  enabled: computed(() => session.authenticated && canExport.value && tasks.value.length > 0),
  // 只在还有未终结的 run 时轮询：全部终结就停，避免页面无限打请求
  refetchInterval: (query) => {
    const snapshots = query.state.data as Record<string, RunSnapshot | null> | undefined
    const anyOpen = Object.values(snapshots ?? {}).some((run) => run !== null && !run.terminal)
    return anyOpen ? 5000 : false
  },
})

const runsQueryData = computed(() => runsQuery.data.value ?? {})

const historySummary = computed(() => summarize(tasks.value, runsQueryData.value))

function runOf(task: PublishTaskView): RunSnapshot | null {
  return runsQueryData.value[task.publish_id] ?? null
}

/**
 * 行展示语义。**把 run 一起传进去**：任务的 `status` 说不了「run 是否已经
 * 终止在发送之前」，只看任务状态会把「执行器已死」的行写成「排队中」。
 */
function presentationOf(task: PublishTaskView) {
  return presentTask(task, runOf(task))
}

function contentTitleOf(task: PublishTaskView): string {
  if (task.title) {
    return task.title
  }
  const hit = candidates.value.find((item) => item.content.content_id === task.content_id)
  return hit?.content.title ?? `#${task.content_id}`
}

function noteOf(task: PublishTaskView): string {
  const presentation = presentationOf(task)
  const run = runOf(task)
  const pieces: string[] = [presentation.note]
  if (run) {
    pieces.push(`run：${runStatusLabel(run.status)}`)
  }
  const code = task.error_code ?? run?.error_code ?? null
  if (code) {
    pieces.push(`错误码 ${code}（${shortErrorHint(code)}）`)
  }
  return pieces.join('；')
}

// ---- 查看 ----
const viewTarget = ref<PublishTaskView | null>(null)

function openView(task: PublishTaskView): void {
  viewTarget.value = task
}

const viewRun = computed<RunSnapshot | null>(() =>
  viewTarget.value ? runOf(viewTarget.value) : null,
)

// ---- 查单（DS-05：只对账，不重发） ----
const reconcileTarget = ref<PublishTaskView | null>(null)
const reconcileCommand = ref('')
const reconcileReason = ref('receipt_lost')
const reconcileError = ref<string | null>(null)
const reconcileBusy = ref(false)

function openReconcile(task: PublishTaskView): void {
  reconcileTarget.value = task
  // 历史行也能自动带出：DS-04 现在返回 publish_command_id
  reconcileCommand.value = task.publish_command_id
  reconcileReason.value = 'receipt_lost'
  reconcileError.value = null
}

async function submitReconcile(): Promise<void> {
  const task = reconcileTarget.value
  if (!task) {
    return
  }
  if (!reconcileCommand.value.trim()) {
    reconcileError.value = '请填写发布时使用的原命令号'
    return
  }
  reconcileBusy.value = true
  reconcileError.value = null
  try {
    const view = await requestReconciliation(
      task.publish_id,
      { original_command_id: reconcileCommand.value.trim(), reason_code: reconcileReason.value },
      newIdempotencyKey(),
    )
    flash(`查单已受理：${view.note}（只查平台结果，不会重新发布）`)
    reconcileTarget.value = null
    await tasksQuery.refetch()
  } catch (error) {
    reconcileError.value = asApiError(error).message
  } finally {
    reconcileBusy.value = false
  }
}

// ---- 转导出（DS-06） ----
const exportTarget = ref<PublishTaskView | null>(null)
const exportFormat = ref<'mp4' | 'zip' | 'pdf'>('mp4')
const exportError = ref<string | null>(null)
const exportBusy = ref(false)

function openTaskExport(task: PublishTaskView): void {
  exportTarget.value = task
  exportFormat.value = 'mp4'
  exportError.value = null
}

async function submitTaskExport(): Promise<void> {
  const task = exportTarget.value
  if (!task) {
    return
  }
  exportBusy.value = true
  exportError.value = null
  try {
    const view = await requestManualExport(
      task.publish_id,
      { artifact_revision: task.artifact_revision, format: exportFormat.value },
      newIdempotencyKey(),
    )
    flash(`${view.note}（导出不等于平台已发布）`)
    exportTarget.value = null
    await tasksQuery.refetch()
  } catch (error) {
    exportError.value = asApiError(error).message
  } finally {
    exportBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// 7. 素材导出（MVP 主交付；AS-28 只登记，不产出文件）
// ---------------------------------------------------------------------------

const exporting = ref(false)

const exportBlocker = computed(() => {
  if (!canExport.value) {
    return '导出需要 data_view_export 能力'
  }
  if (!selectedContent.value) {
    return '先选择要导出的内容'
  }
  if (!businessNodeId.value) {
    return '登记导出需要业务节点（AS-32 解析），当前取不到'
  }
  return undefined
})

/**
 * `AS-28` 导出申请。
 *
 * 只登记记录（`pending`）——本仓 asset 侧没有导出执行器，**没有文件产出**。
 * 所以提示语写「已登记」，不写「已导出」。
 */
async function requestExport(formats: string[], label: string): Promise<void> {
  if (exportBlocker.value) {
    return
  }
  const content = selectedContent.value
  if (!content) {
    return
  }
  exporting.value = true
  try {
    const accepted = await requestAssetExport(
      {
        business_node_id: businessNodeId.value,
        source_service: 'distribution',
        content_id: content.content_id,
        artifact_id: artifact.value?.artifact_id ?? null,
        source_revision: artifact.value?.revision ?? 1,
        formats,
        command_id: newIdempotencyKey(),
      },
      newIdempotencyKey(),
    )
    flash(
      `${label}已登记（记录 ${accepted.record_id}，格式 ${accepted.formats.join('/')}，状态 待生成）。` +
        '本仓 asset 侧没有导出执行器，记录会停在「待生成」，文件不会自动产出——这一点如实告知，不当成已导出。',
    )
  } catch (error) {
    fail(error)
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <div class="sr-publish">
    <header class="page-head">
      <div>
        <h1 class="page-title">内容分发</h1>
        <div class="page-sub">一条内容多平台适配；MVP 以素材导出为主，一键 API 发布属 V1.0</div>
      </div>
      <div class="page-actions">
        <RouterLink class="btn-ghost" to="/edit">返回剪辑台</RouterLink>
        <Button
          variant="primary"
          :loading="exporting"
          :disabled="Boolean(exportBlocker)"
          :disabled-reason="exportBlocker"
          @click="requestExport(['mp4', 'png', 'txt'], '全部素材导出')"
        >
          导出全部素材
        </Button>
      </div>
    </header>

    <States
      v-if="!canPublish"
      kind="permission"
      title="没有发布权限"
      description="外发需要 publish 能力；请联系租户管理员在能力矩阵中开通。"
    />

    <template v-else>
      <div class="hint">
        内容状态：<span class="chip" :class="contentReady ? 'g' : 'y'">
          {{ contentReady ? '已就绪' : '未确认成品' }}
        </span>
        · 请先到剪辑台确认成品。<span class="chip v10">一键发布 V1.0</span>
      </div>

      <p v-if="notice" class="banner banner--ok">{{ notice }}</p>
      <p v-if="actionError" class="banner banner--bad">{{ actionError }}</p>
      <!-- 深链 `?content_id=` 的两种不成立：说清楚，绝不静默换成别的内容 -->
      <p v-if="requestNotice" class="banner banner--bad" role="alert">{{ requestNotice }}</p>
      <p v-if="requestedWithoutArtifact" class="banner banner--bad" role="alert">
        已按 ?content_id={{ requestedContentId }} 选中「{{ selectedContent?.title || '未命名条目' }}」，
        但<b>该内容还没有成片产物</b>（还没有渲染完成、可用的成片），暂时不能外发。
        请先回剪辑台确认成品并出片，或改用下方「素材导出」人工上传。
      </p>

      <div class="grid-2">
        <!-- 左栏 -->
        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>选择发布内容</h3>
              <div class="sub">
                <template v-if="selectedContent">
                  {{ selectedContent.title || '未命名条目' }} ·
                  {{ contentConfirmed ? '脚本已确认' : '脚本未确认' }}
                  <template v-if="artifact"> · 成品 rev {{ artifact.revision }}</template>
                  <template v-else> · 无可用成品</template>
                </template>
                <template v-else>还没有可发布的内容条目</template>
              </div>
            </div>
          </div>

          <States v-if="contentsQuery.isPending.value" kind="loading" title="正在读取可发布内容…" />
          <States
            v-else-if="contentsQuery.error.value"
            kind="error"
            :title="asApiError(contentsQuery.error.value).message"
            :trace-id="asApiError(contentsQuery.error.value).traceId"
            retryable
            @retry="contentsQuery.refetch()"
          />
          <States
            v-else-if="candidates.length === 0"
            kind="empty"
            title="没有可发布的内容条目"
            description="先到规划页建条目、到剪辑台确认成品；分发只发已确认的成品。"
          />

          <template v-else>
            <label class="field">
              <span class="label">发布哪一条（内容条目）</span>
              <select v-model="selectedContentId" class="sr-input">
                <option v-for="item in candidates" :key="item.content.content_id" :value="item.content.content_id">
                  {{ item.content.title || '未命名条目' }} · {{ item.content.schedule_date }} ·
                  {{ isContentConfirmed(item.content) ? '已确认' : '未确认' }}
                </option>
              </select>
            </label>

            <div class="detail-head">
              <span class="detail-thumb" aria-hidden="true">
                {{ (selectedContent?.title || '内').slice(0, 1) }}
              </span>
              <div>
                <b>{{ selectedContent?.title || '未命名条目' }}</b>
                <div class="small muted">
                  #{{ selectedContent?.content_id }} ·
                  {{ contentConfirmed ? '已确认成品' : '未确认' }}
                  <template v-if="artifact"> · {{ artifact.artifact_id }}</template>
                </div>
              </div>
            </div>
          </template>

          <div class="divider" />

          <div class="panel-head">
            <div>
              <h3>发布平台账号</h3>
              <div class="sub">未授权 / 已过期平台将被拦截并引导授权</div>
            </div>
            <RouterLink class="btn-ghost btn-sm" to="/auth">授权管理</RouterLink>
          </div>

          <States v-if="accountsQuery.query.isPending.value" kind="loading" title="正在读取平台账号…" />
          <States
            v-else-if="accountsQuery.error.value"
            kind="error"
            :title="accountsQuery.error.value.message"
            :trace-id="accountsQuery.error.value.traceId"
            retryable
            @retry="accountsQuery.query.refetch()"
          />
          <States
            v-else-if="platformCards.length === 0"
            kind="empty"
            title="还没有绑定平台账号"
            description="先到授权管理登记一条平台授权，校验通过后才能选择该平台外发。"
          />

          <div v-else class="plats">
            <button
              v-for="card in platformCards"
              :key="card.platform"
              type="button"
              class="plat"
              :class="{ active: card.account && selectedPaIds.includes(card.account.pa_id) }"
              :aria-pressed="Boolean(card.account && selectedPaIds.includes(card.account.pa_id))"
              :title="selectabilityOf(card.platform).reason ?? undefined"
              @click="togglePlatform(card.platform)"
            >
              <span class="picon" :style="{ background: card.skin.color }">{{ card.skin.short }}</span>
              <b>{{ card.skin.label }}</b>
              <small>
                <template v-if="card.account">
                  {{ authStatusLabel(card.account.auth_status) }}
                  <template v-if="!selectabilityOf(card.platform).selectable"> · 去授权</template>
                </template>
                <template v-else>未授权 · 去授权</template>
              </small>
            </button>
          </div>

          <div class="divider" />

          <div class="panel-head">
            <div>
              <h3>各平台文案适配</h3>
              <div class="sub">标题 / 标签 / 简介按平台分别保存</div>
            </div>
          </div>

          <p v-if="selectedAccounts.length === 0" class="small muted">
            先在上方选择平台，再按平台填文案。
          </p>

          <template v-else>
            <div class="import-tabs">
              <button
                v-for="account in selectedAccounts"
                :key="account.pa_id"
                type="button"
                class="chip-btn"
                :class="{ active: captionPlatform === account.platform }"
                @click="captionPlatform = account.platform"
              >
                {{ platformLabel(account.platform) }}
              </button>
            </div>

            <template v-if="activeCaptionAccount">
              <div class="form-grid">
                <label class="field">
                  <span class="label">标题</span>
                  <input
                    v-model="captionOf(activeCaptionAccount.pa_id).title"
                    class="sr-input"
                    type="text"
                    maxlength="255"
                    :placeholder="`${platformLabel(activeCaptionAccount.platform)} 的标题`"
                  />
                </label>
                <label class="field">
                  <span class="label">标签</span>
                  <input
                    v-model="captionOf(activeCaptionAccount.pa_id).tags"
                    class="sr-input"
                    type="text"
                    placeholder="用逗号或空格分隔"
                  />
                </label>
              </div>

              <label class="field">
                <span class="label">简介</span>
                <textarea
                  v-model="captionOf(activeCaptionAccount.pa_id).description"
                  class="sr-input"
                  rows="3"
                  :placeholder="`${platformLabel(activeCaptionAccount.platform)} 的简介`"
                />
              </label>

              <div class="row">
                <span class="chip p">封面：自动生成</span>
                <span class="chip p">画幅：{{ ratio }}</span>
                <!--
                  原来这里是 `<RouterLink to="/edit">编辑封面</RouterLink>`，
                  但 `/edit` **没有封面编辑能力**（全页仅一处提到封面，还是提示文案）。
                  原型里这是个假 toast，前端换成一个「点进去做不到」的死链，
                  比假 toast 更糟——用户会以为功能在那边。
                  现在改成如实说明：封面由生成流程自动产出，没有单独编辑入口。
                -->
                <span class="small muted">封面随成片自动生成，暂无单独编辑入口</span>
              </div>
              <p class="small muted">
                文案按平台分开保存在本次会话；提交外发时随该平台的目标一起写入任务，不落独立的文案表。
              </p>
            </template>
          </template>
        </section>

        <!-- 右栏 -->
        <aside class="stack">
          <section class="panel">
            <div class="panel-head">
              <div>
                <h3>发布设置</h3>
                <div class="sub">空值表示立即发布</div>
              </div>
            </div>

            <div class="radio-line">
              <label>
                <input v-model="scheduleMode" type="radio" value="now" />
                立即发布
              </label>
              <label>
                <input v-model="scheduleMode" type="radio" value="time" />
                定时发布
              </label>
            </div>

            <label v-if="scheduleMode === 'time'" class="field" style="margin-top: 12px">
              <span class="label">发布时间（平台本地时区）</span>
              <input v-model="scheduleAt" class="sr-input" type="datetime-local" />
            </label>
            <p v-if="scheduleMode === 'time'" class="small muted">
              时区取各平台账号的 timezone（当前
              {{ selectedAccounts[0]?.timezone || 'Asia/Shanghai' }}）；未填时间等于立即发布。
            </p>

            <div class="divider" />
            <div class="small muted">
              当前已选 <b class="count">{{ selectedAccounts.length }}</b> 个平台 · MVP 可导出 MP4 / 封面 /
              文案脚本自行上传。
            </div>

            <div class="row" style="margin-top: 14px">
              <Button
                variant="ghost"
                :disabled="!readiness.ready"
                :disabled-reason="readiness.reason ?? undefined"
                @click="openSubmit"
              >
                提交外发
              </Button>
              <Button
                variant="primary"
                :loading="exporting"
                :disabled="Boolean(exportBlocker)"
                :disabled-reason="exportBlocker"
                @click="requestExport(['mp4', 'png', 'txt'], '素材导出')"
              >
                导出素材
              </Button>
            </div>
            <p class="small muted" style="margin-top: 8px">
              真调「DS-03」：入队不等于已发出，结果以平台回执或查单为准。
            </p>
          </section>

          <section class="panel">
            <div class="panel-head">
              <div>
                <h3>素材导出（MVP 主交付）</h3>
                <div class="sub">发布失败时的降级路径</div>
              </div>
            </div>
            <div class="row">
              <Button
                variant="ghost"
                :disabled="Boolean(exportBlocker)"
                :disabled-reason="exportBlocker"
                @click="requestExport(['mp4'], 'MP4 导出')"
              >
                导出 MP4
              </Button>
              <Button
                variant="ghost"
                :disabled="Boolean(exportBlocker)"
                :disabled-reason="exportBlocker"
                @click="requestExport(['png'], '封面导出')"
              >
                导出封面
              </Button>
              <Button
                variant="ghost"
                :disabled="Boolean(exportBlocker)"
                :disabled-reason="exportBlocker"
                @click="requestExport(['txt'], '文案脚本导出')"
              >
                导出文案脚本
              </Button>
            </div>
          </section>
        </aside>
      </div>

      <!-- 发布历史 -->
      <section class="panel mt">
        <div class="panel-head">
          <div>
            <h3>发布历史</h3>
            <div class="sub">排队 / 发布中 / 成功 / 失败，失败可重试或转导出</div>
          </div>
          <div class="row">
            <span class="small muted">
              共 {{ tasks.length }} 条：{{ historySummary }}
              <template v-if="partial"> · 部分成功（已发布的平台不重发）</template>
            </span>
            <Button
              variant="ghost"
              :loading="tasksQuery.isFetching.value"
              :disabled="!canExport"
              :disabled-reason="canExport ? undefined : '查看发布历史需要 data_view_export 能力'"
              @click="tasksQuery.refetch()"
            >
              刷新
            </Button>
          </div>
        </div>

        <States v-if="!canExport" kind="permission" title="看不到发布历史" description="`DS-04` 要求 data_view_export 能力。" />
        <States v-else-if="tasksQuery.isPending.value" kind="loading" title="正在读取发布历史…" />
        <States
          v-else-if="tasksError"
          kind="error"
          :title="tasksError.message"
          :trace-id="tasksError.traceId"
          retryable
          @retry="tasksQuery.refetch()"
        />
        <States
          v-else-if="tasks.length === 0"
          kind="empty"
          title="还没有发布任务"
          description="提交外发后会在这里按平台逐条出现。"
        />

        <template v-else>
          <table>
            <thead>
              <tr>
                <th>内容</th>
                <th>平台</th>
                <th>状态</th>
                <th>时间</th>
                <th>说明</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="task in tasks" :key="task.publish_id">
                <td>
                  <span class="tname">{{ contentTitleOf(task) }}</span>
                  <span class="tmeta">#{{ task.publish_id }} · 成品 rev {{ task.artifact_revision }}</span>
                </td>
                <td class="nowrap">{{ platformLabel(task.platform) }}</td>
                <td>
                  <span class="chip" :class="presentationOf(task).tone">
                    {{ presentationOf(task).label }}
                  </span>
                </td>
                <td class="nowrap">{{ formatTime(task.created_at) }}</td>
                <td class="muted">{{ noteOf(task) }}</td>
                <td class="nowrap">
                  <button
                    v-for="action in presentationOf(task).actions"
                    :key="action"
                    type="button"
                    class="link"
                    @click="
                      action === 'view'
                        ? openView(task)
                        : action === 'reconcile'
                          ? openReconcile(task)
                          : openRetry(task)
                    "
                  >
                    {{ action === 'view' ? '查看' : action === 'reconcile' ? '查单' : '重试' }}
                  </button>
                  <button
                    v-if="presentationOf(task).canExport"
                    type="button"
                    class="link"
                    @click="openTaskExport(task)"
                  >
                    转导出
                  </button>
                </td>
              </tr>
            </tbody>
          </table>

          <div class="row" style="margin-top: 12px">
            <Button
              v-if="tasksQuery.hasNextPage.value"
              :loading="tasksQuery.isFetchingNextPage.value"
              @click="tasksQuery.fetchNextPage()"
            >
              加载更多
            </Button>
            <span v-else class="small muted">已到本列表末尾（{{ tasks.length }} 条）。</span>
          </div>
        </template>
      </section>
    </template>

    <!-- 外发确认：不可撤回，必须显式勾选 -->
    <Dialog
      :open="confirmOpen"
      :title="confirmKind === 'retry' ? '只重试这一条子任务？' : '确认向这些平台外发？'"
      @update:open="confirmOpen = $event"
    >
      <p v-if="confirmKind === 'batch'">
        将向 <strong>{{ selectedAccounts.length }}</strong> 个平台外发，每个平台各建一条独立发布任务：
      </p>
      <p v-else>
        只重新提交<strong>这一条</strong>子任务（不整批重发，已成功的平台不会再发一次）：
      </p>
      <ul class="confirm-list">
        <li v-for="target in submitTargets" :key="target">{{ target }}</li>
      </ul>
      <p class="small muted">
        内容：{{ selectedContent?.title || retryTarget?.title || '—' }} · 成品
        rev {{ artifact?.revision ?? retryTarget?.artifact_revision ?? '—' }} · 时间
        {{ scheduleMode === 'time' ? scheduleAt || '（未填＝立即）' : '立即' }}
      </p>
      <p class="warn">
        外发不可撤回：内容一旦发出，本系统无法从平台删除，只能到平台侧人工处理。
        「已受理」不代表已发出，要看发布历史里的 run 状态与错误码。
      </p>
      <label class="checkline">
        <input v-model="ackIrreversible" type="checkbox" />
        <span>我确认成品版本与各平台文案，明白外发后无法撤回</span>
      </label>
      <template #footer>
        <Button @click="confirmOpen = false">取消</Button>
        <Button
          variant="danger"
          :loading="submitting"
          :disabled="!ackIrreversible"
          :disabled-reason="ackIrreversible ? undefined : '请先勾选上面的确认项'"
          @click="confirmSubmit"
        >
          {{ confirmKind === 'retry' ? '确认重试' : '确认外发' }}
        </Button>
      </template>
    </Dialog>

    <!-- 查看：run 真实状态 + 错误码 -->
    <Dialog :open="viewTarget !== null" title="发布任务详情" @update:open="viewTarget = $event ? viewTarget : null">
      <template v-if="viewTarget">
        <dl class="kv">
          <div><dt>任务</dt><dd>{{ viewTarget.publish_id }}</dd></div>
          <div><dt>内容</dt><dd>{{ contentTitleOf(viewTarget) }}（#{{ viewTarget.content_id }}）</dd></div>
          <div><dt>平台</dt><dd>{{ platformLabel(viewTarget.platform) }}</dd></div>
          <div><dt>任务状态</dt><dd>{{ taskStatusLabel(viewTarget.status) }}</dd></div>
          <div><dt>平台结果</dt><dd>{{ presentationOf(viewTarget).label }}</dd></div>
          <div><dt>批次</dt><dd>{{ viewTarget.batch_id }}</dd></div>
          <div><dt>命令号</dt><dd>{{ viewTarget.publish_command_id }}</dd></div>
          <div><dt>成品版本</dt><dd>{{ viewTarget.artifact_id }} rev {{ viewTarget.artifact_revision }}</dd></div>
          <div><dt>run</dt><dd>{{ viewTarget.workflow_run_id }}</dd></div>
          <div>
            <dt>run 状态</dt>
            <dd>{{ viewRun ? runStatusLabel(viewRun.status) : '尚未取到 run 快照' }}</dd>
          </div>
          <div>
            <dt>错误码</dt>
            <dd>
              {{
                viewTarget.error_code || viewRun?.error_code
                  ? errorCodeWithRaw(viewTarget.error_code ?? viewRun?.error_code)
                  : '—'
              }}
            </dd>
          </div>
          <div v-if="viewTarget.published_url"><dt>作品地址</dt><dd>{{ viewTarget.published_url }}</dd></div>
        </dl>
        <p v-if="viewTarget.error_code || viewRun?.error_code" class="small muted">
          {{ errorCodeHint(viewTarget.error_code ?? viewRun?.error_code ?? '') }}
        </p>
      </template>
      <template #footer>
        <Button @click="viewTarget = null">关闭</Button>
      </template>
    </Dialog>

    <!-- 查单：只对账，不重发 -->
    <Dialog
      :open="reconcileTarget !== null"
      title="向平台查单（不会重新发布）"
      @update:open="reconcileTarget = $event ? reconcileTarget : null"
    >
      <p>
        任务 <code>{{ reconcileTarget?.publish_id }}</code> 的平台回执未知：可能已发出，也可能没发出。
        查单只核对平台侧结果，<strong>不会重新发送</strong>。
      </p>
      <label class="field">
        <span class="label">原命令号（发布时的 command_id）</span>
        <input v-model="reconcileCommand" class="sr-input" type="text" />
      </label>
      <label class="field">
        <span class="label">原因</span>
        <select v-model="reconcileReason" class="sr-input">
          <option value="receipt_lost">平台回执丢失</option>
          <option value="adapter_timeout">适配器超时</option>
          <option value="callback_missed">回调未到达</option>
        </select>
      </label>
      <p v-if="reconcileError" class="warn">{{ reconcileError }}</p>
      <template #footer>
        <Button @click="reconcileTarget = null">取消</Button>
        <Button variant="primary" :loading="reconcileBusy" @click="submitReconcile">提交查单</Button>
      </template>
    </Dialog>

    <!-- 转导出（DS-06） -->
    <Dialog :open="exportTarget !== null" title="转为手动导出？" @update:open="exportTarget = $event ? exportTarget : null">
      <p>
        导出任务冻结的成品版本 rev {{ exportTarget?.artifact_revision }}。
        <strong>导出成功不等于平台已发布</strong>——它只是把文件交给你，由人上传。
      </p>
      <label class="field">
        <span class="label">格式</span>
        <select v-model="exportFormat" class="sr-input">
          <option value="mp4">mp4</option>
          <option value="zip">zip</option>
          <option value="pdf">pdf</option>
        </select>
      </label>
      <p v-if="exportError" class="warn">{{ exportError }}</p>
      <template #footer>
        <Button @click="exportTarget = null">取消</Button>
        <Button variant="primary" :loading="exportBusy" @click="submitTaskExport">确认转导出</Button>
      </template>
    </Dialog>

    <AuthorizationDialog
      :open="authOpen"
      :accounts="accounts"
      :loading="accountsQuery.query.isPending.value"
      :error="accountsQuery.error.value"
      :can-manage="session.hasCapability(CAPABILITY.ACCOUNT_MANAGE)"
      :preselect-platform="authPlatform"
      @update:open="authOpen = $event"
      @refresh="accountsQuery.query.refetch()"
    />
  </div>
</template>
