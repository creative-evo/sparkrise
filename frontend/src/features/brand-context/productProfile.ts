/**
 * 产品级资料（`asset_product_profile`，AS-37 `profile_kind='product'`）的
 * 字段解析 / 回填 / 构造纯函数。
 *
 * 品牌管理页（`BrandsPage.vue`）与资产页品牌档案（`BrandProfileTab.vue`）
 * 共用「图片视图 / 价格 / 消费场景」三字段，抽出到这里避免两处解析与
 * 「金额必须与币种成对」规则漂移。
 */

export type ProductViewsChoice = '3' | '6'

/**
 * 「产品价格 / 优惠信息」是**自由文本**（原型 placeholder：`¥29.9 起 · 第二件半价`），
 * 而后端 `price_amount` 是 `DECIMAL(18,6)` 且必须与 `currency` 成对。
 *
 * 只认两种确定形态，其余一律**不写价格**——宁可少存，也不把「第2件半价」
 * 里的 2 当成价钱：
 * 1. 紧跟币种符号的金额：`¥29.9`、`￥ 30`
 * 2. 以数字开头的：`29.9 起`
 *
 * 抽不到就返回 `null`，调用方跳过价格并给用户轻提示，不阻塞保存。
 */
export function parsePriceAmount(text: string): string | null {
  const source = text.trim()
  if (!source) {
    return null
  }
  const matched =
    source.match(/[¥￥$€]\s*(\d+(?:\.\d+)?)/) ?? source.match(/^(\d+(?:\.\d+)?)/)
  if (matched === null) {
    return null
  }
  const amount = matched[1]!
  // `DECIMAL(18,6)` 整数部分最多 12 位，超了后端 400——提前按「识别不出」处理
  const integerPart = amount.split('.')[0]!.replace(/^0+/, '') || '0'
  return integerPart.length > 12 ? null : amount
}

/** 消费场景按 `/`、`、`、`,` 拆成数组（后端 `scenes` 是 JSON 数组）。 */
export function parseScenes(value: string): string[] {
  return value
    .split(/[/、,，]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

/**
 * 后端 `product_views` 是 JSON（`dict | None`）。这里用最小结构 `{"views": 3|6}`，
 * 只记用户选的张数，不编造展示角度/对象引用。
 */
export function toProductViews(value: ProductViewsChoice): Record<string, number> {
  return { views: Number(value) }
}

/** 回填：`{"views":3}` 读回 `'3'`；别的写入形态（裸数字等）也给一个确定值。 */
export function viewsFromProfile(raw: unknown): ProductViewsChoice {
  const value =
    raw !== null && typeof raw === 'object' ? (raw as Record<string, unknown>).views : raw
  return String(value) === '3' ? '3' : '6'
}

/** `DECIMAL(18,6)` 读回来是 `29.900000`，显示前去掉无意义的尾零。 */
export function amountFromProfile(raw: unknown): string {
  const text = String(raw ?? '').trim()
  if (!text) {
    return ''
  }
  const parsed = Number(text)
  return Number.isFinite(parsed) ? String(parsed) : text
}

export interface ProductFieldInput {
  productViews: ProductViewsChoice
  priceInfo: string
  scene: string
}

/** 用户是否真填了产品级内容（三项全空且视图仍是默认 6 → 没有可写的东西）。 */
export function hasProductInput(input: ProductFieldInput): boolean {
  return input.priceInfo.trim() !== '' || input.scene.trim() !== '' || input.productViews !== '6'
}

/** 三项产品级字段 → AS-37 product 资料；字段名照后端 `_upsert_profile` 的 product 分支。 */
export function buildProductFields(input: ProductFieldInput): Record<string, unknown> {
  const amount = parsePriceAmount(input.priceInfo)
  return {
    product_views: toProductViews(input.productViews),
    // 金额与币种**必须成对**（后端仓储强制）；识别不出金额就两个都留空，不瞎猜
    price_amount: amount,
    currency: amount === null ? null : 'CNY',
    scenes: parseScenes(input.scene),
  }
}
