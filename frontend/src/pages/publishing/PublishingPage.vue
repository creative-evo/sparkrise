<script setup lang="ts">
/**
 * P-014 分发页（63 P-W1 多账号版）。
 *
 * ## 与旧版的核心差别（63 §C2 / W0 D1~D5）
 *
 * | 项 | 旧版 | 本版 |
 * | --- | --- | --- |
 * | 账号选择 | 每平台只取首个账号 | 按平台分组展示**全部**账号，按 `pa_id` 勾选 |
 * | 文案 | 按平台共享 | 按账号独立草稿（`usePublishDraft`，`targetKey = pa_id`） |
 * | 摘要 | 只含 content/artifact | `approval_input_hash` 覆盖完整文案/封面/时间；`batch_input_hash` 与后端同算法 |
 * | 提交 | 逐账号循环 POST | **一次** DS-03（targets 1..20，整批一个幂等键），响应按 `target_key` 关联 |
 * | 状态 | 按 `outcome_state` 猜 | 按后端派生 `outbound_state/platform_state/progress_stage/next_action/resend_allowed`（D3） |
 * | 历史 | 平铺表格 + 全量 run 轮询 | 按 `batch_id` 聚合成批次；只对未终结任务限并发取 run，终态/切页停止 |
 * | 导出 | 只有 AS-28 | 无 API/手机辅助目标走素材包导出（AS-28）；DS-06 返回 `session` 显示到期倒计时 |
 *
 * ## 三条不能放松的守卫
 *
 * 1. 外发前必须经过 `PublishReviewDialog` 并勾选「明白外发后无法撤回」；
 * 2. `unknown` 只给「查看 / 查单」，不给重试、不引导转导出（63 §C1.4）；
 * 3. `resend_allowed=false` 时即使失败/拒收也不给「重试此目标」。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'

import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import { CAPABILITY } from '@/shared/api/types'
import type {
  ArtifactView,
  ContentItemView,
  ManualExportStatusView,
  ManualExportView,
  PlatformAccountView,
  PublishBatchRequest,
  PublishTargetV2,
  PublishTaskView,
  RunAcceptedSet,
  RunAcceptedTask,
  RunSnapshot,
} from '@/shared/api/types'
import {
  AuthorizationDialog,
  accountCapabilityHint,
  accountDeliveryMethod,
  accountSelectability,
  accountsByPlatform,
  authStatusLabel,
  maskAccountId,
  platformLabel,
  usePlatformAccounts,
} from '@/features/connect-platform'
import {
  PLATFORM_OPTIONS_KEYS,
  PLATFORM_ORDER,
  PLATFORM_VISIBILITY,
  REQUIRED_PLATFORM_OPTIONS,
  approvalInputHashOf,
  artifactMediaLabel,
  computeBatchInputHash,
  createPublishTasks,
  errorCodeHint,
  formatTime,
  getPublishRuns,
  getRootNodeId,
  groupTasksByBatch,
  isContentConfirmed,
  isPartialSuccess,
  isTerminalTask,
  listArtifacts,
  nextActionLabel,
  outboundStateLabel,
  listPublishableContents,
  listPublishTasks,
  missingRequiredPlatformOptions,
  pickUsableArtifact,
  platformSkin,
  platformStateLabel,
  presentTask,
  progressStageLabel,
  requestAssetExport,
  getAssetExportStatus,
  getManualExportStatus,
  requestManualExport,
  requestReconciliation,
  runStatusLabel,
  safePublishedUrl,
  scheduleToIsoInTz,
  shortErrorHint,
  targetKeyOf,
  taskStatusLabel,
  usePublishDraft,
  visibilityAllowed,
} from '@/features/publish'
import type { AssetExportStatus, ContentCandidate, DraftPatch, TargetDraft } from '@/features/publish'
import { newBatchId } from '@/features/schedule-publish'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

import PublishReviewDialog from './PublishReviewDialog.vue'
import type { ReviewTargetItem } from './PublishReviewDialog.vue'

const route = useRoute()
const session = useSessionStore()
const context = useContextStore()

/** `DS-03` 后端 `scope.require("publish", "plan_manage")`：两个能力都要。 */
const canPublish = computed(() => session.hasCapability(CAPABILITY.PUBLISH))
const canPlanManage = computed(() => session.hasCapability(CAPABILITY.PLAN_MANAGE))
/** `AS-28` 素材包导出登记需要 `data_view_export`。 */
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

function inputValue(event: Event): string {
  return (event.target as HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement).value
}

/** 平台可见性枚举（与后端 `PLATFORM_VISIBILITY` 对齐）。 */
function visibilityOptions(platform: string): readonly string[] {
  return PLATFORM_VISIBILITY[platform] ?? []
}

/** 平台特有字段键（与后端 `PLATFORM_OPTIONS_KEYS` 对齐）。 */
function platformOptionKeys(platform: string): readonly string[] {
  return PLATFORM_OPTIONS_KEYS[platform] ?? []
}

/** 平台特有字段是否必填（与后端 `REQUIRED_PLATFORM_OPTIONS` 对齐）。 */
function platformOptionRequired(platform: string, key: string): boolean {
  return (REQUIRED_PLATFORM_OPTIONS[platform] ?? []).includes(key)
}

/** 平台特有字段的中文标签。 */
function platformOptionLabel(key: string): string {
  switch (key) {
    case 'tid':
      return 'B站分区 ID'
    case 'category_id':
      return 'YouTube 分类 ID'
    case 'poi_name':
      return '定位 POI'
    default:
      return key
  }
}

/** 可见性值的中文标签。 */
function visibilityLabel(value: string): string {
  switch (value) {
    case 'public':
      return '公开'
    case 'private':
      return '私密 / 仅自己'
    case 'friends':
      return '好友可见'
    case 'fans':
      return '粉丝可见'
    case 'only_fans':
      return '仅粉丝'
    case 'unlisted':
      return '不公开（仅链接可见）'
    default:
      return value
  }
}

/** 平台特有字段的输入占位提示。 */
function platformOptionPlaceholder(key: string): string {
  switch (key) {
    case 'tid':
      return '如 213（知识分区）'
    case 'category_id':
      return '如 22（人物与博客）'
    case 'poi_name':
      return '如 上海·外滩'
    default:
      return ''
  }
}

/** 更新单个平台特有字段（不覆盖同平台其它键）。 */
function patchPlatformOption(key: string, value: string): void {
  const current = activeDraft.value.platformOptions ?? {}
  patchActive({ platformOptions: { ...current, [key]: value } })
}

const notice = ref<string | null>(null)
const actionError = ref<string | null>(null)

function flash(message: string): void {
  notice.value = message
  actionError.value = null
}

function fail(error: unknown): void {
  actionError.value = asApiError(error).message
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

const requestedContentId = computed(() => {
  const raw = route.query.content_id
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
})

/** `?content_id=` 只在第一页数据到达时决定一次，之后用户改选不再被覆盖。 */
const requestedResolved = ref(false)
/** 深链指向的内容不在可发布列表里 → 必须说出来，不能装成选中了别的。 */
const requestNotice = ref<string | null>(null)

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
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'publish', 'root-node', session.libraryId ?? ''),
  ),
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
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'publish', 'artifacts', businessNodeId.value),
  ),
  queryFn: ({ signal }) => listArtifacts(businessNodeId.value, signal),
  enabled: computed(
    () => session.authenticated && canPublish.value && Boolean(businessNodeId.value),
  ),
})

const artifactsOfContent = computed<ArtifactView[]>(() => {
  const all = artifactsQuery.data.value ?? []
  const contentId = selectedContent.value?.content_id
  if (!contentId) {
    return []
  }
  return all.filter((item) => item.content_id === contentId)
})

/** 可外发成品（`ready` 且未归档）；列表用于按目标选版本。 */
const usableArtifacts = computed<ArtifactView[]>(() =>
  artifactsOfContent.value.filter((item) => item.status === 'ready' && !item.archived),
)
const artifact = computed<ArtifactView | null>(() => pickUsableArtifact(artifactsOfContent.value))
const contentConfirmed = computed(() => isContentConfirmed(selectedContent.value))
const contentReady = computed(() => contentConfirmed.value && artifact.value !== null)

