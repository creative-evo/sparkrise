<script setup lang="ts">
/**
 * P-011 任务观测（`23` §3 `/preview`、§5 五条硬要求）。
 *
 * 这一页只做一件事：**如实显示一个 run 到哪了**。所以它：
 *
 * 1. **先取快照，再连 SSE**（顺序不能反）：SSE 的游标只能是刚取到的
 *    `last_event_seq`。反过来的话，两次调用之间发生的事件就永久缺失，
 *    而页面还会因为「seq 连续」而假装没缺。
 * 2. **断流不显示失败**：连接断了只显示「正在重连」，任务状态只认服务端
 *    快照。断流是网络事实，不是业务结论——用户看到的应该还是「进行中」。
 * 3. **缺口/超保留 → 重取快照**，然后把日志里那段缺口如实标出来，
 *    不用「重连成功」掩盖它。
 * 4. **有可见状态**：`awaiting_approval`/`reconciling`/`cancel_requested`
 *    都有明确文案——转圈让用户以为卡死了，而这三种状态本来就要等外部动作。
 * 5. **事件按帧合并**后一次性写入，不逐 token 触发重渲染。
 *
 * 缺 `task_id` 时**一个请求都不发**（`23` §2：不猜「全局第一条」）。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useContextStore } from '@/app/providers/context'
import { api } from '@/app/providers/http'
import { createFrameBatcher, openRunStream } from '@/app/providers/sse'
import type {
  RunStreamConnection,
  RunStreamEvent,
  RunStreamHandle,
  RunStreamSnapshot,
} from '@/app/providers/sse'
import { ApiError, toApiError } from '@/shared/api/errors'
import type { GenerationTaskDetail, RunOwner, RunSnapshot } from '@/shared/api/types'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const route = useRoute()
const router = useRouter()
const context = useContextStore()

const OWNERS: readonly RunOwner[] = ['plan', 'production', 'viral', 'conversation', 'account']

function textQuery(key: string): string {
  const value = route.query[key]
  return typeof value === 'string' ? value.trim() : ''
}

/** 入口唯一标识：`/preview?task_id=xxx&owner=production`。 */
const taskId = computed(() => textQuery('task_id'))
const owner = computed<RunOwner>(() => {
  const candidate = textQuery('owner') as RunOwner
  return OWNERS.includes(candidate) ? candidate : 'production'
})
/** 观测的 run 标识；不传时与 `task_id` 同值（PR-01 里两者本就同源）。 */
const runId = computed(() => textQuery('run_id') || taskId.value)

/**
 * 地址优先用 202 响应里给的 `status_url`/`events_url`（后端给的知识），
 * 只有深链进来才按约定拼——拼错了会静默 404，所以这一层要留出口子。
 */
const statusUrl = computed(
  () =>
    textQuery('status_url') ||
    `/api/v1/${owner.value}/runs/${encodeURIComponent(runId.value)}`,
)
const eventsUrl = computed(() => textQuery('events_url') || `${statusUrl.value}/events`)

// ---------------------------------------------------------------------------
// 状态
// ---------------------------------------------------------------------------

const snapshot = ref<RunSnapshot | null>(null)
const detail = ref<GenerationTaskDetail | null>(null)
/** 快照/重取快照失败：这是真错误，要让用户看见。 */
const error = ref<ApiError | null>(null)
/** SSE 终止性错误（400 游标非法 / 404 不存在）。 */
const streamError = ref<ApiError | null>(null)
const connection = ref<RunStreamConnection | null>(null)
const loading = ref(false)
/** 缺口/重置对账提示：如实标出「日志少了一段」，不假装连续。 */
const gapNotice = ref<string | null>(null)

const missingTaskId = computed(() => taskId.value === '')

interface EventLine {
  seq: string | number
  type: string
  at: string | null
  summary: string
}

