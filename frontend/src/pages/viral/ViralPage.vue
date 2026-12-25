<script setup lang="ts">
/**
 * P-018 爆款仿写 Agent —— 按原型 `docs/materials/SparkRise(2).html:1646`
 * （覆盖后的 `renderViral`）整页重做。
 *
 * ## 八个区块，顺序与文案照原型
 *
 * 1. pageHead：「爆款仿写 Agent」/ 副题 /「返回创作」+「开始仿写」
 * 2. 左栏「导入爆款」：副题 + 三 tab（爆款链接 / 上传视频 / 粘贴文案）
 * 3. 合规声明 `.notice`（逐字）+ 合规勾选 +「导入并拆解」
 * 4. 「导入历史」四列表格（**真实 `GET /viral-items`**，不是原型那三条假记录）
 * 5. 右栏「结构拆解报告」：当前样本 +「可读可追踪」chip + 四行结构
 * 6. 右栏「仿写设置」：仿写风格 / 目标平台 + hint（+ 发起仿写 `VR-03`）
 * 7. 底部「仿写结果」：原版对比 toggle + 版本卡（`VR-07`/`VR-08`）+ 生产入口
 *
 * ## 与原型**故意不同**的地方（原型是演示脚本，照做就是假数据 / 漏洞）
 *
 * | 原型写法 | 本页做法 | 原因 |
 * | --- | --- | --- |
 * | `viralProduce` **不检查** `state.compliance` 就直接生产 | 「选中版本进入生产」在未勾选合规时 `disabled`，原因「需先确认合规声明」 | 原型这里是 **P0 缺陷**：合规勾选形同虚设，用户可以直接把侵权内容推进生产。`VR-04` 也要求 `compliance_confirmed=true` |
 * | `viralImport` 未勾选只弹 toast | 同上，两个入口都 `disabled` + 可见原因 | 只弹提示 = 用户点一下就知道能绕过 |
 * | 三条写死的导入历史 | `GET /viral-items` 真实数据（游标分页） | 假记录会让人以为导入成功 |
 * | 结构四项写死文案 | 从 `structure` JSON 的真实键推导，缺就空着 | `structure` 是异步 run 的产出，可能没跑成 |
 * | 「已拆解」写死 | 读 `status`，`imported` 就叫「待拆解」 | 拆解是 `VR-01` 建出的分析 run 的异步产出，完成后才回写 `structured` |
 * | 首响应读 `created.viral_id` | 202 严格 `RunAccepted`（无 `viral_id`），经 run 观测 + 列表定位素材 | `31:155` / §27：受理回执不夹带资源 ID |
 * | 版本卡写死三张 | `VR-07` 列表 + `VR-08` 详情 | 没有版本就该显示空态 |
 * | 「进入生产」纯 toast | `AC-12` 报价 →（草稿先 `VR-04` 确认）→ `VR-05` 交接，带稳定幂等键 | 一个 handoff 意图只能建一个生产任务 |
 *
 * ## 三条硬门槛的落点
 *
 * - **合规勾选**：`importBlockReason` / `handoffBlockReason` 的第一条就是它，
 *   两个按钮共用同一句「需先确认合规声明」。
 * - **URL 不做可达性预检**：`VR-01` 的 URL 受 SSRF/大小/重定向限制，前端只做
 *   `http(s)` 格式校验，抓取交给服务端受控进行——前端去 ping 链接本身就是探测。
 * - **视频 100MB**：`checkVideoFile` 先拦，超限直接拒绝，不把大文件推给后端。
 */
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'
import { useRouter } from 'vue-router'

import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type {
  ImportViralItemRequest,
  MarketContent,
  PointsQuoteView,
  ViralHandoffAccepted,
  ViralItemView,
  ViralRunAccepted,
  ViralVersionView,
} from '@/shared/api/types'
import { formatDateTime } from '@/shared/lib/dates'
import { userErrorText } from '@/shared/lib/errors'
import { displayTitle, evidenceProviderLabel } from '@/features/market'
import MarketDiscoveryDrawer from '@/features/market/components/MarketDiscoveryDrawer.vue'
import { sha256Hex, versionFingerprint } from '@/features/rewrite-viral/viralRewrite'
import { listAllBusinessNodes } from '@/features/manage-business-tree'
import {
  COMPLIANCE_BLOCK_REASON,
  COMPLIANCE_CHECK_LABEL,
  COMPLIANCE_NOTICE,
  IMPORT_TABS,
  TARGET_PLATFORM_OPTIONS,
  WRITE_STYLE_OPTIONS,
  checkSourceText,
  checkSourceUrl,
  checkVideoFile,
  importRunStatusLabel,
  importTypeHint,
  itemStatusLabel,
  itemStatusTone,
  productionStatusLabel,
  itemTitle,
  sourceLabel,
  structureGapText,
  structureReady,
  structureRows,
  versionCard,
} from '@/features/viral/rules'
import type { ImportTab } from '@/features/viral/rules'
import {
  VIRAL_HANDOFF_ACTION,
  confirmViralVersion,
  deleteViralItem,
  getViralRun,
  getViralVersion,
  handoffViralVersion,
  importViralItem,
  listViralItems,
  listViralVersions,
  requestViralHandoffQuote,
  requestViralRewrite,
  uploadViralVideo,
} from '@/features/viral/api'
import {
  VIRAL_IMPORT_MODEL_VERSION_ID,
  viralImportQuote,
} from '@/features/import-viral/viralImport'
import States from '@/shared/ui/States/States.vue'

const router = useRouter()
const session = useSessionStore()
const context = useContextStore()

/**
 * 后端 viral 路由的权限：读写（VR-02~VR-09）要求 `content_edit`；
 * `VR-01` 导入（起分析 run）按 `31:155` 要求 `plan_manage`。
 */
const canEdit = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))
const canPlanManage = computed(() => session.hasCapability(CAPABILITY.PLAN_MANAGE))

function asApiError(value: unknown): ApiError | null {
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
}

function describeError(error: unknown): string {
  return userErrorText(error)
}

// ---------------------------------------------------------------------------
// 业务节点（`VR-01` 的 business_node_id 必填；品牌名也从这里取）
// ---------------------------------------------------------------------------

const nodesQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'viral', 'business-nodes')),
  queryFn: ({ signal }) => listAllBusinessNodes(session.libraryId, signal),
  enabled: computed(() => session.authenticated && canEdit.value),
})

const nodes = computed(() => nodesQuery.data.value ?? [])
const brandNode = computed(() => nodes.value.find((node) => node.profile_kind === 'brand') ?? null)
const brandName = computed(() => brandNode.value?.display_name?.trim() || '')
const brandLabel = computed(() => brandName.value || '当前品牌')
const defaultNodeId = computed(() => brandNode.value?.node_id ?? nodes.value[0]?.node_id ?? '')
const nodesError = computed(() => asApiError(nodesQuery.error.value))

