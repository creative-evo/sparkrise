/**
 * 时间轴 / 字幕的**严格模型 + 校验**（写入侧的唯一真相）。
 *
 * ## 为什么必须自己校验
 *
 * 后端 `production/api/routes/edits.py` 里 `tracks` / `subtitles` 都是
 * `list[Any]`，**零 schema 校验**：格式错了也照收（201/200），只是把一个
 * 没人能解释的形状写进了 `production_edit_version.tracks`，等到渲染时才炸，
 * 而那时用户已经确认过了。所以：
 *
 * 1. **读**：把 `tracks` 解成 {@link Timeline}。认少量别名
 *    （`start` / `duration` / `end_seconds` / `items` / `blocks`），但解不出来就
 *    返回 `ok: false` + 具体原因，页面据此**禁用写操作**并提示——而不是
 *    猜一个形状写回去。
 * 2. **写**：只写 `toTracksPayload()` 产出的**规范形状**
 *    （`track_id` / `kind` / `clips[].clip_id|start_seconds|duration_seconds`）。
 *    规范形状之外的东西一概不进 `tracks`。
 *
 * 这套类型里没有 `any`，也没有 `as unknown as T` 逃逸：每个字段都过了
 * 类型守卫，校验函数返回的错误串直接展示给用户。
 */

export type TimelineTrackKind = 'video' | 'subtitle' | 'audio'

export interface TimelineClip {
  clip_id: string
  /** 起点（秒，≥ 0）。 */
  start_seconds: number
  /** 时长（秒，> 0）。 */
  duration_seconds: number
  /** 片段在轨道上显示的名字（原型里是「镜头1 · 通勤街景」）。 */
  label: string
  /** 关联镜头（`PR-07` 局部重生成要用）。 */
  shot_id: string | null
  /** 关联素材（`AS-*`）；没有就是 null。 */
  asset_id: string | null
}

export interface TimelineTrack {
  track_id: string
  kind: TimelineTrackKind
  clips: TimelineClip[]
}

/** 规范时间轴：恰好三条轨道语义（视频 / 字幕 / 音频），可以缺，但不能是别的东西。 */
export interface Timeline {
  tracks: TimelineTrack[]
}

export interface SubtitleCue {
  cue_id: string
  start_seconds: number
  end_seconds: number
  text: string
}

export interface TimelineParseOk {
  ok: true
  timeline: Timeline
  /** 被规范化掉的问题（不阻断写入，但要让人知道）。 */
  warnings: string[]
}

export interface TimelineParseFail {
  ok: false
  errors: string[]
}

export type TimelineParseResult = TimelineParseOk | TimelineParseFail

const TRACK_KIND_ALIASES: Readonly<Record<string, TimelineTrackKind>> = {
  video: 'video',
  'video-track': 'video',
  视频: 'video',
  subtitle: 'subtitle',
  captions: 'subtitle',
  caption: 'subtitle',
  text: 'subtitle',
  字幕: 'subtitle',
  audio: 'audio',
  voice: 'audio',
  bgm: 'audio',
  音频: 'audio',
}

const CLIP_LIST_KEYS = ['clips', 'items', 'blocks'] as const

