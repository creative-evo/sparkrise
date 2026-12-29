/**
 * 产品级三字段（`asset_product_profile` / AS-37）的解析与构造纯函数。
 *
 * 这组函数同时被 `BrandsPage` 与资产页 `BrandProfileTab` 共用，属于「一次写对、
 * 两处不漂移」的契约：金额必须与币种成对、`product_views` 用最小结构
 * `{"views": 3|6}`、`scenes` 是 JSON 数组、`DECIMAL(18,6)` 读回要去尾零。
 */
import { describe, expect, it } from 'vitest'

import {
  amountFromProfile,
  buildProductFields,
  hasProductInput,
  parsePriceAmount,
  parseScenes,
  toProductViews,
  viewsFromProfile,
} from '@/features/brand-context/productProfile'

describe('parsePriceAmount', () => {
  it('识别紧跟币种符号的金额', () => {
    expect(parsePriceAmount('¥29.9 起 · 第二件半价')).toBe('29.9')
    expect(parsePriceAmount('￥ 30')).toBe('30')
  })

  it('识别以数字开头的金额', () => {
    expect(parsePriceAmount('29.9 起')).toBe('29.9')
  })

  it('识别不出金额返回 null（不把「第2件半价」里的 2 当价钱）', () => {
    expect(parsePriceAmount('第二件半价')).toBeNull()
    expect(parsePriceAmount('')).toBeNull()
    expect(parsePriceAmount('满 99 减 20')).toBeNull()
  })

  it('整数部分超过 12 位（DECIMAL(18,6) 上限）按识别不出处理', () => {
    expect(parsePriceAmount('¥1234567890123')).toBeNull()
  })
})

describe('parseScenes', () => {
  it('按 /、`、`、`,` 拆成数组', () => {
    expect(parseScenes('通勤 / 办公室、户外,居家')).toEqual(['通勤', '办公室', '户外', '居家'])
  })

  it('空串返回空数组', () => {
    expect(parseScenes('')).toEqual([])
  })
})

describe('toProductViews / viewsFromProfile', () => {
  it('写入用最小结构 {views: 3|6}', () => {
    expect(toProductViews('3')).toEqual({ views: 3 })
    expect(toProductViews('6')).toEqual({ views: 6 })
  })

  it('回填：{views:3} 读回 "3"，其它形态也给确定值', () => {
    expect(viewsFromProfile({ views: 3 })).toBe('3')
    expect(viewsFromProfile({ views: 6 })).toBe('6')
    expect(viewsFromProfile(3)).toBe('3')
    expect(viewsFromProfile('3')).toBe('3')
    expect(viewsFromProfile(undefined)).toBe('6')
  })
})

describe('amountFromProfile', () => {
  it('DECIMAL 读回去掉无意义尾零', () => {
    expect(amountFromProfile('29.900000')).toBe('29.9')
  })

  it('空值返回空串，非数字原样返回', () => {
    expect(amountFromProfile(null)).toBe('')
    expect(amountFromProfile(undefined)).toBe('')
    expect(amountFromProfile('abc')).toBe('abc')
  })
})

describe('hasProductInput', () => {
  it('三项全空且视图仍是默认 6 → 没有可写的东西', () => {
    expect(hasProductInput({ productViews: '6', priceInfo: '', scene: '' })).toBe(false)
  })

  it('任一字段填了 / 视图切到 3 → 有可写内容', () => {
    expect(hasProductInput({ productViews: '3', priceInfo: '', scene: '' })).toBe(true)
    expect(hasProductInput({ productViews: '6', priceInfo: '¥29.9', scene: '' })).toBe(true)
    expect(hasProductInput({ productViews: '6', priceInfo: '', scene: '通勤' })).toBe(true)
  })
})

describe('buildProductFields', () => {
  it('识别出金额时 price_amount 与 currency 成对', () => {
    const fields = buildProductFields({
      productViews: '3',
      priceInfo: '¥29.9 起',
      scene: '通勤 / 办公室',
    })
    expect(fields).toEqual({
      product_views: { views: 3 },
      price_amount: '29.9',
      currency: 'CNY',
      scenes: ['通勤', '办公室'],
    })
  })

  it('识别不出金额时 price_amount 与 currency 都留空，不瞎猜', () => {
    const fields = buildProductFields({
      productViews: '6',
      priceInfo: '第二件半价',
      scene: '',
    })
    expect(fields.price_amount).toBeNull()
    expect(fields.currency).toBeNull()
    expect(fields.scenes).toEqual([])
  })
})
