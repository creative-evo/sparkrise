/**
 * 平台元数据的**唯一来源**：稳定编码、显示名、可选图标（单字简称）。
 *
 * 只放「所有功能都认同一件事」的三样东西。**不承载**任何功能的支持集合、
 * 授权/权限判定、展示顺序、配色或提示文案——那些属于各自 feature
 * （发布/授权/规划/市场各自裁剪）：同一个平台在授权页可绑定、在规划页可投放、
 * 在市场页可查询，是三份不同的集合，放进这里会让改一个功能连带改变另一个。
 *
 * 为什么单独抽出来：编码与中文名原先在 `features/connect-platform/rules.ts`、
 * `features/publish/rules.ts`、`features/plan-calendar/labels.ts` 各写一份，
 * 新增平台或改文案时三处必然漂移（`w1-implementation-checklist` §3）。
 */

export interface PlatformIcon {
  /** 单字简称（原型 `.picon` 色块里的字）；颜色由各功能的皮肤表决定。 */
  short: string
}

export interface PlatformMeta {
  /** 稳定平台编码（与后端 `PLATFORMS` 白名单一致，不随界面文案变）。 */
  code: string
  /** 中文显示名。 */
  label: string
  /** 可选图标：新平台未设计图标时允许缺省，调用方回退到首字大写。 */
  icon?: PlatformIcon
}

/** 规范顺序（与后端白名单一致）；功能自己的展示顺序仍由各自 feature 声明。 */
export const PLATFORM_CODES = [
  'douyin',
  'xiaohongshu',
  'shipinhao',
  'bilibili',
  'kuaishou',
  'weibo',
  'youtube',
] as const

export const PLATFORM_META: Readonly<Record<string, PlatformMeta>> = {
  douyin: { code: 'douyin', label: '抖音', icon: { short: '抖' } },
  xiaohongshu: { code: 'xiaohongshu', label: '小红书', icon: { short: '红' } },
  shipinhao: { code: 'shipinhao', label: '视频号', icon: { short: '视' } },
  bilibili: { code: 'bilibili', label: 'B站', icon: { short: 'B' } },
  kuaishou: { code: 'kuaishou', label: '快手', icon: { short: '快' } },
  weibo: { code: 'weibo', label: '微博', icon: { short: '微' } },
  youtube: { code: 'youtube', label: 'YouTube', icon: { short: 'Y' } },
}

/** 取平台元数据；未知编码返回 null（调用方决定如何兜底，不在这里猜中文名）。 */
export function platformMeta(code: string | null | undefined): PlatformMeta | null {
  if (!code) {
    return null
  }
  return PLATFORM_META[code] ?? null
}

/** 显示名：已知编码取中文名，未知编码**原样返回**（排查时能看到是什么值）。 */
export function platformDisplayName(code: string): string {
  return PLATFORM_META[code]?.label ?? code
}
