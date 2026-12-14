<script setup lang="ts">
/**
 * P-026 `/agent` 与 P-027 `/agent/:conversationId` —— **同一个组件两条路由**。
 *
 * `23` §3 原文：
 * - P-026「本人会话列表/新建；**不展示团队会话**」
 * - P-027「同一页面恢复本人消息/本轮 run/SSE；**无权统一不可用**」
 *
 * ## 不展示团队会话 = 不靠前端过滤
 *
 * 后端 `conversation.py` 的每条查询都把 `owner_account_id` 取自认证上下文，
 * 并在 SQL 里过滤（`03` §11「owner 字段不接受客户端赋值」）。前端**不再筛一遍**：
 * 自己筛会让「页面上看不到」变成一种错觉——真正的原因是后端没给，
 * 前端筛只是在掩饰。这里不做 `filter(...)`，只确认接口是 `/conversations`。
 *
 * ## 无权与不存在统一不可用
 *
 * `CH-02` 对「别人的会话」和「不存在」都回 404（防枚举）。所以页面统一显示
 * 「会话不存在或无权访问」，**不区分**，也**不自动跳走**——静默跳回列表会让
 * 用户以为会话被删了。
 *
 * ## SSE 复用 `app/providers/sse.ts`
 *
 * 不重写客户端：断线退避、`seq` 缺口检测、终态关流都在那个模块里。
 * 这里只做它不该做的三件事：把 `message.final` 合并进消息列表、
 * 用 `onControl` 接住无序号的 `turn.status` 控制帧、在**连接非 open** 时才用
 * `CH-05` 轮询兜底（见 `startPolling` 注释）。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { openRunStream } from '@/app/providers/sse'
import type { RunStreamHandle } from '@/app/providers/sse'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import type {
  BusinessNodeView,
  ConversationCreateRequest,
  ConversationMessagePage,
  ConversationMessageView,
  ConversationPage,
  ConversationQuotationView,
  ConversationTurnAccepted,
  ConversationTurnCancelled,
  ConversationTurnView,
  ConversationView,
  Page,
} from '@/shared/api/types'
import {
  conversationStatusLabel,
  formatMessageTime,
  isTerminalTurn,
  mergeMessages,
  turnStatusLabel,
} from '@/features/agent-chat/agentChat'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const CONVERSATIONS = '/api/v1/conversation/conversations'
const NODES_PATH = '/api/v1/asset/business-nodes'
/** 单会话最多往回翻 5 页（1000 条）；再早的历史不加载，并明确告知。 */
const MAX_MESSAGE_PAGES = 5
const MESSAGE_PAGE_SIZE = 200
/** 轮次进行中的状态轮询间隔（秒级即可：`CH-07` 本身是 0.5s 轮询的读接口）。 */

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const context = useContextStore()
const queryClient = useQueryClient()
const accessLost = ref(false)

const baseOf = (id: string) => `${CONVERSATIONS}/${id}`

const conversationId = computed(() => {
  const raw = route.params.conversationId
  return typeof raw === 'string' && raw ? raw : null
})
const canUse = computed(() => session.hasCapability(CAPABILITY.CONVERSATION_USE))
/** 新建/发轮次都要求服务端已选定 workspace+library（`Scope.location()`）。 */
const scopeReady = computed(() => Boolean(session.workspaceId && session.libraryId))

// ---------------------------------------------------------------------------
// 会话列表：游标追加，所以不用 useQuery（它的 key 带游标会变成「替换」）
// ---------------------------------------------------------------------------

const conversations = ref<ConversationView[]>([])
const nextCursor = ref<string | null>(null)
const listLoading = ref(false)
const listError = ref<ApiError | null>(null)
const listLoaded = ref(false)

async function loadConversations(reset = false): Promise<void> {
  if (listLoading.value) {
    return
  }
  const cursor = reset ? null : nextCursor.value
  listLoading.value = true
  listError.value = null
  try {
    const page = await api.get<ConversationPage>(CONVERSATIONS, {
      query: { limit: 20, ...(cursor ? { after_seq: cursor } : {}) },
    })
    conversations.value = reset ? page.items : [...conversations.value, ...page.items]
    nextCursor.value = page.next_cursor
    listLoaded.value = true
  } catch (error) {
    listError.value = error instanceof ApiError ? error : null
  } finally {
    listLoading.value = false
  }
}

