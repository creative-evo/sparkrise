/**
 * 发布中心多账号逐目标草稿（63 P-W1 / C2；纯状态 + 纯函数，可单测）。
 *
 * ## 为什么按 `pa_id` 而不是按平台
 *
 * 同平台可以绑定多个账号（例如两个抖音号）：每个账号各自选择成品版本、
 * 文案、封面、时间与执行方式，互不串写。`targetKey = pa_id` 同时作为
 * DS-03 的 `target_key`，跨重试稳定，响应可按 `target_key` 精确关联回账号行
 * （不按顺序猜，乱序/缺项都不会误配）。
 *
 * ## 为什么改动任一批准字段要重置确认 + 冻结
 *
 * 外发是不可撤回的外部副作用。「用户看到 A 版、点下去却发 B 版」是必须
 * 拦住的错误：任一字段变更 → 该目标 `confirmed` 被清除、整批 `batchFrozen`
 * 失效，必须重新核对。`approval_input_hash` 覆盖全部批准字段，并参与
 * `batch_input_hash`（与后端 `compute_batch_input_hash` 同规范）。
 *
 * ## 冻结快照（一次业务意图一个幂等键）
 *
 * `freezeBatch()` 生成 `batchId` / `commandId` / `idempotencyKey` /
 * `batchInputHash` / `targets`。提交超时后用户重试，只要草稿未变，
 * `freezeBatch()` 复用同一冻结快照（同一幂等键）——后端据此幂等重放，
 * 不会建出第二套发布任务。
 *
 * ## scope 切换
 *
 * 传入 `scope`（如 `context.scopeKey`）后，租户/库/账号/epoch 变化立即清空
 * 草稿、确认与冻结快照，避免把上一租户的文案/选定账号带到下一租户。
 */

import { computed, ref, watch } from 'vue'
import type { ComputedRef, Ref } from 'vue'

import { accountDeliveryMethod, accountSelectability } from '@/features/connect-platform/rules'
import type { DeliveryMethod } from '@/features/connect-platform/rules'
import { newBatchId } from '@/features/schedule-publish/rules'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import type {
  PlatformAccountView,
  PublishCaption,
  PublishTargetV2,
} from '@/shared/api/types'

import {
  approvalInputHashOf,
  computeBatchInputHash,
  scheduleToIsoInTz,
  targetKeyOf,
} from './rules'

/** 单次 DS-03 最多目标数（31：targets 1..20）。 */
export const MAX_TARGETS_PER_BATCH = 20

export interface CaptionDraft {
  title: string
  description: string
  tags: string
}

export interface TargetDraft {
  artifactId: string
  artifactRevision: string
  caption: CaptionDraft
  coverRef: string
  ratio: string
  /** 墙上时间（`datetime-local` 值，如 `2026-12-23T09:00`） */
  scheduleTime: string
  /** IANA 时区（默认取账号 timezone） */
  scheduleTz: string
  mode: 'now' | 'schedule'
  /** 发布可见性（空串=未选择；枚举见 `PLATFORM_VISIBILITY`） */
  visibility: string
  /** 平台特有发布字段（如 B站 `tid`、YouTube `category_id`） */
  platformOptions: Record<string, string>
}

export interface DraftPatch {
  artifactId?: string
  artifactRevision?: string
  caption?: Partial<CaptionDraft>
  coverRef?: string
  ratio?: string
  scheduleTime?: string
  scheduleTz?: string
  mode?: 'now' | 'schedule'
  visibility?: string
  platformOptions?: Record<string, string>
}

export interface FrozenBatch {
  batchId: string
  commandId: string
  /** DS-03 `Idempotency-Key`（与 commandId 同一值：一次意图一个键） */
  idempotencyKey: string
  /** 素材包导出登记（AS-28）的幂等键：与 DS-03 独立，导出重试不重建发布任务 */
  exportCommandId: string
  /** 对 `targets`（自动目标）复算的 `batch_input_hash` */
  batchInputHash: string
  /** 本次 DS-03 提交的自动目标（手机辅助 / 仅导出目标不入 DS-03） */
  targets: PublishTargetV2[]
  /** 需要准备素材包的目标数（手机辅助 / 仅导出） */
  exportCount: number
  frozenAt: string
}

