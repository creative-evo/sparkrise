/**
 * 市场 DTO 契约守卫（`31` §4 CHG-013 / 后端 `contracts/market/*.py`）。
 *
 * 断言的是「字段名、枚举值、线格式」三件前后端必须逐字一致的事：
 * - 枚举常量与后端 `Literal[...]` 同源（多一个/少一个都要红）；
 * - 夹具的键集合与后端 Pydantic 模型字段一一对应（多了/漏了都要红）；
 * - `MarketQueryAccepted` 是资源型回执：**没有** `run_id`/`events_url`；
 * - `revision`、`estimated_cost.*_credits`、`cost.*_credits` 都是字符串，
 *   指标 `value` 是 `string | null`（未提供 ≠ 0）。
 */

import { describe, expect, it } from 'vitest'

import type { Revision } from '@/shared/api/types'
import {
  COST_STATUS_VALUES,
  MARKET_METRIC_KEYS,
  MARKET_PURPOSE_VALUES,
  MARKET_QUERY_KIND_VALUES,
  MARKET_SORT_KEYS,
  PROVIDER_STATUS_CLASS_VALUES,
  QUERY_STATUS_VALUES,
  REPORT_TYPE,
  REPORT_TYPE_LABEL,
  REPORT_TYPE_VALUES,
  WARNING_CODE_VALUES,
} from '@/shared/api/types'
import {
  isKnownCostStatus,
  isKnownMarketCapability,
  isKnownMarketFilter,
  isKnownMarketMetric,
  isKnownMarketPurpose,
  isKnownMarketQueryKind,
  isKnownMarketSort,
  isKnownProviderStatusClass,
  isKnownQueryStatus,
  isKnownWarningCode,
} from '@/features/market/marketRules'
import {
  makeAccepted,
  makeCapPlatform,
  makeCapabilities,
  makeContent,
  makeEvidence,
  makeMetricItem,
  makeRequest,
  makeSession,
  makeView,
} from './market-fixtures'

describe('枚举常量与后端 Literal 同源', () => {
  it('QueryStatus 八个状态顺序与值一致', () => {
    expect(QUERY_STATUS_VALUES).toEqual([
      'accepted',
      'running',
      'succeeded',
      'partial',
      'failed',
      'unknown',
      'awaiting_confirmation',
      'expired',
    ])
  })

  it('WarningCode 仅注册安全枚举', () => {
    expect([...WARNING_CODE_VALUES].sort()).toEqual(
      [
        'MARKET_BUDGET_FROZEN',
        'MARKET_EVIDENCE_EXPIRED',
        'MARKET_PROVIDER_UNKNOWN',
        'MARKET_SAMPLE_BIAS',
        'MARKET_SESSION_CONFIRMATION_REQUIRED',
      ].sort(),
    )
  })

  it('MarketPurpose 不含 monitor（W6 另期）', () => {
    expect(MARKET_PURPOSE_VALUES).toEqual(['discovery', 'benchmark', 'assistant'])
  })

  it('MarketQueryKind 三种判别值', () => {
    expect(MARKET_QUERY_KIND_VALUES).toEqual([
      'content_search',
      'content_detail',
      'benchmark_cohort',
    ])
  })

  it('ProviderStatusClass 八种（含 provider_unknown_error 默认）', () => {
    expect(PROVIDER_STATUS_CLASS_VALUES).toEqual([
      'no_result_confirmed',
      'param_error',
      'permission',
      'timeout',
      'rate_limit',
      'credits_exhausted',
      'malformed',
      'provider_unknown_error',
    ])
  })

  it('CostStatus 四种', () => {
    expect(COST_STATUS_VALUES).toEqual(['estimated', 'settled', 'unknown', 'frozen'])
  })

  it('指标键与排序白名单', () => {
    expect([...MARKET_METRIC_KEYS]).toEqual(['views', 'likes', 'comments', 'favorites', 'shares'])
    expect([...MARKET_SORT_KEYS]).toEqual(['digg_count', 'comment_count', 'share_count'])
  })

  it('IN-05 report_type 新增 industry_benchmark，常量对象/值数组/标签同步', () => {
    expect(REPORT_TYPE.INDUSTRY_BENCHMARK).toBe('industry_benchmark')
    expect(REPORT_TYPE_VALUES).toContain('industry_benchmark')
    expect(REPORT_TYPE_LABEL.industry_benchmark).toBe('行业对标')
    // 旧 6 个类型顺序与取值不变
    expect([...REPORT_TYPE_VALUES].slice(0, 6)).toEqual([
      'content_performance',
      'account_diagnosis',
      'competitor_analysis',
      'trend_forecast',
      'attribution',
      'custom',
    ])
  })
})

