/**
 * ⚠️ 已被 `features/edit-version/timeline.ts` 取代（`/edit` 整页重做时换成严格模型）。
 *
 * 保留原因：`/edit` 之外的调用点（`features/regenerate-shot`）仍经
 * `edit-timeline/api.ts` 的转出使用请求层；本文件的「宽容解析」在重做后不再被
 * 任何页面引用——写入侧必须走 `edit-version/timeline.ts` 的 `parseTimeline()`，
 * 否则又一次把无法校验的形状塞进 `tracks`。请勿在新代码里引用本文件。
 */
/**
 * 时间轴解析 / 校验 / 差异摘要。
 *
 * ## 为什么是「宽容解析」而不是强类型 schema
 *
 * 后端 `edits.py` 的 `tracks` 是 `list[Any]`——只由 DDL 要求「版本化 JSON
 * schema 验证」，没有可读的字段白名单。前端若按某一版假设强解，后端一改键
 * 名就会整页读不出内容（而数据本身没坏）。所以这里：
 *
 * 1. **读**：只认少量键，并且带别名（`start`/`start_seconds`/`start_s`…），
 *    找不到就给 0 并保留原始对象；
 * 2. **写**：只改回「值原本来自哪个键」，别的字段一个都不动。
 *
 * 这样即使将来后端升级 schema，未知字段也会被原样 PATCH 回去，不会因为
 * 「前端不认识」而悄悄丢数据。
 */

export interface TimelineClipView {
  trackIndex: number
  clipIndex: number
  clipId: string
  startSeconds: number
  durationSeconds: number
  label: string
  shotId: string | null
  assetId: string | null
  /** 值原本所在的键名：写回时改同一个键，不新增别名键。 */
  startKey: string
  durationKey: string
}

export interface TimelineTrackView {
  trackIndex: number
  trackId: string
  kind: string
  clips: TimelineClipView[]
  /** 该轨道最后一个片段的结束秒数（用于轨道自身的宽度）。 */
  endSeconds: number
}

const START_KEYS = ['start_seconds', 'start', 'start_s', 'begin_seconds', 'begin']
const DURATION_KEYS = [
  'duration_seconds',
  'duration',
  'duration_s',
  'length_seconds',
  'length',
]
const CLIP_LIST_KEYS = ['clips', 'items', 'blocks']
const CLIP_ID_KEYS = ['clip_id', 'id']
const TRACK_ID_KEYS = ['track_id', 'id']
const TRACK_KIND_KEYS = ['kind', 'type', 'track_type', 'category']
const SHOT_KEYS = ['shot_id', 'shotId']
const ASSET_KEYS = ['asset_id', 'assetId', 'source_asset_id']
const LABEL_KEYS = ['label', 'name', 'title', 'text']

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function pickNumber(
  record: Record<string, unknown>,
  keys: readonly string[],
): { value: number; key: string } | null {
  for (const key of keys) {
    const raw = record[key]
    const num = typeof raw === 'string' ? Number(raw) : raw
    if (typeof num === 'number' && Number.isFinite(num)) {
      return { value: num, key }
    }
  }
  return null
}

function pickString(
  record: Record<string, unknown>,
  keys: readonly string[],
): string | null {
  for (const key of keys) {
    const raw = record[key]
    if (typeof raw === 'string' && raw.trim()) {
      return raw.trim()
    }
  }
  return null
}

function clipListOf(record: Record<string, unknown>): unknown[] {
  for (const key of CLIP_LIST_KEYS) {
    const raw = record[key]
    if (Array.isArray(raw)) {
      return raw
    }
  }
  return []
}

