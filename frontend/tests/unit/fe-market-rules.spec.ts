/**
 * 市场纯规则（`fe-market-rules`）：`—`/0、费用/预计消耗、安全文案、能力裁剪、
 * 筛选校验、请求签名、状态文字。
 */

import { describe, expect, it } from 'vitest'

import { ApiError } from '@/shared/api/errors'
import type { MarketQueryRequest } from '@/shared/api/types'
import {
  DURATION_BANDS,
  FOLLOWER_BANDS,
  RANKING_ONLY_NOTICE,
  SAMPLE_HINT_TEXT,
  UNKNOWN_MARKET_LABEL,
  availableQueryKinds,
  buildContinueRequest,
  buildMarketQueryRequest,
  capabilityBlockedReason,
  contentLimitations,
  costStatusLabel,
  coverageNotes,
  creatorLabel,
  describeCostSummary,
  describeOutboundConditions,
  displayTitle,
  durationBandLabel,
  effectiveFilterNotice,
  effectiveFilters,
  effectiveSorts,
  emptyMarketFilterDraft,
  estimateCostLines,
  evidenceExpiryText,
  evidenceInvalidReason,
  evidenceLines,
  evidenceProviderLabel,
  filtersForKind,
  findPlatformCapability,
  followerBandLabel,
  followerLabel,
  formatMetricValue,
  formatSessionCallCount,
  isAwaitingConfirmation,
  isTerminalQueryStatus,
  marketCapabilitiesErrorText,
  marketErrorText,
  marketQuote,
  metricCaliberText,
  metricEntries,
  metricEstimatedTag,
  metricModeLabel,
  normalizePlatformCapability,
  observedLabel,
  parseCoverageGroups,
  providerStatusClassLabel,
  publishedLabel,
  purposeLabel,
  queryStatusLabel,
  requestSignature,
  requiresConfirmation,
  resolveCapabilities,
  resolveSelectedPlatform,
  sessionNotice,
  shouldStopPolling,
  sortLabel,
  sortsForKind,
  truncateText,
  validateMarketFilterDraft,
  viewResultState,
  warningNotices,
  warningText,
} from '@/features/market/marketRules'
import { makeCapPlatform, makeCapabilities, makeContent, makeEvidence, makeRequest } from './market-fixtures'


const NOW = Date.parse('2026-12-20T12:00:00Z')

describe('指标展示：— vs 0', () => {
  it('缺项/空值显示「—」，真实 0 显示 0，区间/指数原样', () => {
    expect(formatMetricValue(null)).toBe('—')
    expect(formatMetricValue(undefined)).toBe('—')
    expect(formatMetricValue({ ...makeMetricItem(), value: null })).toBe('—')
    expect(formatMetricValue({ ...makeMetricItem(), value: '' })).toBe('—')
    expect(formatMetricValue({ ...makeMetricItem(), value: '0' })).toBe('0')
    expect(formatMetricValue({ ...makeMetricItem(), value: '1.2w' })).toBe('1.2w')
    expect(formatMetricValue({ ...makeMetricItem(), value: '1w-5w', estimated: true })).toBe('1w-5w')
  })

  it('估算标记单独成文字标签；口径说明含模式/窗口', () => {
    expect(metricEstimatedTag({ ...makeMetricItem(), estimated: true })).toBe('估算')
    expect(metricEstimatedTag({ ...makeMetricItem(), estimated: false })).toBeNull()
    expect(metricEstimatedTag(null)).toBeNull()
    expect(metricModeLabel('snapshot')).toBe('快照')
    expect(metricModeLabel('increment')).toBe('增量')
    expect(metricModeLabel('other')).toBe(UNKNOWN_MARKET_LABEL)
    expect(metricCaliberText({ ...makeMetricItem(), estimated: true, window: '7d' })).toContain('估算值')
    expect(metricCaliberText({ ...makeMetricItem(), window: '7d' })).toContain('窗口 7d')
    expect(metricCaliberText(null)).toBe('口径未提供')
  })

  it('metricEntries 按能力声明顺序：缺项 —，0 保留 0，未声明指标不出现', () => {
    const content = makeContent({
      metrics: {
        views: null,
        likes: { ...makeMetricItem(), value: '0' },
        comments: null,
        favorites: null,
        shares: { ...makeMetricItem(), value: '3' },
      },
    })
    const entries = metricEntries(content, ['likes', 'views', 'shares'])
    expect(entries.map((e) => e.key)).toEqual(['views', 'likes', 'shares'])
    // 顺序以注册表（views,likes,comments,favorites,shares）为准
    expect(entries.map((e) => e.value)).toEqual(['—', '0', '3'])
    expect(entries[0]?.estimated).toBe(false)
    expect(entries[1]?.label).toBe('点赞')
  })

  it('未提供指标在卡片行里也显示 —（不是隐藏也不是 0）', () => {
    const entries = metricEntries(makeContent({ metrics: {} }), ['views', 'likes'])
    expect(entries.map((e) => e.value)).toEqual(['—', '—'])
  })
})