/** 深链带过来、也真的选中了，但**这条没有成片产物**。 */
const requestedWithoutArtifact = computed(() => {
  if (!requestedContentId.value || requestedContentId.value !== selectedContentId.value) {
    return false
  }
  if (artifactsQuery.isPending.value || rootNodeQuery.isPending.value) {
    return false
  }
  return artifact.value === null
})

// ---------------------------------------------------------------------------
// 2. 平台账号（全部账号按平台分组；按 pa_id 勾选） + 逐目标草稿
// ---------------------------------------------------------------------------

const accountsQuery = usePlatformAccounts()
const accounts = computed<PlatformAccountView[]>(() => accountsQuery.accounts.value)

function defaultDraftFor(account: PlatformAccountView): Partial<TargetDraft> {
  const art = artifact.value
  return {
    artifactId: art?.artifact_id ?? '',
    artifactRevision: art ? String(art.revision) : '',
    ratio: '9:16',
    scheduleTz: account.timezone || 'Asia/Shanghai',
    mode: 'now',
  }
}

/**
 * 每个选中目标的阻塞项（账号不可选由组合式自己判）。
 *
 * 任何一个阻塞 → 不打开最终确认、不发请求；失效目标不会被静默剔除后继续提交。
 */
function targetBlockers(paId: string): string[] {
  const out: string[] = []
  if (!selectedContent.value) {
    out.push('先选择要发布的内容条目')
  } else if (!contentConfirmed.value) {
    out.push('该内容的脚本还没确认（或已改动待重新确认），请先到剪辑台确认成品')
  }
  if (artifactBlocker.value) {
    out.push(artifactBlocker.value)
  } else if (selectedContent.value && usableArtifacts.value.length === 0) {
    out.push(
      '该内容还没有可外发的成品（还没有渲染完成、可用的成片）；先到剪辑台出片，或走「素材导出」人工上传',
    )
  }
  const d = drafts.value[paId]
  if (d) {
    if (!d.artifactId || !d.artifactRevision) {
      out.push('请选择成品版本')
    } else if (
      !usableArtifacts.value.some(
        (item) => item.artifact_id === d.artifactId && String(item.revision) === d.artifactRevision,
      )
    ) {
      out.push('所选成品版本不可用，请重新选择')
    }
    if (d.mode === 'schedule') {
      const res = scheduleToIsoInTz(d.scheduleTime, d.scheduleTz)
      if (res.error === 'invalid') {
        out.push('定时时间或时区不合法，请检查后重新选择')
      } else if (res.error === 'dst_gap') {
        out.push('该时间在当地时区不存在（夏令时跳变），请重新选择')
      } else if (res.error === 'dst_overlap') {
        out.push('该时间在当地时区出现两次（夏令时重叠），请明确偏移后重新选择')
      } else if (!res.iso) {
        out.push('定时发布需要填写发布时间')
      } else if (Date.parse(res.iso) <= Date.now()) {
        out.push('定时时间已过去，请选择未来时间')
      }
    }
    // 平台特有必填字段（B站 tid、YouTube category_id）+ 可见性枚举
    const account = accounts.value.find((item) => item.pa_id === paId)
    if (account) {
      const missing = missingRequiredPlatformOptions(account.platform, d.platformOptions)
      for (const key of missing) {
        out.push(`缺少必填发布字段：${platformOptionLabel(key)}`)
      }
      if (d.visibility && !visibilityAllowed(account.platform, d.visibility)) {
        out.push('可见性取值不合法，请重新选择')
      }
    }
  }
  return out
}

const draft = usePublishDraft({
  accounts,
  // 切租户/库/账号/epoch（scopeKey 变化）→ 清空草稿、确认与冻结，零串写
  scope: () => context.scopeKey,
  blockersOf: targetBlockers,
  defaultDraft: defaultDraftFor,
})

const {
  selectedPaIds,
  drafts,
  selectedAccounts,
  selectedCount,
  activeAccount,
  activeDraft,
  targets,
  autoTargets,
  autoCount,
  exportCount,
  batchBlockers,
  canReview,
  toggleAccount,
  selectAllOfPlatform,
  setActivePaId,
  updateDraft,
  confirmAll,
  freezeBatch,
  resetAfterSubmit,
} = draft

/** 选中的账号变化后，把草稿里的成品版本同步到当前内容的可用成品。 */
watch([selectedContentId, usableArtifacts], () => {
  const fallback = artifact.value
  for (const paId of Array.from(selectedPaIds.value)) {
    const d = drafts.value[paId]
    if (!d) {
      continue
    }
    const valid = usableArtifacts.value.some(
      (item) => item.artifact_id === d.artifactId && String(item.revision) === d.artifactRevision,
    )
    if (!valid) {
      updateDraft(paId, {
        artifactId: fallback?.artifact_id ?? '',
        artifactRevision: fallback ? String(fallback.revision) : '',
      })
    }
  }
})

const groupedAccounts = computed(() => accountsByPlatform(accounts.value))

/**
 * 平台分组：按平台目录列全部平台（含还没有账号的平台，给「去授权」引导），
 * 额外平台追加在后；同平台**全部账号**都在组内（不再只取首个）。
 */
const platformGroups = computed(() => {
  const known = [...PLATFORM_ORDER]
  const extra = Object.keys(groupedAccounts.value).filter((platform) => !known.includes(platform))
  return [...known, ...extra].map((platform) => {
    const list = groupedAccounts.value[platform] ?? []
    const selectable = list.filter((account) => accountSelectability(account).selectable)
    const selectedOfPlatform = list.filter((account) => selectedPaIds.value.has(account.pa_id))
    return {
      platform,
      skin: platformSkin(platform, platformLabel(platform)),
      accounts: list,
      selectableCount: selectable.length,
      selectedCount: selectedOfPlatform.length,
      allSelected:
        selectable.length > 0 && selectable.every((account) => selectedPaIds.value.has(account.pa_id)),
    }
  })
})

const selectionBreakdown = computed(() => {
  const parts: string[] = []
  for (const group of platformGroups.value) {
    if (group.selectedCount > 0) {
      parts.push(`${group.skin.label} ${group.selectedCount}/${group.accounts.length}`)
    }
  }
  return parts.join('、')
})

const authOpen = ref(false)
const authPlatform = ref('')

// `/publish?auth=1` 深链打开共享授权对话框（`23` §3：/auth 与 /publish 同一个 Dialog）
if (route.query.auth === '1') {
  authOpen.value = true
  authPlatform.value = typeof route.query.platform === 'string' ? route.query.platform : ''
}

/** 本次提交的受理结果：按 target_key 关联回账号行（null = 期望但响应缺项）。 */
const acceptedByTargetKey = ref<Record<string, RunAcceptedTask | null>>({})

function onToggleAccount(account: PlatformAccountView): void {
  const wasSelected = selectedPaIds.value.has(account.pa_id)
  const ok = toggleAccount(account.pa_id)
  if (!ok) {
    return
  }
  if (wasSelected && acceptedByTargetKey.value[account.pa_id] !== undefined) {
    const next = { ...acceptedByTargetKey.value }
    delete next[account.pa_id]
    acceptedByTargetKey.value = next
  }
}

function acceptanceOf(account: PlatformAccountView): RunAcceptedTask | null | undefined {
  const map = acceptedByTargetKey.value
  return Object.prototype.hasOwnProperty.call(map, account.pa_id) ? map[account.pa_id] : undefined
}

function acceptanceLabel(account: PlatformAccountView): string {
  const item = acceptanceOf(account)
  if (!item) {
    return ''
  }
  return `run ${item.run.run_id} · 命令 ${item.run.command_id} · 状态 ${runStatusLabel(item.run.status)}`
}

function patchTarget(paId: string, patch: DraftPatch): void {
  const changed = updateDraft(paId, patch)
  if (changed && acceptedByTargetKey.value[paId] !== undefined) {
    const next = { ...acceptedByTargetKey.value }
    delete next[paId]
    acceptedByTargetKey.value = next
  }
}

function patchActive(patch: DraftPatch): void {
  if (activeAccount.value) {
    patchTarget(activeAccount.value.pa_id, patch)
  }
}

function onArtifactSelect(event: Event): void {
  const value = inputValue(event)
  if (!value) {
    return
  }
  const index = value.lastIndexOf(':')
  const artifactId = index >= 0 ? value.slice(0, index) : value
  const revision = index >= 0 ? value.slice(index + 1) : '1'
  patchActive({ artifactId, artifactRevision: revision })
}