const lines = ref<EventLine[]>([])
/** 已应用的事件序号：**按 run+seq 去重**的第二道保险。 */
const appliedSeq = new Set<string>()
/** 当前流游标。只由「服务端快照」写入，绝不由流内快照帧推进（见 applySnapshot）。 */
const lastSeq = ref<string | number>(0)

let handle: RunStreamHandle | null = null
/** 代际号：重取快照/切任务后，旧流的回调一律作废。 */
let generation = 0
let resyncing = false

/** 一帧内到达的增量合并成一次写入（`23` §5 第 5 条）。 */
const batcher = createFrameBatcher<RunStreamEvent>((batch) => {
  const merged = [...lines.value]
  for (const event of batch) {
    if (appliedSeq.has(String(event.seq))) {
      continue
    }
    appliedSeq.add(String(event.seq))
    merged.push({
      seq: event.seq,
      type: event.type,
      at: event.occurredAt,
      summary: summarize(event.payload),
    })
  }
  merged.sort((left, right) => BigInt(left.seq) < BigInt(right.seq) ? -1 : BigInt(left.seq) > BigInt(right.seq) ? 1 : 0)
  lines.value = merged
})

/** 事件载荷只取一小段可读摘要：这一页不是内容详情页。 */
function summarize(payload: unknown): string {
  if (payload === null || payload === undefined) {
    return ''
  }
  const text = typeof payload === 'string' ? payload : JSON.stringify(payload)
  return text.length > 140 ? `${text.slice(0, 140)}…` : text
}

// ---------------------------------------------------------------------------
// 状态文案（`23` §5 第 4 条：特殊态必须有可见文案）
// ---------------------------------------------------------------------------

type Tone = 'neutral' | 'running' | 'wait' | 'success' | 'danger'

const STATUS_META: Record<string, { label: string; tone: Tone; hint?: string }> = {
  queued: { label: '排队中', tone: 'neutral' },
  pending: { label: '待处理', tone: 'neutral' },
  running: { label: '进行中', tone: 'running' },
  awaiting_approval: {
    label: '等待审批',
    tone: 'wait',
    hint: '任务已停在审批点：审批通过后才会继续，等待期间不会自动推进。',
  },
  reconciling: {
    label: '对账中',
    tone: 'wait',
    hint: '费用正在对账：完成前请勿重复提交，重复提交会多产生一次受理。',
  },
  cancel_requested: {
    label: '取消申请已提交',
    tone: 'wait',
    hint: '取消已提交但服务端还没确认；确认前任务可能仍在执行，不要当成已取消。',
  },
  succeeded: { label: '已完成', tone: 'success' },
  failed: { label: '未完成', tone: 'danger' },
  cancelled: { label: '已取消', tone: 'neutral' },
  dead: { label: '已终止', tone: 'danger' },
  refunded: { label: '已退款', tone: 'success' },
  adapted: { label: '已改写', tone: 'success' },
  purged: { label: '已清理', tone: 'success' },
  gone: { label: '已不可见', tone: 'danger', hint: '运行记录已不存在（可能被清理）。' },
}

const statusMeta = computed(() => {
  const status = snapshot.value?.status ?? ''
  return STATUS_META[status] ?? { label: status || '未知', tone: 'neutral' as Tone }
})

const progress = computed(() => snapshot.value?.progress ?? 0)
const terminal = computed(() => snapshot.value?.terminal === true)

const reconnecting = computed(
  () => connection.value !== null && connection.value.state === 'reconnecting',
)

/** 断流/缺口只影响「连接」这条信息，**不影响任务状态**的展示。 */
const connectionText = computed(() => {
  const current = connection.value
  if (!current || current.state !== 'reconnecting') {
    return ''
  }
  const seconds = Math.round(current.delayMs / 100) / 10
  return `事件流中断，正在第 ${current.attempt} 次重连（约 ${seconds} 秒后）…任务仍在服务端运行，进度以快照为准。`
})

const showTone = computed<Tone>(() => (streamError.value ? 'danger' : statusMeta.value.tone))

