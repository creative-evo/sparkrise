<script setup lang="ts">
/**
 * 「发现爆款」抽屉（`MarketDiscoveryDrawer`，W3 / C4）。
 *
 * 页内模态抽屉（**不新增路由**）：平台/筛选 → 确认卡（未确认不 POST）→ 结果卡 →
 * 详情 → 「下一页」/低粉高互动分组 → 「带入拆解」把候选交回爆款导入卡。
 *
 * ## 不让步的几条
 *
 * - **不自动提交 / 不自动翻页 / 不自动续发**：`查询` 只打开确认卡；`下一页` 只在
 *   点击时调用；`awaiting_confirmation` 停在暂停态，由「确认后继续查询」再弹确认卡。
 * - **只展示可信文本**：不渲染任何封面/播放地址（`MarketContentCard` 无媒体元素），
 *   预警/分组只读注册枚举与防御式解析（`parseCoverageGroups`），不拼接供应商原文。
 * - **可访问性**：`role="dialog" aria-modal="true"`、打开聚焦抽屉内首个控件、`Esc`
 *   关闭、`Tab` 在抽屉内循环；关闭后焦点由页面交回触发按钮。状态只用 `role="status"`
 *   与 `role="alert"` 播报，且都有文字（不只靠颜色）。
 * - **能力决定控件**：能力不可用/降级时整个查询区换成原因 + 「重试」，不渲染假输入框。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import Button from '@/shared/ui/Button/Button.vue'
import { formatDateTime } from '@/shared/lib/dates'
import type { MarketContent, MarketMetricKey } from '@/shared/api/types'

import {
  contentLimitations,
  creatorLabel,
  displayTitle,
  evidenceProviderLabel,
  followerBandLabel,
  isTerminalQueryStatus,
  metricCaliberText,
  metricEntries,
  queryStatusLabel,
  sessionNotice,
} from '../marketRules'
import { useMarketDiscovery } from '../useMarketDiscovery'
import EvidenceBadge from './EvidenceBadge.vue'
import MarketContentCard from './MarketContentCard.vue'
import MarketFilters from './MarketFilters.vue'
import PlatformSelector from './PlatformSelector.vue'
import QueryConfirm from './QueryConfirm.vue'

const emit = defineEmits<{
  close: []
  'use-in-analysis': [content: MarketContent]
}>()

const SAMPLE_BIAS_TEXT = '热门样本参考（非行业全量），不可推断行业分位'

/** 年龄档编码（与后端 `domain/rules/benchmark.py: AGE_BANDS` 同源；显示中文）。 */
const AGE_BAND_LABELS: Readonly<Record<string, string>> = {
  le3d: '≤3 天',
  '4-7d': '4–7 天',
  '8-14d': '8–14 天',
  '15-30d': '15–30 天',
  gt30d: '30 天以上',
}

/** 互动率构成里出现的指标键 → 中文（未登记的键不回显原文）。 */
const METRIC_WORDS: Readonly<Record<string, string>> = {
  likes: '点赞',
  comments: '评论',
  shares: '分享',
  views: '播放量',
  favorites: '收藏',
}

function ageBandLabel(code: string): string {
  return AGE_BAND_LABELS[code] ?? '未识别时长档'
}

function componentLabels(keys: readonly string[] | undefined): string {
  if (!keys || keys.length === 0) {
    return '—'
  }
  return keys.map((key) => METRIC_WORDS[key] ?? '未识别指标').join('、')
}

