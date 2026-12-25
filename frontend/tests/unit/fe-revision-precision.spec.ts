/**
 * C11（R5-4b）客户前端 revision 精度回归：`Revision = string` + BigInt helper。
 *
 * ## 为什么需要这组护栏
 *
 * `26` 中 `revision` / `*_revision` 是 `BIGINT UNSIGNED`（上限 2^64-1），
 * `31:8` §1 要求 JSON 线格式为十进制字符串。浏览器 `JSON.parse` 的 number
 * 只有 IEEE-754 双精度：`9007199254740992` 与 `9007199254740993` 经 number
 * 解析后是同一个值。前端若 `Number(revision)` 或做数值比较/运算，CAS 的
 * `If-Match` / `expected_revision` 就无法区分相邻修订号。
 *
 * 本文件钉死：
 * 1. helper：`compareRevision` 用 BigInt 判定相邻大整数不等；`normalizeRevision`
 *    原样保留字符串、拒绝已丢精度的不安全 number（`9007199254740993` 字面量）；
 *    `parseRevisionOrNull` 按 `^[1-9][0-9]*$` 且 <= uint64 校验；`formatRevision` 原样显示。
 * 2. SuggestionApply 表单：大整数修订号原样进 `target_plan_revision`（不 `Number()`）。
 * 3. `If-Match` 头原样发送大整数字符串（plan / 素材库写接口）。
 * 4. 绑定父 revision 的镜头再生：相邻大整数变动必须判为「版本已变」，提交原样带 `parent_edit_revision`。
 * 5. 静态扫描：`types.ts` 不再有 `revision: number`，源码不再 `Number(...revision...)`。
 *
 * ## 变异验证（把修复改回去用例应红）
 *
 * - 把 `compareRevision` 的 BigInt 比较换成 `Number(a)` 比较：
 *   「相邻大整数 compareRevision 不等」立刻红（两者差被双精度吞掉，返回 0）。
 * - 把 `normalizeRevision` 的 `Number.isSafeInteger` 检查去掉、直接 `String(value)`：
 *   「normalizeRevision(9007199254740993) 抛错」红（会静默返回 `'9007199254740992'`）。
 * - 把表单/头回传改成 `Number(revision)`：SuggestionApply / If-Match / 镜头再生用例红。
 */

import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, sep } from 'node:path'

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { ref } from 'vue'

import type { AssetView, EditRunAccepted, PointsQuoteView, Revision } from '@/shared/api/types'
import {
  compareRevision,
  formatRevision,
  normalizeRevision,
  parseRevisionOrNull,
} from '@/shared/api/revision'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

vi.mock('@/features/edit-timeline/api', () => ({
  requestShotRegeneration: vi.fn(),
  requestShotRegenQuote: vi.fn(),
}))

import { api } from '@/app/providers/http'
import SuggestionApply from '@/features/inspect-report/SuggestionApply.vue'
import { updatePlan } from '@/features/plan-calendar/api'
import { useRegenerateShot } from '@/features/regenerate-shot/useRegenerateShot'
import { requestShotRegeneration, requestShotRegenQuote } from '@/features/edit-timeline/api'
import { patchLibrary } from '@/pages/libraries/api'

const postMock = api.post as unknown as Mock
const patchMock = api.patch as unknown as Mock
const quoteMock = requestShotRegenQuote as unknown as Mock
const regenMock = requestShotRegeneration as unknown as Mock

/** 2^53：JS Number 能精确表示的最大整数 + 1。 */
const BIG_LOW = '9007199254740992'
/** 2^53 + 1：与 BIG_LOW 在 IEEE-754 双精度下是同一个值。 */
const BIG_HIGH = '9007199254740993'
const UINT64_MAX = '18446744073709551615'

beforeEach(() => {
  vi.clearAllMocks()
})