/** `tracks` 是 `unknown[]`：逐层挑出认识的键，其余保持原样。 */
export function buildTimeline(tracks: readonly unknown[]): TimelineTrackView[] {
  return tracks.map((rawTrack, trackIndex) => {
    const track = asRecord(rawTrack) ?? {}
    const clips = clipListOf(track).map((rawClip, clipIndex) => {
      const clip = asRecord(rawClip) ?? {}
      const start = pickNumber(clip, START_KEYS)
      const duration = pickNumber(clip, DURATION_KEYS)
      const assetId = pickString(clip, ASSET_KEYS)
      return {
        trackIndex,
        clipIndex,
        clipId: pickString(clip, CLIP_ID_KEYS) ?? `#${trackIndex + 1}-${clipIndex + 1}`,
        startSeconds: start?.value ?? 0,
        durationSeconds: duration?.value ?? 0,
        label: pickString(clip, LABEL_KEYS) ?? '',
        shotId: pickString(clip, SHOT_KEYS),
        assetId,
        startKey: start?.key ?? 'start_seconds',
        durationKey: duration?.key ?? 'duration_seconds',
      } satisfies TimelineClipView
    })
    const endSeconds = clips.reduce(
      (max, clip) => Math.max(max, clip.startSeconds + clip.durationSeconds),
      0,
    )
    return {
      trackIndex,
      trackId: pickString(track, TRACK_ID_KEYS) ?? `track-${trackIndex + 1}`,
      kind: pickString(track, TRACK_KIND_KEYS) ?? 'video',
      clips,
      endSeconds,
    } satisfies TimelineTrackView
  })
}

export interface TimelineStats {
  trackCount: number
  clipCount: number
  durationSeconds: number
}

export function timelineStats(tracks: readonly unknown[]): TimelineStats {
  const view = buildTimeline(tracks)
  return {
    trackCount: view.length,
    clipCount: view.reduce((sum, track) => sum + track.clips.length, 0),
    durationSeconds: view.reduce((max, track) => Math.max(max, track.endSeconds), 0),
  }
}

/**
 * 保存前校验（`23` §6：时长/裁剪/轨道引用，后端复核）。
 *
 * 后端对这个 JSON 只做「能存」的判断，不会替用户发现「两个片段叠在
 * 同一秒」——那会在渲染时才炸，且用户已经确认过了。所以这里先拦。
 */
export function validateTimeline(tracks: readonly unknown[]): string[] {
  const errors: string[] = []
  buildTimeline(tracks).forEach((track) => {
    const seen = new Set<string>()
    track.clips.forEach((clip, index) => {
      const where = `轨道 ${track.trackIndex + 1}（${track.trackId}）第 ${index + 1} 个片段`
      if (!Number.isFinite(clip.durationSeconds) || clip.durationSeconds <= 0) {
        errors.push(`${where}时长必须大于 0 秒`)
      }
      if (!Number.isFinite(clip.startSeconds) || clip.startSeconds < 0) {
        errors.push(`${where}起点不能为负`)
      }
      if (seen.has(clip.clipId)) {
        errors.push(`${where}片段 ID 重复：${clip.clipId}`)
      }
      seen.add(clip.clipId)

      const clipRecord =
        asRecord(clipListOf(asRecord(tracks[track.trackIndex]) ?? {})[clip.clipIndex]) ?? {}
      // 「轨道引用」：声明了素材键但值为空 = 引用了不存在的素材
      if ('asset_id' in clipRecord && !clip.assetId) {
        errors.push(`${where}声明的素材引用为空（${clip.clipId}）`)
      }
    })

    const ordered = [...track.clips].sort((a, b) => a.startSeconds - b.startSeconds)
    for (let i = 1; i < ordered.length; i += 1) {
      const prev = ordered[i - 1] as TimelineClipView
      const cur = ordered[i] as TimelineClipView
      const prevEnd = prev.startSeconds + prev.durationSeconds
      if (cur.startSeconds < prevEnd - 1e-6) {
        errors.push(
          `轨道 ${track.trackIndex + 1} 内片段「${prev.clipId}」与「${cur.clipId}」时间重叠` +
            `（${formatSeconds(cur.startSeconds)} < ${formatSeconds(prevEnd)}）`,
        )
      }
    }
  })
  return errors
}

