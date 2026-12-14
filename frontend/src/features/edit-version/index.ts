/** `/edit` 编辑页的 feature 出口（请求 / 严格时间轴模型 / 文案映射）。 */

export {
  AUDIO_REGEN_ACTION,
  SHOT_REGEN_ACTION,
  createEditVersion,
  getEditVersion,
  getRunSnapshot,
  listEditVersionPage,
  listEditVersions,
  patchEditVersion,
  requestActionQuote,
  requestAudioGeneration,
  requestAudioRegenQuote,
  requestEditConfirmation,
  requestShotRegeneration,
  requestShotRegenQuote,
} from './api'

export {
  TRACK_KIND_LABEL,
  appendSubtitle,
  cloneTimeline,
  clipsOfKind,
  describeTimelineDiff,
  formatDateTime,
  formatSeconds,
  formatTimecode,
  moveClipLater,
  parseSubtitles,
  parseTimeline,
  shotsOf,
  splitClip,
  timelineDuration,
  timelineStats,
  toSubtitlesPayload,
  toTracksPayload,
} from './timeline'

export type {
  ClipRef,
  SubtitleCue,
  SubtitleParseResult,
  Timeline,
  TimelineClip,
  TimelineParseResult,
  TimelineTrack,
  TimelineTrackKind,
} from './timeline'

export {
  EDITOR_TABS,
  SHOT_PARAM_OPTIONS,
  STYLE_OPTIONS,
  STYLE_PARAM_KEYS,
  VOICE_OPTIONS,
  editStatusLabel,
  isFinalConfirmed,
  runStatusLabel,
  runTypeLabel,
} from './labels'

export type { EditorTab } from './labels'
