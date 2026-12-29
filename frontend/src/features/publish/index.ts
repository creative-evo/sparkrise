/**
 * `/publish` 能力的统一出口：页面只从 `@/features/publish` 拿东西。
 */

export {
  getAssetExportStatus,
  getContentItem,
  getPublishRun,
  getPublishRuns,
  getRootNodeId,
  listArtifacts,
  listPublishableContents,
  requestAssetExport,
} from './api'
export {
  createPublishTasks,
  getManualExportStatus,
  listPublishTasks,
  requestManualExport,
  requestReconciliation,
} from './api'
export type {
  AssetExportAccepted,
  AssetExportRequest,
  AssetExportStatus,
  ContentCandidate,
} from './api'
export {
  PLATFORM_OPTIONS_KEYS,
  PLATFORM_ORDER,
  PLATFORM_VISIBILITY,
  REQUIRED_PLATFORM_OPTIONS,
  approvalInputHash,
  approvalInputHashOf,
  artifactMediaLabel,
  canonicalUtcIso,
  computeBatchInputHash,
  errorCodeHint,
  formatTime,
  groupTasksByBatch,
  isContentConfirmed,
  isPartialSuccess,
  isSafeExternalUrl,
  isTerminalTask,
  missingRequiredPlatformOptions,
  nextActionLabel,
  outboundStateLabel,
  pickUsableArtifact,
  platformSkin,
  platformStateLabel,
  presentTask,
  progressStageLabel,
  publishReadiness,
  runStatusLabel,
  safePublishedUrl,
  scheduleToIso,
  scheduleToIsoInTz,
  sha256Hex,
  shortErrorHint,
  summarize,
  targetKeyOf,
  taskStatusLabel,
  visibilityAllowed,
} from './rules'
export type {
  PlatformSkin,
  PublishReadiness,
  RowAction,
  ScheduleToIsoResult,
  ScheduleTzError,
  TaskBatchGroup,
  TaskPresentation,
} from './rules'
export {
  MAX_TARGETS_PER_BATCH,
  buildTarget,
  buildTargets,
  draftApprovalHash,
  draftScheduleIso,
  emptyDraft,
  parseTags,
  splitTargetsByMethod,
  usePublishDraft,
} from './usePublishDraft'
export type {
  CaptionDraft,
  DraftPatch,
  DraftSnapshot,
  FrozenBatch,
  TargetDraft,
  UsePublishDraftOptions,
} from './usePublishDraft'