/** 修改一个片段的起止时间：只动它原本的键，其余字段原样保留。 */
export function withClipTiming(
  tracks: readonly unknown[],
  target: { trackIndex: number; clipIndex: number },
  startSeconds: number,
  durationSeconds: number,
): unknown[] {
  const next = tracks.map((track, trackIndex) => {
    const record = asRecord(track)
    if (!record || trackIndex !== target.trackIndex) {
      return track
    }
    const listKey = CLIP_LIST_KEYS.find((key) => Array.isArray(record[key])) ?? 'clips'
    const clips = (record[listKey] as unknown[]).map((clip, clipIndex) => {
      if (clipIndex !== target.clipIndex) {
        return clip
      }
      const view = buildTimeline([track])[0]?.clips[clipIndex]
      const clipRecord = asRecord(clip) ?? {}
      return {
        ...clipRecord,
        [view?.startKey ?? 'start_seconds']: startSeconds,
        [view?.durationKey ?? 'duration_seconds']: durationSeconds,
      }
    })
    return { ...record, [listKey]: clips }
  })
  return next
}

export function findClip(
  tracks: readonly unknown[],
  target: { trackIndex: number; clipIndex: number } | null,
): TimelineClipView | null {
  if (!target) {
    return null
  }
  return (
    buildTimeline(tracks)[target.trackIndex]?.clips[target.clipIndex] ?? null
  )
}

export function formatSeconds(value: number): string {
  if (!Number.isFinite(value)) {
    return '—'
  }
  return `${Math.round(value * 100) / 100}s`
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return '—'
  }
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString('zh-CN', { hour12: false })
}

/**
 * 409 冲突时的「对比」：只说**看得懂的差异**，不给用户看 JSON diff。
 * 覆盖不到的情况（值改了但键相同）也明确说「仅 revision 变化」而不是装作没差异。
 */
export function describeTimelineDiff(
  localTracks: readonly unknown[],
  localSubtitles: number,
  localStyleKeys: number,
  serverStats: TimelineStats,
  serverSubtitles: number,
  serverStyleKeys: number,
): string[] {
  const local = timelineStats(localTracks)
  const diff: string[] = []
  if (local.trackCount !== serverStats.trackCount) {
    diff.push(`轨道数：本地 ${local.trackCount} → 服务端 ${serverStats.trackCount}`)
  }
  if (local.clipCount !== serverStats.clipCount) {
    diff.push(`片段数：本地 ${local.clipCount} → 服务端 ${serverStats.clipCount}`)
  }
  if (Math.abs(local.durationSeconds - serverStats.durationSeconds) > 1e-6) {
    diff.push(
      `总时长：本地 ${formatSeconds(local.durationSeconds)} → 服务端 ${formatSeconds(serverStats.durationSeconds)}`,
    )
  }
  if (localSubtitles !== serverSubtitles) {
    diff.push(`字幕条数：本地 ${localSubtitles} → 服务端 ${serverSubtitles}`)
  }
  if (localStyleKeys !== serverStyleKeys) {
    diff.push(`样式字段数：本地 ${localStyleKeys} → 服务端 ${serverStyleKeys}`)
  }
  return diff.length > 0 ? diff : ['本地草稿与服务端结构一致（可能只是 revision/更新时间变化）']
}

/**
 * 深拷贝轨道（编辑草稿与基线必须互不影响）。
 *
 * 用 JSON 而不是 `structuredClone`：`tracks` 来自 JSON 列，本身只含 JSON 值；
 * 而且响应对象在 Vue 里可能是 Proxy，`structuredClone` 对 Proxy 直接抛
 * DataCloneError（实测）。JSON 往返在这里既正确又不会踩到这个坑。
 */
export function cloneTracks(tracks: readonly unknown[]): unknown[] {
  return JSON.parse(JSON.stringify(tracks)) as unknown[]
}