describe('作品文本展示', () => {
  it('标题兜底：标题 → 描述首行 → 未命名作品；长标题截断', () => {
    expect(displayTitle(makeContent({ title: '  真标题  ' }))).toBe('真标题')
    expect(displayTitle(makeContent({ title: null, description: '描述第一行\n第二行' }))).toBe('描述第一行')
    expect(displayTitle(makeContent({ title: null, description: null }))).toBe('未命名作品')
    const long = '标'.repeat(100)
    const truncated = truncateText(long, 10)
    expect(truncated.length).toBe(10)
    expect(truncated.endsWith('…')).toBe(true)
    expect(truncateText('短标题', 10)).toBe('短标题')
  })

  it('作者/粉丝/时间：缺值不编造', () => {
    expect(creatorLabel(makeContent())).toBe('示例作者')
    expect(creatorLabel(makeContent({ creator: null }))).toBe('作者未公开')
    expect(creatorLabel(makeContent({ creator: { display_name: '  ' } }))).toBe('作者未公开')
    expect(followerLabel(makeContent())).toBe('粉丝 12000')
    expect(followerLabel(makeContent({ creator: { follower_count: null } }))).toBeNull()
    expect(followerLabel(makeContent({ creator: { follower_count: 0 } }))).toBe('粉丝 0')
    expect(publishedLabel(makeContent({ published_at: null }))).toBe('—')
    expect(observedLabel(makeContent({ observed_at: null }))).toBe('数据截至 —')
    expect(observedLabel(makeContent())).toMatch(/^数据截至 \d{4}-\d{2}-\d{2}/)
  })

  it('限制标签去空、截断、限量', () => {
    const content = makeContent({ limitations: ['  ', '样本提示', 'x'.repeat(200)] })
    const items = contentLimitations(content)
    expect(items.length).toBe(2)
    expect(items[0]).toBe('样本提示')
    expect(items[1]?.length).toBe(80)
  })
})

describe('费用 / 预计消耗（D3：0 点 + 供应商积分口径，分开说）', () => {
  it('estimated_cost：客户点数与供应商积分分开，区间与单值都能显示', () => {
    const range = estimateCostLines({
      min_credits: '0',
      max_credits: '10',
      unit: 'provider_credits',
      bill_to: 'platform',
    })
    expect(range.points).toContain('0 点')
    expect(range.points).toContain('不向客户扣点')
    expect(range.provider).toContain('0–10')
    expect(range.provider).toContain('仅记平台侧')
    const single = estimateCostLines({
      min_credits: '5',
      max_credits: '5',
      unit: 'provider_credits',
      bill_to: 'platform',
    })
    expect(single.provider).toContain('预计 5')
    expect(single.provider).not.toContain('–')
    expect(estimateCostLines(null).provider).toContain('未知')
  })

  it('cost summary 四种状态文案；未结算不编造数字', () => {
    expect(
      describeCostSummary({ estimated_credits: '4', settled_credits: null, cost_status: 'estimated' }),
    ).toContain('预计消耗：4')
    expect(
      describeCostSummary({ estimated_credits: '4', settled_credits: '4', cost_status: 'settled' }),
    ).toContain('已结算消耗：4')
    expect(
      describeCostSummary({ estimated_credits: null, settled_credits: null, cost_status: 'frozen' }),
    ).toContain('已冻结')
    expect(describeCostSummary({ estimated_credits: null, settled_credits: null, cost_status: 'unknown' })).toContain(
      '费用未知',
    )
    expect(describeCostSummary(null)).toBe('费用：未知')
    expect(costStatusLabel('estimated')).toBe('预计')
    expect(costStatusLabel('settled')).toBe('已结算')
    expect(costStatusLabel('frozen')).toBe('已冻结')
    expect(costStatusLabel('unknown')).toBe('未知')
    expect(costStatusLabel('weird')).toBe(UNKNOWN_MARKET_LABEL)
  })
})

describe('warning / 错误 → 安全文案（不显示供应商原文）', () => {
  it('warning 按注册码映射，忽略 message 里的供应商原文；未知码忽略', () => {
    const notices = warningNotices([
      { code: 'MARKET_PROVIDER_UNKNOWN', message: 'E50000 系统错误：供应商原文不应展示' },
      { code: 'MARKET_SAMPLE_BIAS', message: '样本提醒' },
      { code: 'UPSTREAM_RAW_CODE' as never, message: '未知码原文' },
      { code: 'MARKET_PROVIDER_UNKNOWN', message: '重复项只显示一次' },
    ])
    expect(notices.map((n) => n.code)).toEqual(['MARKET_PROVIDER_UNKNOWN', 'MARKET_SAMPLE_BIAS'])
    const joined = notices.map((n) => `${n.label}${n.detail}`).join(' ')
    expect(joined).not.toContain('E50000')
    expect(joined).not.toContain('供应商原文')
    expect(joined).not.toContain('未知码原文')
    expect(warningText('MARKET_SAMPLE_BIAS')?.label).toBe(SAMPLE_HINT_TEXT)
    expect(warningText('NOPE')).toBeNull()
    expect(warningNotices(null)).toEqual([])
  })

  it('marketErrorText：403/429/网络/开关/预算/幂等冲突各有安全中文，不回显技术原文', () => {
    const forbidden = new ApiError({ kind: 'http', httpStatus: 403, code: 'E0003', message: '需要能力 plan_manage' })
    expect(marketErrorText(forbidden)).toContain('权限')
    expect(marketErrorText(forbidden)).not.toContain('plan_manage')

    const rate = new ApiError({ kind: 'http', httpStatus: 429, code: 'E0008', message: 'too many' })
    expect(marketErrorText(rate)).toContain('频繁')

    const network = new ApiError({ kind: 'network', message: 'fetch failed' })
    expect(marketErrorText(network)).toContain('网络')
    expect(marketErrorText(network)).toContain('不会重复发起')

    const disabled = new ApiError({
      kind: 'http',
      httpStatus: 503,
      code: 'E0011',
      data: { reason: 'MARKET_DISABLED' },
      message: '市场数据功能未开通',
    })
    expect(marketErrorText(disabled)).toContain('尚未开通')

    const budget = new ApiError({
      kind: 'http',
      httpStatus: 409,
      code: 'E0005',
      data: { reason: 'MARKET_BUDGET_EXHAUSTED' },
      message: '预算已用尽',
    })
    expect(marketErrorText(budget)).toContain('预算')

    const idem = new ApiError({
      kind: 'http',
      httpStatus: 409,
      code: 'E0010',
      data: { reason: 'IDEMPOTENCY_KEY_HASH_MISMATCH' },
      message: '幂等键冲突',
    })
    expect(marketErrorText(idem)).toContain('重新确认')

    const cursorExpired = new ApiError({
      kind: 'http',
      httpStatus: 409,
      code: 'E0005',
      data: { reason: 'CURSOR_EXPIRED' },
      message: '翻页游标无效或已过期',
    })
    expect(marketErrorText(cursorExpired)).toBe('翻页已失效，请从第一页重新查询')

    const abort = new ApiError({ kind: 'abort', message: 'cancelled' })
    expect(marketErrorText(abort)).toBe('')

    const technical = new ApiError({
      kind: 'http',
      httpStatus: 422,
      code: 'E0001',
      message: 'scope_kind=workspace 时 workspace_id 必填',
    })
    expect(marketErrorText(technical)).not.toContain('scope_kind')
    expect(marketErrorText('not an error')).not.toBe('')
  })

  it('能力错误文案：403/429/超时降级，不提示成「无权限」以外的假成功', () => {
    expect(
      marketCapabilitiesErrorText(new ApiError({ kind: 'http', httpStatus: 403, code: 'E0003', message: 'x' })),
    ).toContain('没有市场数据权限')
    expect(
      marketCapabilitiesErrorText(new ApiError({ kind: 'http', httpStatus: 429, code: 'E0008', message: 'x' })),
    ).toContain('频繁')
    expect(marketCapabilitiesErrorText(new ApiError({ kind: 'network', message: 'timeout' }))).toContain('超时')
    expect(marketCapabilitiesErrorText(new ApiError({ kind: 'abort', message: 'a' }))).toBe('')
    expect(marketCapabilitiesErrorText(null)).toContain('暂不能发起')
  })
})