// ---------------------------------------------------------------------------
// 会话详情（含标题/状态/revision —— 发轮次要 If-Match 用这个 revision）
// ---------------------------------------------------------------------------

const detailQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'conversation', 'detail', conversationId.value ?? '-'),
  ),
  queryFn: ({ signal }) =>
    api.get<ConversationView>(baseOf(conversationId.value as string), { signal }),
  enabled: computed(() => Boolean(conversationId.value) && session.authenticated),
})

const detail = computed(() => detailQuery.data.value ?? null)
const detailError = computed(() => {
  const value = detailQuery.error.value
  return value instanceof ApiError ? value : null
})
const detailUnavailable = computed(
  () => accessLost.value || (Boolean(conversationId.value) && detailError.value?.code === 'E0004'),
)

// ---------------------------------------------------------------------------
// 消息
// ---------------------------------------------------------------------------

const messages = ref<ConversationMessageView[]>([])
const messagesLoading = ref(false)
const messagesError = ref<ApiError | null>(null)
const messagesTruncated = ref(false)

async function loadMessages(id: string): Promise<void> {
  const epoch = context.epoch
  messagesLoading.value = true
  messagesError.value = null
  const collected: ConversationMessageView[] = []
  let after: string | number = 0
  let truncated = true
  try {
    for (let page = 0; page < MAX_MESSAGE_PAGES; page += 1) {
      const res: ConversationMessagePage = await api.get<ConversationMessagePage>(`${baseOf(id)}/messages`, {
        query: { after_seq: after, limit: MESSAGE_PAGE_SIZE },
      })
      if (context.epoch !== epoch || conversationId.value !== id) return
      collected.push(...res.items)
      if (!res.has_more || res.next_cursor === null) {
        truncated = false
        break
      }
      after = res.next_cursor
    }
    if (context.epoch !== epoch || conversationId.value !== id) return
    messages.value = mergeMessages(messages.value, collected)
    messagesTruncated.value = truncated
  } catch (error) {
    if (context.epoch === epoch && conversationId.value === id) messagesError.value = error instanceof ApiError ? error : null
  } finally {
    if (context.epoch === epoch && conversationId.value === id) messagesLoading.value = false
  }
}

// ---------------------------------------------------------------------------
// 本轮 run / SSE
// ---------------------------------------------------------------------------

const activeTurnId = ref<string | null>(null)
const turnStatus = ref<string | null>(null)
const streamError = ref<ApiError | null>(null)
let subscriptionVersion = 0
let stream: RunStreamHandle | null = null


/**
 * 「流疑似停滞」告警阈值：连接 `open` 但这么久**一帧都没收到**就提示用户。
 *
 * 为什么不是轮询：这里**只翻一个布尔量**，不重拉数据、不改任务状态。
 * 静默轮询（哪怕 30s 一次）会把「状态帧被中间层吞掉」这类问题永远兜住，
 * 测试永远绿；显式告警则把「可能卡住了」交给用户判断，并给出可执行的出口。
 * 任务可能仍在服务端正常跑，所以绝不能显示成「失败」。
 */
const STALL_WARN_MS = 30_000
const streamStalled = ref(false)
let stallTimer: ReturnType<typeof setTimeout> | null = null
let connectionOpen = false

function clearStallTimer(): void {
  if (stallTimer !== null) {
    clearTimeout(stallTimer)
    stallTimer = null
  }
}

/** 重新开始 30s 计时：只在连接 `open` 时计，断线期间由重连提示负责。 */
function armStallTimer(): void {
  clearStallTimer()
  if (!connectionOpen) {
    return
  }
  stallTimer = setTimeout(() => {
    stallTimer = null
    if (connectionOpen) {
      streamStalled.value = true
    }
  }, STALL_WARN_MS)
}

/** 收到**任意**帧（消息 / 控制帧）都算这条流还活着。 */
function noteStreamActivity(): void {
  streamStalled.value = false
  armStallTimer()
}

