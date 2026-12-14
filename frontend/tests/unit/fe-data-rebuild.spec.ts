/**
 * `/data` 数据页重做后的**纯规则**单测（不碰网络/DOM）。
 *
 * 这里钉死的都是「错了会骗人」的地方：
 *
 * 1. **分母 0 → 「—」，不是 0%**（后端 `IN-04` 的口径就是 NULL）
 * 2. **没有该计数 → 「—」**（`counts` 是自由结构，缺 `completes` 就是算不出）
 * 3. **不许出现原型的演示数字**（`128.4w / 8.7% / 42% / 2.3 / 3,821`）
 * 4. **没有对照期 → 无涨跌**（不拿 0 当分母造出 +∞%）
 * 5. **英文枚举不外泄**（`queued/running/...` 一律中文化或「未识别状态」）
 */

import { describe, expect, it } from 'vitest'

import type { MetricObservationView } from '@/shared/api/types'
import { statusLabel } from '@/shared/lib/statusLabels'
import {
  EMPTY_TEXT,
  buildBars,
  buildContentRows,
  buildKpiCards,
  completionRate,
  countTrend,
  engagementRate,
  extractReportSections,
  formatCompact,
  formatPercent,
  ratio,
  roi,
  sparkHeights,
  sumMetric,
  windowTotals,
} from '@/features/insight'

function observation(overrides: Partial<MetricObservationView> = {}): MetricObservationView {
  return {
    observation_id: 'obs-1',
    content_id: 'cnt-1',
    platform: 'douyin',
    platform_account_ref: 'acc-1',
    data_source: 'manual_csv',
    metric_date: '2026-12-07',
    window_start: '2026-12-07T00:00:00Z',
    window_end: '2026-12-07T23:59:59Z',
    caliber_version: 'v1',
    counts: { views: 1000, likes: 50, comments: 10, shares: 5, completes: 400, follows: 2 },
    spend: '100.00',
    revenue: '250.00',
    currency: 'CNY',
    public_metrics: null,
    ...overrides,
  }
}

describe('分母为 0：显示「—」，绝不产出 NaN / Infinity', () => {
  it('ratio 的分母为 0 返回 null', () => {
    expect(ratio(5, 0)).toBeNull()
    expect(ratio(0, 0)).toBeNull()
    expect(ratio(5, null)).toBeNull()
    expect(ratio(null, 5)).toBeNull()
  })

  it('播放为 0 时互动率/完播率都算不出（不是 0%）', () => {
    const totals = windowTotals([
      observation({ counts: { views: 0, likes: 0, comments: 0, shares: 0, completes: 0 } }),
    ])
    expect(engagementRate(totals)).toBeNull()
    expect(completionRate(totals)).toBeNull()
    expect(formatPercent(engagementRate(totals))).toBe(EMPTY_TEXT)
    expect(formatPercent(completionRate(totals))).toBe(EMPTY_TEXT)
  })

  it('花费为 0 时 ROI 算不出', () => {
    const totals = windowTotals([observation({ spend: '0', revenue: '0' })])
    expect(roi(totals)).toBeNull()
  })
})

describe('缺失的计数键：结果是 null，不是 0', () => {
  it('没有任何观察带 completes → 完播率「—」', () => {
    const totals = windowTotals([observation({ counts: { views: 1000, likes: 50 } })])
    expect(totals.completes).toBeNull()
    expect(completionRate(totals)).toBeNull()
  })

  it('整批没有任何观察 → 五个指标全是 null', () => {
    const totals = windowTotals([])
    expect([totals.plays, totals.likes, totals.completes, totals.follows]).toEqual([
      null,
      null,
      null,
      null,
    ])
    expect(totals.spend).toBeNull()
  })

  it('同义词都能认（play_count / digg_count / fans）', () => {
    const totals = windowTotals([
      observation({ counts: { play_count: 500, digg_count: 20, fans: 3 } }),
    ])
    expect(totals.plays).toBe(500)
    expect(totals.likes).toBe(20)
    expect(totals.follows).toBe(3)
  })

  it('字符串数字也认，非法值不算', () => {
    const totals = windowTotals([
      observation({ counts: { views: '1,000', likes: 'abc', comments: null } }),
    ])
    expect(totals.plays).toBeNull() // 千分位字符串不是有限数
    expect(totals.likes).toBeNull()
    expect(sumMetric([observation({ counts: { views: '800' } })], 'plays')).toBe(800)
  })
})