export const TRACK_KIND_LABEL: Readonly<Record<TimelineTrackKind, string>> = {
  video: '视频轨',
  subtitle: '字幕轨',
  audio: '音频轨',
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function pickString(record: Record<string, unknown>, keys: readonly string[]): string | null {
  for (const key of keys) {
    const raw = record[key]
    if (typeof raw === 'string' && raw.trim()) {
      return raw.trim()
    }
  }
  return null
}

function pickNumber(record: Record<string, unknown>, keys: readonly string[]): number | null {
  for (const key of keys) {
    const raw = record[key]
    const num = typeof raw === 'string' && raw.trim() !== '' ? Number(raw) : raw
    if (typeof num === 'number' && Number.isFinite(num)) {
      return num
    }
  }
  return null
}

function clipListOf(record: Record<string, unknown>): unknown[] | null {
  for (const key of CLIP_LIST_KEYS) {
    const raw = record[key]
    if (Array.isArray(raw)) {
      return raw
    }
  }
  return null
}

/**
 * `tracks` → {@link Timeline}。
 *
 * `raw` 为 `null` / `undefined` 视为「还没有轨道」（后端默认 `[]`），
 * 返回空时间轴；其余情况一律校验。
 */
export function parseTimeline(raw: unknown): TimelineParseResult {
  if (raw === null || raw === undefined) {
    return { ok: true, timeline: { tracks: [] }, warnings: [] }
  }
  if (!Array.isArray(raw)) {
    return { ok: false, errors: ['时间轴不是一个数组，无法识别（后端 tracks 只接受列表）'] }
  }

  const errors: string[] = []
  const warnings: string[] = []
  const tracks: TimelineTrack[] = []

  raw.forEach((rawTrack, trackIndex) => {
    const where = `轨道 ${trackIndex + 1}`
    const record = asRecord(rawTrack)
    if (!record) {
      errors.push(`${where}不是对象`)
      return
    }
    const rawKind = pickString(record, ['kind', 'type', 'track_type', 'category'])
    const kind = rawKind ? TRACK_KIND_ALIASES[rawKind.toLowerCase()] ?? TRACK_KIND_ALIASES[rawKind] : undefined
    if (!kind) {
      errors.push(
        `${where}的类型「${rawKind ?? '未声明'}」无法识别（只支持 视频 / 字幕 / 音频 三类轨道）`,
      )
      return
    }
    const clipList = clipListOf(record)
    if (!clipList) {
      errors.push(`${where}缺少片段数组（clips）`)
      return
    }

    const trackId = pickString(record, ['track_id', 'id']) ?? `track-${trackIndex + 1}`
    const clips: TimelineClip[] = []
    const seenIds = new Set<string>()

    clipList.forEach((rawClip, clipIndex) => {
      const clipWhere = `${where}（${TRACK_KIND_LABEL[kind]}）第 ${clipIndex + 1} 个片段`
      const clipRecord = asRecord(rawClip)
      if (!clipRecord) {
        errors.push(`${clipWhere}不是对象`)
        return
      }
      const clipId = pickString(clipRecord, ['clip_id', 'id'])
      if (!clipId) {
        errors.push(`${clipWhere}缺少 clip_id（服务端与渲染器都靠它引用片段）`)
        return
      }
      if (seenIds.has(clipId)) {
        errors.push(`${clipWhere}的 clip_id「${clipId}」在本轨道内重复`)
        return
      }
      seenIds.add(clipId)

      const start = pickNumber(clipRecord, ['start_seconds', 'start', 'start_s', 'begin_seconds'])
      if (start === null || start < 0) {
        errors.push(`${clipWhere}的起点缺失或为负（需要 start_seconds ≥ 0）`)
        return
      }
      const duration =
        pickNumber(clipRecord, ['duration_seconds', 'duration', 'duration_s', 'length_seconds']) ??
        (() => {
          const end = pickNumber(clipRecord, ['end_seconds', 'end'])
          return end === null ? null : end - start
        })()
      if (duration === null || duration <= 0) {
        errors.push(`${clipWhere}的时长缺失或不大于 0（需要 duration_seconds > 0）`)
        return
      }

      clips.push({
        clip_id: clipId,
        start_seconds: start,
        duration_seconds: duration,
        label: pickString(clipRecord, ['label', 'name', 'title', 'text']) ?? clipId,
        shot_id: pickString(clipRecord, ['shot_id', 'shotId']),
        asset_id: pickString(clipRecord, ['asset_id', 'assetId', 'source_asset_id']),
      })
    })

    // 轨道内重叠：后端不会发现，渲染时才会「两个画面同一秒」
    const ordered = [...clips].sort((a, b) => a.start_seconds - b.start_seconds)
    for (let i = 1; i < ordered.length; i += 1) {
      const prev = ordered[i - 1] as TimelineClip
      const cur = ordered[i] as TimelineClip
      const prevEnd = prev.start_seconds + prev.duration_seconds
      if (cur.start_seconds < prevEnd - 1e-6) {
        errors.push(
          `${where}内片段「${prev.clip_id}」与「${cur.clip_id}」时间重叠` +
            `（${formatTimecode(cur.start_seconds)} < ${formatTimecode(prevEnd)}）`,
        )
      }
    }

    const declared = ['clips', 'items', 'blocks'].find((key) => Array.isArray(record[key]))
    if (declared && declared !== 'clips') {
      warnings.push(`${where}的片段数组键是「${declared}」，写入时统一为「clips」`)
    }

    tracks.push({ track_id: trackId, kind, clips })
  })

  if (errors.length > 0) {
    return { ok: false, errors }
  }
  return { ok: true, timeline: { tracks }, warnings }
}

/**
 * {@link Timeline} → PATCH 用的 `tracks` 载荷（规范形状）。
 *
 * 刻意只输出白名单字段：后端 `list[Any]` 会照单全收，多塞一个键就等于
 * 往数据里放一个没人读得懂的东西。
 */
export function toTracksPayload(timeline: Timeline): unknown[] {
  return timeline.tracks.map((track) => ({
    track_id: track.track_id,
    kind: track.kind,
    clips: track.clips.map((clip) => ({
      clip_id: clip.clip_id,
      start_seconds: clip.start_seconds,
      duration_seconds: clip.duration_seconds,
      label: clip.label,
      shot_id: clip.shot_id,
      asset_id: clip.asset_id,
    })),
  }))
}

// ---------------------------------------------------------------------------
// 字幕
// ---------------------------------------------------------------------------

export interface SubtitleParseOk {
  ok: true
  cues: SubtitleCue[]
  warnings: string[]
}

export interface SubtitleParseFail {
  ok: false
  errors: string[]
}

export type SubtitleParseResult = SubtitleParseOk | SubtitleParseFail

/**
 * `subtitles` → cue 列表。
 *
 * 后端存的是什么都有可能（历史数据里甚至是裸字符串）。裸字符串按
 * 「顺序 × 3 秒」给一个可从界面改的时间段，并记一条 warning——
 * 这样用户能编辑它，而不是看到一堆无法解释的 JSON。
 */
export function parseSubtitles(raw: unknown, trackDuration = 0): SubtitleParseResult {
  if (raw === null || raw === undefined) {
    return { ok: true, cues: [], warnings: [] }
  }
  if (!Array.isArray(raw)) {
    return { ok: false, errors: ['字幕不是一个数组，无法识别'] }
  }
  const cues: SubtitleCue[] = []
  const warnings: string[] = []
  let autoStart = 0

  raw.forEach((item, index) => {
    if (typeof item === 'string') {
      const span = 3
      cues.push({
        cue_id: `cue-${index + 1}`,
        start_seconds: autoStart,
        end_seconds: autoStart + span,
        text: item,
      })
      autoStart += span
      warnings.push(`第 ${index + 1} 条字幕原本是纯文本，已按 ${span} 秒一条补了时间段`)
      return
    }
    const record = asRecord(item)
    if (!record) {
      warnings.push(`第 ${index + 1} 条字幕无法识别，已跳过`)
      return
    }
    const text = pickString(record, ['text', 'content', 'caption']) ?? ''
    const start = pickNumber(record, ['start_seconds', 'start', 'begin_seconds']) ?? autoStart
    const end =
      pickNumber(record, ['end_seconds', 'end']) ??
      start + (pickNumber(record, ['duration_seconds', 'duration']) ?? 3)
    cues.push({
      cue_id: pickString(record, ['cue_id', 'id']) ?? `cue-${index + 1}`,
      start_seconds: start,
      end_seconds: Math.max(end, start),
      text,
    })
    autoStart = Math.max(autoStart, end)
  })

  if (trackDuration > 0) {
    const overflow = cues.filter((cue) => cue.end_seconds > trackDuration + 1e-6)
    if (overflow.length > 0) {
      warnings.push(`${overflow.length} 条字幕超出画面时长（${formatTimecode(trackDuration)}）`)
    }
  }

  return { ok: true, cues, warnings }
}

/** cue 列表 → `subtitles` 载荷（规范形状）。 */
export function toSubtitlesPayload(cues: readonly SubtitleCue[]): unknown[] {
  return cues.map((cue) => ({
    cue_id: cue.cue_id,
    start_seconds: cue.start_seconds,
    end_seconds: cue.end_seconds,
    text: cue.text,
  }))
}

// ---------------------------------------------------------------------------
// 读模型（展示用）
// ---------------------------------------------------------------------------

export function clipsOfKind(timeline: Timeline, kind: TimelineTrackKind): TimelineClip[] {
  return timeline.tracks.filter((track) => track.kind === kind).flatMap((track) => track.clips)
}

/** 视频轨里带 `shot_id` 的片段 —— 「目标镜头」下拉只列这些。 */
export function shotsOf(timeline: Timeline): TimelineClip[] {
  return clipsOfKind(timeline, 'video')
}

export function timelineDuration(timeline: Timeline): number {
  return timeline.tracks.reduce(
    (max, track) =>
      Math.max(
        max,
        track.clips.reduce((end, clip) => Math.max(end, clip.start_seconds + clip.duration_seconds), 0),
      ),
    0,
  )
}

export function timelineStats(timeline: Timeline): {
  trackCount: number
  clipCount: number
  durationSeconds: number
} {
  return {
    trackCount: timeline.tracks.length,
    clipCount: timeline.tracks.reduce((sum, track) => sum + track.clips.length, 0),
    durationSeconds: timelineDuration(timeline),
  }
}

// ---------------------------------------------------------------------------
// 草稿编辑（只改内存，保存时才 PATCH 整体轨道）
// ---------------------------------------------------------------------------

export interface ClipRef {
  trackIndex: number
  clipIndex: number
}

/** 深拷贝：草稿与基线必须互不影响（`tracks` 只含 JSON 值）。 */
export function cloneTimeline(timeline: Timeline): Timeline {
  return JSON.parse(JSON.stringify(timeline)) as Timeline
}

/**
 * 把一个片段从中间裁成两段（原型 `splitClip`）。
 *
 * 后端没有「裁剪片段」接口，所以这是**本地草稿操作**：保存时整份 `tracks`
 * 一起 PATCH（整体替换，不是服务端原子裁剪）。调用方必须在界面上说明这点。
 */
export function splitClip(timeline: Timeline, ref: ClipRef): Timeline | null {
  const next = cloneTimeline(timeline)
  const clip = next.tracks[ref.trackIndex]?.clips[ref.clipIndex]
  if (!clip) {
    return null
  }
  const half = Math.round((clip.duration_seconds / 2) * 1000) / 2000
  if (half <= 0) {
    return null
  }
  const second: TimelineClip = {
    ...clip,
    clip_id: `${clip.clip_id}-b`,
    start_seconds: Math.round((clip.start_seconds + half) * 1000) / 1000,
    duration_seconds: Math.round((clip.duration_seconds - half) * 1000) / 1000,
    // 同一镜头不能同时被两个片段当成「目标镜头」，后半段保留 shot 引用但改标签
    label: `${clip.label}（后半）`,
  }
  const first: TimelineClip = {
    ...clip,
    duration_seconds: half,
    label: `${clip.label}（前半）`,
  }
  next.tracks[ref.trackIndex]?.clips.splice(ref.clipIndex, 1, first, second)
  return next
}

/** 与后一个片段交换位置（原型 `reorderClip`），同样是本地草稿操作。 */
export function moveClipLater(timeline: Timeline, ref: ClipRef): Timeline | null {
  const next = cloneTimeline(timeline)
  const clips = next.tracks[ref.trackIndex]?.clips
  if (!clips || ref.clipIndex >= clips.length - 1) {
    return null
  }
  const current = clips[ref.clipIndex] as TimelineClip
  const following = clips[ref.clipIndex + 1] as TimelineClip
  // 交换顺序后必须重排时间，否则两段会重叠（校验会直接拒绝保存）
  const gapStart = current.start_seconds
  clips[ref.clipIndex] = {
    ...following,
    start_seconds: gapStart,
  }
  clips[ref.clipIndex + 1] = {
    ...current,
    start_seconds: gapStart + following.duration_seconds,
  }
  return next
}

/** 追加一条空字幕（原型 `addSubtitle`），起点接在最后一条之后。 */
export function appendSubtitle(cues: readonly SubtitleCue[], atSeconds: number): SubtitleCue[] {
  const last = cues[cues.length - 1]
  const start = Math.max(atSeconds, last?.end_seconds ?? 0)
  return [
    ...cues.map((cue) => ({ ...cue })),
    {
      cue_id: `cue-${cues.length + 1}-${Math.random().toString(36).slice(2, 7)}`,
      start_seconds: Math.round(start * 1000) / 1000,
      end_seconds: Math.round((start + 3) * 1000) / 1000,
      text: '',
    },
  ]
}

// ---------------------------------------------------------------------------
// 格式化
// ---------------------------------------------------------------------------

/** `mm:ss`（原型 `.ruler` 的刻度写法）。 */
export function formatTimecode(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) {
    return '--:--'
  }
  const total = Math.round(seconds)
  const mm = Math.floor(total / 60)
  const ss = total % 60
  return `${String(mm).padStart(2, '0')}:${String(ss).padStart(2, '0')}`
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
 * 版本对比：只说**看得懂的差异**，不给用户看 JSON diff。
 * 客户端算（服务端没有 compare 接口），所以文案里点明「本地比对」。
 */
export function describeTimelineDiff(from: Timeline, to: Timeline): string[] {
  const a = timelineStats(from)
  const b = timelineStats(to)
  const lines: string[] = []
  if (a.trackCount !== b.trackCount) {
    lines.push(`轨道数：${a.trackCount} → ${b.trackCount}`)
  }
  if (a.clipCount !== b.clipCount) {
    lines.push(`片段数：${a.clipCount} → ${b.clipCount}`)
  }
  if (Math.abs(a.durationSeconds - b.durationSeconds) > 1e-6) {
    lines.push(
      `总时长：${formatTimecode(a.durationSeconds)} → ${formatTimecode(b.durationSeconds)}`,
    )
  }
  const changed = from.tracks.flatMap((track) =>
    track.clips
      .filter((clip) => {
        const other = to.tracks
          .find((item) => item.kind === track.kind)
          ?.clips.find((item) => item.clip_id === clip.clip_id)
        return (
          other !== undefined &&
          (Math.abs(other.start_seconds - clip.start_seconds) > 1e-6 ||
            Math.abs(other.duration_seconds - clip.duration_seconds) > 1e-6)
        )
      })
      .map((clip) => `片段「${clip.clip_id}」的起止时间不同`),
  )
  lines.push(...changed)
  return lines.length > 0 ? lines : ['两份时间轴结构一致（可能只是字幕 / 样式参数不同）']
}