/**
 * 用户手动点「刷新」：这是**用户主动**动作，不是自动重拉。
 *
 * 除了重拉消息，还要**单次**核对轮次状态——否则会出现这种死局：终态帧被吞、
 * 消息其实已经落库，用户刷新后看到了回答，但 `activeTurnId` 仍非空，
 * 输入框一直以「上一轮还在进行」为灰，再也不会恢复。这不是轮询（只在点击时
 * 发生一次），也不改变「停滞提示不伪装成轮询」的初衷。
 */
function refreshFromStall(): void {
  const id = conversationId.value
  if (!id) return
  const turnId = activeTurnId.value
  if (turnId) void subscribe(turnId)
  else void loadMessages(id)
}

function closeStream(): void {
  subscriptionVersion += 1
  stream?.close()
  stream = null
  // 关流后不再有帧可等：停滞计时必须一起停，否则终态后还会弹「无响应」
  connectionOpen = false
  streamStalled.value = false
  clearStallTimer()
}

function stopPolling(): void { /* No automatic poll fallback; recovery has one shared budget. */ }

async function subscribe(turnId: string): Promise<void> {
  const id = conversationId.value
  if (!id) return
  closeStream()
  const version = ++subscriptionVersion, epoch = context.epoch
  const current = () => version === subscriptionVersion && context.epoch === epoch && conversationId.value === id
  streamError.value = null
  async function bootstrap(): Promise<{ cursor: string }> {
    let cursor = ''
    const turn = await api.get<ConversationTurnView>(`${baseOf(id!)}/turns/${turnId}`, {
      onResponseHeaders: headers => { cursor = headers.get('X-SR-Event-Cursor') ?? '' },
    })
    if (!current()) throw new ApiError({ kind: 'abort', message: '上下文已切换' })
    turnStatus.value = turn.status
    await loadMessages(id!)
    if (messagesError.value) throw messagesError.value
    if (!current()) throw new ApiError({ kind: 'abort', message: '上下文已切换' })
    if (!cursor) throw new ApiError({ kind: 'network', message: '此历史轮次没有可续传事件源，请手动刷新' })
    if (isTerminalTurn(turn.status)) activeTurnId.value = null
    return { cursor }
  }
  try {
    const initial = await bootstrap()
    if (!current()) return
    stream = openRunStream(`${baseOf(id)}/turns/${turnId}/events`, {
      resumeCursor: initial.cursor,
      refreshCursor: bootstrap,
      getEpoch: () => current() ? context.epoch : -1,
      onActivity: noteStreamActivity,
      onControl: () => noteStreamActivity(),
      onSnapshot: snapshot => {
        if (!current()) return
        noteStreamActivity()
        turnStatus.value = snapshot.status
        if (snapshot.terminal) { activeTurnId.value = null; void loadMessages(id) }
      },
      onEvent: event => {
        if (!current()) return
        noteStreamActivity()
        const payload = event.payload as Partial<ConversationMessageView> & { status?: string } | null
        if (event.type === 'turn.status') { turnStatus.value = payload?.status ?? null; return }
        if (event.type !== 'message.final' || !payload?.message_id || !/^(0|[1-9][0-9]*)$/.test(String(payload.seq))) return
        messages.value = mergeMessages(messages.value, [{
          message_id: payload.message_id, turn_id: payload.turn_id ?? turnId,
          seq: payload.seq!, message_revision: payload.message_revision ?? 0,
          role: payload.role ?? 'assistant', status: payload.status ?? 'completed',
          content_text: payload.content_text ?? '', citations: [], redacted_at: null,
          created_at: payload.created_at ?? '',
        }])
      },
      onConnection: connection => {
        connectionOpen = connection.state === 'open'
        if (connectionOpen) noteStreamActivity()
        else { clearStallTimer(); streamStalled.value = false }
      },
      onFatal: error => { if (current()) { streamError.value = error; if ([401, 403, 404].includes(error.httpStatus)) { messages.value = []; conversations.value = []; draft.value = ''; accessLost.value = true; queryClient.removeQueries({ queryKey: scopedQueryKey(context.scopeKey, 'conversation') }) }; closeStream() } },
    })
  } catch (error) {
    if (current()) { streamError.value = error instanceof ApiError ? error : new ApiError({ kind: 'network', message: '恢复未完成，请手动刷新' }); closeStream() }
  }
}