describe('KPI 卡：只用传入的真实合计，没有原型演示数字', () => {
  it('空数据 → 五张卡全是「—」且「无对照」', () => {
    const cards = buildKpiCards(windowTotals([]), null)
    expect(cards).toHaveLength(5)
    expect(cards.map((card) => card.label)).toEqual([
      '播放量',
      '互动率',
      '完播率',
      'ROI',
      '新增粉丝',
    ])
    for (const card of cards) {
      expect(card.value).toBe(EMPTY_TEXT)
      expect(card.trend).toBeNull()
    }
  })

  it('真实合计 → 数值与涨跌都对（含一个下跌）', () => {
    const current = windowTotals([
      observation(),
      observation({ observation_id: 'obs-2', metric_date: '2026-12-08' }),
    ])
    const previous = windowTotals([
      observation({
        observation_id: 'obs-3',
        metric_date: '2026-12-01',
        counts: { views: 1000, likes: 100, comments: 20, shares: 10, completes: 300, follows: 1 },
        spend: '100.00',
        revenue: '200.00',
      }),
    ])
    const cards = buildKpiCards(current, previous)
    const byKey = Object.fromEntries(cards.map((card) => [card.key, card]))

    expect(byKey.plays?.value).toBe('2,000')
    expect(byKey.plays?.trend?.dir).toBe('up')
    expect(byKey.plays?.trend?.text).toBe('+100.0%')
    // 互动率：本期 (100+20+10)/2000 = 6.5%，上期 (200+40+20)/1000 = 26%
    expect(byKey.engagement?.value).toBe('6.50%')
    expect(byKey.engagement?.trend?.dir).toBe('down')
    expect(byKey.roi?.value).toBe('2.50')
  })

  it('没有对照期 → 不编涨跌', () => {
    const cards = buildKpiCards(windowTotals([observation()]), null)
    expect(cards.every((card) => card.trend === null)).toBe(true)
  })

  it('上一期为 0 → 不给相对涨幅（0 不能当分母）', () => {
    expect(countTrend(100, 0)).toBeNull()
    expect(countTrend(0, 0)).toBeNull()
    expect(countTrend(null, 10)).toBeNull()
    expect(countTrend(110, 100)?.text).toBe('+10.0%')
  })

  it('结果里不出现原型演示数字', () => {
    const cards = buildKpiCards(windowTotals([observation()]), null)
    const joined = cards.map((card) => card.value).join(' ')
    for (const fake of ['128.4', '8.7%', '3,821']) {
      expect(joined).not.toContain(fake)
    }
  })
})

describe('趋势柱：按真实播放归一，缺数据不画矮柱', () => {
  it('高度按窗口内最大值归一到 100', () => {
    // 默认窗口是 7 天；这里只用 2 天，验证归一化本身
    const bars = buildBars(
      [
        observation({ metric_date: '2026-12-07', counts: { views: 500 } }),
        observation({ observation_id: 'obs-2', metric_date: '2026-12-08', counts: { views: 1000 } }),
      ],
      2,
    )
    expect(bars).toHaveLength(2)
    expect(bars[0]?.height).toBe(50)
    expect(bars[1]?.height).toBe(100)
    expect(bars[1]?.label).toBe('12-08')
  })

  it('窗口内没有数据的日期 = 空槽（hasData=false、高度 0）', () => {
    const bars = buildBars(
      [
        observation({ metric_date: '2026-12-07', counts: { views: 100 } }),
        observation({ observation_id: 'obs-2', metric_date: '2026-12-09', counts: { views: 200 } }),
      ],
      3,
    )
    expect(bars).toHaveLength(3)
    expect(bars.map((bar) => bar.date)).toEqual(['2026-12-07', '2026-12-08', '2026-12-09'])
    expect(bars[1]?.hasData).toBe(false)
    expect(bars[1]?.height).toBe(0)
    expect(bars[1]?.value).toBeNull()
  })

  it('没有数据 → 空数组（不画假柱子）', () => {
    expect(buildBars([])).toEqual([])
  })

  it('窗口固定 7 根柱（原型形态），日期连续', () => {
    const bars = buildBars(
      [observation({ metric_date: '2026-12-07', counts: { views: 100 } })],
      7,
    )
    expect(bars).toHaveLength(7)
    expect(bars[6]?.date).toBe('2026-12-07')
    expect(bars.filter((bar) => bar.hasData)).toHaveLength(1)
  })

  it('sparkline 最小 2px，不会因为最大值为 0 而全零', () => {
    expect(sparkHeights([0, 0, 0])).toEqual([2, 2, 2])
    expect(sparkHeights([5, 10])).toEqual([8, 16])
  })
})