// ---------------------------------------------------------------------------
// 导入表单
// ---------------------------------------------------------------------------

const tab = ref<ImportTab>('link')
const sourceUrl = ref('')
const sourceText = ref('')
const videoFile = ref<File | null>(null)
const videoError = ref<string | null>(null)
const compliance = ref(false)
const importBusy = ref(false)
const importError = ref<string | null>(null)
const importNotice = ref<string | null>(null)
const importNoticeTone = ref<'ok' | 'bad'>('ok')

function switchTab(next: ImportTab): void {
  if (tab.value === next) {
    return
  }
  tab.value = next
  importError.value = null
  importNotice.value = null
}

/** 「尚未选择文件」/ 文件名（原型 `:1652` 的小字）。 */
const videoFileName = computed(() => videoFile.value?.name ?? '尚未选择文件')

function onVideoChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  videoError.value = null
  importError.value = null
  if (!file) {
    videoFile.value = null
    return
  }
  const check = checkVideoFile(file)
  if (!check.ok) {
    // 前端直接拒绝：大文件不往后端推（后端也有 512MiB 硬上限，但那是最后一道）
    videoFile.value = null
    videoError.value = check.message ?? '文件不符合要求'
    input.value = ''
    return
  }
  videoFile.value = file
}

/** 当前 tab 的输入校验结果（`null` = 通过）。 */
const inputProblem = computed<string | null>(() => {
  if (tab.value === 'link') {
    return checkSourceUrl(sourceUrl.value)
  }
  if (tab.value === 'text') {
    return checkSourceText(sourceText.value)
  }
  return videoFile.value ? null : '请先选择爆款视频文件'
})

/**
 * 「导入并拆解」的禁用原因。**顺序 = 优先级**：合规第一，
 * 因为它是唯一一条「不看内容也必须先过」的硬门槛。
 */
const importBlockReason = computed<string | null>(() => {
  if (!canEdit.value) {
    return '当前角色没有内容编辑能力'
  }
  if (!canPlanManage.value) {
    return '当前角色没有计划管理能力，不能导入爆款'
  }
  if (session.writeCredentialsMissing) {
    return '会话写凭据已失效，请重新登录后再导入'
  }
  if (!compliance.value) {
    return COMPLIANCE_BLOCK_REASON
  }
  if (!defaultNodeId.value) {
    return session.libraryId
      ? '当前素材库还没有业务节点，请先到素材页建立业务树'
      : '请先到素材库页把要用的库设为「当前库」（需要先有工作空间与素材库）'
  }
  return inputProblem.value
})

const importDisabled = computed(() => Boolean(importBlockReason.value) || importBusy.value)

function buildImportBody(objectId: string | null): ImportViralItemRequest {
  const importType: ImportViralItemRequest['import_type'] =
    tab.value === 'video' ? 'file' : tab.value === 'link' ? 'url' : 'text'
  const common: ImportViralItemRequest = {
    import_type: importType,
    business_node_id: defaultNodeId.value,
    // 权利声明是 `VR-01` 的必填项：勾选合规 + 显式声明来源，缺一个后端 400
    rights_declaration: {
      basis: 'compliance_acknowledged',
      note: '用户在爆款页勾选合规声明后导入，仅用于内部策划参考',
      declared_via: 'customer_ui',
      declared_at: new Date().toISOString(),
    },
    // `31:155` 必填：模型/报价流程未接入前用试点最小占位（见 viralImport.ts）
    model_version_id: VIRAL_IMPORT_MODEL_VERSION_ID,
    quote: viralImportQuote(),
    compliance_confirmed: true,
  }
  if (tab.value === 'link') {
    return { ...common, source_url: sourceUrl.value.trim() }
  }
  if (tab.value === 'text') {
    return { ...common, source_text: sourceText.value.trim() }
  }
  // `file`：视频先落对象存储，这里带 source_object_id
  return { ...common, source_object_id: objectId }
}

/** 导入后的分析 run 状态（`VR-01` 202 回执经 `status_url` 观测）。 */
const importRun = ref<{
  runId: string
  status: string
  terminal: boolean
  errorCode: string | null
} | null>(null)
let importRunToken = 0

const importRunLine = computed(() => {
  const run = importRun.value
  if (!run) {
    return ''
  }
  return `分析任务 ${run.runId}：${importRunStatusLabel(run.status, run.terminal, run.errorCode)}`
})

/** 导入意图的稳定幂等键：同一来源（同一来源指纹）重试复用同一个键。 */
function importIdempotencyKey(body: ImportViralItemRequest): string {
  const source =
    body.import_type === 'url'
      ? (body.source_url ?? '')
      : body.import_type === 'file'
        ? (body.source_object_id ?? '')
        : (body.source_text ?? '')
  return `viral-import:${sha256Hex(`${body.import_type}:${source}`).slice(0, 40)}`
}

/**
 * 用列表定位刚导入的素材：首响应（严格 `RunAccepted`）没有 `viral_id`，
 * 只能按「导入前不存在的新 ID」找；重复导入同一来源不会新增行，按来源匹配。
 */
function locateImportedRow(
  beforeIds: Set<string>,
  body: ImportViralItemRequest,
): ViralItemView | null {
  const fresh = rows.value.find((row) => !beforeIds.has(row.viral_id))
  if (fresh) {
    return fresh
  }
  if (body.import_type === 'url' && body.source_url) {
    return rows.value.find((row) => row.source_url === body.source_url) ?? null
  }
  return null
}

/** 轮询 run 观测到终态后刷新列表并选中素材（受理/拆解/失败/需补文案）。 */
async function trackImportRun(
  accepted: ViralRunAccepted,
  beforeIds: Set<string>,
  body: ImportViralItemRequest,
): Promise<void> {
  const token = ++importRunToken
  importRun.value = {
    runId: accepted.run_id,
    status: accepted.status,
    terminal: false,
    errorCode: null,
  }
  for (let attempt = 0; attempt < 40; attempt += 1) {
    if (token !== importRunToken) {
      return
    }
    try {
      const snapshot = await getViralRun(accepted.run_id, accepted.status_url)
      if (token !== importRunToken) {
        return
      }
      importRun.value = {
        runId: snapshot.run_id,
        status: snapshot.status,
        terminal: snapshot.terminal,
        errorCode: snapshot.error_code,
      }
      if (snapshot.terminal) {
        break
      }
    } catch {
      // 观测失败不阻塞页面：状态停在当前值，用户可手动刷新列表
      break
    }
    await new Promise((resolve) => setTimeout(resolve, 1500))
  }
  if (token !== importRunToken) {
    return
  }
  await listQuery.refetch()
  const located = locateImportedRow(beforeIds, body)
  if (located) {
    selectedViralId.value = located.viral_id
  }
}

