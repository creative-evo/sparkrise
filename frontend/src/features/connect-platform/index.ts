export { default as AuthorizationDialog } from './AuthorizationDialog.vue'
export {
  PLATFORM_ACCOUNTS_PATH,
  bindPlatformAccount,
  listPlatformAccounts,
  revokePlatformAccount,
  updateSyncPolicy,
} from './api'
export {
  PLATFORM_LABELS,
  accountSelectability,
  authStatusLabel,
  platformLabel,
} from './rules'
export type { Selectability } from './rules'
export { usePlatformAccounts } from './usePlatformAccounts'
