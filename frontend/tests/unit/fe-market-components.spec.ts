/**
 * 市场 W1 组件（`fe-market-components`，UI-4 的 W1 子集）。
 *
 * 覆盖：单/双平台与禁用原因、键盘焦点回归；筛选器按能力渲染/复位/错误播报；
 * 作品卡无媒体元素/长标题/空态/—与 0/过期禁用原因；证据徽章的来源/许可/过期/
 * 样本文字；确认卡取消不提交、参数变更后确认失效重确认。所有状态都有文字表达
 * （不只靠颜色）。
 */

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import EvidenceBadge from '@/features/market/components/EvidenceBadge.vue'
import MarketContentCard from '@/features/market/components/MarketContentCard.vue'
import MarketFilters from '@/features/market/components/MarketFilters.vue'
import PlatformSelector from '@/features/market/components/PlatformSelector.vue'
import QueryConfirm from '@/features/market/components/QueryConfirm.vue'
import {
  emptyMarketFilterDraft,
  normalizePlatformCapability,
  type NormalizedPlatformCapability,
} from '@/features/market/marketRules'
import {
  makeCapPlatform,
  makeContent,
  makeEvidence,
  makeRequest,
  makeSession,
} from './market-fixtures'

const NOW = Date.parse('2026-12-20T12:00:00Z')

function platformCaps(): NormalizedPlatformCapability[] {
  return [
    normalizePlatformCapability(makeCapPlatform())!,
    normalizePlatformCapability(makeCapPlatform({ platform: 'kuaishou', capabilities: ['get_ranking'] }))!,
  ]
}

function buttonByText(wrapper: ReturnType<typeof mount>, text: string) {
  const found = wrapper.findAll('button').find((button) => button.text().includes(text))
  if (!found) {
    throw new Error(`button not found: ${text}`)
  }
  return found
}

