<script setup lang="ts">
/**
 * P-013 编辑页 —— 按原型 `docs/materials/SparkRise(2).html` 末尾覆盖后的
 * `renderEdit` / `renderEditAside`（`:1556` 起）整页重做。
 *
 * ## 区块顺序与文案照原型
 *
 * 1. pageHead：「内容自定义编辑」/ 副题 / 「返回生成」+「确认成品 · 状态已就绪」
 * 2. MVP 范围提示条（`.hint.p`）
 * 3. 左栏「预览与时间轴」：副题（当前版本/时长/画幅/已确认成品）+ chip
 *    「草稿自动保存」+ 预览块（无真实产物就空态）+ 三条轨道 + 刻度 + 四个按钮
 * 4. 右栏「编辑面板」：参数 / 字幕 / 版本 / 局部重生成 四个页签
 *
 * ## 四条不能让步的契约（原 `FE-05A` 已实现，这里重做后必须保留）
 *
 * 1. **GET 从不自动建版本**：进页面只 `GET /edit-versions?task_id=`；
 *    列表为空就显示「还没有编辑版本」+ 用户点击才 `POST`。理由不是洁癖：
 *    编辑页会反复重进/轮询，GET 顺手落一版会让版本号暴涨，
 *    `timeline_hash` 也会被「刚建的空版本」冲掉——用户看到内容莫名变空且无法解释。
 * 2. **409 不静默覆盖**：PATCH 带 `If-Match`；冲突只展示「此版本已被他人修改」
 *    + 「另存为新版本」/「载入服务端版本」两个显式动作，**绝不**拿最新
 *    revision 自动重发（那等于替用户覆盖别人的修改，且用户看不到被覆盖了什么）。
 * 3. **局部再生绑定父 revision**：报价那一刻的 revision 钉进
 *    `parent_edit_revision`；提交前若 revision 已变，直接拒绝并要求重新报价。
 * 4. **未配置定价不发供应商请求**：没有 `pricing_policy_id` / `quoted_points`
 *    时按钮禁用并写「该动作暂未开放（定价未配置）」。
 *
 * ## 「草稿自动保存」不是假承诺
 *
 * 原型在左栏写死了 chip「草稿自动保存」。为了不让它是假文案，这里**真的**
 * 做了自动保存：时间轴 / 字幕改动 1.2 秒无操作后自动 PATCH（带 `If-Match`，
 * 走同一条 CAS 通道，409 一样只展示不覆盖）。参数（音色/画面风格/镜头参数）
 * **不**参与自动保存——它们对应原型里那个显式的「保存并重新生成」按钮。
 *
 * ## `tracks` 为什么必须自己校验
 *
 * 后端 `edits.py` 的 `tracks` / `subtitles` 是 `list[Any]`，零 schema 校验：
 * 形状错了也照收，只是往库里写一个没人能解释的东西，等渲染时才炸。
 * 所以本页只用 `features/edit-version/timeline.ts` 的**严格模型**：
 * 解不出来就禁用所有写操作并展示原因，绝不把自由 JSON 塞进 `tracks`。
 *
 * ## 原型里对不上的按钮，怎么处理
 *
 * | 原型 | 后端 | 本页 |
 * | --- | --- | --- |
 * | `splitClip` / `reorderClip` / `addSubtitle` | 无原子接口，只有 PATCH 整体改 tracks | 真改**本地草稿**，并明写「保存时整份 tracks 一次 PATCH（整体替换轨道，不是服务端原子操作）」 |
 * | `replaceClip` | 无接口（替换要么走局部重生成，要么重跑任务） | 禁用 + 可见原因 |
 * | `compareVersion` | 无 compare 接口 | 用两次真实 GET 在**本地**比对，文案点明「本地比对」 |
 * | `saveParams`（保存并重新生成） | 只有 PATCH style_params，没有「按参数重生成」接口 | 真 PATCH 参数；重新渲染指向「确认成品」（说明写在按钮下方） |
 * | `regenVoice` / `replaceBgm`（PR-08） | 接口在，但 `points-pricing.v1` 里**没有** `video.audio_regen` | 先取报价，503 `E0011` 即显示「该动作暂未开放（定价未配置）」并禁用提交 |
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { CAPABILITY } from '@/shared/api/types'
import type {
  EditRunAccepted,
  EditVersionSummary,
  EditVersionView,
  GenerationTaskDetail,
  GenerationTaskSummary,
  PointsQuoteView,
  RunSnapshot,
} from '@/shared/api/types'
import {
  EDITOR_TABS,
  SHOT_PARAM_OPTIONS,
  STYLE_OPTIONS,
  STYLE_PARAM_KEYS,
  TRACK_KIND_LABEL,
  VOICE_OPTIONS,
  appendSubtitle,
  cloneTimeline,
  createEditVersion,
  describeTimelineDiff,
  editStatusLabel,
  formatDateTime,
  formatTimecode,
  getEditVersion,
  getRunSnapshot,
  isFinalConfirmed,
  listEditVersions,
  moveClipLater,
  parseSubtitles,
  parseTimeline,
  patchEditVersion,
  requestAudioGeneration,
  requestAudioRegenQuote,
  requestEditConfirmation,
  runStatusLabel,
  runTypeLabel,
  splitClip,
  timelineDuration,
  timelineStats,
  toSubtitlesPayload,
  toTracksPayload,
} from '@/features/edit-version'
import type {
  ClipRef,
  EditorTab,
  SubtitleCue,
  Timeline,
  TimelineClip,
  TimelineTrackKind,
} from '@/features/edit-version'
import { listRecentGenerationTasks } from '@/features/generation/api'
import { useRegenerateShot } from '@/features/regenerate-shot'
import States from '@/shared/ui/States/States.vue'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const context = useContextStore()
const queryClient = useQueryClient()

/** 所有编辑接口后端都要求 `content_edit`（`common/auth/capabilities.py`，不按角色名判断）。 */
const canEdit = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))

function firstQuery(value: unknown): string {
  const raw = Array.isArray(value) ? value[0] : value
  return typeof raw === 'string' ? raw.trim() : ''
}

const taskId = computed(() => firstQuery(route.query.task_id))
const editIdFromQuery = computed(() => firstQuery(route.query.edit_id))
const enabled = computed(() => Boolean(taskId.value) && session.authenticated && canEdit.value)

/**
 * 没带 `task_id` 时的入口。
 *
 * 原型 `renderEdit`（`SparkRise(2).html:1556-1571`）打开就是完整剪辑台，
 * 没有「先给我一个 task_id」的门禁；但编辑版本、时间轴、确认全按 `task_id`
 * 寻址（`production/api/routes/edits.py`），凭空造一个版本等于造假数据。
 * 所以这里照原型摆出剪辑台的空台子，并在上面给「选一个生成任务」的真实入口。
 */
const PICK_TASK_LIMIT = 10
/** 空台子里一句话说清为什么还不能编辑（禁用按钮的 `title` 与页签说明共用）。 */
const EMPTY_TASK_REASON = '先选定一个生成任务：编辑版本、时间轴与字幕都按 task_id 寻址'

const pickableEnabled = computed(
  () => !taskId.value && session.authenticated && canEdit.value,
)

const pickableTasksQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'production', 'edit-pick-tasks'),
  ),
  queryFn: ({ signal }) => listRecentGenerationTasks({ limit: PICK_TASK_LIMIT }, signal),
  enabled: pickableEnabled,
})

const pickableTasks = computed<GenerationTaskSummary[]>(
  () => pickableTasksQuery.data.value?.items ?? [],
)
const pickableError = computed<ApiError | null>(() => {
  const value = pickableTasksQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

function openEditForTask(id: string): void {
  void router.push({ name: 'edit', query: { task_id: id } })
}

function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    const where = error.httpStatus ? `HTTP ${error.httpStatus}${error.code ? ` / ${error.code}` : ''}` : ''
    return where ? `${error.message}（${where}）` : error.message
  }
  return '操作失败，请稍后重试'
}

/** 定价未配置（`E0011` / `POLICY_MISSING`）：唯一正确的落点文案。 */
const POLICY_MISSING_TEXT = '该动作暂未开放（定价未配置）'

function isPolicyMissing(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === 'E0011' || error.reason === 'POLICY_MISSING')
  )
}

// ---------------------------------------------------------------------------
// 读：任务 / 版本列表 / 当前版本
// ---------------------------------------------------------------------------

const taskQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'production', 'task', taskId.value || 'none'),
  ),
  queryFn: ({ signal }) =>
    api.get<GenerationTaskDetail>(`/api/v1/production/generation-tasks/${taskId.value}`, { signal }),
  enabled,
})

const versionsQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'production', 'edit-versions', taskId.value || 'none'),
  ),
  queryFn: ({ signal }) => listEditVersions(taskId.value, signal),
  enabled,
})

const versions = computed<EditVersionSummary[]>(() => versionsQuery.data.value ?? [])
const task = computed<GenerationTaskDetail | null>(() => taskQuery.data.value ?? null)

const selectedEditId = ref<string | null>(editIdFromQuery.value || null)

/**
 * 当前要看的版本：URL 给的 `edit_id` > 用户选的 > 列表里最新一版。
 *
 * 「没有 `edit_id` 就用最新一版」是**读**的选择，不是**写**的创建：
 * 列表为空时返回 null，页面渲染空态，用户点按钮才 POST。
 */
