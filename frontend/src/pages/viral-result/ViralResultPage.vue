<script setup lang="ts">
/**
 * P-020 爆款仿写结果（`VR-07` 版本列表 / `VR-08` 版本详情 / `VR-04` 确认 / `VR-05` 交接）。
 *
 * ## 缺 `viral_id` 可恢复，不猜
 *
 * 与 `/script`、`/viral/report` 同规则：缺 ID 时不发任何请求，给可恢复错误
 * + 回爆款导入页的链接。猜「列表第一条」等于让用户在没选过的素材上点确认。
 *
 * ## 确认要锁版本 + 指纹（与 FE-03 同构）
 *
 * `VR-04` 的 `version_hash` 是服务端 `sha256(adapted_script)`，比对允许前缀。
 * 前端在这里算同一份指纹（对**原始文本**取散列，不涉及结构序列化，逐字节一致），
 * 确认对话框必须同时显示**版本号 + 指纹 + 正文摘要**——少一样就是让用户盲签。
 *
 * ## 交接只显示「已提交」，绝不显示「已进入生产」
 *
 * `VR-05` 是 **202**：本接口只保证「一个交接意图只建一个生产任务」，
 * 真正的生产任务由 production 域派生、状态还要往后走。把 202 说成
 * 「已进入生产」会让用户以为成品已经在做了——所以界面写「已提交，进入生产队列」，
 * 并把后端给的状态地址原样摆出来。
 */
import { computed, ref, watch } from 'vue'
import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'
import { useRoute } from 'vue-router'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type {
  PointsQuoteView,
  ViralHandoffAccepted,
  ViralItemView,
  ViralVersionPage,
  ViralVersionSummaryView,
  ViralVersionView,
} from '@/shared/api/types'
import { formatDateTime } from '@/shared/lib/dates'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

import { itemStatusLabel, productionStatusLabel, writeStyleLabel } from '@/features/viral/rules'
import {
  handoffIdempotencyKey,
  hashPrefix,
  sortVersionsDesc,
  versionFingerprint,
  versionStatusLabel,
  versionSummary,
} from '@/features/rewrite-viral/viralRewrite'

const ITEMS_PATH = '/api/v1/viral/viral-items'
const VERSIONS_PATH = '/api/v1/viral/viral-versions'
const QUOTE_PATH = '/api/v1/account/points-quotes'
/**
 * 交接生产的报价动作名。策略没配这个 action 时后端 503 `E0011`，
 * 此时页面必须显示「暂未开放」，不能自己编一个点数。
 */
const HANDOFF_ACTION = 'viral.production_handoff'

const route = useRoute()
const session = useSessionStore()
const context = useContextStore()

const canEdit = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))

const viralId = computed<string | null>(() => {
  const raw = route.query.viral_id
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' && value.trim() ? value.trim() : null
})

const enabled = computed(() => Boolean(viralId.value) && session.authenticated && canEdit.value)

// ---------------------------------------------------------------------------
// 读：素材 / 版本列表 / 选中版本详情
// ---------------------------------------------------------------------------

const itemQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'viral', 'item', viralId.value ?? 'none')),
  queryFn: ({ signal }) => api.get<ViralItemView>(`${ITEMS_PATH}/${viralId.value}`, { signal }),
  enabled,
})