describe('PlatformSelector', () => {
  it('单平台：静态「来源：抖音」，不渲染单选框', () => {
    const platforms = platformCaps().slice(0, 1)
    const wrapper = mount(PlatformSelector, {
      props: { platforms, modelValue: 'douyin' },
    })
    expect(wrapper.get('[data-testid="market-source-single"]').text()).toBe('来源：抖音')
    expect(wrapper.find('input[type="radio"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('数据来源平台')
  })

  it('多平台：单选框组，切换发出 update:modelValue，键盘焦点可见', async () => {
    const platforms = platformCaps()
    const wrapper = mount(PlatformSelector, {
      props: { platforms, modelValue: 'douyin' },
      attachTo: document.body,
    })
    const radios = wrapper.findAll('input[type="radio"]')
    expect(radios).toHaveLength(2)
    expect((radios[0]?.element as HTMLInputElement).checked).toBe(true)
    expect(radios[0]?.element.parentElement?.textContent).toContain('抖音')
    expect(radios[1]?.element.parentElement?.textContent).toContain('快手')

    // 原生单选框：可聚焦、同 name 成组（方向键由浏览器处理）
    const first = radios[0]?.element as HTMLInputElement
    first.focus()
    expect(document.activeElement).toBe(first)
    expect((radios[1]?.element as HTMLInputElement).name).toBe(first.name)

    await radios[1]!.setValue(true)
    expect(wrapper.emitted('update:modelValue')?.[0]).toEqual(['kuaishou'])
    wrapper.unmount()
  })

  it('禁用原因：控件禁用并用文字说明原因（不只置灰）', () => {
    const platforms = platformCaps()
    const wrapper = mount(PlatformSelector, {
      props: { platforms, modelValue: 'douyin', disabledReason: '市场能力信息已过期，请刷新' },
    })
    const radios = wrapper.findAll('input[type="radio"]')
    expect(radios.every((radio) => (radio.element as HTMLInputElement).disabled)).toBe(true)
    expect(wrapper.text()).toContain('市场能力信息已过期，请刷新')
    const describedBy = radios[0]?.attributes('aria-describedby')
    expect(describedBy).toBeTruthy()
    expect(wrapper.find(`#${describedBy}`).text()).toContain('市场能力信息已过期')
  })

  it('空态：没有可用平台时明确写出，不渲染空控件', () => {
    const wrapper = mount(PlatformSelector, {
      props: { platforms: [], modelValue: null, disabledReason: '当前账号暂无可用的市场数据能力' },
    })
    expect(wrapper.find('input[type="radio"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('当前没有可用的数据来源平台')
    expect(wrapper.text()).toContain('当前账号暂无可用的市场数据能力')
    expect(wrapper.find('[role="status"]').exists()).toBe(true)
  })
})

describe('MarketFilters', () => {
  const baseDraft = { ...emptyMarketFilterDraft(), keyword: '咖啡' }

  it('只渲染能力声明的筛选与排序（未支持项不出现）', () => {
    const wrapper = mount(MarketFilters, {
      props: {
        filters: ['keyword', 'category_id', 'window'],
        sorts: ['digg_count'],
        modelValue: baseDraft,
      },
    })
    const labels = wrapper.findAll('label').map((label) => label.text())
    expect(labels).toContain('关键词')
    expect(labels).toContain('类目')
    expect(labels).toContain('开始日期')
    expect(labels).toContain('结束日期')
    expect(labels).not.toContain('作品 ID')
    const select = wrapper.get('select')
    expect(select.findAll('option').map((o) => o.text())).toEqual(['默认排序', '点赞最多'])
    expect(wrapper.findAll('input[type="text"]')).toHaveLength(2)
    expect(wrapper.findAll('input[type="date"]')).toHaveLength(2)
  })

  it('缺省能力：无排序/无关键词时不渲染对应控件；完全无能力时不渲染任何控件', () => {
    const partial = mount(MarketFilters, {
      props: { filters: ['category_id'], sorts: [], modelValue: emptyMarketFilterDraft() },
    })
    expect(partial.find('select').exists()).toBe(false)
    expect(partial.findAll('input[type="text"]')).toHaveLength(1)
    expect(partial.text()).not.toContain('关键词')
    expect(partial.text()).not.toContain('排序方式')

    const empty = mount(MarketFilters, {
      props: { filters: [], sorts: [], modelValue: emptyMarketFilterDraft() },
    })
    expect(empty.findAll('input')).toHaveLength(0)
    expect(empty.text()).toContain('当前条件下没有可用的筛选器')
    expect(empty.find('button').exists()).toBe(false)
  })

  it('输入/排序变更只发出更新后的完整草稿', async () => {
    const wrapper = mount(MarketFilters, {
      props: {
        filters: ['keyword', 'category_id'],
        sorts: ['digg_count', 'comment_count'],
        modelValue: baseDraft,
      },
    })
    const textInputs = wrapper.findAll('input[type="text"]')
    await textInputs[1]!.setValue('cat-1')
    expect(wrapper.emitted('update:modelValue')?.[0]?.[0]).toEqual({
      ...baseDraft,
      categoryId: 'cat-1',
    })
    await wrapper.get('select').setValue('comment_count')
    expect(wrapper.emitted('update:modelValue')?.[1]?.[0]).toEqual({
      ...baseDraft,
      sort: 'comment_count',
    })
  })

  it('复位：清空草稿并通知上层重新校验', async () => {
    const wrapper = mount(MarketFilters, {
      props: { filters: ['keyword'], sorts: [], modelValue: baseDraft },
    })
    await buttonByText(wrapper, '复位').trigger('click')
    expect(wrapper.emitted('reset')).toHaveLength(1)
    expect(wrapper.emitted('update:modelValue')?.[0]?.[0]).toEqual(emptyMarketFilterDraft())
  })

  it('错误用文字 + role=alert + aria-invalid/aria-describedby 表达（不只靠红框）', () => {
    const wrapper = mount(MarketFilters, {
      props: {
        filters: ['keyword'],
        sorts: [],
        modelValue: baseDraft,
        errors: { keyword: '关键词最多 100 个字' },
      },
    })
    const input = wrapper.get('input[type="text"]')
    expect(input.attributes('aria-invalid')).toBe('true')
    const errorId = input.attributes('aria-describedby')
    expect(errorId).toBeTruthy()
    const error = wrapper.get(`#${errorId}`)
    expect(error.attributes('role')).toBe('alert')
    expect(error.text()).toBe('关键词最多 100 个字')
    expect(wrapper.text()).toContain('关键词最多 100 个字')
  })

  it('新增控件按能力渲染：粉丝区间/点赞区间/视频时长/粉丝档；未声明不渲染', async () => {
    const wrapper = mount(MarketFilters, {
      props: {
        filters: ['follower_count', 'digg', 'durations', 'follower_band'],
        sorts: [],
        modelValue: emptyMarketFilterDraft(),
      },
    })
    expect(wrapper.findAll('label').map((label) => label.text())).toEqual([
      '粉丝区间',
      '点赞区间',
      '视频时长',
      '粉丝档',
    ])
    const textInputs = wrapper.findAll('input[type="text"]')
    expect(textInputs).toHaveLength(2)
    await textInputs[0]!.setValue('1000-50000')
    expect(wrapper.emitted('update:modelValue')?.[0]?.[0]).toMatchObject({ followerCount: '1000-50000' })
    await textInputs[1]!.setValue('0-100')
    expect(wrapper.emitted('update:modelValue')?.[1]?.[0]).toMatchObject({ digg: '0-100' })

    const selects = wrapper.findAll('select')
    expect(selects).toHaveLength(2)
    expect(selects[0]!.findAll('option').map((option) => option.text())).toEqual([
      '不限时长',
      '0–15 秒',
      '15–30 秒',
      '30–60 秒',
      '60 秒以上',
    ])
    expect(selects[1]!.findAll('option').map((option) => option.text())).toEqual([
      '不限粉丝档',
      '1 千以下',
      '1 千–5 千',
      '5 千–1 万',
      '1 万–5 万',
      '5 万–10 万',
      '10 万以上',
    ])
    await selects[0]!.setValue('15-30')
    expect(wrapper.emitted('update:modelValue')?.[2]?.[0]).toMatchObject({ durations: '15-30' })
    await selects[1]!.setValue('1w-5w')
    expect(wrapper.emitted('update:modelValue')?.[3]?.[0]).toMatchObject({ followerBand: '1w-5w' })

    const minimal = mount(MarketFilters, {
      props: { filters: ['keyword'], sorts: [], modelValue: emptyMarketFilterDraft() },
    })
    expect(minimal.text()).not.toContain('粉丝区间')
    expect(minimal.text()).not.toContain('视频时长')
    expect(minimal.find('select').exists()).toBe(false)
  })

  it('禁用时控件不可操作并写出原因', () => {
    const wrapper = mount(MarketFilters, {
      props: {
        filters: ['keyword'],
        sorts: [],
        modelValue: baseDraft,
        disabled: true,
        disabledReason: '请先选择数据来源平台',
      },
    })
    expect((wrapper.get('input[type="text"]').element as HTMLInputElement).disabled).toBe(true)
    expect((wrapper.get('button').element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.text()).toContain('请先选择数据来源平台')
  })
})

describe('MarketContentCard', () => {
  it('展示标题/作者/时间/数据截至/指标（— vs 0）/限制标签，不加载任何媒体', () => {
    const content = makeContent()
    const wrapper = mount(MarketContentCard, {
      props: { content, metricKeys: ['views', 'likes', 'shares'] },
    })
    const text = wrapper.text()
    expect(text).toContain('一条市场作品')
    expect(text).toContain('示例作者')
    expect(text).toContain('发布时间')
    expect(text).toContain('数据截至')
    expect(text).toContain('热门样本参考（非行业全量）')

    const metrics = wrapper.findAll('.market-card__metric').map((item) => item.text())
    expect(metrics[0]).toContain('播放量')
    expect(metrics[0]).toContain('—')
    expect(metrics[1]).toContain('点赞')
    expect(metrics[1]).toContain('0')
    expect(metrics[2]).toContain('分享')
    expect(metrics[2]).toContain('3')

    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.find('video').exists()).toBe(false)
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.html()).not.toContain('source_url')
  })

  it('长标题截断（完整文本放 title 属性）；描述兜底', () => {
    const longTitle = '标'.repeat(100)
    const wrapper = mount(MarketContentCard, {
      props: { content: makeContent({ title: longTitle }) },
    })
    const heading = wrapper.get('h3')
    expect(heading.text().length).toBeLessThanOrEqual(60)
    expect(heading.text().endsWith('…')).toBe(true)
    expect(heading.attributes('title')).toBe(longTitle)

    const byDescription = mount(MarketContentCard, {
      props: { content: makeContent({ title: null, description: '描述首行\n第二行' }) },
    })
    expect(byDescription.get('h3').text()).toBe('描述首行')
  })

  it('空态：无标题/无作者/无指标都有兜底文字', () => {
    const wrapper = mount(MarketContentCard, {
      props: {
        content: makeContent({ title: null, description: null, creator: null, limitations: [] }),
        metricKeys: [],
      },
    })
    const text = wrapper.text()
    expect(text).toContain('未命名作品')
    expect(text).toContain('作者未公开')
    expect(text).toContain('暂无可展示指标')
    expect(wrapper.text()).not.toContain('null')
  })

  it('详情/带入拆解按钮可键盘聚焦并发出事件；过期时禁用带入拆解并写明原因', async () => {
    const content = makeContent()
    const wrapper = mount(MarketContentCard, {
      props: { content, metricKeys: ['likes'] },
      attachTo: document.body,
    })
    const detail = buttonByText(wrapper, '详情')
    const analysis = buttonByText(wrapper, '带入拆解')
    expect(detail.element.tagName).toBe('BUTTON')
    ;(detail.element as HTMLButtonElement).focus()
    expect(document.activeElement).toBe(detail.element)

    await detail.trigger('click')
    expect(wrapper.emitted('detail')?.[0]?.[0]).toEqual(content)
    await analysis.trigger('click')
    expect(wrapper.emitted('use-in-analysis')?.[0]?.[0]).toEqual(content)
    wrapper.unmount()

    const expired = mount(MarketContentCard, {
      props: { content, metricKeys: ['likes'], expired: true },
    })
    expect(expired.text()).toContain('证据已过期')
    const disabledAnalysis = buttonByText(expired, '带入拆解')
    expect((disabledAnalysis.element as HTMLButtonElement).disabled).toBe(true)
    expect(expired.text()).toContain('证据已过期，不能带入拆解')
    await disabledAnalysis.trigger('click')
    expect(expired.emitted('use-in-analysis')).toBeUndefined()
    // 详情仍可看
    await buttonByText(expired, '详情').trigger('click')
    expect(expired.emitted('detail')).toHaveLength(1)
  })
})

describe('EvidenceBadge', () => {
  it('展示来源/采集时间/许可/有效期/口径/结果/样本提示', () => {
    const wrapper = mount(EvidenceBadge, { props: { evidence: makeEvidence(), now: NOW } })
    const text = wrapper.text()
    expect(text).toContain('证据：蝉妈妈')
    expect(text).toContain('证据有效')
    expect(text).toContain('采集时间')
    expect(text).toContain('许可版本 license-v1')
    expect(text).toContain('有效期至')
    expect(text).toContain('口径版本 market-cm-v1')
    expect(text).toContain('已确认无结果')
    expect(text).toContain('热门样本参考（非行业全量）')
    expect(wrapper.get('section').attributes('aria-label')).toBe('证据：蝉妈妈')
  })

  it('过期证据明确写「已失效/已过期」，不只靠颜色', () => {
    const wrapper = mount(EvidenceBadge, {
      props: { evidence: makeEvidence({ expires_at: '2026-12-19T00:00:00Z' }), now: NOW },
    })
    const text = wrapper.text()
    expect(text).toContain('已失效')
    expect(text).toContain('证据已过期')
    expect(text).toContain('已过期（失效')
    expect(text).not.toContain('证据有效')
    expect(wrapper.find('[role="status"]').exists()).toBe(true)
  })

  it('来源授权不足视为失效；warning_code 显示注册安全文案', () => {
    const wrapper = mount(EvidenceBadge, {
      props: {
        evidence: makeEvidence({ status_class: 'permission', warning_code: 'MARKET_PROVIDER_UNKNOWN' }),
        now: NOW,
      },
    })
    const text = wrapper.text()
    expect(text).toContain('证据已失效（来源授权不足）')
    expect(text).toContain('来源返回异常，结果待核对')
    expect(text).toContain('不会自动重复请求')
    // 其他 status_class 的文案不应混入
    expect(text).not.toContain('查询条件未被来源接受')
  })
})

describe('QueryConfirm', () => {
  const request = makeRequest()
  const cost = {
    min_credits: '0',
    max_credits: '10',
    unit: 'provider_credits' as const,
    bill_to: 'platform' as const,
  }

  it('展示平台/用途/时间/公开条件/预计消耗与上限', () => {
    const wrapper = mount(QueryConfirm, { props: { request, estimatedCost: cost } })
    const text = wrapper.text()
    expect(text).toContain('确认本次市场查询')
    expect(text).toContain('平台：抖音')
    expect(text).toContain('用途：发现')
    expect(text).toContain('时间窗：2026-12-01 ~ 2026-12-07')
    expect(text).toContain('查询类型：关键词/类目检索')
    expect(text).toContain('关键词「咖啡」')
    expect(text).toContain('排序 点赞最多')
    expect(text).toContain('客户点数：0 点')
    expect(text).toContain('不向客户扣点')
    expect(text).toContain('供应商积分：预计 0–10')
    expect(text).toContain('仅记平台侧')
  })

  it('取消不提交：未勾选时确认按钮禁用并说明原因；取消只发 cancel', async () => {
    const wrapper = mount(QueryConfirm, { props: { request, estimatedCost: cost } })
    const confirm = buttonByText(wrapper, '确认并发起查询')
    expect((confirm.element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.text()).toContain('请先勾选确认上述公开条件')
    await confirm.trigger('click')
    expect(wrapper.emitted('confirm')).toBeUndefined()

    await buttonByText(wrapper, '取消').trigger('click')
    expect(wrapper.emitted('cancel')).toHaveLength(1)
    expect(wrapper.emitted('confirm')).toBeUndefined()
  })

  it('勾选后确认发出请求；可键盘聚焦（label 关联 + 按钮可聚焦）', async () => {
    const wrapper = mount(QueryConfirm, {
      props: { request, estimatedCost: cost },
      attachTo: document.body,
    })
    const checkbox = wrapper.get('input[type="checkbox"]')
    const checkboxId = checkbox.attributes('id')
    expect(checkboxId).toBeTruthy()
    expect(wrapper.find(`label[for="${checkboxId}"]`).exists()).toBe(true)
    ;(checkbox.element as HTMLInputElement).focus()
    expect(document.activeElement).toBe(checkbox.element)

    await checkbox.setValue(true)
    const confirm = buttonByText(wrapper, '确认并发起查询')
    expect((confirm.element as HTMLButtonElement).disabled).toBe(false)
    ;(confirm.element as HTMLButtonElement).focus()
    expect(document.activeElement).toBe(confirm.element)
    await confirm.trigger('click')
    expect(wrapper.emitted('confirm')?.[0]?.[0]).toEqual(request)
    wrapper.unmount()
  })

  it('参数变更后已勾选的确认失效，必须重新确认', async () => {
    const wrapper = mount(QueryConfirm, { props: { request, estimatedCost: cost } })
    const checkbox = wrapper.get('input[type="checkbox"]')
    await checkbox.setValue(true)
    expect((buttonByText(wrapper, '确认并发起查询').element as HTMLButtonElement).disabled).toBe(false)

    await wrapper.setProps({ request: makeRequest({ keyword: '茶' }) })
    expect((wrapper.get('input[type="checkbox"]').element as HTMLInputElement).checked).toBe(false)
    const confirm = buttonByText(wrapper, '确认并发起查询')
    expect((confirm.element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.text()).toContain('请先勾选确认上述公开条件')
    await confirm.trigger('click')
    expect(wrapper.emitted('confirm')).toBeUndefined()

    await wrapper.get('input[type="checkbox"]').setValue(true)
    await buttonByText(wrapper, '确认并发起查询').trigger('click')
    expect(wrapper.emitted('confirm')?.[0]?.[0]).toEqual(makeRequest({ keyword: '茶' }))
  })

  it('禁用原因：勾选与按钮禁用，并写出「暂不能发起：…」', () => {
    const wrapper = mount(QueryConfirm, {
      props: { request, estimatedCost: cost, disabledReason: '市场能力信息已过期，请刷新后再发起查询' },
    })
    expect((wrapper.get('input[type="checkbox"]').element as HTMLInputElement).disabled).toBe(true)
    const confirm = buttonByText(wrapper, '确认并发起查询')
    expect((confirm.element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.text()).toContain('暂不能发起：市场能力信息已过期')
  })

  it('会话提醒（notify=true）：写清不自动续发、已用次数，按钮改为沿原会话继续', () => {
    const wrapper = mount(QueryConfirm, {
      props: {
        request: { ...request, session_acknowledge: true, confirmed: false },
        estimatedCost: cost,
        session: makeSession({ notify: true, call_count: 7, reminder_text: '已到提醒次数' }),
      },
    })
    const text = wrapper.text()
    expect(text).toContain('不会自动续发')
    expect(text).toContain('已用次数：7 次')
    expect(text).toContain('已到提醒次数')
    expect(wrapper.findAll('button').some((button) => button.text().includes('确认并继续查询（沿原会话）'))).toBe(
      true,
    )
  })
})