/** 页面恢复：最后一条消息的轮次还在跑，就接着订阅它（P-027「恢复本轮 run/SSE」）。 */
async function resumeTurn(): Promise<void> {
  const id = conversationId.value
  const last = messages.value[messages.value.length - 1]
  if (!id || !last?.turn_id) {
    return
  }
  try {
    const turn = await api.get<ConversationTurnView>(`${baseOf(id)}/turns/${last.turn_id}`)
    turnStatus.value = turn.status
    if (isTerminalTurn(turn.status)) {
      activeTurnId.value = null
      return
    }
    activeTurnId.value = turn.turn_id
    // 轮询由 `subscribe` 的 onConnection 决定（open 即停），这里不再显式启动
    subscribe(turn.turn_id)
  } catch {
    // 轮次读不到不影响历史阅读：不弹错，也不改状态
  }
}

// ---------------------------------------------------------------------------
// 发送：先要报价（不自己造点数），再带 If-Match 发轮次
// ---------------------------------------------------------------------------

const draft = ref('')
const sending = ref(false)
const sendError = ref<string | null>(null)
const quoteBlocked = ref<ApiError | null>(null)
const cancelling = ref(false)

const composerDisabledReason = computed(() => {
  if (!canUse.value) {
    return '当前会话没有 conversation_use 能力'
  }
  if (!scopeReady.value) {
    return '请先在左侧「当前已核验范围」面板选择工作空间与素材库'
  }
  if (activeTurnId.value) {
    return '上一轮还在进行，等它结束或先停止'
  }
  return ''
})

const canSend = computed(
  () => Boolean(conversationId.value && detail.value) && !sending.value && !composerDisabledReason.value,
)

async function send(): Promise<void> {
  const id = conversationId.value
  const current = detail.value
  const text = draft.value.trim()
  if (!id || !current || !text || !canSend.value) {
    return
  }
  sendError.value = null
  sending.value = true
  try {
    let quote: ConversationQuotationView
    try {
      quote = await api.post<ConversationQuotationView>(`${baseOf(id)}/quotes`)
    } catch (error) {
      // 策略未配置 = 功能未开通，不是故障：不重试、不套用别的价格
      if (
        error instanceof ApiError &&
        (error.code === 'E0011' || error.reason === 'POLICY_MISSING')
      ) {
        quoteBlocked.value = error
        return
      }
      throw error
    }

    const accepted = await api.post<ConversationTurnAccepted>(
      `${baseOf(id)}/turns`,
      { content_text: text, quote },
      { headers: { 'If-Match': `"${current.revision}"` } },
    )
    draft.value = ''
    quoteBlocked.value = null
    activeTurnId.value = accepted.turn_id
    turnStatus.value = accepted.status
    // 轮询由 `subscribe` 的 onConnection 决定（open 即停），这里不再显式启动
    subscribe(accepted.turn_id)
    await loadMessages(id)
  } catch (error) {
    sendError.value =
      error instanceof ApiError
        ? `${error.message}（error=${error.code}${error.reason ? ` / ${error.reason}` : ''}）`
        : '发送未完成，请稍后重试'
  } finally {
    sending.value = false
  }
}

async function cancelTurn(): Promise<void> {
  const id = conversationId.value
  const turnId = activeTurnId.value
  if (!id || !turnId) {
    return
  }
  cancelling.value = true
  try {
    const res = await api.post<ConversationTurnCancelled>(
      `${baseOf(id)}/turns/${turnId}/cancel`,
    )
    turnStatus.value = res.status
    stopPolling()
    closeStream()
    activeTurnId.value = null
    await loadMessages(id)
  } catch (error) {
    sendError.value = error instanceof ApiError ? error.message : '停止未完成'
  } finally {
    cancelling.value = false
  }
}

// ---------------------------------------------------------------------------
// 新建会话（标题 + 业务节点，库由服务端按当前范围固定）
// ---------------------------------------------------------------------------

const newTitle = ref('')
const newNodeId = ref('')
const creating = ref(false)
const createError = ref<string | null>(null)

const nodesQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'business-nodes', 'agent')),
  queryFn: ({ signal }) =>
    api.get<Page<BusinessNodeView>>(NODES_PATH, { query: { limit: 100 }, signal }),
  enabled: computed(() => canUse.value && session.authenticated),
})
const nodes = computed(() => nodesQuery.data.value?.items ?? [])