const schedulePreview = computed(() => {
  const d = activeDraft.value
  if (d.mode !== 'schedule') {
    return ''
  }
  const res = scheduleToIsoInTz(d.scheduleTime, d.scheduleTz)
  if (res.error === 'invalid') {
    return '时间或时区不合法：时区请填 IANA 名称（如 Asia/Shanghai），时间格式 YYYY-MM-DDTHH:mm'
  }
  if (res.error === 'dst_gap') {
    return '该当地时间不存在（夏令时跳变），请重新选择'
  }
  if (res.error === 'dst_overlap') {
    return '该当地时间出现两次（夏令时重叠），请明确偏移后重新选择'
  }
  if (!res.iso) {
    return '按所选时区换算：待填写发布时间'
  }
  const past = Date.parse(res.iso) <= Date.now()
  return `按所选时区换算为 UTC：${res.iso}${past ? '（该时间已过去，请选择未来时间）' : ''}`
})

// ---------------------------------------------------------------------------
// 3. 提交：一次 DS-03（自动目标）+ 素材包导出登记（手机辅助/仅导出目标）
// ---------------------------------------------------------------------------

const assetExportBlocker = computed<string | undefined>(() => {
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

/** 提交前的批次级阻塞项（能力/导出节点/组合式阻塞）。 */
const submitBlockers = computed<string[]>(() => {
  const out: string[] = []
  for (const blocker of batchBlockers.value) {
    if (!out.includes(blocker)) {
      out.push(blocker)
    }
  }
  if (selectedCount.value > 0 && autoCount.value > 0 && (!canPublish.value || !canPlanManage.value)) {
    out.push('外发需要 publish 与 plan_manage 能力（DS-03 后端校验）')
  }
  if (selectedCount.value > 0 && exportCount.value > 0) {
    if (!canExport.value) {
      out.push('准备素材包需要 data_view_export 能力（AS-28 导出登记）')
    } else if (!businessNodeId.value) {
      out.push(
        artifactBlocker.value ?? '登记导出需要业务节点（AS-32 解析），当前取不到',
      )
    }
  }
  return out
})

const submitDisabledReason = computed<string | undefined>(() => submitBlockers.value[0])

/** 只有导出/手机辅助目标时，按钮显示「生成素材包」（不调 DS-03）。 */
const submitLabel = computed(() =>
  selectedCount.value > 0 && autoCount.value === 0 ? '生成素材包' : '核对并发布',
)

const reviewOpen = ref(false)
const reviewing = ref(false)
const submitError = ref<string | null>(null)

const reviewItems = computed<ReviewTargetItem[]>(() => {
  const out: ReviewTargetItem[] = []
  for (const account of selectedAccounts.value) {
    const d = drafts.value[account.pa_id]
    if (!d) {
      continue
    }
    const target = targets.value.find((item) => item.platform_account_id === account.pa_id) ?? null
    const tz = d.scheduleTz || account.timezone || 'Asia/Shanghai'
    const res = d.mode === 'schedule' ? scheduleToIsoInTz(d.scheduleTime, tz) : { iso: null, error: null }
    let scheduleText = '立即发布'
    if (d.mode === 'schedule') {
      if (res.iso) {
        scheduleText = `${d.scheduleTime.replace('T', ' ')}（${tz}）＝ UTC ${res.iso}`
      } else {
        scheduleText = `未通过校验（时区 ${tz}）：${d.scheduleTime || '未填写'}`
      }
    }
    out.push({
      paId: account.pa_id,
      targetKey: targetKeyOf(account.pa_id),
      platform: account.platform,
      platformLabel: platformLabel(account.platform),
      accountLabel: maskAccountId(account.external_account_id),
      artifactRef: target?.artifact_ref ?? `${d.artifactId}:${d.artifactRevision}`,
      coverRef: target?.cover_ref ?? null,
      caption: target?.caption ?? {
        title: d.caption.title.trim() || null,
        description: d.caption.description.trim() || null,
        tags: [],
      },
      scheduleLocal: d.mode === 'schedule' ? d.scheduleTime : '',
      scheduleTz: tz,
      scheduleText,
      method: accountDeliveryMethod(account),
      blockers: draft.blockersOf(account.pa_id),
    })
  }
  return out
})

function openReview(): void {
  if (submitBlockers.value.length > 0 || !canReview.value) {
    return
  }
  // 确认全部选中目标（任一有阻塞则整体不确认，不静默剔除）
  if (!confirmAll()) {
    return
  }
  submitError.value = null
  reviewOpen.value = true
}

const exportAccepted = ref<{ recordId: string; status: string; formats: string[] } | null>(null)
const pendingExportRetry = ref<{
  contentId: string
  artifactId: string | null
  revision: string
  commandId: string
} | null>(null)
const exportingPackage = ref(false)

/** 把 DS-03 的 `RunAcceptedSet` 按 `target_key` 关联回账号行（乱序/缺项/重复键都不误配）。 */
function applyAcceptedSet(accepted: RunAcceptedSet): void {
  const expectedAuto = new Set(
    autoTargets.value.map((target) => target.target_key ?? target.platform_account_id),
  )
  const map: Record<string, RunAcceptedTask | null> = {}
  const seen = new Set<string>()
  for (const task of accepted.tasks ?? []) {
    if (!expectedAuto.has(task.target_key) || seen.has(task.target_key)) {
      continue
    }
    // target_key 与账号 ID 必须一致（前端 target_key = pa_id），不一致视为误配不写入
    if (task.platform_account_id !== task.target_key) {
      continue
    }
    map[task.target_key] = task
    seen.add(task.target_key)
  }
  for (const key of expectedAuto) {
    if (!seen.has(key)) {
      map[key] = null
    }
  }
  acceptedByTargetKey.value = map
}

async function confirmSubmit(): Promise<void> {
  if (reviewing.value) {
    return
  }
  const content = selectedContent.value
  if (!content) {
    return
  }
  if (autoCount.value > 0 && (!canPublish.value || !canPlanManage.value)) {
    return
  }
  if (exportCount.value > 0 && !canExport.value) {
    return
  }
  const frozen = freezeBatch()
  if (!frozen) {
    submitError.value = '当前目标未通过核对，请返回修改后重新核对'
    return
  }
  reviewing.value = true
  submitError.value = null
  notice.value = null
  actionError.value = null
  try {
    let batchId = frozen.batchId
    let exportFailed: string | null = null
    if (frozen.targets.length > 0) {
      const body: PublishBatchRequest = {
        targets: frozen.targets,
        batch_input_hash: frozen.batchInputHash,
        confirmed: true,
        command_id: frozen.commandId,
        batch_id: frozen.batchId,
        content_id: content.content_id,
      }
      // 一次 DS-03（整批一个幂等键）；超时重试复用 frozen.idempotencyKey
      const accepted = await createPublishTasks(body, frozen.idempotencyKey)
      batchId = accepted.batch_id || batchId
      applyAcceptedSet(accepted)
    }

    if (frozen.exportCount > 0) {
      if (!canExport.value || !businessNodeId.value) {
        exportFailed = '缺少 data_view_export 能力或业务节点，素材包未登记'
      } else {
        try {
          const exported = await requestAssetExport(
            {
              business_node_id: businessNodeId.value,
              source_service: 'distribution',
              content_id: content.content_id,
              artifact_id: artifact.value?.artifact_id ?? null,
              source_revision: artifact.value?.revision ?? '1',
              formats: ['mp4', 'png', 'txt'],
              command_id: frozen.exportCommandId,
            },
            frozen.exportCommandId,
          )
          exportAccepted.value = {
            recordId: exported.record_id,
            status: exported.status,
            formats: exported.formats,
          }
          assetExportStatus.value = {
            record_id: exported.record_id,
            status: exported.status,
            formats: exported.formats,
          }
          startAssetExportPoll()
          pendingExportRetry.value = null
        } catch (error) {
          exportFailed = asApiError(error).message
          pendingExportRetry.value = {
            contentId: content.content_id,
            artifactId: artifact.value?.artifact_id ?? null,
            revision: artifact.value?.revision ?? '1',
            commandId: frozen.exportCommandId,
          }
          if (frozen.targets.length === 0) {
            // 纯导出路径：没有创建任何发布任务，留在弹窗里同键重试
            submitError.value = `素材包导出登记未完成：${exportFailed}`
            return
          }
        }
      }
    }

    const parts: string[] = []
    if (frozen.targets.length > 0) {
      parts.push(
        `已向 ${frozen.targets.length} 个自动目标提交发布请求（1 次 DS-03，批次 ${batchId}）。` +
          '入队不等于已发出：真实结果见下方「发布记录」的平台证据。',
      )
    }
    if (frozen.exportCount > 0) {
      if (exportAccepted.value && !exportFailed) {
        parts.push(
          `素材包导出已登记（记录 ${exportAccepted.value.recordId}，格式 ${exportAccepted.value.formats.join('/')}，状态 待生成）：` +
            '文件由资产模块生成，导出不等于平台已发布。',
        )
      } else if (exportFailed) {
        actionError.value =
          `素材包导出登记失败：${exportFailed}。可点「重试素材包导出」（复用同一素材包幂等键，不会重建已提交的发布任务）。`
      }
    }
    notice.value = parts.join(' ')
    resetAfterSubmit()
    reviewOpen.value = false
    await tasksQuery.refetch()
  } catch (error) {
    // 超时/网络/5xx：**不重置冻结快照**；再次确认会复用同一幂等键（后端幂等重放）
    submitError.value =
      `${asApiError(error).message}。可用同一幂等键重试（已受理的目标不会重建）；` +
      '若提示摘要或参数不合要求，请返回修改后重新核对。'
  } finally {
    reviewing.value = false
  }
}

async function retryPendingExport(): Promise<void> {
  const pending = pendingExportRetry.value
  if (!pending || exportingPackage.value || !businessNodeId.value) {
    return
  }
  exportingPackage.value = true
  actionError.value = null
  try {
    const exported = await requestAssetExport(
      {
        business_node_id: businessNodeId.value,
        source_service: 'distribution',
        content_id: pending.contentId,
        artifact_id: pending.artifactId,
        source_revision: pending.revision,
        formats: ['mp4', 'png', 'txt'],
        command_id: pending.commandId,
      },
      pending.commandId,
    )
    exportAccepted.value = {
      recordId: exported.record_id,
      status: exported.status,
      formats: exported.formats,
    }
    assetExportStatus.value = {
      record_id: exported.record_id,
      status: exported.status,
      formats: exported.formats,
    }
    startAssetExportPoll()
    pendingExportRetry.value = null
    notice.value = `素材包导出已登记（记录 ${exported.record_id}，状态 待生成）：文件由资产模块生成，导出不等于平台已发布。`
  } catch (error) {
    actionError.value = `素材包导出登记仍未完成：${asApiError(error).message}（可再次重试，复用同一幂等键）`
  } finally {
    exportingPackage.value = false
  }
}

// ---------------------------------------------------------------------------
// 4. 发布记录（DS-04：按批次聚合 + 按证据派生 + 限并发/终态停止轮询）
// ---------------------------------------------------------------------------

const PAGE_LIMIT = 50

const tasksQuery = useInfiniteQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'publish', 'tasks')),
  queryFn: ({ pageParam, signal }) =>
    listPublishTasks({ cursor: pageParam, limit: PAGE_LIMIT }, signal),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => lastPage.next_cursor,
  // D2：查看发布记录只需 publish（不再要求 data_view_export）
  enabled: computed(() => session.authenticated && canPublish.value),
})