describe('能力矩阵裁剪', () => {
  it('空响应/无平台/过期 → 不可用并给出原因', () => {
    const missing = resolveCapabilities(null, NOW)
    expect(missing.available).toBe(false)
    expect(missing.reason).toContain('尚未取得')

    const off = resolveCapabilities(makeCapabilities({ platforms: [], expires_at: null }), NOW)
    expect(off.available).toBe(false)
    expect(off.platforms).toEqual([])
    expect(off.reason).toContain('暂无可用的市场数据能力')

    const expired = resolveCapabilities(makeCapabilities({ expires_at: '2026-12-19T00:00:00Z' }), NOW)
    expect(expired.available).toBe(false)
    expect(expired.expired).toBe(true)
    expect(expired.platforms).toEqual([])
    expect(expired.reason).toContain('过期')
  })

  it('规范快照：未过期且有能力 → 可用；未知能力码忽略，全部未知则平台丢弃', () => {
    const ok = resolveCapabilities(makeCapabilities({ expires_at: '2026-12-25T00:00:00Z' }), NOW)
    expect(ok.available).toBe(true)
    expect(ok.reason).toBeNull()
    expect(ok.platforms[0]?.label).toBe('抖音')

    const unknownOnly = resolveCapabilities(
      makeCapabilities({ platforms: [makeCapPlatform({ capabilities: ['teleport', 'video_understanding'] })] }),
      NOW,
    )
    expect(unknownOnly.available).toBe(false)
    expect(unknownOnly.platforms).toEqual([])

    const mixed = resolveCapabilities(
      makeCapabilities({
        platforms: [
          makeCapPlatform({
            capabilities: ['teleport', 'search_content'],
            filters: ['keyword', 'magic_filter'],
            sorts: ['digg_count', 'views'],
            metrics: ['likes', 'impressions'],
          }),
        ],
      }),
      NOW,
    )
    const platform = mixed.platforms[0]!
    expect(platform.capabilities).toEqual(['search_content'])
    expect(platform.filters).toEqual(['keyword'])
    expect(platform.sorts).toEqual(['digg_count'])
    expect(platform.metrics).toEqual(['likes'])
  })

  it('normalizePlatformCapability：requires_confirmation 缺省按 true（安全默认）', () => {
    const raw = makeCapPlatform()
    delete (raw as Partial<typeof raw>).requires_confirmation
    expect(normalizePlatformCapability(raw as typeof raw)?.requiresConfirmation).toBe(true)
    expect(
      normalizePlatformCapability(makeCapPlatform({ requires_confirmation: false }))?.requiresConfirmation,
    ).toBe(false)
    expect(normalizePlatformCapability(null)).toBeNull()
  })

  it('双平台：自动选单平台、多平台需用户重选、失效平台不保留', () => {
    const dual = resolveCapabilities(
      makeCapabilities({
        platforms: [makeCapPlatform(), makeCapPlatform({ platform: 'kuaishou', capabilities: ['get_ranking'] })],
      }),
      NOW,
    )
    expect(dual.platforms.map((p) => p.label)).toEqual(['抖音', '快手'])
    expect(resolveSelectedPlatform(dual, 'kuaishou')).toBe('kuaishou')
    expect(resolveSelectedPlatform(dual, 'weibo')).toBeNull()
    expect(resolveSelectedPlatform(dual, null)).toBeNull()

    const single = resolveCapabilities(makeCapabilities({ platforms: [makeCapPlatform({ platform: 'douyin' })] }), NOW)
    expect(resolveSelectedPlatform(single, null)).toBe('douyin')
    expect(resolveSelectedPlatform(single, 'kuaishou')).toBe('douyin')
  })

  it('不可用原因：未开放/未选平台/平台无能力', () => {
    const unavailable = resolveCapabilities(makeCapabilities({ platforms: [], expires_at: null }), NOW)
    expect(capabilityBlockedReason(unavailable, 'douyin')).toContain('暂无可用的市场数据能力')

    const ok = resolveCapabilities(makeCapabilities(), NOW)
    expect(capabilityBlockedReason(ok, null)).toBe('请选择数据来源平台')
    expect(capabilityBlockedReason(ok, 'weibo')).toContain('没有可用的市场查询能力')
    expect(capabilityBlockedReason(ok, 'douyin')).toBeNull()
  })

  it('能力 → 可用查询类型/筛选/排序（缺项隐藏）', () => {
    const full = resolveCapabilities(makeCapabilities(), NOW)
    const fullCap = findPlatformCapability(full, 'douyin')!
    expect(availableQueryKinds(fullCap)).toEqual(['content_search', 'content_detail', 'benchmark_cohort'])
    expect(filtersForKind(fullCap, 'content_search')).toEqual(['keyword', 'category_id', 'window'])
    expect(filtersForKind(fullCap, 'content_detail')).toEqual(['content_id'])
    expect(filtersForKind(fullCap, 'benchmark_cohort')).toEqual(['category_id', 'window'])
    expect(sortsForKind(fullCap, 'content_search')).toEqual(['digg_count', 'comment_count', 'share_count'])
    expect(sortsForKind(fullCap, 'content_detail')).toEqual([])
    expect(requiresConfirmation(fullCap)).toBe(true)
    expect(requiresConfirmation(null)).toBe(true)

    const detailOnly = normalizePlatformCapability(
      makeCapPlatform({ capabilities: ['get_content'], filters: ['content_id'], sorts: [], metrics: ['likes'] }),
    )!
    expect(availableQueryKinds(detailOnly)).toEqual(['content_detail'])
    expect(sortsForKind(detailOnly, 'content_search')).toEqual([])
    expect(filtersForKind(detailOnly, 'content_search')).toEqual([])
    expect(filtersForKind(detailOnly, 'content_detail')).toEqual(['content_id'])

    // 缺播放量 → 对应排序不出现（只保留声明过的）
    const partial = normalizePlatformCapability(
      makeCapPlatform({ sorts: ['digg_count', 'comment_count'] }),
    )!
    expect(sortsForKind(partial, 'content_search')).toEqual(['digg_count', 'comment_count'])
    expect(sortLabel('digg_count')).toBe('点赞最多')
    expect(sortLabel('views')).toBe(UNKNOWN_MARKET_LABEL)

    const rankingOnly = normalizePlatformCapability(
      makeCapPlatform({ capabilities: ['get_ranking'], filters: ['category_id', 'window'], sorts: [] }),
    )!
    expect(availableQueryKinds(rankingOnly)).toEqual(['content_search', 'benchmark_cohort'])
    expect(filtersForKind(rankingOnly, 'content_search')).toEqual(['category_id', 'window'])
  })
})

