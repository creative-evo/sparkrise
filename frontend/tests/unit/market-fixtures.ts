/**
 * 市场 W1 单测的共享夹具（**字段逐项对齐** `31` §4 Market DTO / 后端
 * `contracts/market/*.py`；不是从页面反推）。只在测试里用，不打包进应用。
 */

import type {
  MarketCapabilitiesView,
  MarketCapabilityPlatform,
  MarketContent,
  MarketEvidenceRef,
  MarketMetricItem,
  MarketQueryAccepted,
  MarketQueryRequest,
  MarketQueryView,
  MarketSessionSummary,
} from '@/shared/api/types'

export function makeMetricItem(overrides: Partial<MarketMetricItem> = {}): MarketMetricItem {
  return {
    value: '100',
    unit: 'count',
    definition: '互动计数',
    window: '',
    mode: 'snapshot',
    estimated: false,
    caliber_version: 'market-cm-v1',
    ...overrides,
  }
}

export function makeContent(overrides: Partial<MarketContent> = {}): MarketContent {
  return {
    platform: 'douyin',
    provider: 'chanmama',
    provider_version: '2026-12',
    content_id: '7300000000000000001',
    content_type: 'video',
    title: '一条市场作品',
    description: null,
    source_url: null,
    creator: { creator_id: 'creator-1', display_name: '示例作者', follower_count: 12000 },
    published_at: '2026-12-18T08:00:00Z',
    observed_at: '2026-12-20T02:00:00Z',
    metrics: {
      views: null,
      likes: makeMetricItem({ value: '0' }),
      comments: makeMetricItem({ value: '12' }),
      favorites: null,
      shares: makeMetricItem({ value: '3' }),
    },
    limitations: ['热门样本参考（非行业全量）'],
    ...overrides,
  }
}

export function makeCapPlatform(
  overrides: Partial<MarketCapabilityPlatform> = {},
): MarketCapabilityPlatform {
  return {
    platform: 'douyin',
    content_types: ['video'],
    capabilities: ['search_content', 'get_content', 'get_ranking'],
    filters: ['keyword', 'category_id', 'window', 'content_id'],
    sorts: ['digg_count', 'comment_count', 'share_count'],
    metrics: ['views', 'likes', 'comments', 'favorites', 'shares'],
    requires_confirmation: true,
    limitations: ['热门样本参考（非行业全量）', '数据为 T+1（截至昨日），非实时'],
    ...overrides,
  }
}

export function makeCapabilities(
  overrides: Partial<MarketCapabilitiesView> = {},
): MarketCapabilitiesView {
  return {
    purpose: 'discovery',
    version: 'market-v1',
    as_of: '2026-12-20T00:00:00Z',
    platforms: [makeCapPlatform()],
    expires_at: '2026-12-21T00:00:00Z',
    ...overrides,
  }
}

export function makeSession(overrides: Partial<MarketSessionSummary> = {}): MarketSessionSummary {
  return {
    status: 'available',
    call_count: 3,
    count_known: true,
    remind_at: 50,
    notify: false,
    reminder_text: null,
    ...overrides,
  }
}

export function makeEvidence(overrides: Partial<MarketEvidenceRef> = {}): MarketEvidenceRef {
  return {
    evidence_id: 'ev-1',
    query_ref: 'q-1',
    call_ref: 'call-1',
    provider: 'chanmama',
    capability: 'search_content',
    status_class: 'no_result_confirmed',
    warning_code: null,
    http_status: 200,
    call_session: null,
    observed_at: '2026-12-20T02:00:00Z',
    window: { start: '2026-12-13', end: '2026-12-19' },
    caliber_version: 'market-cm-v1',
    license_version: 'license-v1',
    expires_at: '2026-12-27T02:00:00Z',
    request_hash: 'sha256:req',
    response_sha256: 'sha256:resp',
    ...overrides,
  }
}

export function makeAccepted(overrides: Partial<MarketQueryAccepted> = {}): MarketQueryAccepted {
  return {
    owner_service: 'insight',
    query_id: 'q-1',
    status: 'accepted',
    status_url: '/api/v1/insight/market-queries/q-1',
    estimated_cost: {
      min_credits: '0',
      max_credits: '10',
      unit: 'provider_credits',
      bill_to: 'platform',
    },
    expires_at: '2026-12-21T00:00:00Z',
    ...overrides,
  }
}

export function makeRequest(overrides: Partial<MarketQueryRequest> = {}): MarketQueryRequest {
  return {
    platform: 'douyin',
    purpose: 'discovery',
    kind: 'content_search',
    keyword: '咖啡',
    category_id: null,
    content_type: 'video',
    window: { start: '2026-12-01', end: '2026-12-07' },
    sort: 'digg_count',
    filters: {},
    content_id: null,
    follower_band: null,
    cursor_ref: null,
    session_acknowledge: false,
    quote: { cost_points: 0 },
    confirmed: true,
    ...overrides,
  }
}

export function makeView(overrides: Partial<MarketQueryView> = {}): MarketQueryView {
  return {
    query_id: 'q-1',
    platform: 'douyin',
    provider: 'chanmama',
    capability: 'search_content',
    status: 'succeeded',
    items: [makeContent()],
    next_cursor: null,
    as_of: '2026-12-20T02:00:00Z',
    coverage: { items: 1, calls: 1 },
    warnings: [],
    session: makeSession(),
    cost: { estimated_credits: '4', settled_credits: '4', cost_status: 'settled' },
    evidence_refs: [makeEvidence()],
    expires_at: '2026-12-21T00:00:00Z',
    revision: '1',
    ...overrides,
  }
}