export interface UsePublishDraftOptions {
  accounts: Ref<PlatformAccountView[]> | ComputedRef<PlatformAccountView[]>
  /** 当前 scope 标识（`context.scopeKey`）；变化即清空草稿/确认/冻结。 */
  scope?: () => unknown
  /** 各目标的阻塞项（无成片、定时非法等）；账号不可选由本组合式自己判。 */
  blockersOf?: (paId: string) => string[]
  /** 新勾选账号时的草稿默认值（当前成品版本、画幅等）。 */
  defaultDraft?: (account: PlatformAccountView) => Partial<TargetDraft>
  now?: () => number
}

/** 各账号默认草稿（新勾选时初始化）。 */
export function emptyDraft(
  account?: PlatformAccountView | null,
  defaults?: Partial<TargetDraft>,
): TargetDraft {
  const base: TargetDraft = {
    artifactId: '',
    artifactRevision: '',
    caption: { title: '', description: '', tags: '' },
    coverRef: '',
    ratio: '9:16',
    scheduleTime: '',
    scheduleTz: account?.timezone || 'Asia/Shanghai',
    mode: 'now',
    visibility: '',
    platformOptions: {},
  }
  if (!defaults) {
    return base
  }
  return {
    ...base,
    ...defaults,
    caption: { ...base.caption, ...(defaults.caption ?? {}) },
  }
}

/** 标签输入（逗号/空格分隔）→ 字符串数组。 */
export function parseTags(raw: string): string[] {
  return (raw ?? '')
    .split(/[,，\s]+/)
    .map((tag) => tag.trim())
    .filter((tag) => tag.length > 0)
}

function captionPayload(caption: CaptionDraft): PublishCaption {
  return {
    title: caption.title.trim() || null,
    description: caption.description.trim() || null,
    tags: parseTags(caption.tags),
  }
}

function artifactRefOf(draft: TargetDraft): string {
  const id = draft.artifactId.trim()
  if (!id) {
    return ''
  }
  const revision = draft.artifactRevision.trim() || '1'
  return `${id}:${revision}`
}

/** 排期墙上时间 → UTC ISO（无效/夏令时问题返回 null，由预检阻断）。 */
export function draftScheduleIso(draft: TargetDraft): string | null {
  if (draft.mode !== 'schedule') {
    return null
  }
  const result = scheduleToIsoInTz(draft.scheduleTime, draft.scheduleTz)
  return result.error ? null : result.iso
}

/**
 * 单目标草稿的批准指纹（`approval_input_hash`）。
 *
 * 覆盖目标键、产物版本（`artifact_ref`）、完整文案、封面、画幅、排期与
 * 时区；任何一项变化都会得到不同指纹。
 */
export function draftApprovalHash(paId: string, draft: TargetDraft): string {
  return approvalInputHashOf({
    targetKey: targetKeyOf(paId),
    artifactRef: artifactRefOf(draft),
    caption: captionPayload(draft.caption),
    coverRef: draft.coverRef.trim() || null,
    ratio: draft.ratio || '9:16',
    scheduleTime: draftScheduleIso(draft),
    scheduleTz: draft.scheduleTz || 'Asia/Shanghai',
    visibility: draft.visibility.trim() || null,
    platformOptions: draft.platformOptions ?? {},
  })
}