describe('筛选草稿校验（非法值拒、未知筛选器忽略）', () => {
  const options = {
    kind: 'content_search' as const,
    filters: ['keyword', 'category_id', 'window'] as const,
    sorts: ['digg_count', 'comment_count'] as const,
  }

  it('合法草稿 → patch 仅含已声明且已填写的字段', () => {
    const draft = {
      ...emptyMarketFilterDraft(),
      keyword: ' 咖啡 ',
      categoryId: '',
      windowStart: '2026-12-01',
      windowEnd: '2026-12-07',
      sort: 'digg_count',
    }
    const result = validateMarketFilterDraft(draft, { ...options, filters: [...options.filters] })
    expect(result.ok).toBe(true)
    expect(result.errors).toEqual({})
    expect(result.patch).toEqual({
      keyword: '咖啡',
      window: { start: '2026-12-01', end: '2026-12-07' },
      sort: 'digg_count',
    })
  })

  it('content_search 必须 keyword 或 category_id 之一', () => {
    const empty = validateMarketFilterDraft(emptyMarketFilterDraft(), {
      ...options,
      filters: ['keyword', 'category_id'],
      sorts: [],
    })
    expect(empty.ok).toBe(false)
    expect(empty.errors.keyword).toContain('至少填写一项')

    // 关键词未声明时，错误挂到唯一可用的类目字段
    const noKeyword = validateMarketFilterDraft(emptyMarketFilterDraft(), {
      kind: 'content_search',
      filters: ['category_id'],
      sorts: [],
    })
    expect(noKeyword.errors.categoryId).toContain('至少填写一项')
  })

  it('长度/格式/顺序/非法排序都拒', () => {
    const tooLong = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: 'k'.repeat(101) },
      { ...options, filters: [...options.filters] },
    )
    expect(tooLong.errors.keyword).toContain('100')

    const halfWindow = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: '咖啡', windowStart: '2026-12-01' },
      { ...options, filters: [...options.filters] },
    )
    expect(halfWindow.errors.windowStart).toContain('同时填写')

    const badFormat = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: '咖啡', windowStart: '2026/12/01', windowEnd: '2026-12-07' },
      { ...options, filters: [...options.filters] },
    )
    expect(badFormat.errors.windowStart).toContain('YYYY-MM-DD')

    const reversed = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: '咖啡', windowStart: '2026-12-07', windowEnd: '2026-12-01' },
      { ...options, filters: [...options.filters] },
    )
    expect(reversed.errors.windowEnd).toContain('不能早于')

    const badSort = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: '咖啡', sort: 'share_count' },
      { ...options, filters: [...options.filters] },
    )
    expect(badSort.errors.sort).toContain('不可用')

    const unknownSort = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: '咖啡', sort: 'views' },
      { ...options, filters: [...options.filters] },
    )
    expect(unknownSort.errors.sort).toContain('不可用')
  })

  it('无关键词走榜单：草稿残留 sort 被忽略（不报错、不进 patch）', () => {
    const ranking = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), categoryId: 'cat-1', sort: 'digg_count' },
      { kind: 'content_search', filters: ['keyword', 'category_id'], sorts: [] },
    )
    expect(ranking.ok).toBe(true)
    expect(ranking.errors).toEqual({})
    expect(ranking.patch).toEqual({ category_id: 'cat-1' })
    expect('sort' in ranking.patch).toBe(false)
  })

  it('未声明的筛选字段被忽略（不校验、不提交）', () => {
    const result = validateMarketFilterDraft(
      {
        ...emptyMarketFilterDraft(),
        keyword: 'k'.repeat(200),
        contentId: '作品-1',
        sort: 'digg_count',
      },
      { kind: 'content_search', filters: ['category_id'], sorts: [] },
    )
    // keyword/contentId 未声明 → 不校验长度也不进 patch；只剩「至少一项」的类目错误
    expect(result.errors.keyword).toBeUndefined()
    expect(result.errors.contentId).toBeUndefined()
    expect(result.errors.categoryId).toContain('至少填写一项')
    expect(result.patch).toEqual({})
  })

  it('content_detail 必须有作品 ID；content_detail 不校验排序', () => {
    const detailOptions = {
      kind: 'content_detail' as const,
      filters: ['content_id'] as const,
      sorts: ['digg_count'] as const,
    }
    expect(validateMarketFilterDraft(emptyMarketFilterDraft(), { ...detailOptions, filters: [...detailOptions.filters] }).errors.contentId).toContain('作品 ID')
    const ok = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), contentId: '7300000000000000001', sort: 'weird' },
      { ...detailOptions, filters: [...detailOptions.filters] },
    )
    expect(ok.ok).toBe(true)
    expect(ok.patch).toEqual({ content_id: '7300000000000000001' })
  })
})