const versionsQuery = useInfiniteQuery({
  /*
   * key 里的 `'versions-infinite'` 不能省，也不能改成和 `/viral` 页一样的
   * `'versions'`。
   *
   * ## 为什么：同一个 key 被两种 query 类型共用会**在渲染期抛异常**
   *
   * `/viral` 页（`ViralPage.vue:388`）用的是 `useQuery`，key 是
   * `['viral','versions',<id>]`，缓存里存的是**单页对象** `{items, next_cursor}`。
   * 本页用 `useInfiniteQuery`，若 key 相同，TanStack 会把那个**单页对象**
   * 当成 `InfiniteData` 用——它没有 `pages` 字段，于是 `lastPage` 是
   * `undefined`，`getNextPageParam` 读 `lastPage.next_cursor` 就抛
   * `TypeError: Cannot read properties of undefined (reading 'length')`。
   *
   * 实测复现路径：先进 `/viral`（写入单页缓存）→ 点「结果详情」进本页
   * → 抛 2 次该异常、主体全白。直接输入本页 URL 不崩，因为缓存是空的。
   *
   * 所以 infinite 版本的 key 必须与单页版本**区分开**。这不是命名洁癖，
   * 是两种 query 的缓存形状不兼容。
   */
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'viral', 'versions-infinite', viralId.value ?? 'none'),
  ),
  queryFn: ({ pageParam, signal }) =>
    api.get<ViralVersionPage>(`${ITEMS_PATH}/${viralId.value}/versions`, {
      // after_seq 是 version_no（整数），next_cursor 原样回传
      query: { after_seq: pageParam ?? undefined, limit: 20 },
      signal,
    }),
  initialPageParam: null as number | null,
  /*
   * `lastPage` 做空值防御：上面的 key 已经隔离了「单页缓存被当成
   * InfiniteData」这一种情形，但 TanStack 在 observer 初始化/切 key 的
   * 瞬间仍可能用 `undefined` 调一次。少这一层防御的后果是**整块主体白屏**
   * （异常发生在渲染期，`States` 的错误边界接不住），代价远大于一行判断。
   */
  getNextPageParam: (lastPage) => lastPage?.next_cursor ?? undefined,
  enabled,
})

const item = computed<ViralItemView | null>(() => itemQuery.data.value ?? null)
const versions = computed<ViralVersionSummaryView[]>(() =>
  sortVersionsDesc(versionsQuery.data.value?.pages.flatMap((page) => page.items) ?? []),
)

const itemError = computed(() => {
  const value = itemQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})
const versionsError = computed(() => {
  const value = versionsQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})
const versionsEmpty = computed(
  () => !versionsQuery.isPending.value && !versionsError.value && versions.value.length === 0,
)

const selectedId = ref<string | null>(null)

/** 没选过（或选中项被刷新掉）时落到最新一版：版本号最大的那一版。 */
const effectiveId = computed<string | null>(() => {
  if (selectedId.value && versions.value.some((v) => v.version_id === selectedId.value)) {
    return selectedId.value
  }
  return versions.value[0]?.version_id ?? null
})

const detailQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'viral', 'version', effectiveId.value ?? 'none')),
  queryFn: ({ signal }) => api.get<ViralVersionView>(`${VERSIONS_PATH}/${effectiveId.value}`, { signal }),
  enabled: computed(() => enabled.value && Boolean(effectiveId.value)),
})