const effectiveEditId = computed<string | null>(() => {
  const chosen = selectedEditId.value
  if (chosen && versions.value.some((item) => item.edit_id === chosen)) {
    return chosen
  }
  // 深链 `?edit_id=` 指向的版本**必须优先于「最新一版」**：首屏加载时作用域
  // 解析（epoch 0→N）会清掉 `selectedEditId`，若这里直接退回最新版，用户从
  // 成品页点过来的 `edit_id` 会被静默换成另一版（还看得到，但看的是别的内容）。
  const fromUrl = editIdFromQuery.value
  if (fromUrl && (versions.value.length === 0 || versions.value.some((item) => item.edit_id === fromUrl))) {
    return fromUrl
  }
  return versions.value[0]?.edit_id ?? (fromUrl || null)
})

const editQueryKey = computed(() =>
  scopedQueryKey(context.scopeKey, 'production', 'edit-version', effectiveEditId.value ?? 'none'),
)

const editQuery = useQuery({
  queryKey: editQueryKey,
  queryFn: ({ signal }) => getEditVersion(effectiveEditId.value as string, signal),
  enabled: computed(() => Boolean(effectiveEditId.value) && enabled.value),
})

const view = computed<EditVersionView | null>(() => editQuery.data.value ?? null)
const showEmptyVersions = computed(
  () =>
    !versionsQuery.isPending.value &&
    !versionsQuery.error.value &&
    versions.value.length === 0 &&
    !editIdFromQuery.value,
)

// ---------------------------------------------------------------------------
// 草稿（严格模型；只在内存里）
// ---------------------------------------------------------------------------

const serverTimeline = ref<Timeline | null>(null)
const timelineErrors = ref<string[]>([])
const timelineWarnings = ref<string[]>([])
const subtitleWarnings = ref<string[]>([])

const draftTimeline = ref<Timeline | null>(null)
const draftCues = ref<SubtitleCue[]>([])
const draftStyle = ref({
  voice: '',
  visual_style: '',
  shot_param: '',
  bgm: '',
})
/** 服务端 `style_params` 原值：保存时只覆盖我们认识的那几个键，其余原样带回。 */
const serverStyle = ref<Record<string, unknown>>({})

const baselineAuto = ref('')
const baselineParams = ref('')
/** 刚被服务端接受的 `timeline_hash`：等于它就说明「返回的就是我上传的那份」，不重置草稿。 */
const appliedHash = ref<string | null>(null)

/** 409 冲突态。**必须在 `watch(view)` 之前声明**：`immediate` 的 watch 在 setup 期间会读它。 */
interface ConflictState {
  message: string
  traceId: string
  diff: string[]
  server: EditVersionView | null
}

const conflict = ref<ConflictState | null>(null)

/** 下拉选项的字符串视图（`VOICE_OPTIONS` 是字面量元组，`includes(string)` 会报类型错）。 */
const VOICE_LIST: readonly string[] = [...VOICE_OPTIONS]
const STYLE_LIST: readonly string[] = [...STYLE_OPTIONS]
const SHOT_PARAM_LIST: readonly string[] = [...SHOT_PARAM_OPTIONS]

function styleText(source: Record<string, unknown>, key: string): string {
  const raw = source[key]
  return typeof raw === 'string' ? raw : ''
}

function autoSignature(): string {
  return JSON.stringify([draftTimeline.value, draftCues.value])
}

function paramSignature(): string {
  return JSON.stringify(draftStyle.value)
}

const autoDirty = computed(
  () => Boolean(draftTimeline.value) && autoSignature() !== baselineAuto.value,
)
const paramsDirty = computed(() => paramSignature() !== baselineParams.value)
const dirty = computed(() => autoDirty.value || paramsDirty.value)

const draftStats = computed(() =>
  timelineStats(draftTimeline.value ?? { tracks: [] }),
)
const draftDuration = computed(() => timelineDuration(draftTimeline.value ?? { tracks: [] }))
/** 副题里的「30 秒」：优先真实时间轴长度，其次任务目标时长。 */
const headDuration = computed(() => {
  const own = draftDuration.value
  if (own > 0) {
    return Math.round(own)
  }
  return task.value?.target_duration ?? 0
})

const finalConfirmed = computed(() => isFinalConfirmed(view.value))

/** 原型「主字幕」= 预览叠字，即第 1 条字幕（与逐条列表的首行是同一字段）。 */
const mainSubtitle = computed<string>({
  get: () => draftCues.value[0]?.text ?? '',
  set: (value: string) => {
    const first = draftCues.value[0]
    if (first) {
      first.text = value
    }
  },
})

function loadDraft(source: EditVersionView): void {
  const parsed = parseTimeline(source.tracks)
  timelineErrors.value = parsed.ok ? [] : parsed.errors
  timelineWarnings.value = parsed.ok ? parsed.warnings : []
  serverTimeline.value = parsed.ok ? parsed.timeline : null
  draftTimeline.value = parsed.ok ? cloneTimeline(parsed.timeline) : null

  const subtitleParsed = parseSubtitles(
    source.subtitles,
    parsed.ok ? timelineDuration(parsed.timeline) : 0,
  )
  draftCues.value = subtitleParsed.ok ? subtitleParsed.cues : []
  subtitleWarnings.value = subtitleParsed.ok ? subtitleParsed.warnings : subtitleParsed.errors

  serverStyle.value = { ...source.style_params }
  draftStyle.value = {
    voice: source.voice ?? styleText(source.style_params, STYLE_PARAM_KEYS.voice),
    visual_style: styleText(source.style_params, STYLE_PARAM_KEYS.style),
    shot_param: styleText(source.style_params, STYLE_PARAM_KEYS.shot),
    bgm: source.bgm ?? styleText(source.style_params, STYLE_PARAM_KEYS.bgm),
  }

  appliedHash.value = source.timeline_hash
  baselineAuto.value = autoSignature()
  baselineParams.value = paramSignature()
}

// 服务端版本变了就重置草稿。**但「刚保存返回的同一份」不重置**：
// 否则自动保存成功后 PATCH 回来会把自己的草稿覆盖一次（光标跳位、输入被打断）。
watch(
  view,
  (next) => {
    if (!next) {
      return
    }
    if (next.timeline_hash && next.timeline_hash === appliedHash.value) {
      baselineAuto.value = autoSignature()
      baselineParams.value = paramSignature()
      return
    }
    if (!conflict.value) {
      loadDraft(next)
    }
  },
  { immediate: true },
)

// ---------------------------------------------------------------------------
// 写：PATCH（If-Match + 409 只展示）
// ---------------------------------------------------------------------------

const saving = ref(false)
const notice = ref<string | null>(null)
const writeError = ref<string | null>(null)
const saveErrors = ref<string[]>([])

/** 自动保存被 409/其它错误打断后停手：不在用户背后反复重试。 */
const autosaveStopped = ref(false)
const autosaveState = ref<'idle' | 'pending' | 'saving' | 'saved' | 'stopped'>('idle')

function stylePayload(): Record<string, unknown> {
  return {
    ...serverStyle.value,
    [STYLE_PARAM_KEYS.voice]: draftStyle.value.voice,
    [STYLE_PARAM_KEYS.style]: draftStyle.value.visual_style,
    [STYLE_PARAM_KEYS.shot]: draftStyle.value.shot_param,
    [STYLE_PARAM_KEYS.bgm]: draftStyle.value.bgm,
  }
}

function timelinePayload(): unknown[] | null {
  if (!draftTimeline.value) {
    return null
  }
  const check = parseTimeline(toTracksPayload(draftTimeline.value))
  if (!check.ok) {
    saveErrors.value = check.errors
    return null
  }
  return toTracksPayload(draftTimeline.value)
}

async function enterConflict(error: ApiError): Promise<void> {
  const current = view.value
  conflict.value = { message: error.message, traceId: error.traceId, diff: [], server: null }
  autosaveStopped.value = true
  autosaveState.value = 'stopped'
  if (!current) {
    return
  }
  try {
    const server = await getEditVersion(current.edit_id)
    const serverParsed = parseTimeline(server.tracks)
    const local = draftTimeline.value ?? { tracks: [] }
    conflict.value = {
      message: error.message,
      traceId: error.traceId,
      diff: describeTimelineDiff(local, serverParsed.ok ? serverParsed.timeline : { tracks: [] }),
      server,
    }
  } catch {
    // 拿不到服务端详情也要显示冲突本身；绝不把它变成成功
  }
}

async function patchNow(
  body: { tracks?: unknown[]; style_params?: Record<string, unknown>; subtitles?: unknown[] },
  okText: (updated: EditVersionView) => string,
): Promise<EditVersionView | null> {
  const current = view.value
  if (!current || saving.value) {
    return null
  }
  saving.value = true
  writeError.value = null
  try {
    const updated = await patchEditVersion(current.edit_id, body, current.revision)
    appliedHash.value = updated.timeline_hash
    if (body.tracks !== undefined) {
      baselineAuto.value = autoSignature()
      autosaveState.value = 'saved'
    }
    if (body.style_params !== undefined) {
      baselineParams.value = paramSignature()
    }
    queryClient.setQueryData(editQueryKey.value, updated)
    notice.value = okText(updated)
    await versionsQuery.refetch()
    return updated
  } catch (error) {
    if (error instanceof ApiError && error.httpStatus === 409) {
      await enterConflict(error)
    } else if (error instanceof ApiError && error.kind === 'abort') {
      // 切范围丢弃的旧响应：什么也不显示
    } else {
      writeError.value = describeError(error)
      autosaveStopped.value = true
      autosaveState.value = 'stopped'
    }
    return null
  } finally {
    saving.value = false
  }
}

// ---- 自动保存（时间轴 / 字幕）----

let autosaveTimer: ReturnType<typeof setTimeout> | null = null