describe('请求构造 / 签名 / 确认卡文案', () => {
  it('buildMarketQueryRequest 只合并校验通过的字段，并带 cursor/session_acknowledge', () => {
    const request = buildMarketQueryRequest({
      platform: 'douyin',
      purpose: 'discovery',
      kind: 'content_search',
      draft: { ...emptyMarketFilterDraft(), keyword: ' 咖啡 ', sort: 'digg_count' },
      filters: ['keyword'],
      sorts: ['digg_count'],
      quote: { cost_points: 0 },
      confirmed: true,
      cursorRef: 'cursor-2',
      sessionAcknowledge: true,
    })
    expect(request.platform).toBe('douyin')
    expect(request.purpose).toBe('discovery')
    expect(request.kind).toBe('content_search')
    expect(request.keyword).toBe('咖啡')
    expect(request.sort).toBe('digg_count')
    expect(request.cursor_ref).toBe('cursor-2')
    expect(request.session_acknowledge).toBe(true)
    expect(request.confirmed).toBe(true)
    expect(request.quote).toEqual({ cost_points: 0 })
    expect('category_id' in request).toBe(false)
  })

  it('buildContinueRequest：续查需新确认（confirmed=false），不改原对象', () => {
    const base = makeRequest()
    const cont = buildContinueRequest(base)
    expect(cont.session_acknowledge).toBe(true)
    expect(cont.confirmed).toBe(false)
    expect(base.session_acknowledge).toBe(false)
    expect(base.confirmed).toBe(true)
  })

  it('requestSignature 与键顺序无关、忽略 undefined；参数变化签名变化', () => {
    const a: MarketQueryRequest = { platform: 'douyin', purpose: 'discovery', kind: 'content_search', keyword: '咖啡', quote: { cost_points: 0 }, confirmed: true }
    const b: MarketQueryRequest = { confirmed: true, quote: { cost_points: 0 }, keyword: '咖啡', kind: 'content_search', purpose: 'discovery', platform: 'douyin', category_id: undefined }
    expect(requestSignature(a)).toBe(requestSignature(b))
    expect(requestSignature(a)).not.toBe(requestSignature({ ...a, keyword: '茶' }))
    expect(requestSignature(a)).not.toBe(requestSignature({ ...a, confirmed: false }))
    expect(requestSignature(a)).not.toBe(requestSignature({ ...a, cursor_ref: 'c1' }))
  })

  it('describeOutboundConditions：平台/用途/查询类型/时间窗/公开条件', () => {
    const lines = describeOutboundConditions(makeRequest())
    const text = lines.join('\n')
    expect(text).toContain('平台：抖音')
    expect(text).toContain('用途：发现')
    expect(text).toContain('查询类型：关键词/类目检索')
    expect(text).toContain('时间窗：2026-12-01 ~ 2026-12-07')
    expect(text).toContain('关键词「咖啡」')
    expect(text).toContain('排序 点赞最多')

    const noWindow = describeOutboundConditions(
      makeRequest({ window: null, keyword: null, category_id: 'cat-1', sort: null }),
    ).join('\n')
    expect(noWindow).toContain('时间窗：未指定（按默认近 7 天，截至昨日）')
    expect(noWindow).toContain('类目 cat-1')
    expect(purposeLabel('benchmark')).toBe('对标')
    expect(purposeLabel('weird')).toBe(UNKNOWN_MARKET_LABEL)
  })
})