describe('C11 revision helper：字符串精度与 BigInt 比较', () => {
  it('DTO JSON 中的相邻大整数经 JSON.parse 后仍不同，compareRevision 判定 -1/0/1', () => {
    // 模拟后端 `model_dump(mode="json")` 的对外 DTO：revision 是带引号的字符串
    const lowDto = JSON.parse('{"asset_id":"ast_1","revision":"9007199254740992"}') as Pick<
      AssetView,
      'revision'
    >
    const highDto = JSON.parse('{"asset_id":"ast_1","revision":"9007199254740993"}') as Pick<
      AssetView,
      'revision'
    >

    expect(lowDto.revision).toBe(BIG_LOW)
    expect(highDto.revision).toBe(BIG_HIGH)
    expect(lowDto.revision).not.toBe(highDto.revision)
    expect(compareRevision(lowDto.revision, highDto.revision)).toBe(-1)
    expect(compareRevision(highDto.revision, lowDto.revision)).toBe(1)
    expect(compareRevision(highDto.revision, highDto.revision)).toBe(0)

    // normalizeRevision 保留原串（不经过 Number，两个修订号不会塌成同一个值）
    expect(normalizeRevision(lowDto.revision)).toBe(BIG_LOW)
    expect(normalizeRevision(highDto.revision)).toBe(BIG_HIGH)
    expect(normalizeRevision(lowDto.revision)).not.toBe(normalizeRevision(highDto.revision))

    // 反例：若线格式是 JSON number，浏览器解析后两个相邻大整数相等
    const numLow = JSON.parse('{"revision":9007199254740992}') as { revision: number }
    const numHigh = JSON.parse('{"revision":9007199254740993}') as { revision: number }
    expect(numLow.revision).toBe(numHigh.revision)
  })

  it('normalizeRevision：只兼容安全非负整数 number，拒绝已丢精度的 number', () => {
    expect(normalizeRevision(1)).toBe('1')
    expect(normalizeRevision(9007199254740991)).toBe('9007199254740991')
    expect(normalizeRevision('0')).toBe('0')
    expect(normalizeRevision(UINT64_MAX)).toBe(UINT64_MAX)

    // JS 字面量 9007199254740993 实际已是 9007199254740992（超过 2^53-1）
    expect(() => normalizeRevision(9007199254740993)).toThrow(RangeError)
    expect(() => normalizeRevision(9007199254740992)).toThrow(RangeError)
    expect(() => normalizeRevision(-1)).toThrow(RangeError)
    expect(() => normalizeRevision('0123')).toThrow(RangeError)
    expect(() => normalizeRevision('-1')).toThrow(RangeError)
    expect(() => normalizeRevision('1.0')).toThrow(RangeError)
    expect(() => normalizeRevision('18446744073709551616')).toThrow(RangeError)
    expect(() => normalizeRevision(null)).toThrow(TypeError)
  })

  it('compareRevision：非法输入/负数抛错，不静默当成 0', () => {
    expect(compareRevision('1', '2')).toBe(-1)
    expect(compareRevision(1, '2')).toBe(-1)
    expect(() => compareRevision('abc', '1')).toThrow()
    expect(() => compareRevision('-1', '1')).toThrow()
    expect(() => compareRevision(9007199254740993, '1')).toThrow()
    expect(() => compareRevision('1', null)).toThrow()
  })

  it('parseRevisionOrNull：^[1-9][0-9]*$ 且不超过 uint64，非法返回 null', () => {
    expect(parseRevisionOrNull(BIG_HIGH)).toBe(BIG_HIGH)
    expect(parseRevisionOrNull(UINT64_MAX)).toBe(UINT64_MAX)
    expect(parseRevisionOrNull('1')).toBe('1')
    for (const invalid of [
      '',
      '0',
      '01',
      '-1',
      '+1',
      ' 1',
      '1 ',
      '1.0',
      '1e3',
      '18446744073709551616',
      'abc',
      null,
      undefined,
      true,
      9007199254740993,
    ]) {
      expect(parseRevisionOrNull(invalid), `应拒绝 ${String(invalid)}`).toBeNull()
    }
  })

  it('formatRevision：原样显示，不做千分位/数值格式化', () => {
    expect(formatRevision(BIG_HIGH)).toBe('9007199254740993')
    expect(formatRevision(UINT64_MAX)).toBe('18446744073709551615')
    expect(formatRevision(null)).toBe('')
    expect(formatRevision(undefined)).toBe('')
  })
})