const tasks = computed<PublishTaskView[]>(
  () => tasksQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)
const loadedCount = computed(() => tasks.value.length)

const tasksError = computed(() => {
  const value = tasksQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

/** 只对**未终结**任务取 run 快照（终态不再查询，避免历史量放大请求）。 */
const runTargets = computed(() => tasks.value.filter((task) => !isTerminalTask(task)))
const runIdsKey = computed(() => runTargets.value.map((task) => task.workflow_run_id).join(','))

const runsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'publish', 'runs', runIdsKey.value)),
  queryFn: ({ signal }) =>
    getPublishRuns(
      runTargets.value.map((task) => task.workflow_run_id),
      signal,
      4,
    ),
  enabled: computed(
    () => session.authenticated && canPublish.value && runTargets.value.length > 0,
  ),
  refetchInterval: (query) => {
    if (typeof document !== 'undefined' && document.hidden) {
      return false
    }
    const snapshots = query.state.data as Record<string, RunSnapshot | null> | undefined
    const anyOpen = Object.values(snapshots ?? {}).some((run) => run !== null && !run.terminal)
    return anyOpen ? 5000 : false
  },
})

const runsQueryData = computed<Record<string, RunSnapshot | null>>(() => runsQuery.data.value ?? {})

const historyGroups = computed(() => groupTasksByBatch(tasks.value, runsQueryData.value))
const anyPartial = computed(() => historyGroups.value.some((group) => isPartialSuccess(group.tasks)))

function runOf(task: PublishTaskView): RunSnapshot | null {
  return runsQueryData.value[task.workflow_run_id] ?? null
}

function presentationOf(task: PublishTaskView) {
  return presentTask(task, runOf(task))
}