const canCreate = computed(
  () => canUse.value && scopeReady.value && newTitle.value.trim().length > 0 && newNodeId.value !== '',
)

async function createConversation(): Promise<void> {
  if (!canCreate.value || creating.value) {
    return
  }
  createError.value = null
  creating.value = true
  try {
    const body: ConversationCreateRequest = {
      title: newTitle.value.trim(),
      business_node_id: newNodeId.value,
    }
    const created = await api.post<ConversationView>(CONVERSATIONS, body)
    newTitle.value = ''
    await loadConversations(true)
    await router.push(`/agent/${created.conversation_id}`)
  } catch (error) {
    createError.value =
      error instanceof ApiError ? `${error.message}（error=${error.code}）` : '新建未完成'
  } finally {
    creating.value = false
  }
}

// ---------------------------------------------------------------------------
// 生命周期
// ---------------------------------------------------------------------------

watch(
  () => [conversationId.value, context.scopeKey, session.accountId] as const,
  ([id]) => {
    accessLost.value = false
    stopPolling()
    closeStream()
    activeTurnId.value = null
    turnStatus.value = null
    sendError.value = null
    quoteBlocked.value = null
    messages.value = []
    messagesTruncated.value = false
    messagesError.value = null
    if (id) {
      void loadMessages(id).then(resumeTurn)
    }
  },
  { immediate: true },
)

// 会话列表与「当前是否是本人」由服务端决定：登录后拉一次，切范围后重拉
watch(
  () => [session.authenticated, context.scopeKey] as const,
  () => {
    if (session.authenticated) {
      void loadConversations(true)
    }
  },
  { immediate: true, deep: true },
)

onBeforeUnmount(() => {
  stopPolling()
  clearStallTimer()
  closeStream()
})

const pageError = computed(() => listError.value ?? messagesError.value)
</script>