function cancelAutosave(): void {
  if (autosaveTimer !== null) {
    clearTimeout(autosaveTimer)
    autosaveTimer = null
  }
}

function scheduleAutosave(): void {
  cancelAutosave()
  if (!autoDirty.value || autosaveStopped.value || conflict.value || !canEdit.value) {
    if (!autoDirty.value && autosaveState.value === 'pending') {
      autosaveState.value = 'idle'
    }
    return
  }
  autosaveState.value = 'pending'
  autosaveTimer = setTimeout(() => {
    void runAutosave()
  }, 1200)
}

async function runAutosave(): Promise<void> {
  const tracks = timelinePayload()
  if (!tracks || !autoDirty.value) {
    return
  }
  const subtitles = toSubtitlesPayload(draftCues.value)
  autosaveState.value = 'saving'
  await patchNow({ tracks, subtitles }, (updated) => `草稿已自动保存（v${updated.version_no} · revision ${updated.revision}）`)
}

watch([autoDirty, () => view.value?.revision], scheduleAutosave)

// ---- 显式保存：字幕 ----

async function saveSubtitles(): Promise<void> {
  const tracks = timelinePayload()
  if (!tracks) {
    return
  }
  saveErrors.value = []
  await patchNow(
    { tracks, subtitles: toSubtitlesPayload(draftCues.value) },
    (updated) => `字幕已保存（v${updated.version_no} · revision ${updated.revision}）`,
  )
}

// ---- 显式保存：参数（保存并重新生成）----

const paramsSavedHint = ref<string | null>(null)

async function saveParams(): Promise<void> {
  paramsSavedHint.value = null
  const updated = await patchNow(
    { style_params: stylePayload() },
    (item) => `参数已保存（v${item.version_no} · revision ${item.revision}）`,
  )
  if (updated) {
    paramsSavedHint.value = `参数已写入服务端。重新渲染请点右上「确认成品 · 状态已就绪」——服务端没有「按参数重生成」接口，渲染只能在确认动作里发生。`
  }
}

// ---- 冲突出口 ----

const savingAsNew = ref(false)

async function saveAsNewVersion(): Promise<void> {
  const current = view.value
  const tracks = timelinePayload()
  if (!current || !tracks || savingAsNew.value) {
    return
  }
  savingAsNew.value = true
  writeError.value = null
  try {
    const created = await createEditVersion(
      {
        task_id: current.task_id,
        parent_edit_id: current.edit_id,
        tracks,
        style_params: stylePayload(),
        subtitles: toSubtitlesPayload(draftCues.value),
        voice: current.voice,
        bgm: current.bgm,
        edited_script: current.edited_script,
      },
      newIdempotencyKey(),
    )
    conflict.value = null
    autosaveStopped.value = false
    autosaveState.value = 'idle'
    selectedEditId.value = created.edit_id
    await versionsQuery.refetch()
    loadDraft(created)
    queryClient.setQueryData(editQueryKey.value, created)
    notice.value = `已另存为 v${created.version_no}（基于 v${current.version_no} 的本地修改）`
  } catch (error) {
    writeError.value = describeError(error)
  } finally {
    savingAsNew.value = false
  }
}

function loadServerVersion(): void {
  const server = conflict.value?.server
  conflict.value = null
  autosaveStopped.value = false
  autosaveState.value = 'idle'
  if (server) {
    loadDraft(server)
    queryClient.setQueryData(editQueryKey.value, server)
    notice.value = `已载入服务端 v${server.version_no}（revision ${server.revision}）`
  } else {
    void editQuery.refetch()
  }
}

// ---------------------------------------------------------------------------
// 建版本（只在用户点击时）
// ---------------------------------------------------------------------------

const creating = ref(false)
const createError = ref<string | null>(null)

async function createFirstVersion(): Promise<void> {
  if (creating.value || !taskId.value) {
    return
  }
  creating.value = true
  createError.value = null
  try {
    const created = await createEditVersion({ task_id: taskId.value }, newIdempotencyKey())
    selectedEditId.value = created.edit_id
    await versionsQuery.refetch()
    loadDraft(created)
    queryClient.setQueryData(editQueryKey.value, created)
    notice.value = `已创建 v${created.version_no}（草稿）`
  } catch (error) {
    createError.value = describeError(error)
  } finally {
    creating.value = false
  }
}

// ---------------------------------------------------------------------------
// 时间轴交互
// ---------------------------------------------------------------------------

interface LaneClip {
  ref: ClipRef
  clip: TimelineClip
}

interface Lane {
  kind: TimelineTrackKind
  label: string
  clips: LaneClip[]
}

const lanes = computed<Lane[]>(() => {
  const base: Lane[] = [
    { kind: 'video', label: TRACK_KIND_LABEL.video, clips: [] },
    { kind: 'subtitle', label: TRACK_KIND_LABEL.subtitle, clips: [] },
    { kind: 'audio', label: TRACK_KIND_LABEL.audio, clips: [] },
  ]
  const timeline = draftTimeline.value
  if (!timeline) {
    return base
  }
  timeline.tracks.forEach((track, trackIndex) => {
    const lane = base.find((item) => item.kind === track.kind)
    if (!lane) {
      return
    }
    track.clips.forEach((clip, clipIndex) => {
      lane.clips.push({ ref: { trackIndex, clipIndex }, clip })
    })
  })
  return base
})

const selectedClip = ref<ClipRef | null>(null)

const selectedClipView = computed<TimelineClip | null>(() => {
  const target = selectedClip.value
  if (!target || !draftTimeline.value) {
    return null
  }
  return draftTimeline.value.tracks[target.trackIndex]?.clips[target.clipIndex] ?? null
})

function isSelected(ref0: ClipRef): boolean {
  return selectedClip.value?.trackIndex === ref0.trackIndex && selectedClip.value?.clipIndex === ref0.clipIndex
}

/** 刻度：每 8 秒一格，最后一格钉在总时长（30 秒 → 00:00/00:08/00:16/00:24/00:30）。 */
const rulerTicks = computed(() => {
  const total = headDuration.value
  if (total <= 0) {
    return [0]
  }
  const ticks: number[] = []
  for (let at = 0; at < total; at += 8) {
    ticks.push(at)
  }
  ticks.push(total)
  return ticks
})

const timelineLockedReason = computed(() => {
  if (!canEdit.value) return '当前角色没有内容编辑能力'
  if (!view.value) return '尚未选择编辑版本'
  if (!draftTimeline.value) return '该版本的轨道形状无法识别，写操作已禁用'
  return undefined
})

function selectClip(ref0: ClipRef): void {
  selectedClip.value = ref0
  const clip = draftTimeline.value?.tracks[ref0.trackIndex]?.clips[ref0.clipIndex]
  if (clip?.shot_id) {
    regen.shotId.value = clip.shot_id
  }
}

const splitBlockedReason = computed(() => {
  if (timelineLockedReason.value) return timelineLockedReason.value
  if (!selectedClipView.value) return '先在视频轨上选中一个片段'
  return undefined
})

function doSplit(): void {
  if (splitBlockedReason.value || !draftTimeline.value || !selectedClip.value) {
    return
  }
  const next = splitClip(draftTimeline.value, selectedClip.value)
  if (!next) {
    saveErrors.value = ['该片段太短，无法从中间裁剪']
    return
  }
  draftTimeline.value = next
  selectedClip.value = null
  saveErrors.value = []
  notice.value = '已在本地草稿里裁剪片段；保存时整份时间轴一次 PATCH（整体替换轨道，不是服务端原子操作）'
}

const moveBlockedReason = computed(() => {
  if (timelineLockedReason.value) return timelineLockedReason.value
  const target = selectedClip.value
  if (!target || !draftTimeline.value) return '先在视频轨上选中一个片段'
  const clips = draftTimeline.value.tracks[target.trackIndex]?.clips ?? []
  if (target.clipIndex >= clips.length - 1) return '它已经是该轨道最后一个片段'
  return undefined
})

function doMove(): void {
  if (moveBlockedReason.value || !draftTimeline.value || !selectedClip.value) {
    return
  }
  const next = moveClipLater(draftTimeline.value, selectedClip.value)
  if (!next) {
    return
  }
  draftTimeline.value = next
  selectedClip.value = null
  notice.value = '已调整顺序（本地草稿）；保存时整份时间轴一次 PATCH（整体替换轨道）'
}

const addSubtitleBlockedReason = computed(() => timelineLockedReason.value)

function doAddSubtitle(): void {
  if (addSubtitleBlockedReason.value) {
    return
  }
  draftCues.value = appendSubtitle(draftCues.value, draftDuration.value)
  editorTab.value = 'subtitle'
  notice.value = '已加一条空字幕（起止时间接在最后一条之后），填完内容会自动保存'
}

/**
 * 音频轨上要单独画的真实片段。
 *
 * `lane` 里已经包含设置摘要（配音 / BGM 两枚 chip），如果真实片段的名字也以
 * 「配音」「BGM」开头，两处就会显示同一件事（改完音色后还会显示新旧两版）。
 * 这类只保留摘要 chip；其它名字（「旁白音轨」之类）照常显示，不吞数据。
 */
function audioTrackClips(lane: Lane): LaneClip[] {
  return lane.clips.filter((item) => !/^(配音|BGM)/.test(item.clip.label))
}

/** 原型 `replaceClip`：后端没有「替换素材」原子接口。 */
const REPLACE_CLIP_REASON =
  '服务端没有「替换素材」原子接口：换素材必须走右栏「局部重生成」（新子 run，失败保旧画面）或重跑生成任务'

// ---------------------------------------------------------------------------
// 版本切换 / 对比 / 另存
// ---------------------------------------------------------------------------