const md = useMarketDiscovery()
const {
  draft,
  filters,
  sorts,
  errors,
  filterNotice,
  platforms,
  selectedPlatform,
  platformCap,
  capabilityPending,
  capabilityUnavailable,
  unavailableReason,
  confirmOpen,
  confirmRequest,
  confirmSession,
  confirmBlockedReason,
  confirmEstimatedCost,
  queryBlockReason,
  view,
  state,
  items,
  groups,
  expired,
  sampleBias,
  providerOrderText,
  pagesLoaded,
  hiddenDuplicateCount,
  costLines,
  costSummary,
  errorText,
  errorRetryable,
  cursorExpired,
  pilotCostNote,
  selected,
  detailOpen,
  setDraft,
  resetFilters,
  setPlatform,
  submit,
  confirmAndSubmit,
  askContinue,
  cancel,
  loadMore,
  select,
  closeDetail,
  retryQuery,
  refreshCapabilities,
} = md

// 嵌套对象里的 ref 在模板里不会自动解包：逐个提到顶层
const submitting = md.query.submitting
const polling = md.query.polling
const pollExhausted = md.query.pollExhausted
const canLoadMore = md.canLoadMore
const queryPhase = md.query.phase
const queryStatus = md.query.status
const notices = md.query.notices

const metricKeys = computed<MarketMetricKey[]>(() => platformCap.value?.metrics ?? [])
const noticeLines = computed(() => notices.value.filter((notice) => notice.code !== 'MARKET_SAMPLE_BIAS'))
const paging = computed(() => submitting.value || polling.value)
const showResults = computed(() => state.value === 'done' || state.value === 'partial')
const hasNextCursor = computed(() => Boolean(view.value?.next_cursor))
const sessionLine = computed(() => sessionNotice(view.value?.session))

const statusLine = computed(() => {
  if (submitting.value) {
    return '正在提交市场查询（受理中）…'
  }
  const status = queryStatus.value
  if (!status) {
    return ''
  }
  const label = queryStatusLabel(status)
  if (queryPhase.value === 'polling') {
    return `查询状态：${label}（正在等待结果，自动轮询中）`
  }
  if (pollExhausted.value && view.value && !isTerminalQueryStatus(view.value.status)) {
    return `查询状态：${label}（已停止自动轮询，可点「刷新状态」）`
  }
  return `查询状态：${label}`
})

// ---- 详情（只用选中那一条，避免模板里对可空对象取值） ----
const detailTitle = computed(() => displayTitle(selected.value))
const detailAuthor = computed(() => creatorLabel(selected.value))
const detailContentId = computed(() => selected.value?.content_id ?? '')
const detailProvider = computed(() => evidenceProviderLabel(selected.value?.provider))
const detailPublished = computed(() => formatDateTime(selected.value?.published_at))
const detailObserved = computed(() => formatDateTime(selected.value?.observed_at))
const detailMetrics = computed(() => metricEntries(selected.value, metricKeys.value))
const detailLimitations = computed(() => contentLimitations(selected.value))
const asOfText = computed(() => formatDateTime(view.value?.as_of))

function onQueryClick(): void {
  submit()
}

function onAckConfirm(): void {
  void confirmAndSubmit()
}

function onLoadMore(): void {
  void loadMore()
}

function useInAnalysis(content: MarketContent): void {
  emit('use-in-analysis', content)
  emit('close')
}

// ---- 可访问性：初始焦点 / Esc / Tab 循环 ----
const dialogRef = ref<HTMLElement | null>(null)
const confirmRef = ref<HTMLElement | null>(null)

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',')

function focusableElements(): HTMLElement[] {
  const root = dialogRef.value
  if (!root) {
    return []
  }
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) => el.getAttribute('aria-hidden') !== 'true',
  )
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    emit('close')
    return
  }
  if (event.key !== 'Tab') {
    return
  }
  const list = focusableElements()
  const root = dialogRef.value
  if (list.length === 0) {
    event.preventDefault()
    root?.focus()
    return
  }
  const first = list[0]!
  const last = list[list.length - 1]!
  const active = document.activeElement as HTMLElement | null
  const inside = Boolean(active && root?.contains(active))
  if (event.shiftKey) {
    if (!inside || active === first) {
      event.preventDefault()
      last.focus()
    }
  } else if (!inside || active === last) {
    event.preventDefault()
    first.focus()
  }
}