<template>
  <div class="sr-page agent">
    <header class="agent__head">
      <div>
        <h1>AI 对话</h1>
        <p class="sr-muted" style="margin: 0">
          这里只有<strong>你自己</strong>的会话（服务端按账号过滤，页面上不再二次筛选）。
        </p>
      </div>
      <RouterLink class="sr-link" to="/home">回主页</RouterLink>
    </header>

    <div class="agent__grid">
      <!-- 左：本人会话列表 + 新建 -->
      <aside class="agent__side sr-card" aria-label="本人会话列表">
        <h2 class="agent__sub">我的会话</h2>

        <States v-if="listError" kind="error" :title="listError.message" :trace-id="listError.traceId" />
        <States v-else-if="listLoading && conversations.length === 0" kind="loading" />
        <States
          v-else-if="listLoaded && conversations.length === 0"
          kind="empty"
          title="还没有会话"
          description="用下面的表单新建一条，或在别处打开过的会话会出现在这里。"
        />

        <ul v-if="conversations.length" class="agent__list">
          <li v-for="item in conversations" :key="item.conversation_id">
            <RouterLink
              class="agent__item"
              :class="{ 'is-active': item.conversation_id === conversationId }"
              :to="`/agent/${item.conversation_id}`"
            >
              <span class="agent__item-title">{{ item.title }}</span>
              <span class="sr-muted agent__item-meta">
                {{ conversationStatusLabel(item.status) }} · {{ formatMessageTime(item.created_at) }}
              </span>
            </RouterLink>
          </li>
        </ul>

        <div v-if="nextCursor" class="sr-row">
          <Button :loading="listLoading" @click="loadConversations()">加载更多</Button>
        </div>

        <div class="agent__new">
          <h3 class="agent__sub">新建会话</h3>
          <div class="sr-field">
            <label class="sr-field__label" for="agent-title">标题</label>
            <input
              id="agent-title"
              v-model="newTitle"
              class="sr-input"
              maxlength="200"
              :disabled="creating"
            />
          </div>
          <div class="sr-field">
            <label class="sr-field__label" for="agent-node">挂到业务节点</label>
            <select id="agent-node" v-model="newNodeId" class="sr-input" :disabled="creating">
              <option value="">请选择</option>
              <option v-for="node in nodes" :key="node.node_id" :value="node.node_id">
                {{ node.display_name || node.node_id }}
              </option>
            </select>
            <p v-if="nodesQuery.isError.value" class="sr-field__error">业务节点加载失败，暂时无法新建</p>
          </div>
          <Button
            variant="primary"
            :loading="creating"
            :disabled="!canCreate"
            :disabled-reason="
              !canUse
                ? '当前会话没有 conversation_use 能力'
                : !scopeReady
                  ? '请先在左侧「当前已核验范围」面板选择工作空间与素材库'
                  : '请填写标题并选择业务节点'
            "
            @click="createConversation"
          >
            新建
          </Button>
          <p v-if="createError" class="sr-field__error">{{ createError }}</p>
        </div>
      </aside>

      <!-- 右：当前会话 -->
      <section class="agent__main sr-card" aria-label="当前会话">
        <!-- 缺 id：不猜「列表第一条」，只提示选择 -->
        <States
          v-if="!conversationId"
          kind="empty"
          title="还没有选中会话"
          description="从左侧列表选择一条，或新建一条。地址栏里的 /agent 不带会话 ID 时不会自动打开任何会话。"
        />

        <States v-else-if="detailQuery.isPending.value" kind="loading" />

        <!-- 无权与不存在统一不可用（后端同样统一 404，防枚举） -->
        <States
          v-else-if="detailUnavailable"
          kind="permission"
          title="会话不存在或无权访问"
          description="服务端对「不存在」与「别人的会话」返回同一个结果。请确认链接来自你自己的会话列表。"
        />
        <div v-else-if="detailError" class="sr-stack">
          <States
            kind="error"
            :title="detailError.message"
            :description="`error=${detailError.code}${detailError.reason ? ` / reason=${detailError.reason}` : ''}`"
            :trace-id="detailError.traceId"
            retryable
            @retry="detailQuery.refetch()"
          />
          <div class="sr-row">
            <Button @click="router.push('/agent')">返回会话列表</Button>
          </div>
        </div>

        <template v-else>
          <header class="agent__conv-head">
            <div>
              <h2 class="agent__conv-title">{{ detail?.title }}</h2>
              <p class="sr-muted" style="margin: 0">
                {{ conversationStatusLabel(detail?.status ?? '') }} ·
                revision <code>{{ detail?.revision }}</code>
                <template v-if="activeTurnId">
                  · 本轮：{{ turnStatusLabel(turnStatus) || '进行中' }}
                  <Button variant="ghost" :loading="cancelling" @click="cancelTurn">停止</Button>
                </template>
              </p>
            </div>
          </header>

          <!-- 流疑似停滞：连接是 open 的，但 30s 一帧都没收到。
               只说「可能被阻断」，不判失败——任务很可能还在服务端跑。 -->
          <div v-if="streamStalled" class="sr-banner sr-banner--warning agent__stall" role="status">
            <div>
              <p style="margin: 0">
                <strong>事件流已 30 秒无响应</strong>，可能被网络中间层（代理 / 网关）阻断。
                任务可能仍在服务端继续，这里只是没收到新事件。
              </p>
              <p class="sr-muted" style="margin: var(--sr-space-1) 0 0">
                你可以继续等待，或手动刷新查看服务端最新状态（不会自动重连取数）。
              </p>
            </div>
            <Button @click="refreshFromStall">刷新</Button>
          </div>

          <States v-if="pageError" kind="error" :title="pageError.message" :trace-id="pageError.traceId" />

          <States v-else-if="messagesLoading && messages.length === 0" kind="loading" />
          <States
            v-else-if="messages.length === 0"
            kind="empty"
            title="这个会话还没有消息"
            description="历史只包含已提交的消息（服务端不返回 system/tool/思维链）。"
          />

          <ol v-else class="agent__messages">
            <li
              v-for="msg in messages"
              :key="msg.message_id"
              class="agent__msg"
              :class="`agent__msg--${msg.role}`"
            >
              <span class="agent__msg-role">{{ msg.role === 'user' ? '我' : '助手' }}</span>
              <p class="agent__msg-text">{{ msg.content_text }}</p>
              <span class="sr-muted agent__msg-meta">
                #{{ msg.seq }}
                <template v-if="msg.status === 'redacted'">· 已脱敏</template>
                <template v-if="msg.created_at"> · {{ formatMessageTime(msg.created_at) }}</template>
              </span>
            </li>
          </ol>

          <p v-if="messagesTruncated" class="sr-muted agent__note">
            只加载了最早的 1000 条消息，更晚的请用接口分页拉取。
          </p>

          <div v-if="quoteBlocked" class="sr-banner sr-banner--warning" role="alert">
            <p style="margin: 0">{{ quoteBlocked.message }}</p>
            <p class="sr-muted" style="margin: 0">
              后端 `CH-08` 在计费策略配置前一律拒绝（原因：<code :title="'原码 ' + quoteBlocked.code">{{ errorCodeLabel(quoteBlocked.code) }}</code>）。
              这不是故障，也不会静默按 0 点跑——配置好 `conversation.reply` 定价后本页即可发送。
            </p>
          </div>

          <div class="agent__composer">
            <label class="sr-field__label" for="agent-draft">说点什么</label>
            <textarea
              id="agent-draft"
              v-model="draft"
              class="sr-input"
              rows="3"
              maxlength="8000"
              :disabled="Boolean(composerDisabledReason)"
            />
            <div class="sr-row">
              <Button
                variant="primary"
                :loading="sending"
                :disabled="!canSend"
                :disabled-reason="composerDisabledReason || '请先输入内容'"
                @click="send"
              >
                发送
              </Button>
              <span class="sr-muted agent__note">
                发送前会先向后端要报价（`CH-08`）；报价未开通时会被拒绝，不会免费跑。
              </span>
            </div>
            <p v-if="sendError" class="sr-field__error">{{ sendError }}</p>
            <p
              v-if="streamError"
              class="sr-field__error"
              :title="streamError.code ? '原码 ' + streamError.code : undefined"
            >
              事件流中断：{{ streamError.message }}
              <Button @click="refreshFromStall">手动恢复</Button>
            </p>
          </div>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.agent__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
}