/** 单目标草稿 → 31 形状 `PublishTargetV2`（无成品版本返回 null）。 */
export function buildTarget(
  paId: string,
  draft: TargetDraft,
  account?: PlatformAccountView | null,
): PublishTargetV2 | null {
  const artifactRef = artifactRefOf(draft)
  if (!artifactRef) {
    return null
  }
  const scheduleTz = draft.scheduleTz || account?.timezone || 'Asia/Shanghai'
  const scheduleTime = draftScheduleIso({ ...draft, scheduleTz })
  const caption = captionPayload(draft.caption)
  const visibility = draft.visibility.trim() || null
  const platformOptions = draft.platformOptions ?? {}
  const platformOptionsPayload =
    Object.keys(platformOptions).length > 0 ? { ...platformOptions } : null
  return {
    target_key: targetKeyOf(paId),
    platform_account_id: paId,
    artifact_ref: artifactRef,
    caption,
    cover_ref: draft.coverRef.trim() || null,
    ratio: draft.ratio || '9:16',
    schedule_time: scheduleTime,
    schedule_tz: scheduleTz,
    visibility,
    platform_options: platformOptionsPayload,
    approval_input_hash: approvalInputHashOf({
      targetKey: targetKeyOf(paId),
      artifactRef,
      caption,
      coverRef: draft.coverRef.trim() || null,
      ratio: draft.ratio || '9:16',
      scheduleTime,
      scheduleTz,
      visibility,
      platformOptions,
    }),
  }
}

export interface DraftSnapshot {
  selectedPaIds: Iterable<string>
  drafts: Record<string, TargetDraft>
  accounts?: PlatformAccountView[]
}

/**
 * 选中目标的草稿集合 → 31 形状 `PublishTargetV2[]`。
 *
 * 顺序：账号列表顺序（若提供）优先，保证 `buildTargets` 幂等且稳定；
 * `target_key` 恒为 `pa_id`（`targetKeyOf`）。缺草稿/无成品版本的目标不会
 * 被静默混入（由调用方 `canReview` 判定「不得静默剔除」）。
 */
export function buildTargets(snapshot: DraftSnapshot): PublishTargetV2[] {
  const selected = Array.from(snapshot.selectedPaIds)
  const selectedSet = new Set(selected)
  const order: string[] = []
  if (snapshot.accounts) {
    for (const account of snapshot.accounts) {
      if (selectedSet.has(account.pa_id)) {
        order.push(account.pa_id)
      }
    }
  }
  for (const id of selected) {
    if (!order.includes(id)) {
      order.push(id)
    }
  }
  const out: PublishTargetV2[] = []
  for (const paId of order) {
    const draft = snapshot.drafts[paId]
    if (!draft) {
      continue
    }
    const account = snapshot.accounts?.find((item) => item.pa_id === paId) ?? null
    const target = buildTarget(paId, draft, account)
    if (target) {
      out.push(target)
    }
  }
  return out
}

/** 只含自动提交目标的 DS-03 请求目标；手机辅助/仅导出走素材包。 */
export function splitTargetsByMethod(
  targets: PublishTargetV2[],
  methodOf: (paId: string) => DeliveryMethod,
): { auto: PublishTargetV2[]; exportOnly: PublishTargetV2[] } {
  const auto: PublishTargetV2[] = []
  const exportOnly: PublishTargetV2[] = []
  for (const target of targets) {
    if (methodOf(target.platform_account_id) === 'auto') {
      auto.push(target)
    } else {
      exportOnly.push(target)
    }
  }
  return { auto, exportOnly }
}