describe('状态 / 会话 / 证据文案', () => {
  it('状态文案全中文、未知值不回显；终态与暂停判定', () => {
    for (const status of ['accepted', 'running', 'succeeded', 'partial', 'failed', 'unknown', 'awaiting_confirmation', 'expired']) {
      const label = queryStatusLabel(status)
      expect(label).not.toBe('')
      expect(label).not.toBe(status)
      expect(label).not.toBe(UNKNOWN_MARKET_LABEL)
    }
    expect(queryStatusLabel('weird_new_status')).toBe(UNKNOWN_MARKET_LABEL)
    expect(queryStatusLabel(null)).toBe(UNKNOWN_MARKET_LABEL)

    expect(isTerminalQueryStatus('succeeded')).toBe(true)
    expect(isTerminalQueryStatus('partial')).toBe(true)
    expect(isTerminalQueryStatus('failed')).toBe(true)
    expect(isTerminalQueryStatus('unknown')).toBe(true)
    expect(isTerminalQueryStatus('expired')).toBe(true)
    expect(isTerminalQueryStatus('accepted')).toBe(false)
    expect(isTerminalQueryStatus('running')).toBe(false)
    expect(isTerminalQueryStatus('awaiting_confirmation')).toBe(false)

    expect(isAwaitingConfirmation('awaiting_confirmation')).toBe(true)
    expect(shouldStopPolling('awaiting_confirmation')).toBe(true)
    expect(shouldStopPolling('succeeded')).toBe(true)
    expect(shouldStopPolling('weird_new_status')).toBe(true)
    expect(shouldStopPolling('accepted')).toBe(false)
    expect(shouldStopPolling('running')).toBe(false)
  })

  it('已用次数：call_count=null 或计数未知时写「未知」，不写 0', () => {
    const unknown = formatSessionCallCount({
      status: 'available',
      call_count: null,
      count_known: true,
      remind_at: 50,
      notify: true,
      reminder_text: null,
    })
    expect(unknown).toContain('未知')
    expect(unknown).not.toContain('0 次')
    expect(
      formatSessionCallCount({
        status: 'available',
        call_count: 5,
        count_known: false,
        remind_at: null,
        notify: true,
        reminder_text: null,
      }),
    ).toContain('未知')
    expect(formatSessionCallCount({ status: 'available', call_count: 3, count_known: true, remind_at: 50, notify: false, reminder_text: null })).toBe('已用次数：3 次')
    expect(formatSessionCallCount(null)).toContain('未知')
  })

  it('会话提醒：notify=true 才提示，明确「不自动续发」并带已用次数', () => {
    expect(sessionNotice(null)).toBeNull()
    expect(
      sessionNotice({ status: 'available', call_count: 3, count_known: true, remind_at: 50, notify: false, reminder_text: null }),
    ).toBeNull()
    const notice = sessionNotice({
      status: 'available',
      call_count: null,
      count_known: false,
      remind_at: 50,
      notify: true,
      reminder_text: '请确认后继续',
    })
    expect(notice).toContain('不会自动续发')
    expect(notice).toContain('已用次数：未知')
    expect(notice).toContain('请确认后继续')
    expect(notice).not.toContain('0 次')
  })

  it('证据：来源/许可/口径/过期/授权不足/样本提示', () => {
    expect(evidenceProviderLabel('chanmama')).toBe('蝉妈妈')
    expect(evidenceProviderLabel('other')).toBe('外部数据来源')
    expect(evidenceProviderLabel(null)).toBe('数据来源未知')

    const classes = [
      'no_result_confirmed',
      'param_error',
      'permission',
      'timeout',
      'rate_limit',
      'credits_exhausted',
      'malformed',
      'provider_unknown_error',
    ]
    for (const statusClass of classes) {
      const label = providerStatusClassLabel(statusClass)
      expect(label).not.toBe(UNKNOWN_MARKET_LABEL)
      expect(label).not.toBe(statusClass)
    }
    expect(providerStatusClassLabel('raw_vendor_status')).toBe(UNKNOWN_MARKET_LABEL)

    expect(evidenceInvalidReason(makeEvidence(), NOW)).toBeNull()
    expect(evidenceInvalidReason(makeEvidence({ expires_at: '2026-12-19T00:00:00Z' }), NOW)).toContain('过期')
    expect(evidenceInvalidReason(makeEvidence({ status_class: 'permission' }), NOW)).toContain('失效')
    expect(evidenceInvalidReason(null, NOW)).toContain('缺失')

    expect(evidenceExpiryText(makeEvidence({ expires_at: '2026-12-19T00:00:00Z' }), NOW)).toContain('已过期（失效')
    expect(evidenceExpiryText(makeEvidence(), NOW)).toContain('有效期至')
    expect(evidenceExpiryText(makeEvidence({ expires_at: null }), NOW)).toBe('有效期：未提供')

    const lines = evidenceLines(makeEvidence(), NOW)
    expect(lines.map((l) => l.label)).toEqual(['来源', '采集时间', '许可', '有效期', '口径', '结果', '样本'])
    expect(lines.find((l) => l.key === 'source')?.text).toBe('蝉妈妈')
    expect(lines.find((l) => l.key === 'sample')?.text).toBe(SAMPLE_HINT_TEXT)
    const sparse = evidenceLines(makeEvidence({ license_version: null, caliber_version: null }), NOW)
    expect(sparse.find((l) => l.key === 'license')?.text).toBe('许可信息未提供')
    expect(sparse.find((l) => l.key === 'caliber')?.text).toBe('口径未提供')
  })

  it('视图结果状态派生', () => {
    expect(viewResultState(null)).toBe('none')
    expect(viewResultState({ status: 'accepted' } as never)).toBe('pending')
    expect(viewResultState({ status: 'running' } as never)).toBe('pending')
    expect(viewResultState({ status: 'succeeded' } as never)).toBe('done')
    expect(viewResultState({ status: 'partial' } as never)).toBe('partial')
    expect(viewResultState({ status: 'awaiting_confirmation' } as never)).toBe('paused')
    expect(viewResultState({ status: 'failed' } as never)).toBe('failed')
    expect(viewResultState({ status: 'unknown' } as never)).toBe('failed')
    expect(viewResultState({ status: 'expired' } as never)).toBe('failed')
  })
})

