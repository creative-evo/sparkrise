export { default as QuoteConfirmDialog } from './QuoteConfirmDialog.vue'
export { useSubmitGeneration } from './useSubmitGeneration'
export type { SubmitPhase } from './useSubmitGeneration'
export {
  GENERATE_MODES,
  MATERIAL_PREFERENCES,
  RATIOS,
  buildInputSummary,
  classifyQuoteFailure,
  classifySubmitFailure,
  computeInputHash,
  findTaskInWindow,
  isUnknownOutcome,
} from './generationRules'
export type { GenerationSelectionSummary, QuoteFailure, SubmitFailure, SummaryLine } from './generationRules'
export { GENERATION_ACTION, listPointsAccounts } from './api'