describe('素材行：按播放降序，比率缺失给「—」', () => {
  it('两个内容按播放排序，缺 completes 的行完播率为 null', () => {
    const rows = buildContentRows([
      observation({ content_id: 'cnt-a', counts: { views: 100, likes: 5, completes: 50 } }),
      observation({
        observation_id: 'obs-2',
        content_id: 'cnt-b',
        counts: { views: 300, likes: 9 },
      }),
    ])
    expect(rows.map((row) => row.contentId)).toEqual(['cnt-b', 'cnt-a'])
    expect(rows[0]?.completion).toBeNull()
    expect(rows[1]?.completion).toBe(0.5)
    expect(rows[0]?.platforms).toEqual(['douyin'])
  })
})

describe('金额：按币种如实汇总，不做跨币种换算', () => {
  it('同币种相加，币种去重', () => {
    const totals = windowTotals([observation(), observation({ observation_id: 'obs-2' })])
    expect(totals.spend).toBe(200)
    expect(totals.revenue).toBe(500)
    expect(totals.currencies).toEqual(['CNY'])
  })

  it('两种币种都记下来（页面据此提示不合计）', () => {
    const totals = windowTotals([
      observation(),
      observation({ observation_id: 'obs-2', currency: 'USD' }),
    ])
    expect(totals.currencies).toEqual(['CNY', 'USD'])
  })
})

describe('报告证据：只认显式分段，不拆自由文本', () => {
  it('带 section 的条目分到三段', () => {
    const sections = extractReportSections([
      { section: 'highlights', text: '反问钩子互动更高' },
      { kind: 'risks', text: '同期有热点加成' },
      { kind: 'recommendations', text: '下轮加 3 条对照' },
      { section: 'unknown', text: '不该出现' },
      'plain string',
    ])
    expect(sections.highlights).toEqual(['反问钩子互动更高'])
    expect(sections.doubts).toEqual(['同期有热点加成'])
    expect(sections.suggestions).toEqual(['下轮加 3 条对照'])
  })

  it('没有分段标注 → 三段全空（页面写「未提供该维度」）', () => {
    const sections = extractReportSections([{ summary: '一段自由文本' }, 42])
    expect(sections).toEqual({ highlights: [], doubts: [], suggestions: [] })
  })
})

describe('状态中文化：英文枚举不外泄', () => {
  it('已知状态给中文', () => {
    expect(statusLabel('queued')).toBe('排队中')
    expect(statusLabel('retrying')).toBe('重试中')
    expect(statusLabel('succeeded')).toBe('已完成')
    expect(statusLabel('parsing')).toBe('解析中')
  })

  it('未知状态不回显原值', () => {
    expect(statusLabel('something-new')).toBe('未识别状态')
    expect(statusLabel(null)).toBe('未识别状态')
  })
})

describe('数字格式', () => {
  it('万/亿与千分位', () => {
    expect(formatCompact(67359)).toBe('6.7 万')
    expect(formatCompact(999)).toBe('999')
    expect(formatCompact(120_000_000)).toBe('1.2 亿')
    expect(formatCompact(null)).toBe(EMPTY_TEXT)
  })

  it('百分比保留两位', () => {
    expect(formatPercent(0.060467)).toBe('6.05%')
    expect(formatPercent(null)).toBe(EMPTY_TEXT)
  })
})
