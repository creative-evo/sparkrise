/**
 * 生成页三个原生 `<dialog open>` 的定位/遮罩样式护栏（47 §449 缺陷 1）。
 *
 * 三个弹窗（批量变体 / 脚本规划 / 文生视频）只写 `<dialog open>`，
 * 原生 dialog 没调 `showModal()` 时按文档流渲染，会被左侧 `.rail`（z-index:40）
 * 盖住、按钮点不到。修复是在 `components.css` 给 `.sr-generate dialog[open]`
 * 补居中定位与遮罩；这里锁住这些规则，防止样式被删回去。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(
  resolve(__dirname, '../../src/app/styles/components.css'),
  'utf-8',
)

describe('生成页 dialog 定位样式', () => {
  it('dialog[open] 固定定位并在 rail(z-index:40) 之上', () => {
    const start = css.indexOf('.sr-generate dialog[open] {')
    expect(start).toBeGreaterThan(-1)
    const block = css.slice(start, css.indexOf('}', start))
    expect(block).toMatch(/position:\s*fixed/)
    expect(block).toMatch(/z-index:\s*([4-9]\d|\d{3,})/)
  })

  it('有遮罩 backdrop 与可滚动上限', () => {
    expect(css).toContain('.sr-generate dialog[open]::backdrop')
    const start = css.indexOf('.sr-generate dialog[open] {')
    const block = css.slice(start, css.indexOf('}', start))
    expect(block).toMatch(/max-height:\s*calc\(100vh/)
    expect(block).toMatch(/overflow:\s*auto/)
  })

  it('弹窗内表单/门禁/结果区有样式（不再裸奔）', () => {
    expect(css).toContain('.sr-generate dialog[open] .form')
    expect(css).toContain('.sr-generate dialog[open] .gate')
    expect(css).toContain('.sr-generate dialog[open] .result')
  })
})
