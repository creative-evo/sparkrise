/**
 * 平台元数据唯一来源（`shared/platforms/meta.ts`）等价性与旧支持集合不变。
 *
 * 三处旧常量（授权/发布/规划）在迁移后必须**逐值等价**：编码、显示名、单字图标、
 * 选项顺序、支持集合都不变；meta 只承载 code/label/icon，不承载任何功能的
 * 能力/权限/排序/配色，否则改一个功能会连带改另一个。
 */

import { describe, expect, it } from 'vitest'

import {
  PLATFORM_CODES,
  PLATFORM_META,
  platformDisplayName,
  platformMeta,
} from '@/shared/platforms/meta'
import {
  PLATFORM_LABELS as AUTH_PLATFORM_LABELS,
  platformLabel as authPlatformLabel,
} from '@/features/connect-platform/rules'
import { PLATFORM_ORDER, platformSkin } from '@/features/publish/rules'
import {
  PLATFORM_OPTIONS as PLAN_PLATFORM_OPTIONS,
  platformLabel as planPlatformLabel,
} from '@/features/plan-calendar/labels'

/** 迁移前授权页展示名（`features/connect-platform/rules.ts` 原文）。 */
const ORIGINAL_AUTH_LABELS: Record<string, string> = {
  douyin: '抖音',
  xiaohongshu: '小红书',
  shipinhao: '视频号',
  bilibili: 'B站',
  kuaishou: '快手',
  weibo: '微博',
  youtube: 'YouTube (中国境外)',
}

/** 迁移前发布页顺序与皮肤（`features/publish/rules.ts` 原文）。 */
const ORIGINAL_PUBLISH_ORDER = [
  'douyin',
  'xiaohongshu',
  'shipinhao',
  'bilibili',
  'kuaishou',
  'weibo',
  'youtube',
]
const ORIGINAL_SKINS: Record<string, { short: string; color: string }> = {
  douyin: { short: '抖', color: '#161823' },
  xiaohongshu: { short: '红', color: '#ff2442' },
  shipinhao: { short: '视', color: '#07c160' },
  bilibili: { short: 'B', color: '#00a1d6' },
  kuaishou: { short: '快', color: '#ff5000' },
  weibo: { short: '微', color: '#e6162d' },
  youtube: { short: 'Y', color: '#ff0000' },
}

/** 迁移前规划页选项（`features/plan-calendar/labels.ts` 原文，含顺序）。 */
const ORIGINAL_PLAN_OPTIONS = [
  { value: 'douyin', label: '抖音' },
  { value: 'xiaohongshu', label: '小红书' },
  { value: 'shipinhao', label: '视频号' },
  { value: 'kuaishou', label: '快手' },
  { value: 'bilibili', label: 'B站' },
]

describe('meta.ts 是编码/显示名/图标的唯一来源', () => {
  it('7 个稳定编码与规范顺序', () => {
    expect([...PLATFORM_CODES]).toEqual([
      'douyin',
      'xiaohongshu',
      'shipinhao',
      'bilibili',
      'kuaishou',
      'weibo',
      'youtube',
    ])
    for (const code of PLATFORM_CODES) {
      const meta = platformMeta(code)
      expect(meta).not.toBeNull()
      expect(meta?.code).toBe(code)
      expect(meta?.label).toBeTruthy()
      expect(meta?.icon?.short).toBeTruthy()
      expect(platformDisplayName(code)).toBe(meta?.label)
    }
  })

  it('meta 只含 code/label/icon —— 不承载支持集合/权限/排序/配色/文案', () => {
    for (const code of PLATFORM_CODES) {
      const meta = PLATFORM_META[code]!
      expect(Object.keys(meta).sort()).toEqual(['code', 'icon', 'label'])
      expect(Object.keys(meta.icon ?? {})).toEqual(['short'])
      const text = JSON.stringify(meta).toLowerCase()
      expect(text).not.toContain('capabilit')
      expect(text).not.toContain('permission')
      expect(text).not.toContain('color')
      expect(text).not.toContain('require')
    }
  })

  it('未知编码：meta 返回 null，显示名原样返回（不猜中文）', () => {
    expect(platformMeta('tiktok')).toBeNull()
    expect(platformMeta(null)).toBeNull()
    expect(platformDisplayName('tiktok')).toBe('tiktok')
  })
})

describe('三处旧常量迁移后逐值等价', () => {
  it('授权页 PLATFORM_LABELS：键集合/顺序/值全部不变', () => {
    expect(AUTH_PLATFORM_LABELS).toEqual(ORIGINAL_AUTH_LABELS)
    expect(Object.keys(AUTH_PLATFORM_LABELS)).toEqual(Object.keys(ORIGINAL_AUTH_LABELS))
    for (const code of PLATFORM_CODES) {
      expect(authPlatformLabel(code)).toBe(ORIGINAL_AUTH_LABELS[code])
    }
    // 授权页未知平台的既有行为：原样回显
    expect(authPlatformLabel('tiktok')).toBe('tiktok')
  })

  it('规划页支持集合与顺序不变（5 个 chip，快手在 B 站前）', () => {
    expect(PLAN_PLATFORM_OPTIONS).toEqual(ORIGINAL_PLAN_OPTIONS)
    expect(PLAN_PLATFORM_OPTIONS.map((o) => o.value)).not.toContain('weibo')
    expect(PLAN_PLATFORM_OPTIONS.map((o) => o.value)).not.toContain('youtube')
    for (const code of PLATFORM_CODES) {
      // 规划页把 youtube 显示为朴素名称（不含授权页的合规后缀）；其余与 meta 一致
      expect(planPlatformLabel(code)).toBe(code === 'youtube' ? 'YouTube' : platformDisplayName(code))
    }
    // 既有行为：未知平台落「未识别状态」，不回显英文
    expect(planPlatformLabel('tiktok')).toBe('未识别状态')
  })

  it('发布页顺序/支持集合/皮肤（单字+配色）不变', () => {
    expect([...PLATFORM_ORDER]).toEqual(ORIGINAL_PUBLISH_ORDER)
    for (const code of PLATFORM_ORDER) {
      const label = authPlatformLabel(code)
      expect(platformSkin(code, label)).toEqual({ label, ...ORIGINAL_SKINS[code] })
    }
  })

  it('发布页未知平台回退不变（首字大写 + 回退配色）', () => {
    expect(platformSkin('tiktok', 'TikTok')).toEqual({ label: 'TikTok', short: 'T', color: '#6c4cf6' })
  })

  it('meta 不改变任何功能的支持集合：发布/授权仍各有自己的 7 个与规划自己的 5 个', () => {
    expect(Object.keys(AUTH_PLATFORM_LABELS)).toHaveLength(7)
    expect(PLATFORM_ORDER).toHaveLength(7)
    expect(PLAN_PLATFORM_OPTIONS).toHaveLength(5)
    expect(AUTH_PLATFORM_LABELS.youtube).toBe('YouTube (中国境外)')
    expect(PLATFORM_META.youtube?.label).toBe('YouTube')
  })
})
