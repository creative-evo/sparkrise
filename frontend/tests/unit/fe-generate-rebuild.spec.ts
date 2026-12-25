/**
 * 生成页纯逻辑（`features/generation/rules.ts`）的契约级单测。
 *
 * 只钉四类「错一次后果重」的事：
 * 1. **枚举不能漏英文**：后端状态是裸 `str`，页面靠这里中文化。
 * 2. **进度不能造数**：没有快照就是 0 / 等待提交，绝不按时间估算。
 * 3. **模式映射**：UI 两档 → 后端 `script_to_video` / `mixed`。
 * 4. **不把「无 BGM」当曲目提交**，以及 `quote` 只带三个白名单键。
 */

import { describe, expect, it } from 'vitest'

import type { AssetView, ContentItemView, RunSnapshot } from '@/shared/api/types'
import {
  RATIO_OPTIONS,
  apiModeFor,
  apiModeLabel,
  assetChipLabel,
  auditStatusLabel,
  bgmPayload,
  billingOperationLabel,
  buildGenerationRequest,
  confirmedOnly,
  formatTaskTime,
  generationProgress,
  hasRealArtifact,
  pickMixAssets,
  scriptExcerpt,
  taskStatusLabel,
} from '@/features/generation/rules'

function asset(overrides: Partial<AssetView> & Pick<AssetView, 'asset_id' | 'asset_type'>): AssetView {
  return {
    library_id: 'lib-1',
    business_node_id: 'node-1',
    category_id: null,
    file_key: `assets/${overrides.asset_id}.png`,
    sha256_hex: 'a'.repeat(64),
    size_bytes: 1024,
    duration_sec: 0,
    status: 'active',
    version: 1,
    uploader: 'acct-1',
    rights_status: 'cleared',
    tags: [],
    ai_tags: [],
    license: null,
    auth_expire: null,
    channels: [],
    commercial: true,
    angles_3d: [],
    project_tags: [],
    degraded: false,
    error_code: null,
    current_version_id: null,
    revision: '1',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    ...overrides,
  }
}