function selectVersion(editId: string): void {
  if (editId === effectiveEditId.value) {
    return
  }
  if (dirty.value && !window.confirm('有未保存的改动，切换版本会丢弃它。继续吗？')) {
    return
  }
  cancelAutosave()
  selectedClip.value = null
  conflict.value = null
  autosaveStopped.value = false
  autosaveState.value = 'idle'
  selectedEditId.value = editId
}

const compareTargetId = ref<string>('')
const compareLines = ref<string[] | null>(null)
const comparing = ref(false)

const otherVersions = computed(() =>
  versions.value.filter((item) => item.edit_id !== effectiveEditId.value),
)

async function compareVersion(): Promise<void> {
  const current = view.value
  const other = compareTargetId.value
  if (!current || !other || comparing.value) {
    return
  }
  comparing.value = true
  compareLines.value = null
  writeError.value = null
  try {
    const otherView = await getEditVersion(other)
    const otherParsed = parseTimeline(otherView.tracks)
    if (!otherParsed.ok) {
      compareLines.value = [`另一个版本的轨道无法识别：${otherParsed.errors.join('；')}`]
      return
    }
    compareLines.value = describeTimelineDiff(
      draftTimeline.value ?? { tracks: [] },
      otherParsed.timeline,
    )
  } catch (error) {
    writeError.value = describeError(error)
  } finally {
    comparing.value = false
  }
}

const savingNew = ref(false)

async function saveAsNewVersionButton(): Promise<void> {
  const current = view.value
  const tracks = timelinePayload()
  if (!current || !tracks || savingNew.value) {
    return
  }
  savingNew.value = true
  writeError.value = null
  try {
    const created = await createEditVersion(
      {
        task_id: current.task_id,
        parent_edit_id: current.edit_id,
        tracks,
        style_params: stylePayload(),
        subtitles: toSubtitlesPayload(draftCues.value),
        voice: current.voice,
        bgm: current.bgm,
        edited_script: current.edited_script,
      },
      newIdempotencyKey(),
    )
    selectedEditId.value = created.edit_id
    await versionsQuery.refetch()
    loadDraft(created)
    queryClient.setQueryData(editQueryKey.value, created)
    notice.value = `已保存为新版本 v${created.version_no}（父版本 v${current.version_no}）`
  } catch (error) {
    writeError.value = describeError(error)
  } finally {
    savingNew.value = false
  }
}

// ---------------------------------------------------------------------------
// 确认成品（PR-06）
// ---------------------------------------------------------------------------

const confirmOpen = ref(false)
const confirming = ref(false)
const confirmError = ref<string | null>(null)
const confirmResult = ref<EditRunAccepted | null>(null)
const confirmRun = ref<RunSnapshot | null>(null)
const confirmKey = ref<string | null>(null)

/**
 * 「去分发 →」的跳转目标。
 *
 * 有真实 `content_id`（`GenerationTaskDetail.content_id`，必填字段）就带上，
 * 分发页据此**直接选中这一条**；取不到就不拼 query —— 拼出
 * `?content_id=undefined` 会让分发页收到字符串 `"undefined"` 并提示「该内容不在
 * 列表中」，那是一个由前端造出来的假错误。
 */
const publishTarget = computed(() => {
  const contentId = task.value?.content_id?.trim()
  return contentId ? { path: '/publish', query: { content_id: contentId } } : '/publish'
})

const confirmBlockedReason = computed(() => {
  if (!canEdit.value) return '当前角色没有内容编辑能力'
  if (!view.value) return '尚未选择编辑版本'
  if (!view.value.timeline_hash) return '该版本还没有时间轴指纹'
  if (dirty.value) return '有未保存的改动：自动保存完成后再确认（确认的必须是你看到的那份内容）'
  if (!['editing', 'rendering'].includes(view.value.status)) {
    return `当前状态是「${editStatusLabel(view.value.status)}」，不能再次确认`
  }
  return undefined
})

function openConfirm(): void {
  if (confirmBlockedReason.value) {
    return
  }
  confirmError.value = null
  confirmKey.value = newIdempotencyKey()
  confirmOpen.value = true
}

async function submitConfirm(): Promise<void> {
  const current = view.value
  const key = confirmKey.value
  if (!current || !key || !current.timeline_hash || confirming.value) {
    return
  }
  confirming.value = true
  confirmError.value = null
  try {
    const result = await requestEditConfirmation(
      current.edit_id,
      { input_hash: current.timeline_hash },
      current.revision,
      key,
    )
    confirmResult.value = result
    confirmRun.value = null
    confirmOpen.value = false
    confirmKey.value = null
    notice.value = result.note
    await Promise.all([editQuery.refetch(), versionsQuery.refetch()])
    await refreshRun('confirm')
  } catch (error) {
    confirmError.value = describeError(error)
  } finally {
    confirming.value = false
  }
}

// ---------------------------------------------------------------------------
// run 观测（202 之后只能问 run）
// ---------------------------------------------------------------------------

const runError = ref<string | null>(null)

async function fetchRun(
  accepted: EditRunAccepted | null,
  runId: string | null,
): Promise<RunSnapshot | null> {
  const id = accepted?.run_id ?? runId
  if (!id) {
    return null
  }
  try {
    return await getRunSnapshot(id, accepted?.status_url ?? null)
  } catch (error) {
    runError.value = describeError(error)
    return null
  }
}

async function refreshRun(kind: 'confirm' | 'shot' | 'audio'): Promise<void> {
  runError.value = null
  if (kind === 'confirm' && confirmResult.value) {
    confirmRun.value = await fetchRun(confirmResult.value, null)
  } else if (kind === 'shot' && regenAccepted.value) {
    shotRun.value = await fetchRun(regenAccepted.value, null)
  } else if (kind === 'audio' && audioAccepted.value) {
    audioRun.value = await fetchRun(audioAccepted.value, null)
  }
}

// ---------------------------------------------------------------------------
// 局部重生成（PR-07，父 revision 绑定）
// ---------------------------------------------------------------------------

const regen = useRegenerateShot({
  editId: () => view.value?.edit_id ?? null,
  revision: () => view.value?.revision ?? null,
})

const {
  shotId: regenShotId,
  regenPrompt: regenPromptText,
  quote: regenQuote,
  boundRevision: regenBoundRevision,
  phase: regenPhase,
  error: regenError,
  failure: regenFailure,
  accepted: regenAccepted,
  canSubmit: regenCanSubmit,
  submitBlockedReason: regenBlockedReason,
  policyMissing: regenPolicyMissing,
  requestQuote: regenRequestQuote,
  submit: regenSubmit,
  reset: regenReset,
} = regen

const shotRun = ref<RunSnapshot | null>(null)

const shotOptions = computed(() => {
  const timeline = draftTimeline.value
  if (!timeline) {
    return []
  }
  return timeline.tracks
    .filter((track) => track.kind === 'video')
    .flatMap((track) => track.clips)
})

const regenTargetBlocked = computed(() => {
  if (timelineLockedReason.value) return timelineLockedReason.value
  if (shotOptions.value.length === 0) return '这个版本还没有镜头片段，先裁剪/导入素材'
  return undefined
})

function shotKeyOf(clip: TimelineClip): string {
  return clip.shot_id ?? clip.clip_id
}

async function submitShotRegen(): Promise<void> {
  await regenSubmit()
  if (regenAccepted.value) {
    await refreshRun('shot')
  }
}

// ---------------------------------------------------------------------------
// 音频重生成（PR-08，voice / bgm）
// ---------------------------------------------------------------------------

const audioQuote = ref<PointsQuoteView | null>(null)
/** 报价属于哪个 `kind`：换 kind 就要重新问价（`parameters.kind` 进签名）。 */
const audioQuoteKind = ref<'voice' | 'bgm' | null>(null)
const audioBoundRevision = ref<number | null>(null)
const audioProbing = ref(false)
const audioSubmitting = ref(false)
const audioPolicyMissing = ref(false)
const audioPolicyDetail = ref<string | null>(null)
const audioError = ref<string | null>(null)
const audioAccepted = ref<EditRunAccepted | null>(null)
const audioRun = ref<RunSnapshot | null>(null)

const audioQuoteText = computed(() =>
  audioQuote.value ? `报价 ${audioQuote.value.cost_points} 点` : '',
)

const audioBlockedReason = computed(() => {
  if (!canEdit.value) return '当前角色没有内容编辑能力'
  if (!view.value) return '尚未选择编辑版本'
  if (audioPolicyMissing.value) return POLICY_MISSING_TEXT
  if (audioProbing.value) return '正在取报价…'
  if (!audioQuote.value) return '尚未取得报价：第一次点击先取报价，确认点数后再点一次提交'
  if (audioBoundRevision.value !== view.value.revision) {
    return '父版本在报价后已变化，请重新取报价（不会自动绑到新版本）'
  }
  if (audioSubmitting.value) return '正在提交…'
  return undefined
})

const audioCanSubmit = computed(() => audioBlockedReason.value === undefined)

/**
 * 取报价。**不消耗点数、不发供应商请求**；动作没配价就 503 `E0011`，
 * 此时把按钮钉死并写「该动作暂未开放（定价未配置）」。
 */
