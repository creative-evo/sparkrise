/** `features/inspect-report` 的公开入口：页面只从这里拿东西。 */
export { default as EvidenceList } from './EvidenceList.vue'
export { default as SuggestionApply } from './SuggestionApply.vue'
export { default as ReportRequestForm } from './ReportRequestForm.vue'
export {
  evidenceStatusLabel,
  extractSuggestions,
  isReportType,
  parseReportQuery,
  reportTypeLabel,
  toEvidenceEntries,
} from './reportRules'
export type {
  EvidenceEntry,
  EvidenceField,
  ParsedReportQuery,
  ReportQueryProblem,
  ReportQueryProblemCode,
  SuggestItem,
} from './reportRules'
