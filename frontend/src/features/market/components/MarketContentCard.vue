<script setup lang="ts">
/**
 * 市场作品卡（`MarketContentCard`）。
 *
 * **不加载封面/播放地址**：`MarketContent` 本身不带媒体字段；封面与播放地址
 * 来自不可信上游，需要媒体时必须走既有受权代理或对象授权（`62` §3.3），
 * 所以这里一个 `<img>`/`<video>` 都不渲染，只展示文本与指标。
 *
 * 指标按能力声明渲染：缺值显示「—」，真实 0 显示 `0`，估算值贴文字标签
 * （不只靠颜色）；过期证据不能「带入拆解」，禁用时写出原因。
 */
import { computed } from 'vue'

import Button from '@/shared/ui/Button/Button.vue'
import { formatDateTime } from '@/shared/lib/dates'
import {
  MARKET_METRIC_KEYS,
  type MarketContent,
  type MarketMetricKey,
} from '@/shared/api/types'

import {
  contentLimitations,
  creatorLabel,
  displayTitle,
  metricEntries,
  publishedLabel,
  truncateText,
} from '../marketRules'

const props = withDefaults(
  defineProps<{
    content: MarketContent
    /** 能力声明的指标键（顺序即展示顺序）；缺省展示全部注册指标。 */
    metricKeys?: readonly MarketMetricKey[]
    /** 证据已过期：禁止「带入拆解」，详情仍可看。 */
    expired?: boolean
    expiredReason?: string | null
  }>(),
  { metricKeys: () => MARKET_METRIC_KEYS, expired: false, expiredReason: null },
)

const emit = defineEmits<{
  detail: [content: MarketContent]
  'use-in-analysis': [content: MarketContent]
}>()

const title = computed(() => displayTitle(props.content))
const fullTitle = computed(() => props.content.title?.trim() || title.value)
/** 长标题在卡片里截断（完整文本放 `title` 属性/详情里，不撑破布局）。 */
const shortTitle = computed(() => truncateText(title.value, 60))
const author = computed(() => creatorLabel(props.content))
/** 粉丝数：未提供就不显示这一项（不把 null 显示成 0）。 */
const followerCount = computed(() => {
  const count = props.content.creator?.follower_count
  return typeof count === 'number' && Number.isFinite(count) ? count : null
})
const published = computed(() => publishedLabel(props.content))
const observedAt = computed(() => formatDateTime(props.content.observed_at))
const metrics = computed(() => metricEntries(props.content, props.metricKeys))
const limitations = computed(() => contentLimitations(props.content))
const analysisDisabledReason = computed(() =>
  props.expired ? (props.expiredReason ?? '证据已过期，不能带入拆解') : null,
)

function onDetail(): void {
  emit('detail', props.content)
}

function onUseInAnalysis(): void {
  if (analysisDisabledReason.value) {
    return
  }
  emit('use-in-analysis', props.content)
}
</script>

<template>
  <article class="market-card" :data-content-id="props.content.content_id">
    <header class="market-card__head">
      <h3 class="market-card__title" :title="fullTitle">{{ shortTitle }}</h3>
      <span v-if="props.expired" class="market-card__expired" role="status">证据已过期</span>
    </header>

    <dl class="market-card__meta">
      <div>
        <dt>作者</dt>
        <dd>{{ author }}</dd>
      </div>
      <div v-if="followerCount !== null">
        <dt>粉丝数</dt>
        <dd>{{ followerCount }}</dd>
      </div>
      <div>
        <dt>发布时间</dt>
        <dd>{{ published }}</dd>
      </div>
      <div>
        <dt>数据截至</dt>
        <dd>{{ observedAt }}</dd>
      </div>
    </dl>

    <section class="market-card__metrics" aria-label="作品指标">
      <p v-if="metrics.length === 0" class="market-card__empty" role="status">暂无可展示指标</p>
      <ul v-else class="market-card__metric-list">
        <li v-for="entry in metrics" :key="entry.key" class="market-card__metric">
          <span class="market-card__metric-label">{{ entry.label }}</span>
          <span class="market-card__metric-value">
            {{ entry.value }}
            <span
              v-if="entry.value === '—'"
              class="market-card__sr"
            >未提供</span>
          </span>
          <span v-if="entry.estimated" class="market-card__tag">估算</span>
        </li>
      </ul>
    </section>

    <ul v-if="limitations.length > 0" class="market-card__limits" aria-label="数据限制">
      <li v-for="(item, index) in limitations" :key="`${index}-${item}`" class="market-card__tag">
        {{ item }}
      </li>
    </ul>

    <footer class="market-card__actions">
      <Button variant="default" @click="onDetail">详情</Button>
      <Button
        variant="primary"
        :disabled="Boolean(analysisDisabledReason)"
        :disabled-reason="analysisDisabledReason ?? undefined"
        @click="onUseInAnalysis"
      >
        带入拆解
      </Button>
    </footer>
  </article>
</template>

<style scoped>
.market-card {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3, 12px);
  padding: var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
  background: var(--sr-color-surface, #fff);
}

.market-card__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-2, 8px);
}

.market-card__title {
  margin: 0;
  font-size: 15px;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.market-card__expired {
  flex: none;
  font-size: 12px;
  padding: 1px 6px;
  border-radius: var(--sr-radius-sm, 6px);
  border: 1px solid var(--sr-color-danger, #c0392b);
  color: var(--sr-color-danger, #c0392b);
}

.market-card__meta {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: var(--sr-space-2, 8px);
  margin: 0;
}

.market-card__meta div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.market-card__meta dt {
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.market-card__meta dd {
  margin: 0;
  font-size: 13px;
}

.market-card__metric-list {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sr-space-2, 8px);
  margin: 0;
  padding: 0;
  list-style: none;
}

.market-card__metric {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  padding: 2px 8px;
  border-radius: var(--sr-radius-sm, 6px);
  background: var(--sr-color-surface-weak, #f5f5fa);
}

.market-card__metric-label {
  font-size: 12px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.market-card__metric-value {
  font-weight: 600;
}

.market-card__tag {
  font-size: 12px;
  padding: 1px 6px;
  border-radius: var(--sr-radius-sm, 6px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  color: var(--sr-color-text-weak, #6b6b80);
}

.market-card__limits {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.market-card__empty {
  margin: 0;
  font-size: 13px;
  color: var(--sr-color-text-weak, #6b6b80);
}

.market-card__actions {
  display: flex;
  gap: var(--sr-space-2, 8px);
}

.market-card__sr {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
  border: 0;
}
</style>