async function requestAudioQuote(kind: 'voice' | 'bgm'): Promise<void> {
  const current = view.value
  if (!current || audioProbing.value || audioSubmitting.value) {
    return
  }
  if (
    audioQuote.value &&
    audioQuoteKind.value === kind &&
    audioBoundRevision.value === current.revision
  ) {
    return
  }
  audioProbing.value = true
  audioError.value = null
  try {
    const voiceTag = kind === 'voice' ? draftStyle.value.voice : draftStyle.value.bgm
    const quote = await requestAudioRegenQuote(
      `${current.edit_id}:${current.revision}:${kind}:${voiceTag}`,
      kind,
    )
    if (!quote.pricing_policy_id || quote.cost_points <= 0) {
      audioPolicyMissing.value = true
      audioPolicyDetail.value = '服务端返回的报价没有定价策略或点数为 0'
      return
    }
    audioQuote.value = quote
    audioQuoteKind.value = kind
    audioBoundRevision.value = current.revision
  } catch (error) {
    if (isPolicyMissing(error)) {
      audioPolicyMissing.value = true
      const apiError = error as ApiError
      audioPolicyDetail.value = `报价接口返回 HTTP ${apiError.httpStatus || '—'} / ${apiError.code}（reason=${apiError.reason ?? '—'}）：${apiError.developerMessage || '动作未配置定价'}`
      return
    }
    if (error instanceof ApiError && error.kind === 'abort') {
      return
    }
    audioError.value = describeError(error)
  } finally {
    audioProbing.value = false
  }
}

/**
 * 音频按钮是**两阶段**的（原型只有一个「重新生成配音」按钮，但 `PR-08`
 * 要求先报价再提交）：第一次点击取报价并展示点数，第二次点击才提交。
 * 定价未配置时按钮直接禁用，不再发第二次请求。
 */
async function onAudioPrimary(kind: 'voice' | 'bgm'): Promise<void> {
  if (audioPolicyMissing.value) {
    return
  }
  const current = view.value
  if (!current) {
    return
  }
  const quoteReady =
    audioQuote.value !== null &&
    audioQuoteKind.value === kind &&
    audioBoundRevision.value === current.revision
  if (!quoteReady) {
    await requestAudioQuote(kind)
    return
  }
  await submitAudio(kind)
}

const audioPrimaryLabel = computed(() => {
  if (audioSubmitting.value) return '提交中…'
  if (audioProbing.value) return '取报价中…'
  if (audioQuote.value && audioQuoteKind.value === 'voice') return '确认提交重生成'
  return '重新生成配音'
})

const audioPrimaryDisabled = computed(
  () =>
    !canEdit.value ||
    !view.value ||
    audioPolicyMissing.value ||
    audioProbing.value ||
    audioSubmitting.value,
)

async function submitAudio(kind: 'voice' | 'bgm'): Promise<void> {
  const current = view.value
  const quote = audioQuote.value
  if (!current || !quote || !audioCanSubmit.value) {
    return
  }
  audioSubmitting.value = true
  audioError.value = null
  try {
    audioAccepted.value = await requestAudioGeneration(
      current.edit_id,
      {
        kind,
        expected_revision: audioBoundRevision.value ?? current.revision,
        voice: kind === 'voice' ? draftStyle.value.voice : current.voice,
        bgm: kind === 'bgm' ? draftStyle.value.bgm : current.bgm,
        pricing_policy_id: quote.pricing_policy_id,
        quoted_points: quote.cost_points,
      },
      newIdempotencyKey(),
    )
    notice.value = audioAccepted.value.note
    await refreshRun('audio')
  } catch (error) {
    audioError.value = describeError(error)
  } finally {
    audioSubmitting.value = false
  }
}

/** 换音色/换 BGM 后旧报价作废（`input_hash` 变了）。 */
watch(
  () => [draftStyle.value.voice, draftStyle.value.bgm],
  () => {
    audioQuote.value = null
    audioQuoteKind.value = null
    audioBoundRevision.value = null
  },
)

// ---------------------------------------------------------------------------
// 页签
// ---------------------------------------------------------------------------

const editorTab = ref<EditorTab>('params')

// 原型的「逐条字幕」需要能点某一条跳过去
function focusCue(): void {
  editorTab.value = 'subtitle'
}

// ---------------------------------------------------------------------------
// 脏守卫 / 范围切换
// ---------------------------------------------------------------------------

const DIRTY_KEY = '编辑草稿（未保存）'

onBeforeRouteLeave(() => {
  if (!dirty.value) {
    return true
  }
  return window.confirm('有未保存的改动，离开本页会丢弃它。继续吗？')
})

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (dirty.value) {
    event.preventDefault()
  }
}

onMounted(() => {
  context.registerDirty(DIRTY_KEY, () => dirty.value)
  window.addEventListener('beforeunload', onBeforeUnload)
})

onBeforeUnmount(() => {
  cancelAutosave()
  context.unregisterDirty(DIRTY_KEY)
  window.removeEventListener('beforeunload', onBeforeUnload)
})

watch(
  () => context.epoch,
  () => {
    cancelAutosave()
    selectedClip.value = null
    selectedEditId.value = null
    conflict.value = null
    confirmOpen.value = false
    compareLines.value = null
    regen.reset()
  },
)

// ---------------------------------------------------------------------------
// 错误对象（模板里用）
// ---------------------------------------------------------------------------

function asApiError(value: unknown): ApiError | null {
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
}

const taskError = computed(() => asApiError(taskQuery.error.value))
const versionsError = computed(() => asApiError(versionsQuery.error.value))
const editError = computed(() => asApiError(editQuery.error.value))
/**
 * 首屏加载只看任务与版本列表。
 *
 * **不能把 `editQuery.isPending` 算进来**：`effectiveEditId` 为空时该查询是
 * disabled，而 vue-query 对 disabled 查询的 `isPending` 恒为 `true`——算进来
 * 就会让「还没有版本」的空态永远停在「加载中」，按钮也点不到。
 */
const loading = computed(() => taskQuery.isPending.value || versionsQuery.isPending.value)
const editLoading = computed(() => Boolean(effectiveEditId.value) && editQuery.isPending.value)
</script>

