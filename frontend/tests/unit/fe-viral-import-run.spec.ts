/**
 * `VR-01` 导入受理改成 202 严格 `RunAccepted` 后的前端纯逻辑单测。
 *
 * 钉住三件容易回退的事：
 * 1. 首响应没有 `viral_id`（`31` §4/§27）——类型与状态文案都不依赖它；
 * 2. 请求体按 `31:155` 带 `model_version_id` / `quote`，`file` 走 `source_object_id`；
 * 3. run 状态映射中文：受理 / 拆解中 / 完成 / 失败 / 需补文案（`E7001`）。
 */

import { describe, expect, it } from 'vitest'

import {
  VIRAL_IMPORT_MODEL_VERSION_ID,
  buildImportRequest,
  emptyImportDraft,
  viralImportQuote,
} from '@/features/import-viral/viralImport'
import { importRunStatusLabel } from '@/features/viral/rules'

describe('VR-01 请求体（31:155）', () => {
  it('url：import_type=url，带必填 model_version_id / quote', () => {
    const body = buildImportRequest({
      ...emptyImportDraft(),
      mode: 'url',
      sourceUrl: 'https://www.douyin.com/video/7300000000000000000',
      businessNodeId: 'node_1',
      rightsBasis: 'self_owned',
      rightsConfirmed: true,
      rewritePermitted: true,
    })
    expect(body.import_type).toBe('url')
    expect(body.source_url).toBe('https://www.douyin.com/video/7300000000000000000')
    expect(body.model_version_id).toBe(VIRAL_IMPORT_MODEL_VERSION_ID)
    expect(body.quote).toEqual(viralImportQuote())
    expect(body.quote).toMatchObject({ action: 'viral.import', cost_points: 0 })
    expect(body.business_node_id).toBe('node_1')
    expect(body.compliance_confirmed).toBe(true)
  })

  it('text：import_type=text，走 source_text', () => {
    const body = buildImportRequest({
      ...emptyImportDraft(),
      mode: 'text',
      sourceText: '开场三秒抛出反常识结论。',
      businessNodeId: 'node_1',
    })
    expect(body.import_type).toBe('text')
    expect(body.source_text).toBe('开场三秒抛出反常识结论。')
    expect(body.source_url).toBeUndefined()
  })

  it('file：import_type=file，走 source_object_id（不再伪装成 text）', () => {
    const body = buildImportRequest({
      ...emptyImportDraft(),
      mode: 'file',
      sourceObjectId: 'obj_viral_1',
      fileName: 'viral.mp4',
      businessNodeId: 'node_1',
    })
    expect(body.import_type).toBe('file')
    expect(body.source_object_id).toBe('obj_viral_1')
    expect(body.source_key).toBe('viral.mp4')
    expect(body.source_text).toBeUndefined()
  })
})

describe('分析 run 状态中文（不外露英文枚举）', () => {
  it('受理 / 拆解中 / 完成', () => {
    expect(importRunStatusLabel('queued', false)).toBe('已受理，等待拆解')
    expect(importRunStatusLabel('running', false)).toBe('结构拆解中')
    expect(importRunStatusLabel('succeeded', true)).toBe('结构拆解完成')
  })

  it('E7001 → 需补文案；其它失败 → 结构拆解失败', () => {
    expect(importRunStatusLabel('failed', true, 'E7001')).toBe('需补充文案或改用文本导入')
    expect(importRunStatusLabel('failed', true, 'E1002')).toBe('结构拆解失败')
    expect(importRunStatusLabel('dead', true)).toBe('结构拆解失败')
  })

  it('任何状态都不原样回吐英文枚举', () => {
    for (const raw of ['queued', 'running', 'succeeded', 'failed', 'dead', 'cancelled']) {
      const label = importRunStatusLabel(raw, true, null)
      expect(label).not.toBe(raw)
    }
  })
})