// ---------------------------------------------------------------------------
// 发现爆款（W3「发现爆款」抽屉 → 带入拆解）：复用同一 VR-01 导入流
//
// 带入只做三件事：记住候选、回填受控规范链接、绑定候选与链接。
// **不**改 tab/草稿内容（替换已有链接前先二次确认）、**不**勾合规、**不**自动提交。
// ---------------------------------------------------------------------------

const DOUYIN_VIDEO_ID_RE = /^\d{6,25}$/
const DOUYIN_CANONICAL_BASE = 'https://www.douyin.com/video/'
const DOUYIN_HOSTS = new Set(['www.douyin.com', 'douyin.com'])
const DOUYIN_VIDEO_PATH_RE = /^\/video\/(\d{6,25})\/?$/

/**
 * 从输入链接里提取「规范抖音作品链接」的作品 ID。
 *
 * 仅接受 https 协议、host 为 `douyin.com` / `www.douyin.com`、路径 `/video/<id>`
 * 且 id 为 6~25 位纯数字；其它（http、非抖音域名、短链、分享页）一律返回 null，
 * 调用方不得把任意 http(s) `source_url` 当成可导入链接。
 */
function douyinVideoIdFromUrl(raw: string): string | null {
  let parsed: URL
  try {
    parsed = new URL(raw.trim())
  } catch {
    return null
  }
  if (parsed.protocol !== 'https:') {
    return null
  }
  if (!DOUYIN_HOSTS.has(parsed.hostname.toLowerCase())) {
    return null
  }
  const match = DOUYIN_VIDEO_PATH_RE.exec(parsed.pathname)
  return match ? match[1]! : null
}

const discoveryOpen = ref(false)
const discoveryTrigger = ref<HTMLButtonElement | null>(null)
/** 抽屉里「带入拆解」选中的候选（只出现在候选条，不改草稿）。 */
const pendingCandidate = ref<MarketContent | null>(null)
/** 已由候选填入草稿的链接绑定；提交时用来校验「链接与候选一致」。 */
const candidateBound = ref<{ content_id: string; title: string } | null>(null)
/** 草稿已有不同链接时的替换二次确认（确认前草稿保持原样）。 */
const pendingReplace = ref<{ content: MarketContent; url: string } | null>(null)

const discoveryBlockReason = computed<string | null>(() => {
  if (!session.authenticated) {
    return '请先登录后再使用发现爆款'
  }
  if (!canEdit.value) {
    return '当前角色没有内容编辑能力'
  }
  if (!canPlanManage.value) {
    return '当前角色没有计划管理能力，不能发起市场查询'
  }
  return null
})

/**
 * 候选 → 受控规范链接（`62` §3.1：只传受控规范 URL）。
 *
 * 仅当抖音作品 ID 为纯数字 6~25 位时可构造。后端给了 `source_url` 时，只有它本身
 * 就是「https + 抖音 host + /video/<同一 content_id>」的规范链接才优先采用；
 * 其它任意 http(s) 值（如第三方域名）一律忽略，回退为规范 URL
 * `https://www.douyin.com/video/{content_id}`。
 */
function candidateCanonicalUrl(content: MarketContent | null): string | null {
  if (!content || content.platform !== 'douyin' || !DOUYIN_VIDEO_ID_RE.test(content.content_id)) {
    return null
  }
  const provided = content.source_url?.trim()
  if (provided && douyinVideoIdFromUrl(provided) === content.content_id) {
    return provided
  }
  return `${DOUYIN_CANONICAL_BASE}${content.content_id}`
}

const candidateUrl = computed(() => candidateCanonicalUrl(pendingCandidate.value))
const candidateFillReason = computed(() => {
  const content = pendingCandidate.value
  if (!content) {
    return null
  }
  if (content.platform !== 'douyin') {
    return '仅支持抖音作品带入导入链接'
  }
  if (!DOUYIN_VIDEO_ID_RE.test(content.content_id)) {
    return '该来源未提供可导入的规范链接'
  }
  return null
})
const candidateTitle = computed(() => displayTitle(pendingCandidate.value))
const candidateProvider = computed(() => evidenceProviderLabel(pendingCandidate.value?.provider))

function openDiscovery(): void {
  if (discoveryBlockReason.value) {
    return
  }
  discoveryOpen.value = true
}

/** 关闭抽屉并把焦点交回触发按钮。 */
function closeDiscovery(): void {
  if (!discoveryOpen.value) {
    return
  }
  discoveryOpen.value = false
  void nextTick(() => discoveryTrigger.value?.focus())
}

function onUseInAnalysis(content: MarketContent): void {
  pendingCandidate.value = content
  pendingReplace.value = null
  closeDiscovery()
}

function applyCandidateLink(content: MarketContent, url: string): void {
  pendingReplace.value = null
  tab.value = 'link'
  sourceUrl.value = url
  candidateBound.value = { content_id: content.content_id, title: displayTitle(content) }
  importError.value = null
  importNotice.value = null
}

/** 「填入链接」：草稿为空直接填；已有不同链接先二次确认；合规勾选保持不动。 */
function fillCandidateLink(): void {
  const content = pendingCandidate.value
  const url = candidateUrl.value
  if (!content || !url) {
    return
  }
  const current = sourceUrl.value.trim()
  if (current && current !== url) {
    pendingReplace.value = { content, url }
    return
  }
  applyCandidateLink(content, url)
}

function confirmReplaceLink(): void {
  const pending = pendingReplace.value
  if (!pending) {
    return
  }
  applyCandidateLink(pending.content, pending.url)
}

function cancelReplaceLink(): void {
  pendingReplace.value = null
}

function cancelCandidate(): void {
  pendingCandidate.value = null
  pendingReplace.value = null
}

/** 同步重入锁：`disabled` 要等下一次 flush 才落到 DOM，同帧连点会进两次。 */
let importInFlight = false

/**
 * 导入（`VR-01`）。页头「开始仿写」与面板内「导入并拆解」**同一个入口**，
 * 所以合规门槛只有一处判定，不会出现「一个按钮能点、一个不能」。
 */