function content(overrides: Partial<ContentItemView> & Pick<ContentItemView, 'content_id' | 'status'>): ContentItemView {
  return {
    plan_id: 'plan-1',
    schedule_date: '2026-12-18',
    content_type: 'video',
    title: '条目',
    current_script_revision_id: 'scr-1',
    confirmed_script_revision_id: 'scr-1',
    requires_reconfirmation: false,
    revision: '1',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

function snapshot(overrides: Partial<RunSnapshot>): RunSnapshot {
  return {
    owner_service: 'production',
    run_id: 'run-1',
    status: 'running',
    run_type: 'production.generate',
    stage: null,
    progress: 0,
    last_event_seq: 0,
    revision: '1',
    error_code: null,
    terminal: false,
    created_at: null,
    updated_at: null,
    ...overrides,
  }
}

describe('枚举中文化：界面上不出现英文原始枚举', () => {
  it('任务 / 审核 / 账单 / 模式都有中文，未知值不回显原值', () => {
    expect(taskStatusLabel('generating')).toBe('生成中')
    expect(taskStatusLabel('ready')).toBe('生成完成')
    expect(taskStatusLabel('failed')).toBe('生成失败')
    expect(taskStatusLabel('weird_new_status')).toBe('未识别状态')

    expect(auditStatusLabel('pending')).toBe('审核中')
    expect(auditStatusLabel('approved')).toBe('审核通过')
    expect(billingOperationLabel('reserve')).toBe('冻结点数')
    expect(apiModeLabel('mixed')).toBe('AI + 实拍混剪')
    expect(apiModeLabel('script_to_video')).toBe('纯 AI 全生成')
    expect(apiModeLabel('image_to_video')).toBe('图生视频')
    expect(apiModeLabel('unknown_mode')).toBe('未识别状态')
  })

  it('UI 两档模式映射到后端白名单值', () => {
    expect(apiModeFor('pure')).toBe('script_to_video')
    expect(apiModeFor('mix')).toBe('mixed')
  })
})

describe('进度：只取真实值，不造数', () => {
  it('没有快照也没有任务行 → 0% / 等待提交', () => {
    expect(generationProgress(null)).toEqual({ percent: 0, label: '等待提交', stageIndex: 0 })
  })

  it('running 时百分比原样取快照，阶段按 stage 分档', () => {
    const running = generationProgress(snapshot({ status: 'running', progress: 37 }))
    expect(running.percent).toBe(37)
    expect(running.stageIndex).toBe(2)

    const subtitle = generationProgress(snapshot({ status: 'running', progress: 72, stage: 'subtitles' }))
    expect(subtitle.percent).toBe(72)
    expect(subtitle.stageIndex).toBe(3)
    expect(subtitle.label).toContain('字幕合成')
  })

  it('越界与 NaN 一律钳位，不产生假进度', () => {
    expect(generationProgress(snapshot({ progress: 130 })).percent).toBe(100)
    expect(generationProgress(snapshot({ progress: -5 })).percent).toBe(0)
    expect(generationProgress(snapshot({ progress: Number.NaN })).percent).toBe(0)
  })

  it('刷新后没有 run 快照时，沿用任务行里的 progress / status', () => {
    const restored = generationProgress(null, 15, 'generating')
    expect(restored.percent).toBe(15)
    expect(restored.label).toBe('模型生成中')
    expect(generationProgress(null, 100, 'ready').label).toBe('生成完成')
    expect(generationProgress(null, 0, 'failed').label).toBe('生成失败')
  })

  it('只有 ready + artifact_id 才算真实产物', () => {
    expect(hasRealArtifact({ status: 'ready', artifact_id: 'art-1' } as never)).toBe(true)
    expect(hasRealArtifact({ status: 'ready', artifact_id: null } as never)).toBe(false)
    expect(hasRealArtifact({ status: 'generating', artifact_id: 'art-1' } as never)).toBe(false)
    expect(hasRealArtifact(null)).toBe(false)
  })
})

describe('条目与素材筛选', () => {
  it('只留已确认条目，去重并按排期升序', () => {
    const list = [
      content({ content_id: 'c2', status: 'confirmed', schedule_date: '2026-12-20' }),
      content({ content_id: 'c1', status: 'draft', schedule_date: '2026-12-01' }),
      content({ content_id: 'c3', status: 'confirmed', schedule_date: '2026-12-08' }),
      content({ content_id: 'c2', status: 'confirmed', schedule_date: '2026-12-20' }),
    ]
    expect(confirmedOnly(list).map((item) => item.content_id)).toEqual(['c3', 'c2'])
  })

  it('混剪只要图片 / 视频，最多 4 个', () => {
    const assets = [
      asset({ asset_id: 'a1', asset_type: 'image' }),
      asset({ asset_id: 'a2', asset_type: 'audio' }),
      asset({ asset_id: 'a3', asset_type: 'video' }),
      asset({ asset_id: 'a4', asset_type: 'image' }),
      asset({ asset_id: 'a5', asset_type: 'image' }),
      asset({ asset_id: 'a6', asset_type: 'video' }),
    ]
    expect(pickMixAssets(assets).map((item) => item.asset_id)).toEqual(['a1', 'a3', 'a4', 'a5'])
  })

  it('素材名不把内容指纹当文件名', () => {
    expect(assetChipLabel(asset({ asset_id: 'a1', asset_type: 'image', file_key: 'assets/t/2026/12/产品主图.png' }))).toBe(
      '产品主图.png',
    )
    expect(
      assetChipLabel(
        asset({
          asset_id: 'a2',
          asset_type: 'video',
          file_key: 'assets/t/2026/12/0123456789abcdef0123',
          tags: ['短视频'],
        }),
      ),
    ).toBe('视频素材 · 短视频')
  })

  it('脚本摘要按 40 字截断、换行换成空格', () => {
    expect(scriptExcerpt('第一行\n第二行')).toBe('第一行 第二行')
    const long = '一'.repeat(60)
    expect(scriptExcerpt(long)).toHaveLength(41) // 40 字 + 省略号
  })
})

describe('请求体：金额与报价键都被固定在白名单内', () => {
  const input = {
    contentId: 'cnt-1',
    scriptRevisionId: 'scr-2',
    uiMode: 'mix' as const,
    ratio: '3:4',
    voice: '自然女声',
    bgm: '无 BGM',
    targetDuration: 15,
    materialPreference: 'ai_first',
    assetIds: ['a1'],
    assets: [asset({ asset_id: 'a1', asset_type: 'image' })],
  }
  const quote = { pricing_policy_id: 'pol-1', quoted_points: 140, quote_id: 'quo-1' }

  it('模式 / 画幅 / 时长原样进请求，报价只带三个白名单键', () => {
    const body = buildGenerationRequest(input, quote)
    expect(body.mode).toBe('mixed')
    expect(body.ratio).toBe('3:4')
    expect(body.target_duration).toBe(15)
    expect(body.script_revision_id).toBe('scr-2')
    expect(body.quote).toEqual({ pricing_policy_id: 'pol-1', quoted_points: 140, quote_id: 'quo-1' })
    expect(body.asset_refs?.[0]).toMatchObject({ asset_id: 'a1', rights_status: 'cleared' })
  })

  it('「无 BGM」不当作曲目提交', () => {
    expect(buildGenerationRequest(input, quote).bgm).toBeNull()
    expect(bgmPayload('轻快氛围')).toBe('轻快氛围')
  })

  it('四个画幅都是后端白名单内的值', () => {
    expect([...RATIO_OPTIONS]).toEqual(['9:16', '3:4', '16:9', '1:1'])
  })

  it('时间列当天只显示时分，跨天带月日', () => {
    const now = new Date(2026, 11, 13, 10, 0, 0)
    expect(formatTaskTime('2026-12-13T09:05:00', now)).toBe('09:05')
    expect(formatTaskTime('2026-12-11T21:07:00', now)).toBe('12-11 21:07')
    expect(formatTaskTime(null)).toBe('—')
  })
})