<template>
  <div class="sr-edit">
    <!-- 1. pageHead -->
    <header class="page-head">
      <div>
        <h1 class="page-title">内容自定义编辑</h1>
        <div class="page-sub">局部修改，不必整条重做；支持时间轴、字幕、配音与版本对比</div>
      </div>
      <div class="page-actions">
        <RouterLink class="btn-ghost" to="/generate">返回生成</RouterLink>
        <!--
          剪辑 → 分发是主流程的下一站，但原型 pageHead 只有两个按钮，所以这里
          **只在成品已确认后**出现：未确认时不显示，避免让人以为没确认也能发。
          `finalConfirmed` 读的是服务端状态（不是本地一次性的成功回调），
          刷新/重进已确认的版本也照样有入口。
        -->
        <RouterLink
          v-if="finalConfirmed"
          class="btn-ghost"
          :to="publishTarget"
          :title="
            task?.content_id
              ? '成品已确认，去分发页会直接选中这一条内容'
              : '成品已确认，但取不到内容项 id：去分发页需手动选择内容'
          "
        >
          去分发 →
        </RouterLink>
        <button
          type="button"
          class="btn-primary"
          :disabled="Boolean(confirmBlockedReason) || confirming"
          :title="
            confirmBlockedReason ??
            (finalConfirmed
              ? '成品已确认；再次点击会按当前 revision 重新登记渲染 run'
              : '按当前 revision 与时间轴指纹登记渲染 run')
          "
          @click="openConfirm"
        >
          {{ finalConfirmed ? '成品已就绪' : '确认成品 · 状态已就绪' }}
        </button>
      </div>
    </header>

    <!-- 2. MVP 范围 -->
    <div class="hint p">
      MVP 范围：基础时间轴编辑 + 字幕修改；局部重生成与完整剪辑台为 V1.0 能力，当前保留入口演示。
    </div>

    <!-- 3. 没带 task_id：不拿报错框把人挡在门外。
         原型 `renderEdit`（`SparkRise(2).html:1556-1571`）打开就是剪辑台，没有 task_id 门禁；
         这里照原型摆出「预览与时间轴 + 编辑面板」的空台子（空轨道 / 无产物提示），
         上面给一个真实的选任务入口（编辑版本按 task_id 寻址，不能凭空造一个版本）。 -->
    <template v-if="!taskId">
      <div class="hint p" data-testid="edit-no-task-hint">
        剪辑台绑定一次生成任务：编辑版本、时间轴与字幕都按任务寻址。下面选一个最近的生成任务进入；
        还没有任务就先去「内容生产引擎」提交一次生成。
      </div>

      <section class="panel" data-testid="edit-pick-task">
        <div class="panel-head">
          <div>
            <h3>选择要编辑的成片</h3>
            <div class="sub">最近 {{ PICK_TASK_LIMIT }} 个生成任务</div>
          </div>
        </div>

        <!-- 未登录 / 无 `content_edit` 时这条查询是关掉的，vue-query v5 里
             `isPending` 恒为 true —— 必须先判「查询开着」再显示加载中 -->
        <States v-if="pickableEnabled && pickableTasksQuery.isPending.value" kind="loading" />
        <p v-else-if="!session.authenticated" class="small muted">
          需要先登录：生成任务按会话范围核验，登录后这里才列得出来。
        </p>
        <p v-else-if="!canEdit" class="small muted">
          当前角色没有内容编辑能力（content_edit），读不到生成任务列表。
        </p>
        <States
          v-else-if="pickableError"
          kind="error"
          :title="pickableError.message"
          :description="`error=${pickableError.code}`"
          :trace-id="pickableError.traceId"
          retryable
          @retry="pickableTasksQuery.refetch()"
        />
        <p v-else-if="pickableTasks.length === 0" class="small muted">
          还没有生成任务可编辑：到「内容生产引擎」提交一次生成，任务受理后这里就能进来。
        </p>
        <ul v-else class="pick-list">
          <li v-for="item in pickableTasks" :key="item.task_id">
            <span class="tname">#{{ item.task_id }}</span>
            <span class="tmeta">{{ item.ratio }} · {{ formatDateTime(item.created_at) }}</span>
            <span class="chip">{{ runStatusLabel(item.status) }}</span>
            <button type="button" class="btn-primary btn-sm" @click="openEditForTask(item.task_id)">
              进入剪辑台
            </button>
          </li>
        </ul>
      </section>

      <!-- 原型同款空台子：没有版本就没有轨道，结构照摆 -->
      <div class="grid-2">
        <section class="panel" data-testid="edit-empty-console">
          <div class="panel-head">
            <div>
              <h3>预览与时间轴</h3>
              <div class="sub">尚未选定生成任务 · 无编辑版本 · 无成片</div>
            </div>
            <span class="chip">未载入</span>
          </div>

          <div class="video-preview is-empty">
            <div class="vp-title">暂无可预览的成片</div>
            <div class="vp-sub">选定生成任务并创建编辑版本后，这里会出现画面与时间轴。</div>
          </div>

          <div class="timeline">
            <div class="track">
              <span class="lb">{{ TRACK_KIND_LABEL.video }}</span>
              <div class="clips"><span class="clip-ph">尚无镜头片段</span></div>
            </div>
            <div class="track">
              <span class="lb">{{ TRACK_KIND_LABEL.subtitle }}</span>
              <div class="clips"><span class="clip-ph">尚无字幕</span></div>
            </div>
            <div class="track">
              <span class="lb">{{ TRACK_KIND_LABEL.audio }}</span>
              <div class="clips"><span class="clip-ph">尚无音频</span></div>
            </div>
            <div class="ruler">
              <span>00:00</span>
              <span>00:08</span>
              <span>00:16</span>
              <span>00:24</span>
              <span>00:30</span>
            </div>
          </div>

          <div class="row actions">
            <button type="button" class="btn-ghost btn-sm" disabled :title="EMPTY_TASK_REASON">
              裁剪片段
            </button>
            <button type="button" class="btn-ghost btn-sm" disabled :title="REPLACE_CLIP_REASON">
              替换素材
            </button>
            <button type="button" class="btn-ghost btn-sm" disabled :title="EMPTY_TASK_REASON">
              调整顺序
            </button>
            <button type="button" class="btn-ghost btn-sm" disabled :title="EMPTY_TASK_REASON">
              + 字幕
            </button>
          </div>
        </section>

        <aside class="panel">
          <div class="panel-head">
            <div>
              <h3>编辑面板</h3>
              <div class="sub">只改不满意的部分</div>
            </div>
          </div>
          <div class="editor-tabs" role="tablist">
            <button
              v-for="tab in EDITOR_TABS"
              :key="tab.value"
              type="button"
              role="tab"
              disabled
              :aria-selected="false"
              :title="EMPTY_TASK_REASON"
            >
              {{ tab.label }}
            </button>
          </div>
          <p class="small muted">{{ EMPTY_TASK_REASON }}。</p>
        </aside>
      </div>

      <div class="row">
        <RouterLink class="btn-ghost" to="/generate">去内容生产引擎</RouterLink>
      </div>
    </template>

    <States
      v-else-if="!session.authenticated"
      kind="permission"
      title="需要先登录"
      description="编辑版本、时间轴与报价都由服务端按会话范围核验，登录后才会加载。"
    />

    <States
      v-else-if="!canEdit"
      kind="permission"
      title="当前角色没有内容编辑能力"
      description="时间轴、字幕、确认与重生成都需要 content_edit 能力。请联系租户管理员调整授权后再试。"
    />

    <States v-else-if="loading" kind="loading" />

    <States
      v-else-if="taskError"
      kind="error"
      :title="taskError.message"
      :description="`error=${taskError.code}${taskError.reason ? ` / reason=${taskError.reason}` : ''}`"
      :trace-id="taskError.traceId"
      retryable
      @retry="taskQuery.refetch()"
    />
    <States
      v-else-if="versionsError"
      kind="error"
      :title="versionsError.message"
      :description="`error=${versionsError.code}${versionsError.reason ? ` / reason=${versionsError.reason}` : ''}`"
      :trace-id="versionsError.traceId"
      retryable
      @retry="versionsQuery.refetch()"
    />

    <template v-else>
      <div v-if="notice" class="hint p" role="status">{{ notice }}</div>
      <div v-if="createError" class="hint hint--error" role="alert">{{ createError }}</div>

      <!-- 4. 还没有版本：只有按钮，POST 由点击触发 -->
      <section v-if="showEmptyVersions" class="panel">
        <div class="panel-head">
          <div>
            <h3>还没有编辑版本</h3>
            <div class="sub">
              编辑版本只在你明确创建时产生——读接口不会顺手建一版，否则版本号会随刷新暴涨、
              时间轴指纹也会被空版本冲掉。
            </div>
          </div>
        </div>
        <div class="row">
          <button
            type="button"
            class="btn-primary"
            :disabled="creating"
            @click="createFirstVersion"
          >
            {{ creating ? '创建中…' : '创建第一个版本' }}
          </button>
        </div>
      </section>

      <States
        v-else-if="!effectiveEditId"
        kind="empty"
        title="未选择编辑版本"
        description="请在上方选择或创建一个版本。"
      />

      <States v-else-if="editLoading" kind="loading" />

      <States
        v-else-if="editError"
        kind="error"
        :title="editError.message"
        :description="`error=${editError.code}${editError.reason ? ` / reason=${editError.reason}` : ''}`"
        :trace-id="editError.traceId"
        retryable
        @retry="editQuery.refetch()"
      />

      <template v-else-if="view">
        <!-- 401 冲突（只展示，不自动重发） -->
        <section v-if="conflict" class="panel conflict" role="alert">
          <div class="panel-head">
            <div>
              <h3>此版本已被他人修改（冲突，未覆盖）</h3>
              <div class="sub">
                {{ conflict.message }}
                <template v-if="conflict.traceId"> · 追踪编号 {{ conflict.traceId }}</template>
              </div>
            </div>
          </div>
          <ul v-if="conflict.diff.length" class="diff">
            <li v-for="line in conflict.diff" :key="line">{{ line }}</li>
          </ul>
          <p class="small muted">
            保存不会重试：请选择把本地改动另存为新版本，或放弃本地改动载入服务端版本。
          </p>
          <div class="row">
            <button type="button" class="btn-primary" :disabled="savingAsNew" @click="saveAsNewVersion">
              {{ savingAsNew ? '另存中…' : '另存为新版本' }}
            </button>
            <button type="button" class="btn-ghost" @click="loadServerVersion">
              放弃本地改动，载入服务端版本
            </button>
          </div>
        </section>

        <div class="grid-2">
          <!-- 左栏：预览与时间轴 -->
          <section class="panel">
            <div class="panel-head">
              <div>
                <h3>预览与时间轴</h3>
                <div class="sub">
                  当前版本 v{{ view.version_no }} · {{ headDuration }} 秒 · {{ task?.ratio ?? '—' }} ·
                  已确认成品：{{ finalConfirmed ? '是' : '否' }}
                  <template v-if="dirty"> · 有未保存改动</template>
                </div>
              </div>
              <span class="chip g" :title="`时间轴与字幕改动会在停止输入 1.2 秒后自动保存（带 If-Match 的 PATCH）；参数需点「保存并重新生成」`">
                {{ autosaveState === 'pending' ? '草稿待保存' : autosaveState === 'saving' ? '草稿保存中' : autosaveState === 'stopped' ? '自动保存已暂停' : '草稿自动保存' }}
              </span>
            </div>

            <!-- 预览：没有真实产物就空态，不画假视频 -->
            <div class="video-preview" :class="{ 'is-empty': !view.has_output }">
              <template v-if="view.has_output">
                <div class="vp-title">该版本已出片</div>
                <div class="vp-sub">
                  播放与下载只能在成品页按授权现签后取（本接口不返回媒体地址）。
                </div>
                <RouterLink class="btn-ghost btn-sm" :to="{ path: '/products', query: { task_id: view.task_id } }">
                  去成品页播看
                </RouterLink>
              </template>
              <template v-else>
                <div class="vp-title">暂无可预览的成片</div>
                <div class="vp-sub">
                  这个版本还没有渲染产物。确认成品后由渲染 run 产出，才会出现画面。
                </div>
              </template>
              <div v-if="draftCues.length > 0" class="vp-caption">
                {{ draftCues[0]?.text || '（首条字幕为空）' }}
              </div>
            </div>

            <!-- 三条轨道 -->
            <div class="timeline">
              <div v-for="lane in lanes" :key="lane.kind" class="track">
                <span class="lb">{{ lane.label }}</span>
                <div class="clips">
                  <template v-if="lane.kind === 'video'">
                    <button
                      v-for="item in lane.clips"
                      :key="item.clip.clip_id"
                      type="button"
                      class="clip"
                      :class="{ sel: isSelected(item.ref) }"
                      :title="`${item.clip.clip_id} · ${formatTimecode(item.clip.start_seconds)} 起 ${item.clip.duration_seconds}s`"
                      @click="selectClip(item.ref)"
                    >
                      {{ item.clip.label }}
                    </button>
                    <span v-if="lane.clips.length === 0" class="clip-ph">尚无镜头片段</span>
                  </template>

                  <template v-else-if="lane.kind === 'subtitle'">
                    <button
                      v-for="item in lane.clips"
                      :key="item.clip.clip_id"
                      type="button"
                      class="clip s"
                      :class="{ sel: isSelected(item.ref) }"
                      @click="selectClip(item.ref)"
                    >
                      {{ item.clip.label }}
                    </button>
                    <button
                      v-for="cue in draftCues"
                      :key="cue.cue_id"
                      type="button"
                      class="clip s"
                      :title="`${formatTimecode(cue.start_seconds)}-${formatTimecode(cue.end_seconds)}｜点击去「字幕」页签编辑`"
                      @click="focusCue"
                    >
                      {{ cue.text || '（空字幕）' }}
                    </button>
                    <span v-if="lane.clips.length === 0 && draftCues.length === 0" class="clip-ph">尚无字幕</span>
                  </template>

                  <template v-else>
                    <!-- 真实音频片段里若已经叫「配音 · X / BGM · Y」，就不再重复下面两枚设置 chip -->
                    <button
                      v-for="item in audioTrackClips(lane)"
                      :key="item.clip.clip_id"
                      type="button"
                      class="clip a"
                      :class="{ sel: isSelected(item.ref) }"
                      @click="selectClip(item.ref)"
                    >
                      {{ item.clip.label }}
                    </button>
                    <span class="clip a" title="配音音色来自编辑版本 voice / style_params.voice">
                      配音 · {{ draftStyle.voice || '未设置' }}
                    </span>
                    <span class="clip a" title="BGM 来自编辑版本 bgm / style_params.bgm">
                      BGM · {{ draftStyle.bgm || '未设置' }}
                    </span>
                  </template>
                </div>
              </div>
              <div class="ruler">
                <span v-for="tick in rulerTicks" :key="tick">{{ formatTimecode(tick) }}</span>
              </div>
            </div>

            <div class="row actions">
              <button
                type="button"
                class="btn-ghost btn-sm"
                :disabled="Boolean(splitBlockedReason)"
                :title="splitBlockedReason"
                @click="doSplit"
              >
                裁剪片段
              </button>
              <button
                type="button"
                class="btn-ghost btn-sm"
                disabled
                :title="REPLACE_CLIP_REASON"
                aria-disabled="true"
              >
                替换素材
              </button>
              <button
                type="button"
                class="btn-ghost btn-sm"
                :disabled="Boolean(moveBlockedReason)"
                :title="moveBlockedReason"
                @click="doMove"
              >
                调整顺序
              </button>
              <button
                type="button"
                class="btn-ghost btn-sm"
                :disabled="Boolean(addSubtitleBlockedReason)"
                :title="addSubtitleBlockedReason"
                @click="doAddSubtitle"
              >
                + 字幕
              </button>
            </div>
            <p class="field-note">
              裁剪 / 调整顺序 / + 字幕 只改本地草稿；保存时整份 tracks 一次 PATCH（整体替换轨道，不是服务端原子操作）。
              「替换素材」后端没有原子接口，故禁用。
            </p>

            <div v-if="timelineErrors.length" class="hint hint--error" role="alert">
              <b>轨道形状无法识别，写操作已禁用：</b>
              <ul class="diff">
                <li v-for="line in timelineErrors" :key="line">{{ line }}</li>
              </ul>
            </div>
            <p v-else-if="timelineWarnings.length" class="field-note">
              {{ timelineWarnings.join('；') }}
            </p>

            <div v-if="saveErrors.length" class="hint hint--error" role="alert">
              <ul class="diff">
                <li v-for="line in saveErrors" :key="line">{{ line }}</li>
              </ul>
            </div>
            <div v-if="writeError" class="hint hint--error" role="alert">{{ writeError }}</div>

            <p v-if="confirmResult" class="hint p" role="status">
              确认已受理（{{ runTypeLabel(confirmResult.run_type) }}）：{{ confirmResult.note }}
              <br />
              run <code>{{ confirmResult.run_id }}</code> · 真实状态
              <b>{{ confirmRun ? runStatusLabel(confirmRun.status) : runStatusLabel(confirmResult.status) }}</b>
              <template v-if="confirmRun"> · 进度 {{ confirmRun.progress }}%</template>
              <button type="button" class="link" @click="refreshRun('confirm')">刷新状态</button>
              <br />
              下一步：<RouterLink class="link" :to="publishTarget">去分发 →</RouterLink>
              <br />
              <!--
                诚实说明（比按钮文案重要）：`finalConfirmed` 只表示 PR-06 受理了渲染请求。
                后端 `runtime/task_handlers.py` 的 `RUN_EXECUTOR_DEFERRED` 里登记了
                ("production", "production.render_confirm")，本仓没有「渲染编辑版本并登记
                正式版本」的处理器，所以确认后不会产出 asset_artifact。不写这句，用户到分发页
                看到红横幅会以为是分发页坏了或自己操作错了。
              -->
              <span class="small muted">
                注意：「确认成品」只代表渲染请求已被受理，不等于已经出片。本环境还没有注册
                「渲染编辑版本」的执行器，确认后不会产出成片；分发页会提示「该内容还没有成片产物」，
                此时只能走素材导出（MP4 / 封面 / 文案脚本）。
              </span>
            </p>
          </section>

          <!-- 右栏：编辑面板 -->
          <aside class="panel">
            <div class="panel-head">
              <div>
                <h3>编辑面板</h3>
                <div class="sub">只改不满意的部分</div>
              </div>
            </div>

            <div class="editor-tabs" role="tablist">
              <button
                v-for="tab in EDITOR_TABS"
                :key="tab.value"
                type="button"
                role="tab"
                :aria-selected="editorTab === tab.value"
                :class="{ active: editorTab === tab.value }"
                @click="editorTab = tab.value"
              >
                {{ tab.label }}
              </button>
            </div>

            <!-- 参数 -->
            <div v-if="editorTab === 'params'">
              <div class="field">
                <label for="edit-voice">配音音色</label>
                <select id="edit-voice" v-model="draftStyle.voice" :disabled="Boolean(timelineLockedReason)">
                  <option value="">未设置</option>
                  <option v-for="option in VOICE_OPTIONS" :key="option" :value="option">{{ option }}</option>
                  <option
                    v-if="draftStyle.voice && !VOICE_LIST.includes(draftStyle.voice)"
                    :value="draftStyle.voice"
                  >
                    {{ draftStyle.voice }}
                  </option>
                </select>
              </div>
              <div class="field">
                <label for="edit-style">画面风格</label>
                <select id="edit-style" v-model="draftStyle.visual_style" :disabled="Boolean(timelineLockedReason)">
                  <option value="">未设置</option>
                  <option v-for="option in STYLE_OPTIONS" :key="option" :value="option">{{ option }}</option>
                  <option
                    v-if="draftStyle.visual_style && !STYLE_LIST.includes(draftStyle.visual_style)"
                    :value="draftStyle.visual_style"
                  >
                    {{ draftStyle.visual_style }}
                  </option>
                </select>
              </div>
              <div class="field">
                <label for="edit-shot-param">镜头参数</label>
                <select id="edit-shot-param" v-model="draftStyle.shot_param" :disabled="Boolean(timelineLockedReason)">
                  <option value="">未设置</option>
                  <option v-for="option in SHOT_PARAM_OPTIONS" :key="option" :value="option">{{ option }}</option>
                  <option
                    v-if="draftStyle.shot_param && !SHOT_PARAM_LIST.includes(draftStyle.shot_param)"
                    :value="draftStyle.shot_param"
                  >
                    {{ draftStyle.shot_param }}
                  </option>
                </select>
              </div>
              <div class="row">
                <button
                  type="button"
                  class="btn-primary btn-sm"
                  :disabled="Boolean(timelineLockedReason) || saving || !paramsDirty"
                  :title="!paramsDirty ? '参数没有改动' : timelineLockedReason"
                  @click="saveParams"
                >
                  {{ saving ? '保存中…' : '保存并重新生成' }}
                </button>
                <button
                  type="button"
                  class="btn-ghost btn-sm"
                  :disabled="audioPrimaryDisabled"
                  :title="audioBlockedReason ?? 'BGM 替换属于音频重生成（PR-08）：先取报价，再提交'"
                  @click="onAudioPrimary('bgm')"
                >
                  {{ audioQuote && audioQuoteKind === 'bgm' ? '确认替换 BGM' : '替换 BGM' }}
                </button>
              </div>
              <p v-if="audioPolicyMissing" class="hint hint--error" role="alert">
                {{ POLICY_MISSING_TEXT }}——{{ audioPolicyDetail }}
              </p>
              <p v-if="audioQuote && audioQuoteKind === 'bgm'" class="field-note">
                BGM 替换报价 {{ audioQuote.cost_points }} 点 · 定价版本
                <code>{{ audioQuote.pricing_policy_id }}</code>
              </p>
              <p v-if="paramsSavedHint" class="field-note">{{ paramsSavedHint }}</p>
              <p class="field-note">
                配音音色写进 style_params.voice（PATCH 不接受 voice 列，那一列只能建版时给）。
              </p>
            </div>

            <!-- 字幕 -->
            <div v-else-if="editorTab === 'subtitle'">
              <div class="field">
                <label for="edit-main-subtitle">主字幕</label>
                <textarea
                  id="edit-main-subtitle"
                  v-model="mainSubtitle"
                  rows="2"
                  aria-label="主字幕"
                  :disabled="Boolean(timelineLockedReason) || draftCues.length === 0"
                />
                <p v-if="draftCues.length === 0" class="field-note">
                  还没有字幕。点左栏「+ 字幕」加一条，或在下方「保存字幕」前先加。
                </p>
                <p v-else class="field-note">主字幕 = 预览叠字，即第 1 条字幕（与下面第一行同一字段）。</p>
              </div>

              <div class="subtitle-line" v-for="(cue, index) in draftCues" :key="cue.cue_id">
                <span>{{ formatTimecode(cue.start_seconds) }}-{{ formatTimecode(cue.end_seconds) }}</span>
                <input
                  v-model="cue.text"
                  type="text"
                  :aria-label="`第 ${index + 1} 条字幕`"
                  :disabled="Boolean(timelineLockedReason)"
                />
              </div>

              <p v-if="subtitleWarnings.length" class="field-note">{{ subtitleWarnings.join('；') }}</p>

              <div class="row">
                <button
                  type="button"
                  class="btn-ghost btn-sm"
                  :disabled="Boolean(timelineLockedReason) || saving"
                  @click="saveSubtitles"
                >
                  {{ saving ? '保存中…' : '保存字幕' }}
                </button>
                <button
                  type="button"
                  class="btn-primary btn-sm"
                  :disabled="audioPrimaryDisabled"
                  :title="audioBlockedReason ?? '第一次点击先取报价，确认点数后再点一次提交'"
                  @click="onAudioPrimary('voice')"
                >
                  {{ audioPrimaryLabel }}
                </button>
              </div>

              <p v-if="audioBlockedReason && !audioPolicyMissing" class="field-note">
                {{ audioBlockedReason }}
              </p>
              <p v-if="audioPolicyMissing" class="hint hint--error" role="alert">
                {{ POLICY_MISSING_TEXT }}——{{ audioPolicyDetail }}
              </p>
              <p v-else-if="audioError" class="hint hint--error" role="alert">{{ audioError }}</p>
              <p v-if="audioQuote" class="field-note">
                {{ audioQuoteText }} · 定价版本 <code>{{ audioQuote.pricing_policy_id }}</code> · 绑定 revision
                {{ audioBoundRevision }}
              </p>
              <p v-if="audioAccepted" class="hint p" role="status">
                已受理（{{ runTypeLabel(audioAccepted.run_type) }}）：{{ audioAccepted.note }}<br />
                run <code>{{ audioAccepted.run_id }}</code> · 真实状态
                <b>{{ audioRun ? runStatusLabel(audioRun.status) : runStatusLabel(audioAccepted.status) }}</b>
                <button type="button" class="link" @click="refreshRun('audio')">刷新状态</button>
              </p>
            </div>

            <!-- 版本 -->
            <div v-else-if="editorTab === 'version'">
              <div class="chips">
                <button
                  v-for="item in versions"
                  :key="item.edit_id"
                  type="button"
                  class="chip-btn"
                  :class="{ active: item.edit_id === effectiveEditId }"
                  :title="`${editStatusLabel(item.status)} · ${formatDateTime(item.created_at)}`"
                  @click="selectVersion(item.edit_id)"
                >
                  v{{ item.version_no }}
                </button>
              </div>
              <div class="divider" />
              <div class="kv"><span>当前版本</span><span>v{{ view.version_no }}</span></div>
              <div class="kv"><span>生成时间</span><span>{{ formatDateTime(view.created_at) }}</span></div>
              <div class="kv">
                <span>状态</span>
                <span>
                  <span class="chip" :class="finalConfirmed ? 'g' : 'y'">{{ editStatusLabel(view.status) }}</span>
                </span>
              </div>
              <div class="divider" />
              <div class="row">
                <select
                  v-model="compareTargetId"
                  class="inline-select"
                  aria-label="对比对象版本"
                  :disabled="otherVersions.length === 0"
                >
                  <option value="">
                    {{ otherVersions.length === 0 ? '没有其它版本可对比' : '选择对比对象' }}
                  </option>
                  <option v-for="item in otherVersions" :key="item.edit_id" :value="item.edit_id">
                    v{{ item.version_no }} · {{ editStatusLabel(item.status) }}
                  </option>
                </select>
                <button
                  type="button"
                  class="btn-ghost btn-sm"
                  :disabled="!compareTargetId || comparing"
                  @click="compareVersion"
                >
                  {{ comparing ? '对比中…' : '对比版本' }}
                </button>
                <button
                  type="button"
                  class="btn-ghost btn-sm"
                  :disabled="Boolean(timelineLockedReason) || savingNew"
                  :title="timelineLockedReason"
                  @click="saveAsNewVersionButton"
                >
                  {{ savingNew ? '另存中…' : '保存新版本' }}
                </button>
              </div>
              <ul v-if="compareLines" class="diff">
                <li v-for="line in compareLines" :key="line">{{ line }}</li>
              </ul>
              <p v-if="compareLines" class="field-note">
                对比在本页完成（服务端没有版本对比接口）：两次真实 GET 后按轨道 / 片段 / 时长比对。
              </p>
            </div>

            <!-- 局部重生成 -->
            <div v-else>
              <div class="notice">选择时间轴上的单个镜头，仅重生成该镜头，原片段保留兜底</div>

              <div class="field" style="margin-top: 14px">
                <label for="edit-regen-shot">目标镜头</label>
                <select
                  id="edit-regen-shot"
                  :value="regenShotId"
                  :disabled="Boolean(regenTargetBlocked)"
                  @change="regenShotId = ($event.target as HTMLSelectElement).value"
                >
                  <option value="">
                    {{ shotOptions.length === 0 ? '这个版本还没有镜头片段' : '选择镜头' }}
                  </option>
                  <option v-for="clip in shotOptions" :key="clip.clip_id" :value="shotKeyOf(clip)">
                    {{ clip.label }}{{ clip.shot_id ? ` · ${clip.shot_id}` : '' }}
                  </option>
                </select>
                <p v-if="regenTargetBlocked" class="field-note">{{ regenTargetBlocked }}</p>
              </div>

              <div class="field">
                <label for="edit-regen-prompt">修改指令</label>
                <textarea
                  id="edit-regen-prompt"
                  v-model="regenPromptText"
                  rows="3"
                  placeholder="光线更暖，人物情绪更自然"
                />
              </div>

              <p v-if="regenQuote" class="field-note">
                报价 {{ regenQuote.cost_points }} 点 · 定价版本 <code>{{ regenQuote.pricing_policy_id }}</code>
                · 绑定 revision <b>{{ regenBoundRevision ?? view.revision }}</b>
              </p>
              <p v-if="regenPolicyMissing" class="hint hint--error" role="alert">
                {{ POLICY_MISSING_TEXT }}——报价接口返回 503 / E0011，未发出任何供应商请求。
              </p>
              <p v-else-if="regenFailure === 'revision_conflict'" class="hint hint--error" role="alert">
                父版本已变更：本次结果仅可查看/显式应用，不会自动替换当前画面。
              </p>
              <p v-else-if="regenError" class="hint hint--error" role="alert">
                {{ describeError(regenError) }}
              </p>
              <p v-if="regenAccepted" class="hint p" role="status">
                已受理（{{ runTypeLabel(regenAccepted.run_type) }}）：{{ regenAccepted.note }}<br />
                run <code>{{ regenAccepted.run_id }}</code> · 真实状态
                <b>{{ shotRun ? runStatusLabel(shotRun.status) : runStatusLabel(regenAccepted.status) }}</b>
                <button type="button" class="link" @click="refreshRun('shot')">刷新状态</button>
              </p>

              <div class="row">
                <button
                  type="button"
                  class="btn-ghost btn-sm"
                  :disabled="regenPolicyMissing || regenPhase === 'quoting' || Boolean(regenTargetBlocked)"
                  @click="regenRequestQuote()"
                >
                  {{ regenPhase === 'quoting' ? '取报价中…' : '获取报价' }}
                </button>
                <button
                  type="button"
                  class="btn-primary btn-sm"
                  :disabled="!regenCanSubmit"
                  :title="regenBlockedReason"
                  @click="submitShotRegen()"
                >
                  {{ regenPhase === 'submitting' ? '提交中…' : '局部重生成' }}
                </button>
                <button v-if="regenQuote" type="button" class="btn-ghost btn-sm" @click="regenReset()">
                  重置报价
                </button>
              </div>
              <p v-if="regenBlockedReason && !regenPolicyMissing" class="field-note">
                {{ regenBlockedReason }}
              </p>
            </div>
          </aside>
        </div>

        <p v-if="runError" class="hint hint--error" role="alert">{{ runError }}</p>
      </template>
    </template>

    <!-- 确认对话框：先让用户看见版本 + 指纹，再发请求 -->
    <div v-if="confirmOpen" class="modal-mask" role="dialog" aria-modal="true" aria-labelledby="confirm-title">
      <div class="modal">
        <h2 id="confirm-title">确认 v{{ view?.version_no }} 进入渲染</h2>
        <div class="kv"><span>版本</span><span>v{{ view?.version_no }}（{{ editStatusLabel(view?.status) }}）</span></div>
        <div class="kv"><span>revision</span><span>{{ view?.revision }}</span></div>
        <div class="kv"><span>input_hash</span><span><code>{{ view?.timeline_hash }}</code></span></div>
        <div class="kv">
          <span>内容规模</span>
          <span>{{ draftStats.trackCount }} 轨道 / {{ draftStats.clipCount }} 片段</span>
        </div>
        <p class="small muted">
          确认后按当前 revision 与上面的指纹登记渲染 run；之后任何改动都需要重新确认。
        </p>
        <p v-if="confirmError" class="hint hint--error" role="alert">{{ confirmError }}</p>
        <div class="row modal-foot">
          <button type="button" class="btn-primary btn-sm" :disabled="confirming" @click="submitConfirm">
            {{ confirming ? '提交中…' : '确认并提交渲染' }}
          </button>
          <button type="button" class="btn-ghost btn-sm" :disabled="confirming" @click="confirmOpen = false">
            取消
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
