<script setup lang="ts">
/**
 * 指标观察列表（`IN-04`）：按窗口展示计数、金额与**可选的比率**。
 *
 * 比率这一列为什么由用户选分子/分母：`counts` 是后端自由结构
 * （`dict[str, Any]`，没有固定键名），前端**不能假定** `impressions` 一定存在。
 * 于是把所有观察里真实出现过的键做成下拉，默认只选「点击类 / 曝光类」一组
 * （选不到就空着）。分母为 0 时显示「—」——见 `metricRules.ratioOf` 的说明。
 */
import { computed, ref, watch } from 'vue'

import type { MetricObservationView } from '@/shared/api/types'

import {
  EMPTY_NUMBER_TEXT,
  collectCountKeys,
  collectCurrencies,
  formatCount,
  formatRatio,
  pickDefaultRatioKeys,
  ratioHint,
} from './metricRules'

const props = defineProps<{
  observations: MetricObservationView[]
}>()

const keys = computed(() => collectCountKeys(props.observations))
const currencies = computed(() => collectCurrencies(props.observations))

const numeratorKey = ref('')
const denominatorKey = ref('')

watch(
  keys,
  (list) => {
    // 只在当前选择失效时重置，避免用户选好后被一次刷新打回默认
    const fallback = pickDefaultRatioKeys(list)
    if (!list.includes(numeratorKey.value)) {
      numeratorKey.value = fallback?.numerator ?? ''
    }
    if (!list.includes(denominatorKey.value)) {
      denominatorKey.value = fallback?.denominator ?? ''
    }
  },
  { immediate: true },
)

const ratioActive = computed(() => Boolean(numeratorKey.value && denominatorKey.value))

function ratioValue(observation: MetricObservationView): string {
  if (!ratioActive.value) {
    return EMPTY_NUMBER_TEXT
  }
  return formatRatio(observation.counts?.[numeratorKey.value], observation.counts?.[denominatorKey.value])
}

function ratioTitle(observation: MetricObservationView): string {
  if (!ratioActive.value) {
    return '请选择分子与分母'
  }
  return ratioHint(observation.counts?.[numeratorKey.value], observation.counts?.[denominatorKey.value])
}

function countEntries(observation: MetricObservationView): Array<[string, unknown]> {
  return Object.entries(observation.counts ?? {})
}
</script>

<template>
  <section class="observations" aria-label="指标观察">
    <p v-if="currencies.length > 1" class="sr-banner sr-banner--warning">
      检测到多种币种（{{ currencies.join('、') }}）：金额按原币种分行展示，
      <strong>不做跨币种合计</strong>。
    </p>

    <div v-if="keys.length > 0" class="observations__ratio">
      <h3 class="observations__subtitle">比率口径</h3>
      <label class="sr-field">
        <span class="sr-field__label">分子</span>
        <select v-model="numeratorKey" class="sr-input">
          <option value="">不计算</option>
          <option v-for="key in keys" :key="`n-${key}`" :value="key">{{ key }}</option>
        </select>
      </label>
      <label class="sr-field">
        <span class="sr-field__label">分母</span>
        <select v-model="denominatorKey" class="sr-input">
          <option value="">不计算</option>
          <option v-for="key in keys" :key="`d-${key}`" :value="key">{{ key }}</option>
        </select>
      </label>
      <p class="observations__note sr-muted">
        比率 = 分子 ÷ 分母。<strong>分母为 0 时显示「—」</strong>：那是「算不出」，
        不是「0 次」。
      </p>
    </div>

    <table class="observations__table">
      <caption class="observations__caption">
        共 {{ props.observations.length }} 条（接口无游标，单次最多 500 条）
      </caption>
      <thead>
        <tr>
          <th scope="col">日期</th>
          <th scope="col">平台 / 账号</th>
          <th scope="col">窗口</th>
          <th scope="col">计数</th>
          <th scope="col">比率（{{ numeratorKey || '—' }} / {{ denominatorKey || '—' }}）</th>
          <th scope="col">花费 / 收入</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="observation in props.observations" :key="observation.observation_id">
          <td>{{ observation.metric_date }}</td>
          <td>
            {{ observation.platform }}
            <span v-if="observation.platform_account_ref" class="observations__muted">
              / {{ observation.platform_account_ref }}
            </span>
            <span class="observations__muted">（{{ observation.data_source }}）</span>
          </td>
          <td class="observations__muted">
            {{ observation.window_start }} → {{ observation.window_end }}
          </td>
          <td>
            <ul class="observations__counts">
              <li v-for="[key, value] in countEntries(observation)" :key="`${observation.observation_id}-${key}`">
                <span class="observations__count-key">{{ key }}</span>
                <span class="observations__count-value">{{ formatCount(value) }}</span>
              </li>
            </ul>
          </td>
          <td class="observations__ratio-cell" :title="ratioTitle(observation)">
            {{ ratioValue(observation) }}
          </td>
          <td>
            <span v-if="observation.spend !== null">花费 {{ observation.spend }}</span>
            <span v-if="observation.revenue !== null"> / 收入 {{ observation.revenue }}</span>
            <span v-if="observation.currency" class="observations__muted">
              {{ observation.currency }}
            </span>
            <span
              v-if="observation.spend === null && observation.revenue === null"
              class="observations__muted"
            >{{ EMPTY_NUMBER_TEXT }}</span>
          </td>
        </tr>
      </tbody>
    </table>
  </section>
</template>

<style scoped>
.observations {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.observations__ratio {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: var(--sr-space-2);
  align-items: end;
}

.observations__note {
  margin: 0;
  font-size: 12px;
  grid-column: 1 / -1;
}

.observations__subtitle {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  grid-column: 1 / -1;
}

.observations__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.observations__caption {
  text-align: left;
  color: var(--sr-color-text-muted);
  font-size: 12px;
  padding-bottom: var(--sr-space-1);
}

.observations__table th,
.observations__table td {
  border-bottom: 1px solid var(--sr-color-border);
  padding: var(--sr-space-1) var(--sr-space-2);
  text-align: left;
  vertical-align: top;
}

.observations__table th {
  color: var(--sr-color-text-muted);
  font-weight: 500;
}

.observations__muted {
  color: var(--sr-color-text-muted);
  font-size: 12px;
}

.observations__counts {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: var(--sr-space-1);
}

.observations__count-key {
  color: var(--sr-color-text-muted);
  margin-right: 4px;
}

.observations__ratio-cell {
  font-family: var(--sr-font-mono);
}
</style>