export function usePublishDraft(options: UsePublishDraftOptions) {
  const selectedPaIds = ref<Set<string>>(new Set())
  const drafts = ref<Record<string, TargetDraft>>({})
  const confirmedKeys = ref<Set<string>>(new Set())
  const batchFrozen = ref<FrozenBatch | null>(null)
  const activePaId = ref('')

  const accountsList = computed<PlatformAccountView[]>(() => options.accounts.value ?? [])
  const accountById = computed(() => {
    const map = new Map<string, PlatformAccountView>()
    for (const account of accountsList.value) {
      map.set(account.pa_id, account)
    }
    return map
  })

  const selectedAccounts = computed<PlatformAccountView[]>(() =>
    accountsList.value.filter((account) => selectedPaIds.value.has(account.pa_id)),
  )
  const selectedCount = computed(() => selectedPaIds.value.size)
  const activeAccount = computed<PlatformAccountView | null>(
    () => accountById.value.get(activePaId.value) ?? selectedAccounts.value[0] ?? null,
  )
  const activeDraft = computed<TargetDraft>(() => {
    const id = activeAccount.value?.pa_id ?? ''
    return drafts.value[id] ?? emptyDraft(activeAccount.value)
  })

  function methodOf(paId: string): DeliveryMethod {
    const account = accountById.value.get(paId)
    return account ? accountDeliveryMethod(account) : 'export'
  }

  /** 某目标的全部阻塞项（账号不可选 + 外部注入的业务阻塞）。 */
  function blockersOf(paId: string): string[] {
    const out: string[] = []
    const account = accountById.value.get(paId)
    if (!account) {
      out.push('账号不在当前范围')
    } else {
      const state = accountSelectability(account)
      if (!state.selectable) {
        out.push(state.reason ?? '账号当前不可用')
      }
    }
    for (const item of options.blockersOf?.(paId) ?? []) {
      if (item && !out.includes(item)) {
        out.push(item)
      }
    }
    return out
  }

  const targets = computed<PublishTargetV2[]>(() =>
    buildTargets({
      selectedPaIds: selectedPaIds.value,
      drafts: drafts.value,
      accounts: accountsList.value,
    }),
  )

  const autoTargets = computed<PublishTargetV2[]>(
    () => splitTargetsByMethod(targets.value, methodOf).auto,
  )
  const exportTargets = computed<PublishTargetV2[]>(
    () => splitTargetsByMethod(targets.value, methodOf).exportOnly,
  )
  const autoCount = computed(() => autoTargets.value.length)
  const exportCount = computed(() => exportTargets.value.length)
  const batchInputHash = computed(() => computeBatchInputHash(autoTargets.value))

  const batchBlockers = computed<string[]>(() => {
    const out: string[] = []
    const count = selectedPaIds.value.size
    if (count === 0) {
      out.push('至少选择一个已授权账号')
    }
    if (count > MAX_TARGETS_PER_BATCH) {
      out.push(`单次最多 ${MAX_TARGETS_PER_BATCH} 个目标，当前已选 ${count} 个`)
    }
    for (const paId of selectedPaIds.value) {
      for (const blocker of blockersOf(paId)) {
        if (!out.includes(blocker)) {
          out.push(blocker)
        }
      }
    }
    if (count > 0 && targets.value.length !== count) {
      out.push('存在缺少成品版本的目标：请补全后再核对（不会静默剔除失效目标）')
    }
    return out
  })

  /** 能否打开最终确认（已选 ≥1、≤20、所有选中目标无阻塞）。 */
  const canReview = computed(
    () =>
      selectedPaIds.value.size >= 1 &&
      selectedPaIds.value.size <= MAX_TARGETS_PER_BATCH &&
      batchBlockers.value.length === 0 &&
      targets.value.length === selectedPaIds.value.size,
  )

  function isTargetConfirmed(paId: string): boolean {
    return confirmedKeys.value.has(paId)
  }

  /** 所有选中目标都已确认且无阻塞。 */
  const canConfirmBatch = computed(
    () =>
      canReview.value &&
      selectedPaIds.value.size > 0 &&
      Array.from(selectedPaIds.value).every((id) => confirmedKeys.value.has(id)),
  )

  function invalidateFreeze(): void {
    batchFrozen.value = null
  }

  function toggleAccount(paId: string): boolean {
    const account = accountById.value.get(paId)
    if (!account) {
      return false
    }
    if (selectedPaIds.value.has(paId)) {
      const next = new Set(selectedPaIds.value)
      next.delete(paId)
      selectedPaIds.value = next
      const nextDrafts = { ...drafts.value }
      delete nextDrafts[paId]
      drafts.value = nextDrafts
      const nextConfirmed = new Set(confirmedKeys.value)
      nextConfirmed.delete(paId)
      confirmedKeys.value = nextConfirmed
      if (activePaId.value === paId) {
        activePaId.value = Array.from(next)[0] ?? ''
      }
      invalidateFreeze()
      return true
    }
    if (!accountSelectability(account).selectable) {
      return false
    }
    if (selectedPaIds.value.size >= MAX_TARGETS_PER_BATCH) {
      return false
    }
    const next = new Set(selectedPaIds.value)
    next.add(paId)
    selectedPaIds.value = next
    drafts.value = {
      ...drafts.value,
      [paId]: emptyDraft(account, options.defaultDraft?.(account)),
    }
    activePaId.value = paId
    invalidateFreeze()
    return true
  }

  /** 全选/取消全选某平台下**全部可用账号**（按 pa_id，不按平台首个）。 */
  function selectAllOfPlatform(platform: string): void {
    const selectable = accountsList.value.filter(
      (account) => account.platform === platform && accountSelectability(account).selectable,
    )
    if (selectable.length === 0) {
      return
    }
    const allSelected = selectable.every((account) => selectedPaIds.value.has(account.pa_id))
    if (allSelected) {
      for (const account of selectable) {
        if (selectedPaIds.value.has(account.pa_id)) {
          toggleAccount(account.pa_id)
        }
      }
      return
    }
    for (const account of selectable) {
      if (selectedPaIds.value.has(account.pa_id)) {
        continue
      }
      if (selectedPaIds.value.size >= MAX_TARGETS_PER_BATCH) {
        break
      }
      toggleAccount(account.pa_id)
    }
  }

  function setActivePaId(paId: string): void {
    if (selectedPaIds.value.has(paId)) {
      activePaId.value = paId
    }
  }

  /**
   * 修改某账号的草稿。任一字段变化都会：
   * 1) 清除该目标 `confirmed`；2) 让整批冻结失效（必须重新核对）。
   * 无实际变化的 patch 不清确认（避免无意义抖动）。
   */
  function updateDraft(paId: string, patch: DraftPatch): boolean {
    const current = drafts.value[paId]
    if (!current) {
      return false
    }
    const next: TargetDraft = {
      ...current,
      ...patch,
      caption: { ...current.caption, ...(patch.caption ?? {}) },
    }
    if (JSON.stringify(next) === JSON.stringify(current)) {
      return false
    }
    drafts.value = { ...drafts.value, [paId]: next }
    const nextConfirmed = new Set(confirmedKeys.value)
    nextConfirmed.delete(paId)
    confirmedKeys.value = nextConfirmed
    invalidateFreeze()
    return true
  }

  function confirmTarget(paId: string): boolean {
    if (!selectedPaIds.value.has(paId)) {
      return false
    }
    if (blockersOf(paId).length > 0) {
      return false
    }
    const next = new Set(confirmedKeys.value)
    next.add(paId)
    confirmedKeys.value = next
    return true
  }

  function unconfirmTarget(paId: string): void {
    if (!confirmedKeys.value.has(paId)) {
      return
    }
    const next = new Set(confirmedKeys.value)
    next.delete(paId)
    confirmedKeys.value = next
  }

  /** 确认所有选中目标（任一有阻塞则整体不确认，不静默剔除）。 */
  function confirmAll(): boolean {
    if (!canReview.value) {
      return false
    }
    const next = new Set(confirmedKeys.value)
    for (const paId of selectedPaIds.value) {
      next.add(paId)
    }
    confirmedKeys.value = next
    return true
  }

  /**
   * 冻结整批：生成 `batchId` / `commandId` / `idempotencyKey` / `batchInputHash`。
   *
   * 若已有冻结快照且摘要/导出数一致（草稿未变），**复用同一快照**——超时
   * 重试沿用同一幂等键，后端幂等重放，不会重复建任务。
   * 有阻塞（未确认/无成品等）时返回 null，不产生可提交快照。
   */
  function freezeBatch(): FrozenBatch | null {
    if (!canReview.value) {
      return null
    }
    const count = selectedPaIds.value.size
    const all = buildTargets({
      selectedPaIds: selectedPaIds.value,
      drafts: drafts.value,
      accounts: accountsList.value,
    })
    if (all.length !== count) {
      return null
    }
    const { auto, exportOnly } = splitTargetsByMethod(all, methodOf)
    const hash = computeBatchInputHash(auto)
    const existing = batchFrozen.value
    if (
      existing &&
      existing.batchInputHash === hash &&
      existing.exportCount === exportOnly.length &&
      existing.targets.length === auto.length
    ) {
      return existing
    }
    const commandId = newIdempotencyKey()
    const frozen: FrozenBatch = {
      batchId: newBatchId(),
      commandId,
      idempotencyKey: commandId,
      exportCommandId: newIdempotencyKey(),
      batchInputHash: hash,
      targets: auto,
      exportCount: exportOnly.length,
      frozenAt: new Date(options.now?.() ?? Date.now()).toISOString(),
    }
    batchFrozen.value = frozen
    return frozen
  }

  /**
   * 提交成功（已拿到 202 受理回执）后：清除确认与冻结快照，保留选中的账号
   * 与草稿（本次受理结果仍挂在这些账号行上）；下一次提交必须重新核对确认。
   * 失败/超时**不调用**本函数——保留冻结快照以便同键重试。
   */
  function resetAfterSubmit(): void {
    confirmedKeys.value = new Set()
    batchFrozen.value = null
  }

  /** 清空全部草稿/选中/确认/冻结（切 scope 或切内容时用）。 */
  function reset(): void {
    selectedPaIds.value = new Set()
    drafts.value = {}
    confirmedKeys.value = new Set()
    batchFrozen.value = null
    activePaId.value = ''
  }

  if (options.scope) {
    watch(
      () => options.scope?.(),
      () => {
        reset()
      },
    )
  }

  // 账号刷新后剔除已不可发布/已不在范围的账号，避免用失效行提交
  watch(accountsList, (list) => {
    if (selectedPaIds.value.size === 0) {
      return
    }
    const invalid = new Set<string>()
    const usable = new Map(list.map((account) => [account.pa_id, account]))
    for (const paId of selectedPaIds.value) {
      const account = usable.get(paId)
      if (!account || !accountSelectability(account).selectable) {
        invalid.add(paId)
      }
    }
    if (invalid.size === 0) {
      return
    }
    const next = new Set(Array.from(selectedPaIds.value).filter((id) => !invalid.has(id)))
    selectedPaIds.value = next
    const nextDrafts = { ...drafts.value }
    for (const id of invalid) {
      delete nextDrafts[id]
    }
    drafts.value = nextDrafts
    confirmedKeys.value = new Set(Array.from(confirmedKeys.value).filter((id) => !invalid.has(id)))
    if (invalid.has(activePaId.value)) {
      activePaId.value = Array.from(next)[0] ?? ''
    }
    invalidateFreeze()
  })

  return {
    // state
    selectedPaIds,
    drafts,
    confirmedKeys,
    batchFrozen,
    activePaId,
    // derived
    accountsList,
    selectedAccounts,
    selectedCount,
    activeAccount,
    activeDraft,
    targets,
    autoTargets,
    exportTargets,
    autoCount,
    exportCount,
    batchInputHash,
    batchBlockers,
    canReview,
    canConfirmBatch,
    // actions
    methodOf,
    blockersOf,
    isTargetConfirmed,
    toggleAccount,
    selectAllOfPlatform,
    setActivePaId,
    updateDraft,
    confirmTarget,
    unconfirmTarget,
    confirmAll,
    freezeBatch,
    resetAfterSubmit,
    reset,
  }
}