async function submitImport(): Promise<void> {
  if (importInFlight || importDisabled.value) {
    return
  }
  // 候选绑定校验：链接必须是抖音规范链接且作品 ID 等于选中的候选，否则阻断（一个请求都不发）
  let boundSourceId: string | null = null
  if (candidateBound.value && tab.value === 'link') {
    const linkedId = douyinVideoIdFromUrl(sourceUrl.value)
    if (!linkedId || linkedId !== candidateBound.value.content_id) {
      importError.value = '候选与链接不一致，已阻止导入'
      importNotice.value = null
      return
    }
    boundSourceId = candidateBound.value.content_id
  }
  importInFlight = true
  importBusy.value = true
  importError.value = null
  importNotice.value = null
  importRun.value = null
  ++importRunToken
  try {
    let objectId: string | null = null
    if (tab.value === 'video' && videoFile.value) {
      // 视频先落对象存储（私有直传），再拿 object_id 登记素材
      const uploaded = await uploadViralVideo(videoFile.value)
      objectId = uploaded.objectId
    }
    const body = buildImportBody(objectId)
    const beforeIds = new Set(rows.value.map((row) => row.viral_id))
    const accepted = await importViralItem(body, importIdempotencyKey(body))
    importNoticeTone.value = 'ok'
    importNotice.value =
      `已受理导入（202）：分析任务 ${accepted.run_id}，${importRunStatusLabel(accepted.status, false)}。` +
      '素材与结构拆解结果会在后台任务完成后出现在下方。' +
      (boundSourceId ? ` 来源：发现爆款 · 作品 ${boundSourceId}` : '')
    // 重置输入，保留合规勾选之外的状态；视频文件已用掉
    sourceUrl.value = ''
    sourceText.value = ''
    videoFile.value = null
    if (boundSourceId) {
      // 受理成功后解绑：候选条与绑定都不再保留
      candidateBound.value = null
      pendingReplace.value = null
      if (pendingCandidate.value?.content_id === boundSourceId) {
        pendingCandidate.value = null
      }
    }
    // 首响应没有 viral_id：刷新列表后按差集/来源定位并选中
    await listQuery.refetch()
    const created = locateImportedRow(beforeIds, body)
    if (created) {
      selectedViralId.value = created.viral_id
    }
    void trackImportRun(accepted, beforeIds, body)
  } catch (error) {
    importNoticeTone.value = 'bad'
    importError.value = describeError(error)
  } finally {
    importInFlight = false
    importBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// 导入历史（`VR-06`，游标分页）
// ---------------------------------------------------------------------------

const listQuery = useInfiniteQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'viral', 'items')),
  queryFn: ({ pageParam, signal }) =>
    listViralItems({ cursor: pageParam ?? null, limit: 20 }, signal),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  enabled: computed(() => session.authenticated && canEdit.value),
})

const rows = computed<ViralItemView[]>(
  () => listQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)
const listError = computed(() => asApiError(listQuery.error.value))
const listPending = computed(() => listQuery.isPending.value)

/** 当前样本（右栏用）：手动选中的那条，否则列表第一条。 */
const selectedViralId = ref<string | null>(null)
const selectedItem = computed<ViralItemView | null>(() => {
  const chosen = rows.value.find((row) => row.viral_id === selectedViralId.value)
  return chosen ?? rows.value[0] ?? null
})

const structureData = computed(() => structureRows(selectedItem.value?.structure ?? null))
const structureIsReady = computed(() => structureReady(selectedItem.value?.structure ?? null))
const structureGap = computed(() =>
  selectedItem.value ? structureGapText(selectedItem.value) : '',
)

/**
 * 当前样本直接取列表行：`VR-06` 的每条就是 `VR-02` 的完整视图（后端同一个
 * `_item_view`），所以**不额外发一个 `GET /viral-items/{id}`**。
 * 只有需要「刚被 worker 回写过的最新状态」时才靠列表 refetch 拿。
 */

// ---------------------------------------------------------------------------
// 仿写设置（`VR-03`）
// ---------------------------------------------------------------------------

const settings = reactive<{ writeStyle: string; platform: string }>({
  // 风格存**码**（real_life），显示中文；见 `WRITE_STYLE_OPTIONS` 的注释
  writeStyle: WRITE_STYLE_OPTIONS[0]?.value ?? 'real_life',
  platform: TARGET_PLATFORM_OPTIONS[0] ?? '抖音',
})
const rewriteBusy = ref(false)
const rewriteNotice = ref<string | null>(null)
const rewriteError = ref<string | null>(null)

const rewriteBlockReason = computed<string | null>(() => {
  if (!canEdit.value) {
    return '当前角色没有内容编辑能力'
  }
  if (!compliance.value) {
    return COMPLIANCE_BLOCK_REASON
  }
  if (!selectedItem.value) {
    return '请先在「导入历史」中选择一条素材'
  }
  if (!selectedItem.value.compliance_confirmed) {
    return '该素材未完成合规确认，不能发起仿写'
  }
  if (selectedItem.value.status === 'adapting') {
    return '该素材已有仿写任务在进行中'
  }
  return null
})

const rewriteDisabled = computed(() => Boolean(rewriteBlockReason.value) || rewriteBusy.value)

async function submitRewrite(): Promise<void> {
  const item = selectedItem.value
  if (!item || rewriteDisabled.value) {
    return
  }
  rewriteBusy.value = true
  rewriteError.value = null
  rewriteNotice.value = null
  try {
    const inputHash = await sha256Hex(
      JSON.stringify({
        viral_id: item.viral_id,
        source_revision: item.source_revision,
        write_style: settings.writeStyle,
        target_platform: settings.platform,
        variants_count: 3,
      }),
    )
    const accepted = await requestViralRewrite(
      item.viral_id,
      {
        write_style: settings.writeStyle,
        target_platform: settings.platform,
        variants_count: 3,
        knowledge_ids: [],
        input_hash: inputHash,
      },
      // 同一素材同一输入复用同一个键：连点不会排两次队
      `viral-rewrite:${item.viral_id}:${inputHash.slice(0, 32)}`,
    )
    rewriteNotice.value =
      `已受理改写请求（202，request_id=${accepted.request_id}），服务端状态「${itemStatusLabel(accepted.status)}」。` +
      '文案由后台任务生成，完成后会在下方「仿写结果」出现新版本。'
    await listQuery.refetch()
    await versionsQuery.refetch()
  } catch (error) {
    rewriteError.value = describeError(error)
  } finally {
    rewriteBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// 版本（`VR-07` 列表 + `VR-08` 详情）
// ---------------------------------------------------------------------------

const versionsQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'viral', 'versions', selectedItem.value?.viral_id ?? 'none'),
  ),
  queryFn: ({ signal }) =>
    listViralVersions(selectedItem.value?.viral_id ?? '', { limit: 20 }, signal),
  enabled: computed(() => Boolean(selectedItem.value) && canEdit.value),
})

const versionSummaries = computed(() => versionsQuery.data.value?.items ?? [])
const versionsError = computed(() => asApiError(versionsQuery.error.value))

const versionDetailsQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(
      context.scopeKey,
      'viral',
      'version-details',
      selectedItem.value?.viral_id ?? 'none',
      versionSummaries.value.map((version) => version.version_id).join(','),
    ),
  ),
  queryFn: async ({ signal }) =>
    Promise.all(
      versionSummaries.value.map((version) => getViralVersion(version.version_id, signal)),
    ),
  enabled: computed(() => versionSummaries.value.length > 0 && canEdit.value),
})

const versionDetails = computed<ViralVersionView[]>(() => versionDetailsQuery.data.value ?? [])

const selectedVersionId = ref<string | null>(null)
const selectedVersion = computed<ViralVersionView | null>(() => {
  const chosen = versionDetails.value.find((v) => v.version_id === selectedVersionId.value)
  return chosen ?? versionDetails.value[0] ?? null
})

const versionCards = computed(() =>
  versionDetails.value.map((detail) =>
    versionCard(detail, brandLabel.value, detail.version_id === selectedVersion.value?.version_id),
  ),
)

const compareOpen = ref(false)

/** 原版对比说明：只从真实字段拼，没有结构就直说。 */
const originalCompareText = computed(() => {
  const item = selectedItem.value
  if (!item) {
    return '尚未选择样本。'
  }
  const source =
    item.source_url ??
    (item.import_type === 'object' ? '已上传的爆款视频' : '粘贴的爆款文案（服务端未回传原文）')
  const parts = structureData.value
    .filter((row) => row.value)
    .map((row) => `${row.label}：${row.value}`)
  const structureText = parts.length > 0 ? parts.join('；') : '结构尚未拆解，暂无对比依据'
  return `原版：${source}（${sourceLabel(item.import_type)}）· ${structureText}。仿写版本保留结构、替换品牌与场景。`
})

// ---------------------------------------------------------------------------
// 报价（AC-12）+ 交接生产（VR-05）
// ---------------------------------------------------------------------------

const quote = ref<PointsQuoteView | null>(null)
const quoteBusy = ref(false)
const quoteError = ref<ApiError | null>(null)
const handoffBusy = ref(false)
const handoffNotice = ref<string | null>(null)
const handoffError = ref<string | null>(null)
const handoffResult = ref<ViralHandoffAccepted | null>(null)

const versionHash = computed(() =>
  selectedVersion.value ? versionFingerprint(selectedVersion.value) : '',
)

async function loadQuote(): Promise<void> {
  const version = selectedVersion.value
  quote.value = null
  quoteError.value = null
  if (!version) {
    return
  }
  quoteBusy.value = true
  try {
    quote.value = await requestViralHandoffQuote(
      (await sha256Hex(`${version.version_id}:${versionHash.value}`)).slice(0, 64),
    )
  } catch (error) {
    quoteError.value = asApiError(error)
  } finally {
    quoteBusy.value = false
  }
}

/**
 * 只在**换版本**时重置交接状态。
 *
 * 不能 `watch(selectedVersion)`：交接成功后 `VR-07/08` 会 refetch，返回的是
 * 新对象，computed 的身份变了但版本没变——那样会把刚拿到的任务号、幂等键
 * 一起清掉，用户点完生产却看不到结果。
 */
watch(
  () => selectedVersion.value?.version_id ?? null,
  (next) => {
    selectedVersionId.value = next
    handoffResult.value = null
    handoffNotice.value = null
    handoffError.value = null
    void loadQuote()
  },
)

const handoffBlockReason = computed<string | null>(() => {
  if (!canEdit.value) {
    return '当前角色没有内容编辑能力'
  }
  // 硬门槛：原型 `viralProduce` 会绕过这一条直接生产，本页不允许
  if (!compliance.value) {
    return COMPLIANCE_BLOCK_REASON
  }
  if (session.writeCredentialsMissing) {
    return '会话写凭据已失效，请重新登录后再提交生产'
  }
  if (!selectedItem.value) {
    return '请先在「导入历史」中选择一条素材'
  }
  if (!selectedVersion.value) {
    return '还没有可进入生产的仿写版本'
  }
  if (quoteBusy.value) {
    return '正在获取生产报价…'
  }
  if (!quote.value) {
    const detail = quoteError.value
      ? `报价不可用：${quoteError.value.message}`
      : '尚未拿到生产报价'
    return detail
  }
  return null
})

const handoffDisabled = computed(() => Boolean(handoffBlockReason.value) || handoffBusy.value)

/**
 * 交接的**同步**重入锁。
 *
 * 为什么不用 `handoffBusy` 一个 ref 兜住：`disabled` 属性要等 Vue 下一次
 * flush 才落到 DOM，同一帧里连发两个 click 就可能都进到函数体。这是**同步
 * 变量**，进入函数的第一条语句就置位，第二次调用直接返回。
 * 后端还按 `Idempotency-Key` 兜底（同一版本只会有一个生产任务），
 * 但「一个意图只发一次请求」是 UI 自己该守的。
 */
let handoffInFlight = false

async function submitHandoff(): Promise<void> {
  if (handoffInFlight) {
    return
  }
  const version = selectedVersion.value
  const currentQuote = quote.value
  if (!version || !currentQuote || handoffDisabled.value) {
    return
  }
  handoffInFlight = true
  handoffBusy.value = true
  handoffError.value = null
  handoffNotice.value = null
  try {
    // 1) 草稿版本先走 VR-04 确认（锁版本 + 合规硬门槛）
    if (version.status === 'draft') {
      await confirmViralVersion(version.version_id, {
        version_hash: versionHash.value,
        compliance_confirmed: true,
      })
    }
    // 2) VR-05 交接：幂等键按版本派生，连点两次后端只建一个任务
    const result = await handoffViralVersion(version.version_id, {
      quote: {
        pricing_policy_id: currentQuote.pricing_policy_id,
        quoted_points: currentQuote.cost_points,
      },
      confirmed: true,
    })
    handoffResult.value = result
    handoffNotice.value =
      `已提交（202）：生产任务 ${result.task_id ?? '待生产域回填'}，服务端状态「${productionStatusLabel(result.status)}」，` +
      `冻结 ${currentQuote.cost_points} 点，交接记录 ${result.vv_id}。`
    await versionsQuery.refetch()
    await versionDetailsQuery.refetch()
  } catch (error) {
    handoffError.value = describeError(error)
  } finally {
    handoffInFlight = false
    handoffBusy.value = false
  }
}

/** 复制脚本：不是接口调用，但要给真实结果（成功/失败都说）。 */
const copyNotice = ref<string | null>(null)
async function copyScript(): Promise<void> {
  const version = selectedVersion.value
  if (!version) {
    return
  }
  try {
    await navigator.clipboard.writeText(version.adapted_script)
    copyNotice.value = `已复制 v${version.version_no} 的脚本全文`
  } catch {
    copyNotice.value = '浏览器拒绝了剪贴板写入，请手动选中复制'
  }
}