function accountLabelOf(task: PublishTaskView): string {
  const account = accounts.value.find((item) => item.pa_id === task.platform_account_id)
  return maskAccountId(account?.external_account_id ?? task.platform_account_id)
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
const viewSafeUrl = computed<string | null>(() =>
  viewTarget.value ? safePublishedUrl(viewTarget.value) : null,
)

// ---- 只重试这一条目标（DS-03 只含该 target 1 项；需后端 resend_allowed=true） ----
const retryTarget = ref<PublishTaskView | null>(null)
const retryAck = ref(false)
const retrying = ref(false)
const retryError = ref<string | null>(null)

function openRetry(task: PublishTaskView): void {
  if (!canPublish.value || !canPlanManage.value) {
    return
  }
  // 新契约（派生字段在）：必须显式为 resend_allowed=true；旧响应回退允许单条重试
  if (task.outbound_state && task.resend_allowed !== true) {
    return
  }
  retryTarget.value = task
  retryAck.value = false
  retryError.value = null
}

async function confirmRetry(): Promise<void> {
  const task = retryTarget.value
  if (!task || retrying.value || !retryAck.value) {
    return
  }
  if (!canPublish.value || !canPlanManage.value) {
    return
  }
  if (task.outbound_state && task.resend_allowed !== true) {
    return
  }
  retrying.value = true
  retryError.value = null
  try {
    const account = accounts.value.find((item) => item.pa_id === task.platform_account_id) ?? null
    const tz = account?.timezone || 'Asia/Shanghai'
    const artifactRef = `${task.artifact_id}:${task.artifact_revision}`
    const targetKey = targetKeyOf(task.platform_account_id)
    const caption = { title: task.title ?? null, description: null, tags: [] }
    const target: PublishTargetV2 = {
      target_key: targetKey,
      platform_account_id: task.platform_account_id,
      artifact_ref: artifactRef,
      caption,
      cover_ref: null,
      ratio: null,
      schedule_time: null,
      schedule_tz: tz,
      approval_input_hash: approvalInputHashOf({
        targetKey,
        artifactRef,
        caption,
        coverRef: null,
        ratio: null,
        scheduleTime: null,
        scheduleTz: tz,
      }),
    }
    const batchId = newBatchId()
    const commandId = newIdempotencyKey()
    const accepted = await createPublishTasks(
      {
        targets: [target],
        batch_input_hash: computeBatchInputHash([target]),
        confirmed: true,
        command_id: commandId,
        batch_id: batchId,
        content_id: task.content_id,
      },
      commandId,
    )
    flash(
      `已只重新提交该目标（批次 ${accepted.batch_id}，共 1 项，不影响其它目标）。` +
        '已受理不等于已发出，结果见下方发布记录。',
    )
    retryTarget.value = null
    await tasksQuery.refetch()
  } catch (error) {
    retryError.value = asApiError(error).message
  } finally {
    retrying.value = false
  }
}

// ---- 查单（DS-05：只对账，不重发） ----
const reconcileTarget = ref<PublishTaskView | null>(null)
const reconcileCommand = ref('')
const reconcileReason = ref('receipt_lost')
const reconcileError = ref<string | null>(null)
const reconcileBusy = ref(false)

function openReconcile(task: PublishTaskView): void {
  reconcileTarget.value = task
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

// ---- 转导出（DS-06；返回手机会话，只展示到期时间，不展示/保存 token） ----
const exportTarget = ref<PublishTaskView | null>(null)
const exportFormat = ref<'mp4' | 'zip' | 'pdf'>('mp4')
const exportError = ref<string | null>(null)
const exportBusy = ref(false)
const exportResult = ref<ManualExportView | null>(null)
const exportNowMs = ref(Date.now())
let exportTimer: ReturnType<typeof setInterval> | null = null
// DS-06 落地：导出记录状态（pending/completed/failed）与下载地址轮询
const exportStatus = ref<ManualExportStatusView | null>(null)
let exportPollTimer: ReturnType<typeof setInterval> | null = null

function stopExportTimer(): void {
  if (exportTimer !== null) {
    clearInterval(exportTimer)
    exportTimer = null
  }
}

function startExportTimer(): void {
  stopExportTimer()
  exportNowMs.value = Date.now()
  exportTimer = setInterval(() => {
    exportNowMs.value = Date.now()
  }, 1000)
}

function stopExportPoll(): void {
  if (exportPollTimer !== null) {
    clearInterval(exportPollTimer)
    exportPollTimer = null
  }
}

async function pollExportStatus(): Promise<void> {
  const task = exportTarget.value
  const recordId = exportResult.value?.record_id
  if (!task || !recordId) {
    return
  }
  try {
    const status = await getManualExportStatus(task.publish_id, recordId)
    exportStatus.value = status
    if (status.status === 'completed' || status.status === 'failed') {
      stopExportPoll()
    }
  } catch {
    // 单次轮询失败不打断：网络抖动不该把「导出中」错标成失败，下次再试
  }
}

function startExportPoll(): void {
  stopExportPoll()
  if (exportResult.value?.record_id) {
    void pollExportStatus()
    exportPollTimer = setInterval(() => {
      void pollExportStatus()
    }, 3000)
  }
}

function closeExportDialog(): void {
  exportTarget.value = null
  exportResult.value = null
  exportStatus.value = null
  stopExportTimer()
  stopExportPoll()
}

function onExportDialogOpen(open: boolean): void {
  if (!open) {
    closeExportDialog()
  }
}

function openTaskExport(task: PublishTaskView): void {
  exportTarget.value = task
  exportFormat.value = 'mp4'
  exportError.value = null
  exportResult.value = null
  exportStatus.value = null
  stopExportTimer()
  stopExportPoll()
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
    exportResult.value = view
    exportStatus.value = null
    flash(`${view.note}（导出不等于平台已发布）`)
    if (view.session) {
      startExportTimer()
    }
    if (view.record_id) {
      startExportPoll()
    }
    await tasksQuery.refetch()
  } catch (error) {
    exportError.value = asApiError(error).message
  } finally {
    exportBusy.value = false
  }
}

const exportSessionRemaining = computed(() => {
  const sessionInfo = exportResult.value?.session
  if (!sessionInfo) {
    return 0
  }
  const expiresMs = Date.parse(sessionInfo.expires_at)
  if (Number.isNaN(expiresMs)) {
    return 0
  }
  return Math.max(0, Math.floor((expiresMs - exportNowMs.value) / 1000))
})

const exportExpired = computed(
  () => Boolean(exportResult.value?.session) && exportSessionRemaining.value <= 0,
)

function formatCountdown(seconds: number): string {
  const min = Math.floor(seconds / 60)
  const sec = seconds % 60
  return `${String(min).padStart(2, '0')}:${String(sec).padStart(2, '0')}`
}

// ---------------------------------------------------------------------------
// 5. 独立素材导出（AS-28 只登记，不产出文件；沿用）
// ---------------------------------------------------------------------------

const exporting = ref(false)

// AS-28 落地：素材包导出记录状态（pending/completed/failed）与下载地址轮询
const assetExportStatus = ref<AssetExportStatus | null>(null)
let assetExportPollTimer: ReturnType<typeof setInterval> | null = null

function stopAssetExportPoll(): void {
  if (assetExportPollTimer !== null) {
    clearInterval(assetExportPollTimer)
    assetExportPollTimer = null
  }
}

async function pollAssetExportStatus(): Promise<void> {
  const recordId = assetExportStatus.value?.record_id
  if (!recordId) {
    return
  }
  try {
    const status = await getAssetExportStatus(recordId)
    assetExportStatus.value = status
    if (status.status === 'completed' || status.status === 'failed') {
      stopAssetExportPoll()
    }
  } catch {
    // 单次轮询失败不打断：网络抖动不该把「导出中」错标成失败，下次再试
  }
}

function startAssetExportPoll(): void {
  stopAssetExportPoll()
  if (assetExportStatus.value?.record_id) {
    void pollAssetExportStatus()
    assetExportPollTimer = setInterval(() => {
      void pollAssetExportStatus()
    }, 3000)
  }
}

async function requestExport(formats: string[], label: string): Promise<void> {
  if (assetExportBlocker.value) {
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
        source_revision: artifact.value?.revision ?? '1',
        formats,
        command_id: newIdempotencyKey(),
      },
      newIdempotencyKey(),
    )
    assetExportStatus.value = {
      record_id: accepted.record_id,
      status: accepted.status,
      formats: accepted.formats,
    }
    startAssetExportPoll()
    flash(
      `${label}已登记（记录 ${accepted.record_id}，格式 ${accepted.formats.join('/')}）。` +
        '素材包正在后台生成，生成完成后可在右侧「素材导出」面板下载（导出不等于平台已发布）。',
    )
  } catch (error) {
    fail(error)
  } finally {
    exporting.value = false
  }
}

onBeforeUnmount(() => {
  stopExportTimer()
  stopAssetExportPoll()
})
</script>