// ---------------------------------------------------------------------------
// 取数
// ---------------------------------------------------------------------------

function stopStream(): void {
  handle?.close()
  handle = null
}

/**
 * 快照落地。
 *
 * `syncCursor` 只对「REST 快照」为真：流内的 `run.snapshot` 帧虽然也带
 * `last_event_seq`，但那是 run 行的水位，可能已经越过我们还没收到的事件；
 * 用它推进游标会把中间事件直接吞掉。所以流内快照只更新状态，不动游标。
 */
function applySnapshot(source: RunSnapshot | RunStreamSnapshot, syncCursor: boolean): void {
  snapshot.value = {
    owner_service: source.owner_service ?? owner.value,
    run_id: source.run_id ?? runId.value,
    status: source.status,
    run_type: source.run_type ?? null,
    stage: source.stage ?? null,
    progress: typeof source.progress === 'number' ? source.progress : 0,
    last_event_seq: source.last_event_seq ?? '0',
    revision: typeof source.revision === 'number' ? source.revision : 0,
    error_code: source.error_code ?? null,
    terminal: source.terminal === true,
    created_at: source.created_at ?? null,
    updated_at: source.updated_at ?? null,
  }
  if (syncCursor) {
    lastSeq.value = snapshot.value.last_event_seq
  }
}

async function loadDetail(ticket: number): Promise<void> {
  // 业务投影（成本/账单状态）只在 production 有这个读接口；取不到不影响观测。
  try {
    const value = await api.get<GenerationTaskDetail>(
      `/api/v1/production/generation-tasks/${encodeURIComponent(taskId.value)}`,
    )
    if (ticket === generation) {
      detail.value = value
    }
  } catch (cause) {
    if (cause instanceof ApiError && cause.kind === 'abort') {
      return
    }
    // 观测层不因为「业务详情取不到」而报错：那是两个不同的数据源
  }
}

async function start(): Promise<void> {
  const ticket = ++generation
  resyncing = false
  stopStream()
  batcher.cancel()
  lines.value = []
  appliedSeq.clear()
  lastSeq.value = 0
  snapshot.value = null
  detail.value = null
  error.value = null
  streamError.value = null
  connection.value = null
  gapNotice.value = null

  if (missingTaskId.value) {
    // 缺 ID → 可恢复错误，**不发任何请求**（更不猜「列表第一条」）
    loading.value = false
    return
  }

  loading.value = true
  try {
    // ① 先快照（`23` §5 第 1 条）
    const snap = await api.get<RunSnapshot>(statusUrl.value)
    if (ticket !== generation) {
      return
    }
    applySnapshot(snap, true)
    loading.value = false

    if (owner.value === 'production') {
      void loadDetail(ticket)
    }

    // ② 终态不必接流：服务端也会在发完最后一帧后关流
    if (!snap.terminal) {
      connect(ticket)
    } else {
      connection.value = { state: 'closed' }
    }
  } catch (cause) {
    if (ticket !== generation) {
      return
    }
    loading.value = false
    const failure = toApiError(cause)
    if (failure.kind !== 'abort') {
      error.value = failure
    }
  }
}

function connect(ticket: number): void {
  handle = openRunStream(eventsUrl.value, {
    lastEventSeq: lastSeq.value,
    getEpoch: () => context.epoch,
    onSnapshot: (value) => {
      if (ticket !== generation) {
        return
      }
      applySnapshot(value, false)
    },
    onEvent: (event) => {
      if (ticket !== generation) {
        return
      }
      batcher.push(event)
    },
    // 缺口与 reset 是同一类处理：**重取快照，不判失败**
    onGap: (expected, received) => {
      if (ticket !== generation) {
        return
      }
      void resync(ticket, `事件流出现缺口（期望 seq ${expected}，实际 ${received}）`)
    },
    onReset: () => {
      if (ticket !== generation) {
        return
      }
      void resync(ticket, '游标超出事件保留范围')
    },
    onConnection: (value) => {
      if (ticket !== generation) {
        return
      }
      connection.value = value
    },
    onFatal: (failure) => {
      if (ticket !== generation) {
        return
      }
      handle = null
      streamError.value = failure
    },
  })
}