// ---------------------------------------------------------------------------
// 软删（VR-09）：二次确认 + 写明「软删，保留审计记录」
// ---------------------------------------------------------------------------

const deleteTarget = ref<ViralItemView | null>(null)
const deleteBusy = ref(false)
const deleteError = ref<string | null>(null)
const deleteNotice = ref<string | null>(null)

function askDelete(item: ViralItemView): void {
  deleteError.value = null
  deleteTarget.value = item
}

function cancelDelete(): void {
  if (deleteBusy.value) {
    return
  }
  deleteTarget.value = null
  deleteError.value = null
}

async function confirmDelete(): Promise<void> {
  const target = deleteTarget.value
  if (!target || deleteBusy.value) {
    return
  }
  deleteBusy.value = true
  deleteError.value = null
  try {
    const result = await deleteViralItem(target.viral_id, target.revision)
    deleteNotice.value = `已软删 ${result.viral_id}（deleted_at=${formatDateTime(result.deleted_at)}，状态「${itemStatusLabel(result.status)}」）。行保留供审计，可联系管理员恢复。`
    deleteTarget.value = null
    if (selectedViralId.value === result.viral_id) {
      selectedViralId.value = null
    }
    await listQuery.refetch()
    await versionsQuery.refetch()
  } catch (error) {
    deleteError.value = describeError(error)
  } finally {
    deleteBusy.value = false
  }
}

function goHome(): void {
  void router.push({ name: 'home' })
}

function selectRow(item: ViralItemView): void {
  selectedViralId.value = item.viral_id
  selectedVersionId.value = null
  handoffNotice.value = null
  handoffError.value = null
}

/** 交接状态地址（服务端给，不自己拼）。 */
const handoffStatusUrl = computed(() => handoffResult.value?.status_url ?? '')
const handoffEventUrl = computed(() => handoffResult.value?.events_url ?? '')
/** 报价点数文案。 */
const quoteText = computed(() => {
  if (quoteBusy.value) {
    return '正在获取报价…'
  }
  if (quote.value) {
    return `生产将冻结 ${quote.value.cost_points} 点（定价 ${quote.value.pricing_policy_id}，动作 ${VIRAL_HANDOFF_ACTION}）`
  }
  if (quoteError.value) {
    return `报价不可用：${quoteError.value.message}`
  }
  return '选择版本后展示真实报价'
})
</script>