<template>
  <div class="sr-publish">
    <header class="page-head">
      <div>
        <h1 class="page-title">内容分发</h1>
        <div class="page-sub">一条内容多平台适配；按账号逐项核对后提交，导出素材包为人工发布降级路径</div>
      </div>
      <div class="page-actions">
        <RouterLink class="btn-ghost" to="/edit">返回剪辑台</RouterLink>
        <Button
          variant="primary"
          :loading="exporting"
          :disabled="Boolean(assetExportBlocker)"
          :disabled-reason="assetExportBlocker"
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

      <p v-if="notice" class="banner banner--ok" data-testid="publish-notice">{{ notice }}</p>
      <p v-if="actionError" class="banner banner--bad" role="alert">{{ actionError }}</p>
      <div v-if="pendingExportRetry" class="row" style="margin: -6px 0 12px">
        <Button
          variant="ghost"
          :loading="exportingPackage"
          @click="retryPendingExport"
        >
          重试素材包导出
        </Button>
        <span class="small muted">复用同一素材包幂等键，不会重建已提交的发布任务。</span>
      </div>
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
                  <template v-if="artifact"> · {{ artifact.artifact_id }} rev {{ artifact.revision }}</template>
                </div>
              </div>
            </div>
          </template>

          <div class="divider" />

          <div class="panel-head">
            <div>
              <h3>发布平台账号</h3>
              <div class="sub">
                按平台分组展示全部账号；同平台多账号各自独立编辑，按账号勾选
                <template v-if="selectedCount > 0">
                  · 已选 {{ selectedCount }} 个账号<template v-if="selectionBreakdown">（{{ selectionBreakdown }}）</template>
                </template>
              </div>
            </div>
            <div class="row">
              <button type="button" class="link" @click="accountsQuery.query.refetch()">刷新账号</button>
              <RouterLink class="btn-ghost btn-sm" to="/auth">授权管理</RouterLink>
            </div>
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

          <div v-else class="plat-groups" data-testid="account-groups">
            <section
              v-for="group in platformGroups"
              :key="group.platform"
              class="plat-group"
              :data-platform="group.platform"
            >
              <div class="plat-group__head">
                <span class="picon" :style="{ background: group.skin.color }">{{ group.skin.short }}</span>
                <b>{{ group.skin.label }}</b>
                <span v-if="group.accounts.length > 0" class="small muted">
                  已选 {{ group.selectedCount }}/{{ group.accounts.length }}
                </span>
                <span v-else class="small muted">未授权</span>
                <button
                  v-if="group.selectableCount > 0"
                  type="button"
                  class="link"
                  @click="selectAllOfPlatform(group.platform)"
                >
                  {{ group.allSelected ? '取消全选' : '全选可用账号' }}
                </button>
                <RouterLink
                  v-if="group.accounts.length === 0"
                  class="link"
                  :to="{ path: '/auth', query: { platform: group.platform } }"
                >
                  去授权
                </RouterLink>
              </div>

              <ul v-if="group.accounts.length > 0" class="acct-list">
                <li
                  v-for="account in group.accounts"
                  :key="account.pa_id"
                  class="acct-row"
                  :class="{ selected: selectedPaIds.has(account.pa_id) }"
                  data-testid="account-row"
                  :data-pa-id="account.pa_id"
                  :data-platform="account.platform"
                >
                  <input
                    type="checkbox"
                    class="acct-row__check"
                    :checked="selectedPaIds.has(account.pa_id)"
                    :disabled="!accountSelectability(account).selectable"
                    :title="accountSelectability(account).reason ?? undefined"
                    :aria-label="`选择 ${platformLabel(account.platform)} 账号 ${maskAccountId(account.external_account_id)}`"
                    @change="onToggleAccount(account)"
                  />
                  <span class="acct-avatar" :style="{ background: group.skin.color }" aria-hidden="true">
                    {{ (account.external_account_id || account.platform).slice(0, 1).toUpperCase() }}
                  </span>
                  <div class="acct-main">
                    <div class="acct-line">
                      <b>{{ maskAccountId(account.external_account_id) }}</b>
                      <span class="chip">{{ platformLabel(account.platform) }}</span>
                      <span class="chip" :class="accountSelectability(account).selectable ? 'ok' : 'bad'">
                        {{ authStatusLabel(account.auth_status) }}
                      </span>
                      <span v-if="account.auth_expire" class="small muted">
                        到期 {{ formatTime(account.auth_expire) }}
                      </span>
                    </div>
                    <div class="small muted">{{ accountCapabilityHint(account) }}</div>
                    <div v-if="!accountSelectability(account).selectable" class="small muted">
                      {{ accountSelectability(account).reason }}
                      ·
                      <RouterLink :to="{ path: '/auth', query: { platform: account.platform } }">去授权</RouterLink>
                    </div>
                    <div
                      v-if="acceptanceOf(account) !== undefined"
                      class="small"
                      data-testid="account-acceptance"
                      :data-pa-id="account.pa_id"
                    >
                      <template v-if="acceptanceOf(account)">
                        <span class="chip ok">已受理</span>
                        {{ acceptanceLabel(account) }}
                      </template>
                      <template v-else>
                        <span class="chip bad">未返回受理回执</span>
                        该目标未出现在响应中：请刷新发布记录核对，切勿直接重复提交
                      </template>
                    </div>
                  </div>
                </li>
              </ul>
            </section>
          </div>

          <div class="divider" />

          <div class="panel-head">
            <div>
              <h3>各账号文案与设置</h3>
              <div class="sub">标题 / 正文 / 话题 / 封面 / 时间按账号分别保存，改动任一字段会清除该账号的确认</div>
            </div>
          </div>

          <p v-if="selectedAccounts.length === 0" class="small muted">
            先在上方勾选账号，再按账号填文案与设置。
          </p>

          <template v-else>
            <div class="import-tabs target-tabs" data-testid="target-tabs">
              <button
                v-for="account in selectedAccounts"
                :key="account.pa_id"
                type="button"
                class="chip-btn"
                :class="{ active: activeAccount?.pa_id === account.pa_id }"
                :data-pa-id="account.pa_id"
                @click="setActivePaId(account.pa_id)"
              >
                {{ platformLabel(account.platform) }} · {{ maskAccountId(account.external_account_id) }}
              </button>
            </div>

            <template v-if="activeAccount">
              <div class="form-grid">
                <label class="field">
                  <span class="label">标题</span>
                  <input
                    :value="activeDraft.caption.title"
                    class="sr-input"
                    type="text"
                    maxlength="255"
                    data-field="title"
                    :placeholder="`${platformLabel(activeAccount.platform)} 的标题`"
                    @input="patchActive({ caption: { title: inputValue($event) } })"
                  />
                </label>
                <label class="field">
                  <span class="label">话题 / 标签</span>
                  <input
                    :value="activeDraft.caption.tags"
                    class="sr-input"
                    type="text"
                    data-field="tags"
                    placeholder="用逗号或空格分隔"
                    @input="patchActive({ caption: { tags: inputValue($event) } })"
                  />
                </label>
              </div>

              <label class="field">
                <span class="label">正文</span>
                <textarea
                  :value="activeDraft.caption.description"
                  class="sr-input"
                  rows="3"
                  data-field="description"
                  :placeholder="`${platformLabel(activeAccount.platform)} 的简介`"
                  @input="patchActive({ caption: { description: inputValue($event) } })"
                />
              </label>

              <div class="form-grid">
                <label class="field">
                  <span class="label">成品版本</span>
                  <select
                    :value="`${activeDraft.artifactId}:${activeDraft.artifactRevision}`"
                    class="sr-input"
                    data-field="artifact"
                    @change="onArtifactSelect"
                  >
                    <option v-if="usableArtifacts.length === 0" value="">（无可用成品）</option>
                    <option
                      v-for="item in usableArtifacts"
                      :key="item.artifact_id"
                      :value="`${item.artifact_id}:${item.revision}`"
                    >
                      {{ item.artifact_id }} · rev {{ item.revision }} · {{ artifactMediaLabel(item) }}
                    </option>
                  </select>
                </label>
                <label class="field">
                  <span class="label">封面引用（可空＝随成片）</span>
                  <input
                    :value="activeDraft.coverRef"
                    class="sr-input"
                    type="text"
                    data-field="cover-ref"
                    placeholder="封面引用（可空）"
                    @input="patchActive({ coverRef: inputValue($event) })"
                  />
                </label>
              </div>

              <div class="form-grid">
                <label class="field">
                  <span class="label">画幅</span>
                  <select
                    :value="activeDraft.ratio"
                    class="sr-input"
                    data-field="ratio"
                    @change="patchActive({ ratio: inputValue($event) })"
                  >
                    <option value="9:16">9:16 竖版</option>
                    <option value="16:9">16:9 横版</option>
                    <option value="1:1">1:1 方形</option>
                  </select>
                </label>
                <label class="field">
                  <span class="label">时区（定时用，IANA）</span>
                  <input
                    :value="activeDraft.scheduleTz"
                    class="sr-input"
                    type="text"
                    data-field="schedule-tz"
                    placeholder="Asia/Shanghai"
                    @input="patchActive({ scheduleTz: inputValue($event) })"
                  />
                </label>
              </div>

              <div
                v-if="
                  visibilityOptions(activeAccount.platform).length > 0 ||
                  platformOptionKeys(activeAccount.platform).length > 0
                "
                class="form-grid"
                style="margin-top: 8px"
              >
                <label v-if="visibilityOptions(activeAccount.platform).length > 0" class="field">
                  <span class="label">可见性</span>
                  <select
                    :value="activeDraft.visibility"
                    class="sr-input"
                    data-field="visibility"
                    @change="patchActive({ visibility: inputValue($event) })"
                  >
                    <option value="">（默认）</option>
                    <option
                      v-for="v in visibilityOptions(activeAccount.platform)"
                      :key="v"
                      :value="v"
                    >
                      {{ visibilityLabel(v) }}
                    </option>
                  </select>
                </label>
                <label
                  v-for="key in platformOptionKeys(activeAccount.platform)"
                  :key="key"
                  class="field"
                >
                  <span class="label">
                    {{ platformOptionLabel(key) }}
                    <span v-if="platformOptionRequired(activeAccount.platform, key)" class="warn-text">
                      *必填
                    </span>
                  </span>
                  <input
                    :value="activeDraft.platformOptions[key] ?? ''"
                    class="sr-input"
                    type="text"
                    :data-field="`platform-option-${key}`"
                    :placeholder="platformOptionPlaceholder(key)"
                    @input="patchPlatformOption(key, inputValue($event))"
                  />
                </label>
              </div>

              <div class="radio-line">
                <label>
                  <input
                    type="radio"
                    :name="`mode-${activeAccount.pa_id}`"
                    value="now"
                    :checked="activeDraft.mode === 'now'"
                    @change="patchActive({ mode: 'now' })"
                  />
                  立即发布
                </label>
                <label>
                  <input
                    type="radio"
                    :name="`mode-${activeAccount.pa_id}`"
                    value="schedule"
                    :checked="activeDraft.mode === 'schedule'"
                    @change="patchActive({ mode: 'schedule' })"
                  />
                  定时发布
                </label>
              </div>

              <label v-if="activeDraft.mode === 'schedule'" class="field" style="margin-top: 10px">
                <span class="label">发布时间（{{ activeDraft.scheduleTz || 'Asia/Shanghai' }} 当地时间）</span>
                <input
                  :value="activeDraft.scheduleTime"
                  class="sr-input"
                  type="datetime-local"
                  data-field="schedule-time"
                  @input="patchActive({ scheduleTime: inputValue($event) })"
                />
              </label>
              <p v-if="activeDraft.mode === 'schedule'" class="small muted" data-testid="schedule-preview">
                {{ schedulePreview }}
              </p>

              <div class="row" style="margin-top: 8px">
                <span class="chip p">执行方式：{{ accountDeliveryMethod(activeAccount) === 'auto' ? '自动提交' : accountDeliveryMethod(activeAccount) === 'mobile' ? '手机辅助' : '仅导出' }}</span>
                <span class="chip p">画幅：{{ activeDraft.ratio }}</span>
                <span class="chip p">目标键：{{ activeAccount.pa_id }}</span>
              </div>
              <p v-if="draft.blockersOf(activeAccount.pa_id).length > 0" class="small warn-text" role="alert">
                当前账号阻塞项：{{ draft.blockersOf(activeAccount.pa_id).join('；') }}
              </p>
              <p class="small muted">
                文案与时间按账号分开保存在本次会话；提交时随该账号的目标一起写入任务，不落独立的文案表。
              </p>
            </template>
          </template>
        </section>

        <!-- 右栏 -->
        <aside class="stack">
          <section class="panel">
            <div class="panel-head">
              <div>
                <h3>提交与导出</h3>
                <div class="sub">自动目标一次提交；手机辅助 / 仅导出目标准备素材包</div>
              </div>
            </div>

            <div class="small muted">
              已选 <b class="count">{{ selectedCount }}</b> 个账号
              <template v-if="selectionBreakdown">（{{ selectionBreakdown }}）</template>
              · 自动提交 <b>{{ autoCount }}</b> 项 · 素材包 <b>{{ exportCount }}</b> 份
            </div>
            <p class="small muted" style="margin-top: 6px">
              自动提交目标经一次 DS-03 提交（整批一个幂等键）；手机辅助与仅导出目标只登记素材包导出，
              不调用外发接口。导出不等于平台已发布。
            </p>

            <div class="row" style="margin-top: 14px">
              <Button
                :variant="autoCount > 0 ? 'primary' : 'default'"
                :disabled="Boolean(submitDisabledReason)"
                :disabled-reason="submitDisabledReason"
                data-testid="publish-submit"
                @click="openReview"
              >
                {{ submitLabel }}
              </Button>
              <Button
                variant="ghost"
                :loading="exporting"
                :disabled="Boolean(assetExportBlocker)"
                :disabled-reason="assetExportBlocker"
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
                :disabled="Boolean(assetExportBlocker)"
                :disabled-reason="assetExportBlocker"
                @click="requestExport(['mp4'], 'MP4 导出')"
              >
                导出 MP4
              </Button>
              <Button
                variant="ghost"
                :disabled="Boolean(assetExportBlocker)"
                :disabled-reason="assetExportBlocker"
                @click="requestExport(['png'], '封面导出')"
              >
                导出封面
              </Button>
              <Button
                variant="ghost"
                :disabled="Boolean(assetExportBlocker)"
                :disabled-reason="assetExportBlocker"
                @click="requestExport(['txt'], '文案脚本导出')"
              >
                导出文案脚本
              </Button>
            </div>

            <div
              v-if="assetExportStatus"
              class="session-box"
              style="margin-top: 12px"
              data-testid="asset-export-status"
            >
              <template v-if="assetExportStatus.status === 'pending'">
                <p class="small muted">素材包正在后台生成，请稍候…</p>
              </template>
              <template v-else-if="assetExportStatus.status === 'failed'">
                <p class="small warn-text">素材包生成失败，请重试或联系管理员。</p>
              </template>
              <template v-else-if="assetExportStatus.status === 'completed'">
                <p class="small">素材包已生成（格式 {{ assetExportStatus.formats.join('/') }}）。</p>
                <a
                  v-if="assetExportStatus.download_url"
                  :href="assetExportStatus.download_url"
                  target="_blank"
                  rel="noopener"
                  class="link"
                  data-testid="download-asset-export-file"
                >
                  下载素材包
                </a>
                <p v-else class="small warn-text">文件已生成但下载地址缺失，请稍后重试导出。</p>
              </template>
            </div>
          </section>
        </aside>
      </div>

      <!-- 发布记录 -->
      <section class="panel mt" data-testid="publish-history">
        <div class="panel-head">
          <div>
            <h3>发布记录</h3>
            <div class="sub">
              按批次展开账号行；状态按平台证据派生（平台已接收 ≠ 已公开；结果待核实禁止重发）
            </div>
          </div>
          <div class="row">
            <span v-if="anyPartial" class="small muted">存在部分成功批次（平台已接收的账号不重发）</span>
            <Button
              variant="ghost"
              :loading="tasksQuery.isFetching.value"
              :disabled="!canPublish"
              :disabled-reason="canPublish ? undefined : '查看发布记录需要 publish 能力'"
              @click="tasksQuery.refetch()"
            >
              刷新
            </Button>
          </div>
        </div>

        <States v-if="!canPublish" kind="permission" title="看不到发布记录" description="DS-04 需要 publish 能力。" />
        <States v-else-if="tasksQuery.isPending.value" kind="loading" title="正在读取发布记录…" />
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
          description="提交后会在「发布记录」里按批次出现各账号目标。"
        />

        <template v-else>
          <div class="row" style="margin-bottom: 10px">
            <span class="small muted" data-testid="history-loaded">
              已加载 {{ loadedCount }} 条 · {{ historyGroups.length }} 个批次
              <template v-if="tasksQuery.hasNextPage.value">（分页未取完，总数未知）</template>
              <template v-else>（已全部加载）</template>
            </span>
          </div>

          <div
            v-for="group in historyGroups"
            :key="group.batchId"
            class="batch-group"
            data-testid="batch-group"
            :data-batch-id="group.batchId"
          >
            <div class="batch-head">
              <b>批次 {{ group.batchId }}</b>
              <span class="chip pending">{{ group.summary }}</span>
              <span v-if="isPartialSuccess(group.tasks)" class="chip bad">部分成功（已接收账号不重发）</span>
              <span class="small muted">{{ group.tasks.length }} 个账号目标</span>
            </div>
            <table>
              <thead>
                <tr>
                  <th>内容</th>
                  <th>平台 / 账号</th>
                  <th>状态</th>
                  <th>时间</th>
                  <th>说明</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="task in group.tasks" :key="task.publish_id" :data-publish-id="task.publish_id">
                  <td>
                    <span class="tname">{{ contentTitleOf(task) }}</span>
                    <span class="tmeta">#{{ task.publish_id }} · 成品 rev {{ task.artifact_revision }}</span>
                  </td>
                  <td class="nowrap">
                    {{ platformLabel(task.platform) }} · {{ accountLabelOf(task) }}
                  </td>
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
                      {{ action === 'view' ? '查看' : action === 'reconcile' ? '查单' : '重试此目标' }}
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
          </div>

          <div class="row" style="margin-top: 12px">
            <Button
              v-if="tasksQuery.hasNextPage.value"
              :loading="tasksQuery.isFetchingNextPage.value"
              @click="tasksQuery.fetchNextPage()"
            >
              加载更多
            </Button>
            <span v-else class="small muted">已到本列表末尾（已加载 {{ loadedCount }} 条）。</span>
          </div>
        </template>
      </section>
    </template>

    <!-- 最终确认（按账号列出平台/账号/版本与封面/完整文案/当地时区/执行方式/阻塞项） -->
    <PublishReviewDialog
      :open="reviewOpen"
      :items="reviewItems"
      :auto-count="autoCount"
      :export-count="exportCount"
      :blockers="submitBlockers"
      :submitting="reviewing"
      :submit-error="submitError"
      @update:open="reviewOpen = $event"
      @confirm="confirmSubmit"
    />

    <!-- 重试此目标（只含该目标 1 项；需显式勾选确认） -->
    <Dialog
      :open="retryTarget !== null"
      title="只重试这个目标？"
      @update:open="retryTarget = $event ? retryTarget : null"
    >
      <template v-if="retryTarget">
        <p>
          只重新提交<strong>这一个目标</strong>（不整批重发，已受理/已接收的目标不会再发一次）：
        </p>
        <ul class="confirm-list">
          <li>
            {{ platformLabel(retryTarget.platform) }} · {{ accountLabelOf(retryTarget) }} ·
            成品 {{ retryTarget.artifact_id }} rev {{ retryTarget.artifact_revision }}
          </li>
        </ul>
        <p class="small muted">
          新批次只含 1 项；结果仍以平台回执为准，入队不等于已发出。
        </p>
        <p class="warn">
          外发不可撤回：内容一旦发出，本系统无法从平台删除，只能到平台侧人工处理。
        </p>
        <label class="checkline">
          <input v-model="retryAck" type="checkbox" data-testid="retry-ack" />
          <span>我确认只重试这一条目标，明白外发后无法撤回</span>
        </label>
        <p v-if="retryError" class="warn" role="alert">{{ retryError }}</p>
      </template>
      <template #footer>
        <Button @click="retryTarget = null">取消</Button>
        <Button
          variant="danger"
          :loading="retrying"
          :disabled="!retryAck"
          :disabled-reason="retryAck ? undefined : '请先勾选确认项'"
          @click="confirmRetry"
        >
          确认重试此目标
        </Button>
      </template>
    </Dialog>

    <!-- 查看：run 真实状态 + 错误码 + 派生状态 -->
    <Dialog :open="viewTarget !== null" title="发布任务详情" @update:open="viewTarget = $event ? viewTarget : null">
      <template v-if="viewTarget">
        <dl class="kv">
          <div><dt>任务</dt><dd>{{ viewTarget.publish_id }}</dd></div>
          <div><dt>内容</dt><dd>{{ contentTitleOf(viewTarget) }}（#{{ viewTarget.content_id }}）</dd></div>
          <div><dt>平台 / 账号</dt><dd>{{ platformLabel(viewTarget.platform) }} · {{ accountLabelOf(viewTarget) }}</dd></div>
          <div v-if="viewTarget.target_key"><dt>目标键</dt><dd>{{ viewTarget.target_key }}</dd></div>
          <div><dt>任务状态</dt><dd>{{ taskStatusLabel(viewTarget.status) }}</dd></div>
          <div><dt>平台结果</dt><dd>{{ presentationOf(viewTarget).label }}</dd></div>
          <div v-if="viewTarget.outbound_state"><dt>外发结果</dt><dd>{{ outboundStateLabel(viewTarget.outbound_state) }}</dd></div>
          <div v-if="viewTarget.platform_state"><dt>公开状态</dt><dd>{{ platformStateLabel(viewTarget.platform_state) }}</dd></div>
          <div v-if="viewTarget.progress_stage"><dt>流程阶段</dt><dd>{{ progressStageLabel(viewTarget.progress_stage) }}</dd></div>
          <div v-if="viewTarget.next_action"><dt>下一步</dt><dd>{{ nextActionLabel(viewTarget.next_action) }}</dd></div>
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
                  ? errorCodeLabel(viewTarget.error_code ?? viewRun?.error_code)
                  : '—'
              }}
            </dd>
          </div>
          <div v-if="viewTarget.published_url">
            <dt>作品地址</dt>
            <dd>
              <a
                v-if="viewSafeUrl"
                :href="viewSafeUrl"
                target="_blank"
                rel="noopener noreferrer nofollow"
              >{{ viewTarget.published_url }}</a>
              <span v-else>{{ viewTarget.published_url }}（地址未通过安全校验，未渲染为链接）</span>
            </dd>
          </div>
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

    <!-- 转导出（DS-06）：返回短期只读手机会话，只展示到期时间，不展示/保存 token -->
    <Dialog
      :open="exportTarget !== null"
      title="转为手动导出？"
      @update:open="onExportDialogOpen"
    >
      <template v-if="exportTarget">
        <template v-if="!exportResult">
          <p>
            导出任务冻结的成品版本 rev {{ exportTarget.artifact_revision }}。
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
        </template>
        <template v-else>
          <p class="banner banner--ok">导出已登记，文件由资产模块生成（导出不等于平台已发布）。</p>
          <p class="small muted">{{ exportResult.note }}</p>
          <p class="small muted">
            格式：{{ exportResult.format || exportFormat }}；登记状态：{{ exportResult.status }}。
          </p>
          <div v-if="exportResult.session" class="session-box" data-testid="export-session">
            <p class="small" data-testid="export-session-expires" :data-expires-at="exportResult.session.expires_at">
              手机会话到期时间：{{ formatTime(exportResult.session.expires_at) }}
            </p>
            <p class="small" :class="exportExpired ? 'warn-text' : 'muted'">
              <template v-if="exportExpired">会话已过期，请重新获取（令牌只返回一次）</template>
              <template v-else>
                会话剩余 {{ formatCountdown(exportSessionRemaining) }}（共 {{ exportResult.session.ttl_seconds }} 秒）
              </template>
            </p>
            <p class="small muted">
              会话令牌只在本次响应返回一次，本页只在内存持有、不展示、不落本地存储。
            </p>
          </div>
          <div v-if="exportResult.record_id" class="session-box" data-testid="export-record-status">
            <template v-if="exportStatus === null">
              <p class="small muted">正在查询素材文件进度…</p>
            </template>
            <template v-else-if="exportStatus.status === 'pending'">
              <p class="small muted">素材文件生成中，请稍候…</p>
            </template>
            <template v-else-if="exportStatus.status === 'failed'">
              <p class="small warn-text">素材文件生成失败，请重试或联系管理员。</p>
            </template>
            <template v-else-if="exportStatus.status === 'completed'">
              <p class="small">素材文件已生成。</p>
              <a
                v-if="exportStatus.download_url"
                :href="exportStatus.download_url"
                target="_blank"
                rel="noopener"
                class="link"
                data-testid="download-export-file"
              >
                下载素材文件
              </a>
              <p v-else class="small warn-text">文件已生成但下载地址缺失，请稍后重新打开本弹窗查询。</p>
            </template>
          </div>
        </template>
      </template>
      <template #footer>
        <template v-if="exportResult">
          <Button variant="primary" @click="closeExportDialog">关闭</Button>
        </template>
        <template v-else>
          <Button @click="closeExportDialog">取消</Button>
          <Button variant="primary" :loading="exportBusy" @click="submitTaskExport">确认转导出</Button>
        </template>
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