/**
 * 重取快照对齐。
 *
 * 关键点：这里是**恢复**，不是失败处理——不断言任务失败，不清空已有事件，
 * 只用快照把状态对齐，然后从新的 `last_event_seq` 续流。
 */
async function resync(ticket: number, reason: string): Promise<void> {
  if (ticket !== generation || resyncing) {
    return
  }
  resyncing = true
  gapNotice.value = `${reason}，已重取快照对齐（任务状态未判失败）。`
  stopStream()
  try {
    const snap = await api.get<RunSnapshot>(statusUrl.value)
    if (ticket !== generation) {
      return
    }
    applySnapshot(snap, true)
    if (snap.terminal) {
      connection.value = { state: 'closed' }
      return
    }
    connect(ticket)
  } catch (cause) {
    if (ticket !== generation) {
      return
    }
    const failure = toApiError(cause)
    if (failure.kind !== 'abort') {
      // 连重取快照都失败：这时才把错误摆出来，且仍不写「任务失败」
      error.value = failure
    }
  } finally {
    resyncing = false
  }
}

function refresh(): void {
  void start()
}

function goEdit(): void {
  void router.push({ path: '/edit', query: { task_id: taskId.value } })
}

function goBack(): void {
  if (window.history.length > 1) {
    router.back()
  } else {
    void router.push('/plan')
  }
}

function formatTime(value: string | null): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN')
}

onMounted(() => {
  void start()
})

watch(
  () => [taskId.value, owner.value, textQuery('run_id')].join('|'),
  () => {
    void start()
  },
)

onBeforeUnmount(() => {
  generation += 1
  stopStream()
  batcher.cancel()
})
</script>