<template>
  <div class="sr-viral">
    <!-- 1. pageHead -->
    <header class="page-head">
      <div>
        <h1 class="page-title">爆款仿写 Agent</h1>
        <div class="page-sub">拆解爆款结构，结合自有品牌素材生成适配脚本，不直接搬运</div>
      </div>
      <div class="page-actions">
        <button type="button" class="btn-ghost" @click="goHome">返回创作</button>
        <button
          type="button"
          class="btn-primary"
          :disabled="importDisabled"
          :title="importBlockReason ?? undefined"
          @click="submitImport"
        >
          {{ importBusy ? '提交中…' : '开始仿写' }}
        </button>
      </div>
    </header>

    <States
      v-if="!session.authenticated"
      kind="permission"
      title="需要先登录"
      description="爆款素材会被写入服务端核验过的租户/工作空间/素材库范围，登录后才会加载。"
    />

    <States
      v-else-if="!canEdit"
      kind="permission"
      title="当前角色没有内容编辑能力"
      description="导入爆款、查看结构拆解与交接生产都要求 content_edit 能力，请联系租户管理员调整授权。"
    />

    <template v-else>
      <!-- 系统性提示：节点 / 列表错误。面向用户只说「没读到数据 + 怎么办」，不带内部标识 -->
      <div v-if="nodesError" class="hint hint--error" data-testid="viral-nodes-error">
        暂未加载到业务数据，请先在页头选择工作空间与素材库后再试。
        <button type="button" class="link" @click="nodesQuery.refetch()">重试</button>
      </div>

      <div class="grid-2">
        <!-- ================= 左栏 ================= -->
        <section class="panel">
          <!-- 2. 导入爆款 -->
          <div class="panel-head">
            <div>
              <h3>导入爆款</h3>
              <div class="sub">每次导入必现合规声明</div>
            </div>
            <button
              ref="discoveryTrigger"
              type="button"
              class="btn-ghost btn-sm"
              data-testid="viral-open-discovery"
              :disabled="Boolean(discoveryBlockReason)"
              :title="discoveryBlockReason ?? undefined"
              @click="openDiscovery"
            >
              发现爆款
            </button>
          </div>

          <!-- 2.0 发现爆款候选条：只回填来源，不覆盖草稿、不自动提交 -->
          <section
            v-if="pendingCandidate"
            class="candidate-bar"
            data-testid="viral-candidate-bar"
            aria-label="发现爆款候选"
          >
            <p class="candidate-bar__text" role="status">
              已选候选：{{ candidateTitle }}（作品 ID {{ pendingCandidate.content_id }}，来源
              {{ candidateProvider }}）
            </p>
            <div class="row">
              <button
                type="button"
                class="btn-primary btn-sm"
                data-testid="viral-candidate-fill"
                :disabled="Boolean(candidateFillReason)"
                :title="candidateFillReason ?? undefined"
                @click="fillCandidateLink"
              >
                填入链接
              </button>
              <span v-if="candidateFillReason" class="small muted">{{ candidateFillReason }}</span>
              <button
                type="button"
                class="btn-ghost btn-sm"
                data-testid="viral-candidate-cancel"
                @click="cancelCandidate"
              >
                取消
              </button>
            </div>
          </section>

          <div class="import-tabs" role="tablist" aria-label="导入方式">
            <button
              v-for="option in IMPORT_TABS"
              :key="option.value"
              type="button"
              role="tab"
              class="chip-btn"
              :class="{ active: tab === option.value }"
              :aria-selected="tab === option.value"
              @click="switchTab(option.value)"
            >
              {{ option.label }}
            </button>
          </div>

          <!-- 2a. 链接 / 文案：`.field` + textarea。文案逐字照原型 -->
          <div v-if="tab === 'link'" class="field">
            <label for="viral-link">爆款链接</label>
            <textarea
              id="viral-link"
              v-model="sourceUrl"
              :placeholder="'粘贴抖音 / 小红书 / 视频号链接'"
              rows="3"
            />
            <p class="field-note">链接只登记来源，不会访问任意地址；结构拆解需要可读文案，无法提取时请改用「粘贴文案」导入。</p>
          </div>

          <div v-else-if="tab === 'text'" class="field">
            <label for="viral-text">爆款标题与口播文案</label>
            <textarea
              id="viral-text"
              v-model="sourceText"
              placeholder="粘贴爆款标题与口播文案"
              rows="5"
            />
            <p class="field-note">系统将识别钩子与叙事节奏；结构拆解结果由后台任务回写。</p>
          </div>

          <!-- 2b. 视频：`.import-box` + 文件名小字 -->
          <div v-else class="import-box">
            <label class="import-box__label" for="viral-video">
              点击上传爆款视频（mp4 / mov，≤100MB）
            </label>
            <input
              id="viral-video"
              class="import-box__input"
              type="file"
              accept="video/mp4,video/quicktime,.mp4,.mov"
              @change="onVideoChange"
            />
            <p class="small muted">点击上方文字即可选择本地文件。</p>
            <div class="small muted">{{ videoFileName }}</div>
            <p v-if="videoError" class="field-note field-note--bad">{{ videoError }}</p>
          </div>

          <!-- 3. 合规声明 + 勾选 -->
          <div class="notice">{{ COMPLIANCE_NOTICE }}</div>

          <div class="checkline">
            <input id="viral-compliance" v-model="compliance" type="checkbox" />
            <label for="viral-compliance">{{ COMPLIANCE_CHECK_LABEL }}</label>
          </div>

          <div class="row">
            <button
              type="button"
              class="btn-primary btn-sm"
              :disabled="importDisabled"
              :title="importBlockReason ?? undefined"
              @click="submitImport"
            >
              {{ importBusy ? '导入中…' : '导入并拆解' }}
            </button>
            <span v-if="importBlockReason" class="small muted">{{ importBlockReason }}</span>
          </div>

          <p v-if="importError" class="hint hint--error" role="alert">导入失败：{{ importError }}</p>
          <p
            v-else-if="importNotice"
            class="hint"
            :class="importNoticeTone === 'bad' ? 'hint--error' : 'hint--ok'"
            role="status"
          >
            {{ importNotice }}
          </p>
          <p v-if="importRunLine" class="hint" role="status">{{ importRunLine }}</p>

          <div class="divider" />

          <!-- 4. 导入历史（真实数据） -->
          <div class="panel-head">
            <div>
              <h3>导入历史</h3>
              <div class="sub">可回溯复用历史爆款记录</div>
            </div>
          </div>

          <States v-if="listPending" kind="loading" />

          <States
            v-else-if="listError"
            kind="error"
            :title="listError.message"
            :trace-id="listError.traceId"
            retryable
            @retry="listQuery.refetch()"
          />

          <States
            v-else-if="rows.length === 0"
            kind="empty"
            title="还没有导入过爆款"
            description="用上面的链接 / 视频 / 文案登记第一条素材，导入后可在这里回溯。"
          />

          <table v-else class="viral-table">
            <thead>
              <tr>
                <th scope="col">爆款</th>
                <th scope="col">来源</th>
                <th scope="col">状态</th>
                <th scope="col">导入时间</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="item in rows"
                :key="item.viral_id"
                :class="{ 'is-selected': item.viral_id === selectedItem?.viral_id }"
              >
                <td>
                  <button type="button" class="tname" @click="selectRow(item)">
                    {{ itemTitle(item) }}
                  </button>
                  <button
                    type="button"
                    class="row-del"
                    :aria-label="`软删素材 ${item.viral_id}`"
                    @click="askDelete(item)"
                  >
                    删除
                  </button>
                </td>
                <td>{{ importTypeHint(item.import_type) }}</td>
                <td>
                  <span class="chip" :class="itemStatusTone(item.status)">
                    {{ itemStatusLabel(item.status) }}
                  </span>
                </td>
                <td>{{ formatDateTime(item.created_at) }}</td>
              </tr>
            </tbody>
          </table>

          <p v-if="deleteNotice" class="hint hint--ok" role="status">{{ deleteNotice }}</p>

          <div v-if="listQuery.hasNextPage.value" class="row">
            <button
              type="button"
              class="btn-ghost btn-sm"
              :disabled="listQuery.isFetchingNextPage.value"
              @click="listQuery.fetchNextPage()"
            >
              {{ listQuery.isFetchingNextPage.value ? '加载中…' : '加载更多' }}
            </button>
          </div>
        </section>

        <!-- ================= 右栏 ================= -->
        <aside class="stack">
          <!-- 5. 结构拆解报告 -->
          <section class="panel">
            <div class="panel-head">
              <div>
                <h3>结构拆解报告</h3>
                <div class="sub">
                  当前样本：{{ selectedItem ? itemTitle(selectedItem, 20) : '尚未选择样本' }}
                </div>
              </div>
              <span class="chip p">可读可追踪</span>
            </div>

            <div v-if="!selectedItem" class="struct-empty">
              还没有可拆解的样本：先在左侧导入，或从「导入历史」里选一条。
            </div>

            <template v-else>
              <div class="structure">
                <div v-for="row in structureData" :key="row.key" class="struct-item">
                  <b>{{ row.label }}</b>
                  <p v-if="row.value">{{ row.value }}</p>
                  <p v-else class="struct-item__missing">该维度暂无拆解结果</p>
                </div>
              </div>

              <p v-if="!structureIsReady" class="hint hint--warn">{{ structureGap }}</p>

              <p class="small muted">
                素材 {{ selectedItem.viral_id }} · 输入版本 r{{ selectedItem.source_revision }} ·
                权利声明 {{ selectedItem.rights_declared ? '已声明' : '未声明' }} ·
                合规 {{ selectedItem.compliance_confirmed ? '已确认' : '未确认' }}
                <template v-if="selectedItem.infringement_risk"> · 检测到侵权风险，限制直搬</template>
              </p>

              <div class="row">
                <RouterLink
                  class="btn-ghost btn-sm link-btn"
                  :to="{ path: '/viral/report', query: { viral_id: selectedItem.viral_id } }"
                >
                  完整分析报告
                </RouterLink>
                <RouterLink
                  class="btn-ghost btn-sm link-btn"
                  :to="{ path: '/viral/result', query: { viral_id: selectedItem.viral_id } }"
                >
                  结果详情
                </RouterLink>
              </div>
            </template>
          </section>

          <!-- 6. 仿写设置 -->
          <section class="panel">
            <div class="panel-head">
              <div>
                <h3>仿写设置</h3>
                <div class="sub">
                  <template v-if="brandName">绑定 {{ brandName }} 品牌素材库（RAG）</template>
                  <template v-else>绑定当前品牌素材库（RAG）</template>
                </div>
              </div>
            </div>

            <div class="form-grid">
              <div class="field">
                <label for="viral-style">仿写风格</label>
                <select id="viral-style" v-model="settings.writeStyle">
                  <option v-for="option in WRITE_STYLE_OPTIONS" :key="option.value" :value="option.value">
                    {{ option.label }}
                  </option>
                </select>
              </div>
              <div class="field">
                <label for="viral-platform">目标平台</label>
                <select id="viral-platform" v-model="settings.platform">
                  <option v-for="option in TARGET_PLATFORM_OPTIONS" :key="option" :value="option">
                    {{ option }}
                  </option>
                </select>
              </div>
            </div>

            <div class="hint">生成结果与原版结构相似但文案不同，自动植入品牌与产品信息。</div>

            <div class="row">
              <button
                type="button"
                class="btn-ghost btn-sm"
                :disabled="rewriteDisabled"
                :title="rewriteBlockReason ?? undefined"
                @click="submitRewrite"
              >
                {{ rewriteBusy ? '提交中…' : '按当前设置发起仿写' }}
              </button>
              <span v-if="rewriteBlockReason" class="small muted">{{ rewriteBlockReason }}</span>
            </div>

            <p v-if="rewriteError" class="hint hint--error" role="alert">
              发起仿写失败：{{ rewriteError }}
            </p>
            <p v-else-if="rewriteNotice" class="hint hint--ok" role="status">{{ rewriteNotice }}</p>
          </section>
        </aside>
      </div>

      <!-- 7. 仿写结果 -->
      <section class="panel mt">
        <div class="panel-head">
          <div>
            <h3>仿写结果</h3>
            <div class="sub">多版本与原版对比，确认后一键进入内容生产</div>
          </div>
          <button
            type="button"
            class="chip-btn"
            :class="{ active: compareOpen }"
            :aria-pressed="compareOpen"
            @click="compareOpen = !compareOpen"
          >
            原版对比
          </button>
        </div>

        <div v-if="compareOpen" class="notice">{{ originalCompareText }}</div>

        <States v-if="versionsQuery.isPending.value" kind="loading" />

        <States
          v-else-if="versionsError"
          kind="error"
          :title="versionsError.message"
          :trace-id="versionsError.traceId"
          retryable
          @retry="versionsQuery.refetch()"
        />

        <div v-else-if="versionDetails.length === 0" class="struct-empty">
          还没有仿写版本：先按上面的设置发起仿写。版本由后台任务生成，完成后会出现在这里。
        </div>

        <template v-else>
          <div class="version-list">
            <button
              v-for="card in versionCards"
              :key="card.versionId"
              type="button"
              class="version"
              :class="{ active: card.selected }"
              :aria-pressed="card.selected"
              @click="selectedVersionId = card.versionId"
            >
              <div class="vh">
                <b>{{ card.badge }}</b>
                <span class="chip" :class="card.chipTone">{{ card.chipLabel }}</span>
              </div>
              <p>「{{ card.title }}」</p>
              <small class="muted">{{ card.summary }}</small>
              <small class="muted">{{ card.meta }}</small>
            </button>
          </div>

          <p class="small muted">{{ quoteText }}</p>

          <div class="row">
            <button
              type="button"
              class="btn-primary"
              :disabled="handoffDisabled"
              :title="handoffBlockReason ?? undefined"
              @click="submitHandoff"
            >
              {{ handoffBusy ? '提交中…' : '选中版本进入生产 →' }}
            </button>
            <button
              type="button"
              class="btn-ghost"
              :disabled="!selectedVersion"
              @click="copyScript"
            >
              复制脚本
            </button>
            <span v-if="handoffBlockReason" class="small muted">{{ handoffBlockReason }}</span>
          </div>

          <p v-if="copyNotice" class="hint" role="status">{{ copyNotice }}</p>

          <div v-if="handoffError" class="hint hint--error" role="alert">
            提交生产失败：{{ handoffError }}
          </div>
          <div v-else-if="handoffNotice" class="hint hint--ok" role="status">
            <p>{{ handoffNotice }}</p>
            <p class="small">同一版本重复提交不会重复建单。</p>
            <p v-if="handoffStatusUrl" class="small">
              状态地址：<a :href="handoffStatusUrl">{{ handoffStatusUrl }}</a>
            </p>
            <p v-if="handoffEventUrl" class="small">
              事件地址：<a :href="handoffEventUrl">{{ handoffEventUrl }}</a>
            </p>
          </div>
        </template>
      </section>
      <!-- 8. 发现爆款抽屉（页内模态，不新增路由） -->
      <MarketDiscoveryDrawer
        v-if="discoveryOpen"
        @close="closeDiscovery"
        @use-in-analysis="onUseInAnalysis"
      />
    </template>

    <!-- 替换草稿链接二次确认（确认前不改草稿） -->
    <div
      v-if="pendingReplace"
      class="vd"
      role="dialog"
      aria-modal="true"
      aria-labelledby="viral-replace-title"
      data-testid="viral-replace-dialog"
    >
      <div class="vd__card">
        <h2 id="viral-replace-title">替换草稿中的爆款链接？</h2>
        <p class="small muted">
          草稿已有链接 <code>{{ sourceUrl.trim() }}</code
          >，将替换为候选作品的受控链接 <code>{{ pendingReplace.url }}</code
          >。取消则草稿保持原样；替换只改「爆款链接」，不会改合规勾选，也不会自动提交导入。
        </p>
        <div class="vd__foot">
          <button type="button" class="btn-ghost" data-testid="viral-replace-cancel" @click="cancelReplaceLink">
            取消
          </button>
          <button
            type="button"
            class="btn-primary"
            data-testid="viral-replace-confirm"
            @click="confirmReplaceLink"
          >
            确认替换链接
          </button>
        </div>
      </div>
    </div>

    <!-- 软删二次确认（`VR-09` 是软删，不是物理删） -->
    <div v-if="deleteTarget" class="vd" role="dialog" aria-modal="true" aria-labelledby="viral-del-title">
      <div class="vd__card">
        <h2 id="viral-del-title">删除这条爆款素材？</h2>
        <p class="small muted">
          将软删 <code>{{ deleteTarget.viral_id }}</code>
          （{{ itemTitle(deleteTarget, 24) }}）。删除只落 `deleted_at` 并标记为已归档，
          <b>软删，保留审计记录</b>；不物理删除版本，已交接的生产任务仍可追溯。
        </p>
        <p v-if="deleteError" class="hint hint--error">{{ deleteError }}</p>
        <div class="vd__foot">
          <button type="button" class="btn-ghost" :disabled="deleteBusy" @click="cancelDelete">取消</button>
          <button type="button" class="btn-primary" :disabled="deleteBusy" @click="confirmDelete">
            {{ deleteBusy ? '删除中…' : '确认软删' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.candidate-bar {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
  padding: var(--sr-space-2, 8px) var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-primary, #6c4cf6);
  border-radius: var(--sr-radius-md, 8px);
  background: var(--sr-color-surface-weak, #f5f5fa);
}

.candidate-bar__text {
  margin: 0;
  font-size: 13px;
  overflow-wrap: anywhere;
}
</style>