<style scoped>
.plat-groups {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.plat-group {
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  padding: 8px 10px;
  background: var(--sr-color-surface);
}

.plat-group__head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.acct-list {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.acct-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 8px;
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
}

.acct-row.selected {
  border-color: var(--sr-color-primary);
  background: var(--sr-color-primary-weak);
}

.acct-row__check {
  margin-top: 3px;
}

.acct-avatar {
  width: 26px;
  height: 26px;
  flex: 0 0 26px;
  border-radius: 50%;
  color: #fff;
  font-size: 11px;
  font-weight: 800;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.acct-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.acct-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.batch-group {
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  padding: 10px;
  margin-bottom: 12px;
  background: var(--sr-color-surface);
}

.batch-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.target-tabs {
  margin-bottom: 12px;
}

.warn-text {
  color: var(--sr-color-danger);
  margin: 6px 0 0;
}

.confirm-list {
  margin: 6px 0 8px;
  padding-left: 18px;
  font-size: 12px;
}

.warn {
  margin: 10px 0 0;
  padding: 8px 10px;
  border: 1px solid var(--sr-color-warning-weak);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-warning-weak);
  color: var(--sr-color-warning);
  font-size: 12px;
  line-height: 1.6;
}

.session-box {
  margin: 8px 0;
  padding: 8px 10px;
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface-muted);
}

.session-box p {
  margin: 2px 0;
}

/* 对话框在 scoped 内：给嵌套的 .warn / .checkline / .small 补齐样式 */
:deep(.warn) {
  margin: 10px 0 0;
  padding: 8px 10px;
  border: 1px solid var(--sr-color-warning-weak);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-warning-weak);
  color: var(--sr-color-warning);
  font-size: 12px;
  line-height: 1.6;
}

:deep(.checkline) {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 10px;
  font-size: 12.5px;
}
</style>