<template>
  <section class="preview">
    <header class="preview__head">
      <div class="preview__head-main">
        <h1>任务观测</h1>
        <p class="preview__ids">
          <span>任务 <code>{{ taskId || '未提供' }}</code></span>
          <span>run <code>{{ runId || '未提供' }}</code></span>
          <span>域 <code>{{ owner }}</code></span>
        </p>
      </div>
      <div class="preview__head-actions">
        <span class="preview__badge" :class="`preview__badge--${showTone}`">
          {{ streamError ? '事件流不可用' : statusMeta.label }}
        </span>
        <Button :disabled="missingTaskId" disabled-reason="缺少 task_id，无法刷新" @click="refresh">
          刷新
        </Button>
      </div>
    </header>

    <!-- 缺 ID：可恢复错误，不发请求 -->
    <States
      v-if="missingTaskId"
      kind="error"
      title="缺少任务标识"
      description="链接里没有 task_id，无法恢复观测状态。请从任务列表重新进入，或返回上一页；本页不会去猜「最近一条任务」。"
    />

    <States v-else-if="loading && !snapshot" kind="loading" title="正在读取任务快照…" />

    <States
      v-else-if="error"
      kind="error"
      :title="error.code === 'E0004' ? '无权访问或不存在' : '任务快照读取失败'"
      :description="error.message"
      :trace-id="error.traceId"
      retryable
      @retry="refresh"
    />

    <template v-else-if="snapshot">
      <!-- 断流：只提示重连，绝不显示成失败 -->
      <p v-if="reconnecting" class="preview__banner preview__banner--warn">
        {{ connectionText }}
      </p>

      <p v-if="streamError" class="preview__banner preview__banner--error">
        <template v-if="streamError.code === 'E0004'">
          无权访问或不存在：该任务对当前账号不可见，或已被清理。
        </template>
        <template v-else-if="streamError.httpStatus === 400">
          事件流游标失效（服务端拒绝续流）。已停止重试——重复重连只会得到同样的错误，请点「刷新」从新快照重新接流。
        </template>
        <template v-else>{{ streamError.message }}</template>
        <template v-if="streamError.traceId">（追踪编号 {{ streamError.traceId }}）</template>
      </p>

      <p v-if="statusMeta.hint" class="preview__banner preview__banner--info">
        {{ statusMeta.hint }}
      </p>

      <!-- 主区：进度 / 阶段 / 错误码 -->
      <div class="preview__panel">
        <div class="preview__progress-wrap">
          <div
            class="preview__progress"
            role="progressbar"
            :aria-valuenow="progress"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-label="`任务进度 ${progress}%`"
          >
            <div class="preview__progress-bar" :style="{ width: `${progress}%` }" />
          </div>
          <span class="preview__progress-num">{{ progress }}%</span>
        </div>

        <dl class="preview__facts">
          <div>
            <dt>状态</dt>
            <dd>{{ statusMeta.label }} <code>{{ snapshot.status }}</code></dd>
          </div>
          <div>
            <dt>当前阶段</dt>
            <dd>{{ snapshot.stage || '—' }}</dd>
          </div>
          <div>
            <dt>错误码（排查用）</dt>
            <dd
              :class="{ 'preview__bad': snapshot.error_code }"
              :title="snapshot.error_code ? '原码 ' + snapshot.error_code : undefined"
            >{{ snapshot.error_code ? errorCodeLabel(snapshot.error_code) : '—' }}</dd>
          </div>
          <div>
            <dt>事件水位</dt>
            <dd>seq {{ snapshot.last_event_seq }}</dd>
          </div>
          <div>
            <dt>修订号</dt>
            <dd>{{ snapshot.revision }}</dd>
          </div>
          <div>
            <dt>更新时间</dt>
            <dd>{{ formatTime(snapshot.updated_at) }}</dd>
          </div>
        </dl>

        <dl v-if="detail" class="preview__facts preview__facts--detail">
          <div>
            <dt>内容项</dt>
            <dd><code>{{ detail.content_id }}</code></dd>
          </div>
          <div>
            <dt>模式 / 比例</dt>
            <dd>{{ detail.mode }} / {{ detail.ratio }}</dd>
          </div>
          <div>
            <dt>账单状态</dt>
            <dd>
              {{ detail.billing_state }}（{{ detail.cost_points }} 点）
              <span v-if="detail.billing_state === 'reserved'" class="preview__note">
                已冻结点数，结算前不是最终费用
              </span>
            </dd>
          </div>
          <div>
            <dt>产物</dt>
            <dd>
              <code v-if="detail.artifact_id">{{ detail.artifact_id }}</code>
              <span v-else>尚未登记</span>
            </dd>
          </div>
          <div>
            <dt>来源脚本修订</dt>
            <dd><code v-if="detail.script_revision_ref">{{ detail.script_revision_ref }}</code><span v-else>—</span></dd>
          </div>
          <div>
            <dt>审核状态</dt>
            <dd>{{ detail.audit_status }}</dd>
          </div>
        </dl>
      </div>

      <!-- 事件流 -->
      <div class="preview__panel">
        <div class="preview__panel-head">
          <h2>事件流</h2>
          <span class="preview__note">
            已收到 {{ lines.length }} 条{{ terminal ? '（终态，服务端已关流）' : '' }}
          </span>
        </div>

        <p v-if="gapNotice" class="preview__banner preview__banner--warn">{{ gapNotice }}</p>

        <States
          v-if="lines.length === 0"
          kind="empty"
          title="还没有事件"
          description="任务可能刚受理，事件会在执行开始后到达；本页会自动接收。"
        />
        <ol v-else class="preview__events">
          <li v-for="line in lines" :key="line.seq" class="preview__event">
            <span class="preview__event-seq">#{{ line.seq }}</span>
            <span class="preview__event-type">{{ line.type }}</span>
            <span class="preview__event-time">{{ formatTime(line.at) }}</span>
            <span v-if="line.summary" class="preview__event-payload">{{ line.summary }}</span>
          </li>
        </ol>
      </div>

      <footer class="preview__foot">
        <Button variant="primary" :disabled="!taskId" disabled-reason="缺少 task_id" @click="goEdit">
          进入编辑
        </Button>
        <Button variant="ghost" @click="goBack">返回</Button>
      </footer>
    </template>
  </section>