const detail = computed<ViralVersionView | null>(() => detailQuery.data.value ?? null)
const detailError = computed(() => {
  const value = detailQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

/** 版本指纹：后端 `sha256(adapted_script)`，确认时原样回传。 */
const fingerprint = computed(() => (detail.value ? versionFingerprint(detail.value) : ''))

const snapshotFields = computed(() => {
  const snapshot = detail.value?.source_snapshot ?? {}
  if (typeof snapshot !== 'object' || Array.isArray(snapshot)) {
    // 契约是 `Record<string, unknown>`，但历史行/跨版本数据可能是数组或标量。
    // 模板里只 `v-for` 它，退化成空数组比整页白屏好。
    return []
  }
  return Object.entries(snapshot).map(([key, value]) => ({
    key,
    value: typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value),
  }))
})

/**
 * 引用知识 ID 列表。
 *
 * 后端 `viral.py:949` 恒返回数组（`row.get(...) or []`），但模板里直接写
 * `detail.knowledge_ids.length` 意味着**只要有一条数据不合预期就整页白屏**，
 * 而这一行只是可选的补充信息。这里统一兜成数组，缺字段时整块不渲染。
 */
const knowledgeIds = computed<string[]>(() => {
  const value = detail.value?.knowledge_ids
  return Array.isArray(value) ? value : []
})

/**
 * 正文按行切分。
 *
 * 模板里直接 `detail.adapted_script.split('\n')` 会在该字段为 `null`
 * （历史行/导入路径遗漏）时抛 `Cannot read properties of null`，
 * 把整页打成白屏——而它只是一个展示区。
 */
const adaptedLines = computed<string[]>(() => {
  const text = detail.value?.adapted_script
  return typeof text === 'string' && text !== '' ? text.split('\n') : []
})

watch(() => context.epoch, () => {
  selectedId.value = null
  confirmOpen.value = false
  handoffOpen.value = false
})

// ---------------------------------------------------------------------------
// 确认（VR-04）
// ---------------------------------------------------------------------------

const confirmOpen = ref(false)
const confirmAcknowledged = ref(false)
const confirmBusy = ref(false)
const confirmError = ref<string | null>(null)
const notice = ref<string | null>(null)

const canConfirm = computed(
  () => canEdit.value && detail.value?.status === 'draft' && !confirmBusy.value,
)

function openConfirm(): void {
  if (!detail.value) {
    return
  }
  confirmAcknowledged.value = false
  confirmError.value = null
  confirmOpen.value = true
}

async function submitConfirm(): Promise<void> {
  const current = detail.value
  if (!current || !confirmAcknowledged.value || confirmBusy.value) {
    return
  }
  confirmBusy.value = true
  confirmError.value = null
  try {
    const confirmed = await api.post<ViralVersionView>(
      `${VERSIONS_PATH}/${current.version_id}/confirmations`,
      { version_hash: fingerprint.value, compliance_confirmed: true },
    )
    confirmOpen.value = false
    notice.value = `已确认 v${confirmed.version_no}（指纹 ${hashPrefix(fingerprint.value)}），现在可以交接生产。`
    await detailQuery.refetch()
    await versionsQuery.refetch()
  } catch (error) {
    confirmError.value = describeError(error)
  } finally {
    confirmBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// 交接生产（VR-05）：报价来自 AC-12，不自己造点数
// ---------------------------------------------------------------------------

const handoffOpen = ref(false)
const handoffAck = ref(false)
const handoffBusy = ref(false)
const handoffError = ref<string | null>(null)
const quote = ref<PointsQuoteView | null>(null)
const quoteBusy = ref(false)
const quoteError = ref<ApiError | null>(null)
const handedOff = ref<ViralHandoffAccepted | null>(null)

const canHandoff = computed(() => canEdit.value && detail.value?.status === 'confirmed')

function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    const reason = error.reason ? `（reason=${error.reason}）` : ''
    return `${error.message}${reason}`
  }
  return '操作失败，请稍后重试'
}

async function openHandoff(): Promise<void> {
  const current = detail.value
  if (!current) {
    return
  }
  handoffAck.value = false
  handoffError.value = null
  quote.value = null
  quoteError.value = null
  quoteBusy.value = true
  handoffOpen.value = true
  try {
    quote.value = await api.post<PointsQuoteView>(QUOTE_PATH, {
      action: HANDOFF_ACTION,
      input_hash: fingerprint.value.slice(0, 64),
      parameters: { viral_id: current.viral_id, version_id: current.version_id },
    })
  } catch (error) {
    quoteError.value = error instanceof ApiError ? error : null
    if (!quoteError.value) {
      throw error
    }
  } finally {
    quoteBusy.value = false
  }
}

async function submitHandoff(): Promise<void> {
  const current = detail.value
  const currentQuote = quote.value
  if (!current || !currentQuote || !handoffAck.value || handoffBusy.value) {
    return
  }
  handoffBusy.value = true
  handoffError.value = null
  try {
    const result = await api.post<ViralHandoffAccepted>(
      `${VERSIONS_PATH}/${current.version_id}/production-handoffs`,
      {
        // quote 只透传服务端下发的报价：点数不由前端决定
        quote: {
          pricing_policy_id: currentQuote.pricing_policy_id,
          quoted_points: currentQuote.cost_points,
          quote_id: currentQuote.quote_id,
        },
        confirmed: true,
      },
      // 幂等：同一版本连点两次拿到同一个键，后端只建一个生产任务
      { idempotencyKey: handoffIdempotencyKey(current.version_id) },
    )
    handoffOpen.value = false
    handedOff.value = result
    notice.value = null
    await detailQuery.refetch()
    await versionsQuery.refetch()
  } catch (error) {
    handoffError.value = describeError(error)
  } finally {
    handoffBusy.value = false
  }
}
</script>

<template>
  <div class="sr-page sr-stack">
    <!-- 1) 缺 viral_id：可恢复错误，零请求 -->
    <template v-if="!viralId">
      <States
        kind="error"
        title="缺少 viral_id，无法打开仿写结果"
        description="本页必须绑定到一条具体素材。请回到爆款导入页选择一条后进入，本页不会替你猜测是哪一个。"
      />
      <div class="sr-row">
        <RouterLink to="/viral">返回爆款导入页选择素材</RouterLink>
      </div>
    </template>

    <States
      v-else-if="!canEdit"
      kind="permission"
      title="当前角色没有内容编辑能力"
      description="查看仿写版本、确认与交接生产需要 content_edit 能力，请联系租户管理员调整授权。"
    />

    <States v-else-if="itemQuery.isPending.value" kind="loading" />

    <States
      v-else-if="itemError"
      kind="error"
      :title="itemError.message"
      :description="`error=${itemError.code}${itemError.reason ? ` / reason=${itemError.reason}` : ''}`"
      :trace-id="itemError.traceId"
      retryable
      @retry="itemQuery.refetch()"
    >
    </States>
    <div v-if="viralId && itemError" class="sr-row">
      <RouterLink to="/viral">返回爆款导入页</RouterLink>
    </div>

    <template v-else-if="item">
      <header class="result__head">
        <div>
          <h1>仿写结果</h1>
          <p class="sr-muted">
            改写自素材 <code>{{ item.viral_id }}</code> · 输入版本 r{{ item.source_revision }} ·
            素材状态 {{ itemStatusLabel(item.status) }}
          </p>
          <p class="sr-muted">
            这里是同一爆款的多份<strong>可追溯仿写修订</strong>：每个版本都记着「基于哪次输入、用什么设置」。
          </p>
        </div>
        <div class="sr-row">
          <RouterLink :to="{ path: '/viral/report', query: { viral_id: item.viral_id } }">返回分析报告</RouterLink>
          <RouterLink to="/viral">返回导入页</RouterLink>
        </div>
      </header>

      <p v-if="notice" class="result__notice" role="status">{{ notice }}</p>

      <section v-if="handedOff" class="sr-card" aria-labelledby="handoff-done-title">
        <h2 id="handoff-done-title" class="sr-card__title">交接已提交</h2>
        <p class="result__notice" role="status">
          已提交，进入生产队列（202 已受理）。生产任务由生产域派生，尚未完成——
          服务端状态「{{ productionStatusLabel(handedOff.status) }}」，任务标识
          <code>{{ handedOff.task_id || '待生产域回填' }}</code>，
          交接记录 <code>{{ handedOff.vv_id }}</code>。
        </p>
        <p class="sr-muted result__hint">
          状态地址：<a :href="handedOff.status_url">{{ handedOff.status_url }}</a> ·
          事件地址：<a :href="handedOff.events_url">{{ handedOff.events_url }}</a>
        </p>
        <p class="sr-muted result__hint">
          同一版本重复点击不会重复建单：幂等键固定为
          <code>{{ handoffIdempotencyKey(detail?.version_id || '') }}</code>。
        </p>
      </section>

      <div class="result__layout">
        <aside class="result__aside">
          <section class="sr-card" aria-labelledby="versions-title">
            <h2 id="versions-title" class="sr-card__title">版本</h2>

            <States v-if="versionsQuery.isPending.value" kind="loading" />

            <States
              v-else-if="versionsError"
              kind="error"
              :title="versionsError.message"
              :description="`error=${versionsError.code}`"
              :trace-id="versionsError.traceId"
              retryable
              @retry="versionsQuery.refetch()"
            />

            <States
              v-else-if="versionsEmpty"
              kind="empty"
              title="还没有仿写版本"
              description="先到分析报告页设置风格并「发起仿写」，后台产出后会出现在这里。"
            />

            <template v-else>
              <ul class="result__versions">
                <li v-for="version in versions" :key="version.version_id">
                  <button
                    type="button"
                    class="result__version"
                    :class="{ 'result__version--selected': version.version_id === effectiveId }"
                    :aria-selected="version.version_id === effectiveId"
                    @click="selectedId = version.version_id"
                  >
                    <span class="result__version-no">v{{ version.version_no }}</span>
                    <span class="result__version-meta">
                      {{ versionStatusLabel(version.status) }} · {{ writeStyleLabel(version.write_style) }}
                      <template v-if="!version.producible"> · 不可直接生产</template>
                    </span>
                    <span class="sr-muted result__version-time">{{ formatDateTime(version.created_at) }}</span>
                  </button>
                </li>
              </ul>
              <div v-if="versionsQuery.hasNextPage.value" class="sr-row">
                <Button :loading="versionsQuery.isFetchingNextPage.value" @click="versionsQuery.fetchNextPage()">
                  加载更早版本
                </Button>
              </div>
            </template>
          </section>
        </aside>

        <main class="result__main">
          <States v-if="detailQuery.isPending.value" kind="loading" />

          <States
            v-else-if="detailError"
            kind="error"
            :title="detailError.message"
            :description="`error=${detailError.code}`"
            :trace-id="detailError.traceId"
            retryable
            @retry="detailQuery.refetch()"
          />

          <template v-else-if="detail">
            <section class="sr-card" aria-labelledby="content-title">
              <h2 id="content-title" class="sr-card__title">
                v{{ detail.version_no }} 仿写正文
                <span class="result__status">{{ versionStatusLabel(detail.status) }}</span>
              </h2>
              <p class="sr-muted result__hint">
                版本指纹 <code>{{ hashPrefix(fingerprint) }}</code> ·
                风格 {{ writeStyleLabel(detail.write_style) }} · 目标 {{ detail.target_platform }} ·
                模型 {{ detail.model_version_id || '默认' }}
                <template v-if="detail.confirmed_at">
                  · 确认于 {{ formatDateTime(detail.confirmed_at) }}
                </template>
              </p>
              <div class="result__body">
                <p v-for="(line, index) in adaptedLines" :key="index">{{ line }}</p>
                <p v-if="adaptedLines.length === 0" class="sr-muted">
                  这一版没有正文内容（后端返回空）。若是刚受理还没生成完，稍后重试。
                </p>
              </div>
            </section>

            <section class="sr-card" aria-labelledby="trace-title">
              <h2 id="trace-title" class="sr-card__title">这一版的来源与证据</h2>
              <dl v-if="snapshotFields.length" class="sr-dl result__facts">
                <template v-for="field in snapshotFields" :key="field.key">
                  <dt>{{ field.key }}</dt>
                  <dd>{{ field.value }}</dd>
                </template>
              </dl>
              <p v-else class="sr-muted">后端没有返回 source_snapshot（不可追溯，请联系支持）。</p>
              <p v-if="knowledgeIds.length" class="sr-muted result__hint">
                引用知识：{{ knowledgeIds.join('、') }}
              </p>
            </section>

            <section class="sr-card" aria-labelledby="actions-title">
              <h2 id="actions-title" class="sr-card__title">操作</h2>
              <div class="sr-row">
                <Button
                  variant="primary"
                  :disabled="!canConfirm"
                  :disabled-reason="
                    canConfirm ? undefined : detail.status === 'draft' ? '正在处理中' : '只有草稿版本可以确认'
                  "
                  @click="openConfirm"
                >
                  确认 v{{ detail.version_no }}
                </Button>
                <Button
                  :disabled="!canHandoff"
                  :disabled-reason="canHandoff ? undefined : '只有已确认的版本可以交接生产'"
                  @click="openHandoff"
                >
                  交接生产
                </Button>
                <span class="sr-muted result__hint">
                  确认会把生产输入锁到这一版（按指纹校验）；交接只是提交意图，不代表已开始生产。
                </span>
              </div>
            </section>
          </template>
        </main>
      </div>
    </template>

    <!-- 确认对话框：版本号 + 指纹 + 摘要，缺一样就是盲签 -->
    <div v-if="confirmOpen && detail" class="vd" role="dialog" aria-modal="true" aria-labelledby="vd-title">
      <div class="vd__panel">
        <header class="vd__header">
          <h2 id="vd-title" class="vd__title">确认版本 v{{ detail.version_no }}</h2>
          <button type="button" class="vd__close" aria-label="关闭" @click="confirmOpen = false">×</button>
        </header>
        <div class="vd__body sr-stack">
          <p class="result__hint">
            你正在确认 <strong>v{{ detail.version_no }}</strong>（版本 ID
            <code>{{ detail.version_id }}</code>）。确认后交接生产只会用这一版。
          </p>
          <dl class="sr-dl result__facts">
            <dt>版本指纹</dt>
            <dd><code>{{ fingerprint }}</code></dd>
            <dt>内容摘要</dt>
            <dd>{{ versionSummary(detail.adapted_script) || '（正文为空）' }}</dd>
            <dt>来源素材</dt>
            <dd>
              <code>{{ detail.viral_id }}</code> · 输入版本 r{{ item?.source_revision ?? '—' }}
            </dd>
          </dl>
          <p class="sr-muted result__hint">
            指纹是服务端对正文算的同一份散列，确认时原样回传；如果正文在你看完之后被改动，服务端会拒绝（409）。
          </p>
          <label class="result__check">
            <input v-model="confirmAcknowledged" type="checkbox" />
            <span>我确认这一版内容合规、可用于生产</span>
          </label>
          <p v-if="confirmError" class="result__error" role="alert">{{ confirmError }}</p>
        </div>
        <footer class="vd__footer">
          <Button @click="confirmOpen = false">取消</Button>
          <Button
            variant="primary"
            :disabled="!confirmAcknowledged"
            :disabled-reason="confirmAcknowledged ? undefined : '请先勾选合规确认'"
            :loading="confirmBusy"
            @click="submitConfirm"
          >
            确认 v{{ detail.version_no }}
          </Button>
        </footer>
      </div>
    </div>

    <!-- 交接对话框：报价来自服务端，提交后只说「已提交」 -->
    <div v-if="handoffOpen && detail" class="vd" role="dialog" aria-modal="true" aria-labelledby="hd-title">
      <div class="vd__panel">
        <header class="vd__header">
          <h2 id="hd-title" class="vd__title">提交生产交接（v{{ detail.version_no }}）</h2>
          <button type="button" class="vd__close" aria-label="关闭" @click="handoffOpen = false">×</button>
        </header>
        <div class="vd__body sr-stack">
          <States v-if="quoteBusy" kind="loading" title="正在获取报价…" />
          <template v-else-if="quote">
            <dl class="sr-dl result__facts">
              <dt>消耗点数</dt>
              <dd>{{ quote.cost_points }}</dd>
              <dt>定价版本</dt>
              <dd><code>{{ quote.pricing_policy_id }}</code></dd>
              <dt>报价有效期</dt>
              <dd>{{ formatDateTime(quote.expires_at) }}</dd>
            </dl>
          </template>
          <p v-else-if="quoteError" class="result__error" role="alert">
            暂时无法提交：{{ describeError(quoteError) }}（未配置定价时不会替你估算点数）
          </p>
          <p class="sr-muted result__hint">
            提交后是「已受理」（202）：生产任务由生产域派生，本页只能确认交接意图已记录，不能代替生产状态。
          </p>
          <label class="result__check">
            <input v-model="handoffAck" type="checkbox" />
            <span>我确认把 v{{ detail.version_no }} 交接给生产</span>
          </label>
          <p v-if="handoffError" class="result__error" role="alert">{{ handoffError }}</p>
        </div>
        <footer class="vd__footer">
          <Button @click="handoffOpen = false">取消</Button>
          <Button
            variant="primary"
            :disabled="!handoffAck || !quote"
            :disabled-reason="!quote ? '缺少有效报价' : handoffAck ? undefined : '请先勾选确认'"
            :loading="handoffBusy"
            @click="submitHandoff"
          >
            提交交接
          </Button>
        </footer>
      </div>
    </div>
  </div>