onMounted(() => {
  document.addEventListener('keydown', onKeydown)
  void nextTick(() => {
    const list = focusableElements()
    ;(list[0] ?? dialogRef.value)?.focus()
  })
})

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeydown)
})

// 确认卡打开后滚动到可见位置（jsdom 无 scrollIntoView，需判存在）
watch(confirmOpen, (open) => {
  if (!open) {
    return
  }
  void nextTick(() => {
    const el = confirmRef.value
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ block: 'nearest' })
    }
  })
})
</script>

<template>
  <div class="md-overlay" data-testid="market-discovery-overlay" @click.self="emit('close')">
    <div
      ref="dialogRef"
      class="md-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="md-title"
      data-testid="market-discovery-dialog"
      tabindex="-1"
    >
      <header class="md-head">
        <div>
          <h2 id="md-title" class="md-title">发现爆款</h2>
          <p class="md-sub">
            从市场检索中发现候选作品；带入后只回填候选来源，不覆盖草稿、不自动提交导入，也不下载任何内容。
          </p>
        </div>
        <button type="button" class="md-close" data-testid="md-close" @click="emit('close')">关闭</button>
      </header>

      <div class="md-body">
        <!-- 能力加载 / 降级：整个查询区换成原因 + 重试 -->
        <p v-if="capabilityPending" class="md-hint" role="status">正在加载市场能力…</p>
        <div
          v-else-if="capabilityUnavailable"
          class="md-unavailable"
          data-testid="md-unavailable"
          role="status"
        >
          <p>{{ unavailableReason }}</p>
          <Button variant="default" @click="refreshCapabilities()">重试</Button>
        </div>

        <template v-else>
          <!-- 条件区 -->
          <section class="md-section" aria-label="查询条件">
            <PlatformSelector
              :platforms="platforms"
              :model-value="selectedPlatform"
              @update:model-value="setPlatform"
            />
            <MarketFilters
              :model-value="draft"
              :filters="filters"
              :sorts="sorts"
              :errors="errors"
              :disabled="Boolean(queryBlockReason)"
              :disabled-reason="queryBlockReason"
              @update:model-value="setDraft"
              @reset="resetFilters"
            />
            <p v-if="filterNotice" class="md-hint" data-testid="md-ranking-notice">{{ filterNotice }}</p>
            <div class="md-actions">
              <Button
                variant="primary"
                data-testid="md-query"
                :disabled="Boolean(queryBlockReason)"
                :disabled-reason="queryBlockReason ?? undefined"
                :loading="submitting"
                @click="onQueryClick"
              >
                查询
              </Button>
              <span v-if="queryBlockReason" class="md-hint">{{ queryBlockReason }}</span>
            </div>
          </section>

          <!-- 确认卡：只有确认后才 POST -->
          <section v-if="confirmOpen" ref="confirmRef" class="md-confirm" data-testid="md-confirm">
            <QueryConfirm
              :request="confirmRequest"
              :estimated-cost="confirmEstimatedCost"
              :session="confirmSession"
              :disabled-reason="confirmBlockedReason"
              :loading="submitting"
              @confirm="onAckConfirm"
              @cancel="cancel()"
            />
            <p class="md-hint" data-testid="md-cost-note">{{ pilotCostNote }}</p>
          </section>

          <!-- 状态区（文字播报） -->
          <section class="md-status" role="status" aria-live="polite" data-testid="md-status">
            <p v-if="statusLine">{{ statusLine }}</p>
            <p v-else-if="!view && !errorText" class="md-hint">
              填写条件后点「查询」，确认外发条件与预计消耗后才会发起；不会自动提交。
            </p>
          </section>

          <!-- 暂停等确认：不自动续发 -->
          <div v-if="state === 'paused'" class="md-paused" data-testid="md-paused">
            <p v-if="sessionLine" data-testid="md-session-notice">{{ sessionLine }}</p>
            <p class="md-hint">已有结果已保留；继续查询需你再次确认，不会自动续发。</p>
            <Button
              variant="primary"
              :disabled="Boolean(queryBlockReason)"
              :disabled-reason="queryBlockReason ?? undefined"
              @click="askContinue()"
            >
              确认后继续查询
            </Button>
          </div>

          <!-- 错误 -->
          <div v-if="errorText" class="md-error" role="alert" data-testid="md-error">
            <p>{{ errorText }}</p>
            <Button v-if="cursorExpired" variant="default" @click="onQueryClick">从第一页重新查询</Button>
            <Button v-else-if="errorRetryable" variant="default" @click="retryQuery()">重试</Button>
          </div>

          <!-- 结果 -->
          <template v-if="view">
            <div class="md-meta" data-testid="md-result-meta">
              <span>供应商顺序：{{ providerOrderText }} · 总量：未知</span>
              <span v-if="pagesLoaded > 1" data-testid="md-pages">已加载 {{ pagesLoaded }} 页</span>
              <span v-if="hiddenDuplicateCount > 0" data-testid="md-duplicates">
                已隐藏 {{ hiddenDuplicateCount }} 条重复作品
              </span>
            </div>
            <p v-if="sampleBias" class="md-bias" role="note" data-testid="md-sample-bias">
              {{ SAMPLE_BIAS_TEXT }}
            </p>
            <p v-if="expired" class="md-bias" role="note" data-testid="md-expired">
              证据已过期：结果仅可查看，不能带入拆解。
            </p>
            <ul v-if="noticeLines.length > 0" class="md-notices" aria-label="数据提示">
              <li v-for="notice in noticeLines" :key="notice.code">
                {{ notice.label }}：{{ notice.detail }}
              </li>
            </ul>

            <dl class="md-cost" data-testid="md-cost">
              <div>
                <dt>客户点数</dt>
                <dd>{{ costLines.points }}</dd>
              </div>
              <div>
                <dt>预计消耗（受理回执）</dt>
                <dd>{{ costLines.provider }}</dd>
              </div>
              <div>
                <dt>查询费用</dt>
                <dd>{{ costSummary }}</dd>
              </div>
              <div>
                <dt>费用说明</dt>
                <dd>{{ pilotCostNote }}</dd>
              </div>
            </dl>

            <!-- 详情：EvidenceBadge + 指标口径 + 限制 -->
            <section
              v-if="detailOpen && selected"
              class="md-detail"
              data-testid="md-detail"
              aria-label="作品详情"
            >
              <header class="md-detail__head">
                <h3>{{ detailTitle }}</h3>
                <Button variant="default" @click="closeDetail()">返回列表</Button>
              </header>
              <dl class="md-detail__meta">
                <div>
                  <dt>作品 ID</dt>
                  <dd>{{ detailContentId }}</dd>
                </div>
                <div>
                  <dt>作者</dt>
                  <dd>{{ detailAuthor }}</dd>
                </div>
                <div>
                  <dt>来源</dt>
                  <dd>{{ detailProvider }}</dd>
                </div>
                <div>
                  <dt>发布时间</dt>
                  <dd>{{ detailPublished }}</dd>
                </div>
                <div>
                  <dt>数据截至</dt>
                  <dd>{{ detailObserved }}</dd>
                </div>
                <div>
                  <dt>查询数据截至</dt>
                  <dd>{{ asOfText }}</dd>
                </div>
              </dl>
              <ul class="md-detail__metrics" aria-label="指标口径">
                <li v-for="entry in detailMetrics" :key="entry.key">
                  <span>{{ entry.label }}：{{ entry.value }}</span>
                  <span v-if="entry.estimated" class="md-tag">估算</span>
                  <span class="md-hint">{{ metricCaliberText(entry.item) }}</span>
                </li>
              </ul>
              <ul v-if="detailLimitations.length > 0" class="md-detail__limits" aria-label="数据限制">
                <li v-for="(line, index) in detailLimitations" :key="index">{{ line }}</li>
              </ul>
              <EvidenceBadge
                v-for="evidence in view.evidence_refs"
                :key="evidence.evidence_id"
                :evidence="evidence"
              />
            </section>

            <!-- 结果列表 -->
            <template v-if="showResults">
              <p v-if="items.length === 0" class="md-hint" role="status">
                没有查询到作品，可调整关键词或条件后重新查询。
              </p>
              <ol v-else class="md-list">
                <li v-for="item in items" :key="`${item.platform}:${item.content_id}`">
                  <MarketContentCard
                    :content="item"
                    :metric-keys="metricKeys"
                    :expired="expired"
                    @detail="select"
                    @use-in-analysis="useInAnalysis"
                  />
                </li>
              </ol>

              <!-- 分页：只有显式点击「下一页」才会请求；点击本身即确认 -->
              <div class="md-pager">
                <p v-if="paging" class="md-hint" role="status">正在加载下一页…</p>
                <Button v-else-if="canLoadMore" variant="default" @click="onLoadMore">下一页</Button>
                <p v-else-if="!hasNextCursor" class="md-hint" data-testid="md-last-page">
                  已是最后一页（总量未知）
                </p>
              </div>
            </template>

            <!-- 低粉高互动分组：有数据才渲染（没有分组不是错误） -->
            <section
              v-if="groups.length > 0"
              class="md-groups"
              data-testid="md-groups"
              aria-label="低粉高互动分组"
            >
              <h3>低粉高互动分组</h3>
              <p class="md-hint">按粉丝档 × 发布后时长分档；互动率仅为组内相对比较，不代表行业水平。</p>
              <ul class="md-group-list">
                <li
                  v-for="group in groups"
                  :key="`${group.follower_band}:${group.age_band}`"
                  class="md-group"
                  data-testid="md-group"
                >
                  <div class="md-group__head">
                    <b>{{ followerBandLabel(group.follower_band) }} · {{ ageBandLabel(group.age_band) }}</b>
                    <span>{{ group.n }} 条 · {{ group.n_authors }} 位作者</span>
                  </div>
                  <dl class="md-group__median">
                    <div>
                      <dt>点赞中位数</dt>
                      <dd>{{ group.median.likes ?? '—' }}</dd>
                    </div>
                    <div>
                      <dt>评论中位数</dt>
                      <dd>{{ group.median.comments ?? '—' }}</dd>
                    </div>
                    <div>
                      <dt>分享中位数</dt>
                      <dd>{{ group.median.shares ?? '—' }}</dd>
                    </div>
                  </dl>
                  <div class="md-group__interaction">
                    <template v-if="group.interaction.available === false">
                      <p>互动率不可用：{{ group.interaction.reason ?? '样本不足' }}</p>
                      <p class="md-hint">
                        公式：{{ group.interaction.formula ?? '—' }} · 构成：{{
                          componentLabels(group.interaction.components)
                        }}
                        <template v-if="group.interaction.missing_components?.length">
                          · 缺失项：{{ componentLabels(group.interaction.missing_components) }}
                        </template>
                      </p>
                    </template>
                    <template v-else-if="group.interaction.available === true">
                      <p>互动率（组内）：中位数 {{ group.interaction.median_rate ?? '—' }} · 高互动阈值 {{ group.interaction.high_threshold_rate ?? '—' }}</p>
                      <p class="md-hint">
                        公式：{{ group.interaction.formula ?? '—' }} · 构成：{{
                          componentLabels(group.interaction.components)
                        }}
                        <template v-if="group.interaction.missing_components?.length">
                          · 缺失项：{{ componentLabels(group.interaction.missing_components) }}
                        </template>
                      </p>
                      <p>高互动标记：{{ group.high_interaction_ids.length }} 条</p>
                    </template>
                    <template v-else>
                      <p class="md-hint">互动率：未提供</p>
                    </template>
                  </div>
                  <p v-if="group.notes.length > 0" class="md-hint">{{ group.notes[0] }}</p>
                </li>
              </ul>
            </section>
          </template>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.md-overlay {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: flex;
  justify-content: flex-end;
  background: rgba(20, 20, 35, 0.45);
}