describe('C11 消费点：表单/If-Match 原样传字符串', () => {
  it('SuggestionApply：大整数修订号原样进 target_plan_revision + confirmed=true', async () => {
    postMock.mockResolvedValue({
      suggestion_id: 'sug_1',
      status: 'accepted',
      accepted: true,
      applied: false,
      command_id: 'cmd_1',
      note: '已受理',
    })
    const wrapper = mount(SuggestionApply, {
      props: { canApply: true, presetSuggestionId: 'sug_1' },
    })

    await wrapper.find('input[placeholder="plan_..."]').setValue('plan_1')
    await wrapper.find('input[inputmode="numeric"]').setValue(BIG_HIGH)
    await wrapper.find('input[type="checkbox"]').setValue(true)
    await wrapper.findAll('button').find((b) => b.text().includes('采纳到计划'))!.trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = postMock.mock.calls[0] as [
      string,
      Record<string, unknown>,
      { idempotencyKey?: string },
    ]
    expect(path).toBe('/api/v1/insight/suggestions/sug_1/application-requests')
    expect(body).toEqual({
      target_plan_id: 'plan_1',
      target_plan_revision: '9007199254740993',
      confirmed: true,
    })
    expect(body.target_plan_revision).not.toBe(9007199254740992)
    expect(options.idempotencyKey).toBeTruthy()
    wrapper.unmount()
  })

  it('SuggestionApply：非法修订号（0/前导零/非数字）本地拦下，不发请求', async () => {
    const wrapper = mount(SuggestionApply, {
      props: { canApply: true, presetSuggestionId: 'sug_1' },
    })
    await wrapper.find('input[placeholder="plan_..."]').setValue('plan_1')
    await wrapper.find('input[type="checkbox"]').setValue(true)

    for (const bad of ['0', '01', '1.5', '9007199254740993x']) {
      await wrapper.find('input[inputmode="numeric"]').setValue(bad)
      await wrapper.findAll('button').find((b) => b.text().includes('采纳到计划'))!.trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('目标计划版本必须是 ≥ 1 的正十进制整数')
    }
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('If-Match 头原样传大整数字符串：plan PATCH 与素材库 PATCH', async () => {
    patchMock.mockResolvedValue({ plan_id: 'plan_1' })
    await updatePlan({ plan_id: 'plan_1', audience: '新人群' }, BIG_HIGH)
    expect(patchMock).toHaveBeenCalledWith(
      '/api/v1/plan/plans',
      { plan_id: 'plan_1', audience: '新人群' },
      { headers: { 'If-Match': '9007199254740993' } },
    )

    patchMock.mockResolvedValue({ library_id: 'lib_1' })
    await patchLibrary('lib_1', { description: '新说明' }, BIG_LOW)
    expect(patchMock).toHaveBeenCalledWith(
      '/api/v1/asset/libraries/lib_1',
      { description: '新说明' },
      { headers: { 'If-Match': '9007199254740992' }, idempotencyKey: true },
    )
  })

  it('镜头再生：报价绑定父 revision，相邻大整数变动判为版本已变，提交原样带 parent_edit_revision', async () => {
    const currentRevision = ref<Revision>(BIG_HIGH)
    const state = useRegenerateShot({
      editId: () => 'edit_1',
      revision: () => currentRevision.value,
    })
    state.shotId.value = 'shot_1'

    quoteMock.mockResolvedValue({
      pricing_policy_id: 'policy-shot',
      cost_points: 8,
    } as PointsQuoteView)
    await state.requestQuote()
    expect(quoteMock).toHaveBeenCalledWith(`edit_1:${BIG_HIGH}:shot_1`)
    expect(state.canSubmit.value).toBe(true)

    // 相邻大整数只差 1：若用 Number 比较会误判相等并放行旧报价
    currentRevision.value = BIG_LOW
    expect(state.canSubmit.value).toBe(false)
    expect(state.submitBlockedReason.value).toContain('父版本在报价后已变化')

    currentRevision.value = BIG_HIGH
    regenMock.mockResolvedValue({ edit_id: 'edit_1', status: 'accepted' } as EditRunAccepted)
    await state.submit()
    expect(regenMock).toHaveBeenCalledTimes(1)
    const [, body] = regenMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(body.parent_edit_revision).toBe('9007199254740993')
    expect(body.shot_id).toBe('shot_1')
  })
})

describe('C11 静态护栏', () => {
  const SRC = join(__dirname, '..', '..', 'src')

  function walk(dir: string): string[] {
    const out: string[] = []
    for (const name of readdirSync(dir)) {
      const full = join(dir, name)
      if (statSync(full).isDirectory()) {
        out.push(...walk(full))
      } else if (name.endsWith('.ts') || name.endsWith('.vue')) {
        out.push(full)
      }
    }
    return out
  }

  it('types.ts 不再有 revision/*_revision 的 number 声明，且定义了 Revision = string', () => {
    const typesSource = readFileSync(join(SRC, 'shared', 'api', 'types.ts'), 'utf8')
    expect(typesSource).toMatch(/export type Revision = string/)
    const numberRevisionDecls = typesSource.match(/^\s*[a-z_]*revision\??:\s*number\b/gim)
    expect(numberRevisionDecls, `不应再有 number revision 声明：${String(numberRevisionDecls)}`).toBeNull()
    // 泛化检查：任何 revision 结尾字段不得再带 number（含 `string | number`）
    const anyNumber = typesSource.match(/^\s*[a-z_]*revision\??:[^;\n]*\bnumber\b/gim)
    expect(anyNumber, `revision 字段不应允许 number：${String(anyNumber)}`).toBeNull()
  })

  it('源码不再 Number()/parseInt() 修订号（防精度丢失回归）', () => {
    const offenders: string[] = []
    for (const file of walk(SRC)) {
      const text = readFileSync(file, 'utf8')
      text.split('\n').forEach((line, index) => {
        const trimmed = line.trim()
        if (trimmed.startsWith('*') || trimmed.startsWith('//')) return
        if (/\b(?:Number|parseInt|parseFloat)\s*\(\s*[^)\n]*revision[^)\n]*\)/i.test(line)) {
          offenders.push(`${relative(SRC, file).split(sep).join('/')}:${index + 1}: ${trimmed}`)
        }
      })
    }
    expect(offenders).toEqual([])
  })
})