describe('有界筛选草稿（粉丝/点赞区间、时长、粉丝档）', () => {
  const searchFilters = ['keyword', 'category_id', 'window', 'follower_count', 'digg', 'durations'] as const

  it('合法区间/时长写入 patch.filters（仅声明的键）', () => {
    const result = validateMarketFilterDraft(
      {
        ...emptyMarketFilterDraft(),
        keyword: '咖啡',
        followerCount: ' 1000-50000 ',
        digg: '0-100',
        durations: '15-30',
      },
      { kind: 'content_search', filters: searchFilters, sorts: [] },
    )
    expect(result.ok).toBe(true)
    expect(result.errors).toEqual({})
    expect(result.patch).toEqual({
      keyword: '咖啡',
      filters: { follower_count: '1000-50000', digg: '0-100', durations: '15-30' },
    })
  })

  it('非法区间/时长给字段级错误且不写 filters', () => {
    const bad = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: '咖啡', followerCount: 'abc', digg: '500-100', durations: '99' },
      { kind: 'content_search', filters: searchFilters, sorts: [] },
    )
    expect(bad.ok).toBe(false)
    expect(bad.errors.followerCount).toContain('格式')
    expect(bad.errors.digg).toContain('最小值不能大于')
    expect(bad.errors.durations).toContain('不合法')
    expect(bad.patch.filters).toBeUndefined()
  })

  it('超 9 位或残缺区间都拒', () => {
    for (const value of ['1234567890-1', '1-1234567890', '100-', '-100', '100']) {
      const result = validateMarketFilterDraft(
        { ...emptyMarketFilterDraft(), keyword: 'k', followerCount: value },
        { kind: 'content_search', filters: searchFilters, sorts: [] },
      )
      expect(result.errors.followerCount).toBeTruthy()
    }
  })

  it('未声明的筛选不校验也不提交', () => {
    const result = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: 'k', followerCount: 'abc', durations: '99' },
      { kind: 'content_search', filters: ['keyword'], sorts: [] },
    )
    expect(result.ok).toBe(true)
    expect(result.errors.followerCount).toBeUndefined()
    expect(result.patch).toEqual({ keyword: 'k' })
    expect('filters' in result.patch).toBe(false)
  })

  it('粉丝档仅 benchmark_cohort 写入 follower_band，且只收白名单编码', () => {
    const options = {
      kind: 'benchmark_cohort' as const,
      filters: ['category_id', 'window', 'follower_band'] as const,
      sorts: [] as const,
    }
    const ok = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), categoryId: 'cat-1', followerBand: '1w-5w' },
      { ...options, filters: [...options.filters] },
    )
    expect(ok.ok).toBe(true)
    expect(ok.patch).toEqual({ category_id: 'cat-1', follower_band: '1w-5w' })

    const bad = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), categoryId: 'cat-1', followerBand: 'huge' },
      { ...options, filters: [...options.filters] },
    )
    expect(bad.errors.followerBand).toContain('不合法')

    const wrongKind = validateMarketFilterDraft(
      { ...emptyMarketFilterDraft(), keyword: 'k', followerBand: '1w-5w' },
      { kind: 'content_search', filters: ['keyword', 'follower_band'], sorts: [] },
    )
    expect(wrongKind.errors.followerBand).toContain('仅用于')

    expect([...FOLLOWER_BANDS]).toEqual(['lt1k', '1k-5k', '5k-1w', '1w-5w', '5w-10w', 'gt10w'])
    expect(DURATION_BANDS).toEqual(['0-15', '15-30', '30-60', '60-'])
    expect(followerBandLabel('lt1k')).toContain('1 千')
    expect(followerBandLabel('weird')).toBe(UNKNOWN_MARKET_LABEL)
    expect(durationBandLabel('60-')).toContain('60')
    expect(durationBandLabel('99')).toBe(UNKNOWN_MARKET_LABEL)
  })

  it('buildMarketQueryRequest 仅在填写后写 filters/follower_band；marketQuote 为 0 点占位', () => {
    const withFilters = buildMarketQueryRequest({
      platform: 'douyin',
      purpose: 'discovery',
      kind: 'content_search',
      draft: { ...emptyMarketFilterDraft(), keyword: '咖啡', followerCount: '1000-5000', durations: '60-' },
      filters: searchFilters,
      sorts: [],
      quote: marketQuote(),
      confirmed: true,
    })
    expect(withFilters.filters).toEqual({ follower_count: '1000-5000', durations: '60-' })
    expect(withFilters.quote).toEqual({
      quote_id: 'insight.market_query',
      action: 'insight.market_query',
      cost_points: 0,
    })
    expect(marketQuote().cost_points).toBe(0)

    const bare = buildMarketQueryRequest({
      platform: 'douyin',
      purpose: 'discovery',
      kind: 'content_search',
      draft: { ...emptyMarketFilterDraft(), keyword: '咖啡' },
      filters: searchFilters,
      sorts: [],
      quote: marketQuote(),
      confirmed: true,
    })
    expect('filters' in bare).toBe(false)
    expect('follower_band' in bare).toBe(false)
  })
})