.agent__grid {
  display: grid;
  grid-template-columns: minmax(240px, 300px) 1fr;
  gap: var(--sr-space-3);
  align-items: start;
}

@media (max-width: 900px) {
  .agent__grid {
    grid-template-columns: 1fr;
  }
}

.agent__side,
.agent__main {
  padding: var(--sr-space-3);
}

.agent__sub {
  font-size: 13px;
  font-weight: 600;
  color: var(--sr-color-text-muted);
  margin: 0 0 var(--sr-space-2);
}

.agent__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.agent__item {
  display: flex;
  flex-direction: column;
  padding: var(--sr-space-1) var(--sr-space-2);
  border-radius: var(--sr-radius-sm);
  color: inherit;
  text-decoration: none;
}

.agent__item.is-active {
  background: var(--sr-color-surface-muted, rgb(0 0 0 / 4%));
}

.agent__item-meta {
  font-size: 12px;
}

.agent__new {
  margin-top: var(--sr-space-4);
  border-top: 1px solid var(--sr-color-border);
  padding-top: var(--sr-space-3);
}

.agent__conv-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: var(--sr-space-3);
}

/* 停滞告警：文案在左、刷新按钮在右，窄屏自动换行 */
.agent__stall {
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  margin-bottom: var(--sr-space-3);
}

.agent__conv-title {
  font-size: 16px;
  margin: 0;
}

.agent__messages {
  list-style: none;
  margin: 0 0 var(--sr-space-3);
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  max-height: 46vh;
  overflow-y: auto;
}

.agent__msg {
  border-left: 3px solid var(--sr-color-border);
  padding: var(--sr-space-1) var(--sr-space-2);
}

.agent__msg--assistant {
  border-left-color: var(--sr-color-primary);
}

.agent__msg-role {
  font-size: 12px;
  color: var(--sr-color-text-muted);
}

.agent__msg-text {
  margin: 2px 0;
  white-space: pre-wrap;
  word-break: break-word;
}

.agent__msg-meta {
  font-size: 11px;
}

.agent__note {
  font-size: 12px;
}

.agent__composer {
  border-top: 1px solid var(--sr-color-border);
  padding-top: var(--sr-space-3);
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-1);
}
</style>