.md-dialog {
  display: flex;
  flex-direction: column;
  width: min(720px, 100%);
  height: 100%;
  overflow: auto;
  background: var(--sr-color-surface, #fff);
  box-shadow: -8px 0 24px rgba(0, 0, 0, 0.18);
  padding: var(--sr-space-4, 16px);
  gap: var(--sr-space-3, 12px);
}

.md-dialog:focus {
  outline: none;
}

.md-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3, 12px);
}

.md-title {
  margin: 0;
  font-size: 18px;
}

.md-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.md-close {
  flex: none;
  padding: 4px 12px;
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-sm, 6px);
  background: var(--sr-color-surface, #fff);
  cursor: pointer;
}

.md-body {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3, 12px);
}

.md-section {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
  padding: var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
}

.md-actions {
  display: flex;
  align-items: flex-start;
  gap: var(--sr-space-2, 8px);
}

.md-hint {
  margin: 0;
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.md-unavailable,
.md-error,
.md-paused {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sr-space-2, 8px);
  padding: var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
  font-size: 13px;
}

.md-error {
  border-color: var(--sr-color-danger, #c0392b);
  color: var(--sr-color-danger, #c0392b);
}

.md-error p,
.md-unavailable p,
.md-paused p {
  margin: 0;
}

.md-status p {
  margin: 0;
  font-size: 13px;
}

.md-confirm {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
}

.md-meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sr-space-2, 8px) var(--sr-space-3, 12px);
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.md-bias {
  margin: 0;
  padding: var(--sr-space-2, 8px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-sm, 6px);
  background: var(--sr-color-surface-weak, #f5f5fa);
  font-size: 13px;
}

.md-notices {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.md-cost {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: var(--sr-space-2, 8px);
  margin: 0;
  font-size: 12px;
}

.md-cost div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.md-cost dt {
  color: var(--sr-color-text-weak, #6b6b80);
}

.md-cost dd {
  margin: 0;
}

.md-detail {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
  padding: var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
}

.md-detail__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-2, 8px);
}

.md-detail__head h3 {
  margin: 0;
  font-size: 15px;
  overflow-wrap: anywhere;
}

.md-detail__meta {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: var(--sr-space-2, 8px);
  margin: 0;
  font-size: 12px;
}

.md-detail__meta div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.md-detail__meta dt {
  color: var(--sr-color-text-weak, #6b6b80);
}

.md-detail__meta dd {
  margin: 0;
}

.md-detail__metrics,
.md-detail__limits {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
}

.md-tag {
  font-size: 11px;
  padding: 1px 6px;
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-sm, 6px);
  color: var(--sr-color-text-weak, #6b6b80);
}

.md-list {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3, 12px);
  margin: 0;
  padding: 0;
  list-style: none;
}

.md-pager {
  display: flex;
  align-items: center;
  gap: var(--sr-space-2, 8px);
}

.md-groups {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
  padding: var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
}

.md-groups h3 {
  margin: 0;
  font-size: 15px;
}

.md-group-list {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
  margin: 0;
  padding: 0;
  list-style: none;
}

.md-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: var(--sr-space-2, 8px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-sm, 6px);
  font-size: 12px;
}

.md-group__head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 6px;
}

.md-group__median {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(100px, 1fr));
  gap: var(--sr-space-2, 8px);
  margin: 0;
}

.md-group__median dt {
  color: var(--sr-color-text-weak, #6b6b80);
}

.md-group__median dd {
  margin: 0;
}

.md-group__interaction p {
  margin: 0;
}
</style>