</template>

<style scoped>
.preview {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-4);
}

.preview__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
}

.preview__head-main h1 {
  margin: 0 0 var(--sr-space-1);
  font-size: 20px;
}

.preview__ids {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  gap: var(--sr-space-3);
  color: var(--sr-color-text-muted);
  font-size: 13px;
}

.preview__head-actions {
  display: flex;
  align-items: center;
  gap: var(--sr-space-2);
}

.preview__badge {
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 13px;
  border: 1px solid var(--sr-color-border);
  background: var(--sr-color-surface);
}

.preview__badge--running {
  border-color: #9dc0f0;
  background: #eef5ff;
}

.preview__badge--wait {
  border-color: #f0c36d;
  background: #fff7e6;
}

.preview__badge--success {
  border-color: #b7e0c4;
  background: #f0faf3;
}

.preview__badge--danger {
  border-color: #f2b9b9;
  background: #fdf1f1;
}

.preview__banner {
  margin: 0;
  padding: var(--sr-space-2) var(--sr-space-3);
  border-radius: var(--sr-radius-md);
  font-size: 13px;
  border: 1px solid var(--sr-color-border);
}

.preview__banner--warn {
  border-color: #f0c36d;
  background: #fff7e6;
}

.preview__banner--info {
  border-color: #9dc0f0;
  background: #eef5ff;
}

.preview__banner--error {
  border-color: #f2b9b9;
  background: #fdf1f1;
  color: #b42318;
}

.preview__panel {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
  padding: var(--sr-space-4);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-md);
  background: var(--sr-color-surface);
}

.preview__panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sr-space-2);
}

.preview__panel-head h2 {
  margin: 0;
  font-size: 15px;
}

.preview__progress-wrap {
  display: flex;
  align-items: center;
  gap: var(--sr-space-2);
}

.preview__progress {
  flex: 1;
  height: 8px;
  border-radius: 999px;
  background: var(--sr-color-border);
  overflow: hidden;
}

.preview__progress-bar {
  height: 100%;
  background: var(--sr-color-primary);
  transition: width 0.2s ease;
}

.preview__progress-num {
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  color: var(--sr-color-text-muted);
}

.preview__facts {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: var(--sr-space-3);
  margin: 0;
}

.preview__facts dt {
  font-size: 12px;
  color: var(--sr-color-text-muted);
}

.preview__facts dd {
  margin: 2px 0 0;
  font-size: 14px;
  word-break: break-all;
}

.preview__facts--detail {
  border-top: 1px dashed var(--sr-color-border);
  padding-top: var(--sr-space-3);
}

.preview__bad {
  color: #b42318;
}

.preview__note {
  color: var(--sr-color-text-muted);
  font-size: 12px;
}

.preview__events {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 420px;
  overflow-y: auto;
}

.preview__event {
  display: grid;
  grid-template-columns: 60px minmax(140px, 220px) 160px minmax(0, 1fr);
  gap: var(--sr-space-2);
  align-items: baseline;
  font-size: 13px;
  padding: 4px 0;
  border-bottom: 1px dashed var(--sr-color-border);
}

.preview__event-seq {
  color: var(--sr-color-text-muted);
  font-variant-numeric: tabular-nums;
}

.preview__event-type {
  font-family: var(--sr-font-mono, monospace);
}

.preview__event-time,
.preview__event-payload {
  color: var(--sr-color-text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview__foot {
  display: flex;
  gap: var(--sr-space-2);
}
</style>