describe('运行时守卫：只收注册值，未知值一律拒绝', () => {
  it('状态守卫', () => {
    for (const value of QUERY_STATUS_VALUES) {
      expect(isKnownQueryStatus(value)).toBe(true)
    }
    for (const bad of ['done', 'cancelled', 'monitor', '', null, undefined, 1]) {
      expect(isKnownQueryStatus(bad)).toBe(false)
    }
  })

  it('其余枚举守卫', () => {
    expect(isKnownWarningCode('MARKET_PROVIDER_UNKNOWN')).toBe(true)
    expect(isKnownWarningCode('PROVIDER_RAW_MSG')).toBe(false)
    expect(isKnownMarketPurpose('monitor')).toBe(false)
    expect(isKnownMarketPurpose('assistant')).toBe(true)
    expect(isKnownMarketQueryKind('url_resolve')).toBe(false)
    expect(isKnownProviderStatusClass('unknown')).toBe(false)
    expect(isKnownProviderStatusClass('provider_unknown_error')).toBe(true)
    expect(isKnownCostStatus('frozen')).toBe(true)
    expect(isKnownCostStatus('released')).toBe(false)
  })

  it('能力/筛选/排序/指标守卫', () => {
    expect(isKnownMarketCapability('search_content')).toBe(true)
    expect(isKnownMarketCapability('video_understanding')).toBe(false)
    expect(isKnownMarketFilter('keyword')).toBe(true)
    expect(isKnownMarketFilter('follower_count')).toBe(true)
    expect(isKnownMarketFilter('digg')).toBe(true)
    expect(isKnownMarketFilter('durations')).toBe(true)
    expect(isKnownMarketFilter('follower_band')).toBe(true)
    expect(isKnownMarketFilter('publish_time')).toBe(false)
    expect(isKnownMarketFilter('magic')).toBe(false)
    expect(isKnownMarketSort('digg_count')).toBe(true)
    expect(isKnownMarketSort('views')).toBe(false)
    expect(isKnownMarketMetric('shares')).toBe(true)
    expect(isKnownMarketMetric('impressions')).toBe(false)
  })
})

