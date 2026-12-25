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
  accountCapabilityHint,
  accountDeliveryMethod,
  accountSelectability,
  accountsByPlatform,
  authStatusLabel,
  deliveryMethodLabel,
  maskAccountId,
  platformLabel,
} from './rules'
export type { DeliveryMethod, Selectability } from './rules'
export { usePlatformAccounts } from './usePlatformAccounts'