</template>

<style scoped>
.result__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
}

.result__head h1 {
  margin: 0 0 var(--sr-space-1);
  font-size: 20px;
}

.result__head p {
  margin: 0;
  font-size: 13px;
}

.result__layout {
  display: grid;
  grid-template-columns: minmax(240px, 320px) minmax(0, 1fr);
  gap: var(--sr-space-4);
  align-items: start;
}

.result__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.result__versions {
  list-style: none;
  margin: 0 0 var(--sr-space-2);
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
}

.result__version {
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: var(--sr-space-2);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.result__version--selected {
  border-color: var(--sr-color-primary);
  box-shadow: inset 0 0 0 1px var(--sr-color-primary);
}

.result__version-no {
  font-weight: 600;
}

.result__version-meta,
.result__version-time {
  font-size: 12px;
}

.result__status {
  margin-left: var(--sr-space-2);
  font-size: 12px;
  color: var(--sr-color-text-muted);
}

.result__body {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  line-height: 1.7;
  white-space: pre-wrap;
}

.result__body p {
  margin: 0;
}

.result__facts {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--sr-space-1) var(--sr-space-3);
  margin: 0;
  font-size: 13px;
}

.result__facts dt {
  color: var(--sr-color-text-muted);
  white-space: nowrap;
}