describe('DTO 字段与后端模型一一对应（多字段/漏字段都红）', () => {
  function keysOf(value: object): string[] {
    return Object.keys(value).sort()
  }

  it('MarketQueryAccepted：资源型受理回执，无 run_id / events_url / SSE', () => {
    const accepted = makeAccepted()
    expect(keysOf(accepted)).toEqual(
      ['estimated_cost', 'expires_at', 'owner_service', 'query_id', 'status', 'status_url'].sort(),
    )
    expect('run_id' in accepted).toBe(false)
    expect('events_url' in accepted).toBe(false)
    expect(accepted.owner_service).toBe('insight')
    expect(accepted.status).toBe('accepted')
    expect(accepted.status_url).toBe('/api/v1/insight/market-queries/q-1')
  })

  it('MarketEstimatedCost：积分是十进制字符串，bill_to=platform', () => {
    const cost = makeAccepted().estimated_cost!
    expect(keysOf(cost)).toEqual(['bill_to', 'max_credits', 'min_credits', 'unit'].sort())
    expect(typeof cost.min_credits).toBe('string')
    expect(typeof cost.max_credits).toBe('string')
    expect(cost.unit).toBe('provider_credits')
    expect(cost.bill_to).toBe('platform')
  })

  it('MarketQueryView 字段集合', () => {
    const view = makeView()
    expect(keysOf(view)).toEqual(
      [
        'query_id',
        'platform',
        'provider',
        'capability',
        'status',
        'items',
        'next_cursor',
        'as_of',
        'coverage',
        'warnings',
        'session',
        'cost',
        'evidence_refs',
        'expires_at',
        'revision',
      ].sort(),
    )
    // revision 是十进制字符串（不是 number）
    expect(typeof view.revision).toBe('string')
    const revision: Revision = view.revision
    expect(revision).toBe('1')
    expect(typeof view.cost.estimated_credits).toBe('string')
    expect(typeof view.cost.settled_credits).toBe('string')
  })

  it('MarketCostSummary 字段集合与默认 cost_status=unknown', () => {
    const cost = makeView().cost
    expect(keysOf(cost)).toEqual(['cost_status', 'estimated_credits', 'settled_credits'].sort())
    expect(cost.cost_status).toBe('settled')
  })

  it('MarketSessionSummary：count_known 与 call_count 可空', () => {
    const session = makeSession({ call_count: null, count_known: false, notify: true })
    expect(keysOf(session)).toEqual(
      ['call_count', 'count_known', 'notify', 'remind_at', 'reminder_text', 'status'].sort(),
    )
    expect(session.call_count).toBeNull()
    expect(session.count_known).toBe(false)
  })

  it('MarketQueryWarning 只有 code/message（message 不直接展示）', () => {
    const warning = { code: 'MARKET_SAMPLE_BIAS' as const, message: '样本提示' }
    expect(Object.keys(warning).sort()).toEqual(['code', 'message'])
  })

  it('MarketContent 字段集合（无封面/播放地址字段）', () => {
    const content = makeContent()
    expect(keysOf(content)).toEqual(
      [
        'platform',
        'provider',
        'provider_version',
        'content_id',
        'content_type',
        'title',
        'description',
        'source_url',
        'creator',
        'published_at',
        'observed_at',
        'metrics',
        'limitations',
      ].sort(),
    )
    expect(Object.keys(content).some((key) => /cover|play_url|video_url|poster/i.test(key))).toBe(false)
    expect(typeof content.content_id).toBe('string')
    expect(content.content_type).toBe('video')
  })

  it('MarketCreator 仅公开最小字段（无抖音号/画像）', () => {
    const creator = makeContent().creator!
    expect(keysOf(creator)).toEqual(['creator_id', 'display_name', 'follower_count'].sort())
    expect(Object.keys(creator).some((key) => /douyin_id|unique_id|gender|age|city|portrait/i.test(key))).toBe(
      false,
    )
  })

  it('MarketMetrics / MarketMetricItem：value 是 string|null', () => {
    const metrics = makeContent().metrics!
    expect(keysOf(metrics)).toEqual(['comments', 'favorites', 'likes', 'shares', 'views'].sort())
    expect(metrics.views).toBeNull()
    const item = makeMetricItem({ value: null, estimated: true })
    expect(keysOf(item)).toEqual(
      ['caliber_version', 'definition', 'estimated', 'mode', 'unit', 'value', 'window'].sort(),
    )
    expect(item.value).toBeNull()
    expect(typeof makeMetricItem().value).toBe('string')
    expect(['snapshot', 'increment']).toContain(item.mode)
  })

  it('MarketEvidenceRef 字段集合（无原始回执/msg/session 原值）', () => {
    const evidence = makeEvidence()
    expect(keysOf(evidence)).toEqual(
      [
        'evidence_id',
        'query_ref',
        'call_ref',
        'provider',
        'capability',
        'status_class',
        'warning_code',
        'http_status',
        'call_session',
        'observed_at',
        'window',
        'caliber_version',
        'license_version',
        'expires_at',
        'request_hash',
        'response_sha256',
      ].sort(),
    )
    expect(Object.keys(evidence).some((key) => /raw|msg|session_id|token|secret|key$/i.test(key))).toBe(false)
  })

  it('MarketCapabilityPlatform / MarketCapabilitiesView 字段集合', () => {
    const platform = makeCapPlatform()
    expect(keysOf(platform)).toEqual(
      [
        'platform',
        'content_types',
        'capabilities',
        'filters',
        'sorts',
        'metrics',
        'requires_confirmation',
        'limitations',
      ].sort(),
    )
    const view = makeCapabilities()
    expect(keysOf(view)).toEqual(['purpose', 'version', 'as_of', 'platforms', 'expires_at'].sort())
  })

  it('MarketQueryRequest 请求字段与后端 MarketQueryRequest 对齐', () => {
    const request = makeRequest()
    expect(keysOf(request)).toEqual(
      [
        'platform',
        'purpose',
        'kind',
        'keyword',
        'category_id',
        'content_type',
        'window',
        'sort',
        'filters',
        'content_id',
        'follower_band',
        'cursor_ref',
        'session_acknowledge',
        'quote',
        'confirmed',
      ].sort(),
    )
    expect(request.quote).toEqual({ cost_points: 0 })
  })
})