describe('effectiveSorts / effectiveFilters（无关键词走热门榜单）', () => {
  const cap = normalizePlatformCapability(
    makeCapPlatform({
      filters: [
        'keyword',
        'category_id',
        'window',
        'content_id',
        'follower_count',
        'digg',
        'durations',
        'follower_band',
      ],
    }),
  )!

  it('filtersForKind 只返回声明过且该类型允许的键', () => {
    expect(filtersForKind(cap, 'content_search')).toEqual([
      'keyword',
      'category_id',
      'window',
      'follower_count',
      'digg',
      'durations',
    ])
    expect(filtersForKind(cap, 'content_detail')).toEqual(['content_id'])
    expect(filtersForKind(cap, 'benchmark_cohort')).toEqual(['category_id', 'window', 'follower_band'])

    const sparse = normalizePlatformCapability(
      makeCapPlatform({ filters: ['keyword', 'follower_count'], sorts: [] }),
    )!
    expect(filtersForKind(sparse, 'content_search')).toEqual(['keyword', 'follower_count'])
    expect(effectiveSorts('content_search', true, sparse)).toEqual([])
  })

  it('无关键词：排序为空、粉丝/点赞/时长被剔除并给出说明', () => {
    expect(effectiveSorts('content_search', true, cap)).toEqual(['digg_count', 'comment_count', 'share_count'])
    expect(effectiveSorts('content_search', false, cap)).toEqual([])
    expect(effectiveSorts('benchmark_cohort', true, cap)).toEqual([])
    expect(effectiveSorts('content_detail', true, cap)).toEqual([])
    expect(effectiveSorts('content_search', true, null)).toEqual([])
    expect(sortsForKind(cap, 'content_search')).toEqual(['digg_count', 'comment_count', 'share_count'])

    expect(effectiveFilters('content_search', true, cap)).toEqual([
      'keyword',
      'category_id',
      'window',
      'follower_count',
      'digg',
      'durations',
    ])
    expect(effectiveFilters('content_search', false, cap)).toEqual(['keyword', 'category_id', 'window'])
    expect(effectiveFilters('benchmark_cohort', false, cap)).toEqual([
      'category_id',
      'window',
      'follower_band',
    ])
    expect(effectiveFilterNotice('content_search', false, cap)).toBe(RANKING_ONLY_NOTICE)
    expect(RANKING_ONLY_NOTICE).toContain('热门榜单')
    expect(effectiveFilterNotice('content_search', true, cap)).toBeNull()
    expect(effectiveFilterNotice('benchmark_cohort', false, cap)).toBeNull()
  })

  it('确认卡逐行说明新增筛选条件', () => {
    const text = describeOutboundConditions(
      makeRequest({
        filters: { follower_count: '1000-5000', digg: '0-100', durations: '15-30' },
        follower_band: '1w-5w',
      }),
    ).join('\n')
    expect(text).toContain('粉丝区间 1000-5000')
    expect(text).toContain('点赞区间 0-100')
    expect(text).toContain('视频时长 15–30 秒')
    expect(text).toContain('粉丝档 1 万–5 万')
  })
})

describe('coverage 防御式解析（分页/去重/顺序/分组）', () => {
  const coverage = {
    items: 6,
    calls: 1,
    page: 2,
    duplicates_dropped: 3,
    provider_order: 'digg_count',
    total_known: false,
    sample_bias: true,
    unknown_key: { secret: '不应展示' },
    groups: [
      {
        follower_band: '1w-5w',
        age_band: '4-7d',
        n: 6,
        n_authors: 4,
        median: { likes: '120', comments: null, shares: '5' },
        interaction: {
          available: true,
          formula: '(likes+comments+shares)/follower_count',
          components: ['likes', 'comments', 'shares'],
          missing_components: ['comments'],
          n_rateable: 5,
          median_rate: '0.0123',
          high_threshold_rate: '0.02',
        },
        high_interaction_ids: ['7300000000000000001'],
        notes: ['组内相对比较，不代表行业水平'],
        extra_vendor_field: 'ignored',
      },
      {
        follower_band: 'lt1k',
        age_band: 'gt30d',
        n: 2,
        n_authors: 1,
        interaction: { available: false, reason: '样本不足（少于 5 条可比）' },
      },
      { broken: true },
      null,
    ],
  }

  it('parseCoverageGroups：保留合法组、忽略未知键与坏条目', () => {
    const groups = parseCoverageGroups(coverage)
    expect(groups).toHaveLength(2)
    expect(groups[0]).toMatchObject({
      follower_band: '1w-5w',
      age_band: '4-7d',
      n: 6,
      n_authors: 4,
      median: { likes: '120', comments: null, shares: '5' },
      high_interaction_ids: ['7300000000000000001'],
      notes: ['组内相对比较，不代表行业水平'],
    })
    expect(groups[0]?.interaction).toMatchObject({
      available: true,
      missing_components: ['comments'],
      n_rateable: 5,
      median_rate: '0.0123',
      high_threshold_rate: '0.02',
    })
    expect(groups[1]?.interaction).toEqual({ available: false, reason: '样本不足（少于 5 条可比）' })
    expect(JSON.stringify(groups)).not.toContain('extra_vendor_field')
    expect(parseCoverageGroups(null)).toEqual([])
    expect(parseCoverageGroups(undefined)).toEqual([])
    expect(parseCoverageGroups({ groups: 'not-array' })).toEqual([])
    expect(parseCoverageGroups({ groups: [null, 1, 'x', []] })).toEqual([])
    expect(parseCoverageGroups({ groups: [{ n: 3 }] })).toEqual([])
  })

  it('coverageNotes：页/重复/总量未知/来源顺序；未知键不回显', () => {
    const notes = coverageNotes(coverage)
    expect(notes.map((n) => n.code)).toEqual([
      'MARKET_COVERAGE_PAGE',
      'MARKET_COVERAGE_DUPLICATES',
      'MARKET_COVERAGE_TOTAL_UNKNOWN',
      'MARKET_COVERAGE_ORDER',
    ])
    expect(notes[0]?.label).toContain('2')
    expect(notes[1]?.label).toContain('3')
    expect(notes[3]?.label).toContain('点赞最多')
    expect(JSON.stringify(notes)).not.toContain('secret')
    expect(coverageNotes(null)).toEqual([])
    expect(coverageNotes({ page: 1, duplicates_dropped: 0 }).map((n) => n.code)).toEqual([
      'MARKET_COVERAGE_PAGE',
    ])

    const unknownOrder = coverageNotes({ provider_order: 'raw_vendor_order' })
    expect(unknownOrder.map((n) => n.code)).toEqual(['MARKET_COVERAGE_ORDER'])
    expect(unknownOrder[0]?.label).toContain(UNKNOWN_MARKET_LABEL)
    expect(unknownOrder[0]?.label).not.toContain('raw_vendor_order')
  })
})

function makeMetricItem() {
  return { value: '1', unit: 'count', definition: '', window: '', mode: 'snapshot' as const, estimated: false, caliber_version: 'cal-v1' }
}