.result__facts dd {
  margin: 0;
  word-break: break-all;
}

.result__hint {
  font-size: 12px;
  margin: 0;
}

.result__notice {
  margin: 0;
  padding: var(--sr-space-2) var(--sr-space-3);
  border: 1px solid #b7e0c4;
  border-radius: var(--sr-radius-md);
  background: #f0faf3;
  font-size: 13px;
}

.result__error {
  margin: 0;
  color: #b42318;
  font-size: 13px;
}

.result__check {
  display: flex;
  align-items: flex-start;
  gap: var(--sr-space-2);
  font-size: 13px;
}

.vd {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sr-space-4);
  background: rgb(16 24 40 / 45%);
}

.vd__panel {
  width: min(620px, 100%);
  max-height: calc(100vh - 64px);
  overflow-y: auto;
  background: var(--sr-color-surface);
  border-radius: var(--sr-radius-md);
  padding: var(--sr-space-4);
  box-shadow: 0 12px 32px rgb(16 24 40 / 18%);
}

.vd__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-3);
}

.vd__title {
  margin: 0;
  font-size: 16px;
}

.vd__close {
  border: none;
  background: transparent;
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
  color: var(--sr-color-text-muted);
}

.vd__body {
  margin-top: var(--sr-space-3);
}

.vd__footer {
  margin-top: var(--sr-space-4);
  display: flex;
  justify-content: flex-end;
  gap: var(--sr-space-2);
}

@media (max-width: 1000px) {
  .result__layout {
    grid-template-columns: 1fr;
  }
}
</style>
