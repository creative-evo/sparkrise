/**
 * 平台授权（`03` DS-01/DS-02 / `23` §3 P-015）请求封装。
 *
 * 路径只写在这一处。两条与安全相关的约定：
 * 1. **凭据只以「引用」形式提交**：`secret_ref` / `key_id` 指向密钥系统里的
 *    条目，前端从不接收、也不保存平台 token 或密码（`23` §2：凭据只在内存，
 *    不落 localStorage）。
 * 2. **撤权带 `If-Match`**：后端用 CAS（`WHERE revision = :rev`）拦住并发，
 *    拿旧 revision 去撤会 409，而不是静默覆盖别人刚改过的账号。
 */

import { api } from '@/app/providers/http'
import type {
  BindPlatformAccountRequest,
  BindPlatformAccountView,
  PlatformAccountListResponse,
  PlatformAccountRevocationView,
  PlatformAccountView,
  Revision,
  RevokePlatformAccountRequest,
  SyncPolicyRequest,
} from '@/shared/api/types'

export const PLATFORM_ACCOUNTS_PATH = '/api/v1/distribution/platform-accounts'

/** DS-01 GET：本租户（已选库时限本库）的平台账号。返回裸列表。 */
export function listPlatformAccounts(signal?: AbortSignal): Promise<PlatformAccountListResponse> {
  return api.get<PlatformAccountListResponse>(PLATFORM_ACCOUNTS_PATH, { signal })
}

/** DS-01 POST：登记授权意图（202）。授权可用性由后台校验。 */
export function bindPlatformAccount(
  body: BindPlatformAccountRequest,
  idempotencyKey: string,
): Promise<BindPlatformAccountView> {
  return api.post<BindPlatformAccountView>(PLATFORM_ACCOUNTS_PATH, body, { idempotencyKey })
}

/** DS-02 撤权（202）：停新外发，**不追回已发出的**。 */
export function revokePlatformAccount(
  paId: string,
  body: RevokePlatformAccountRequest,
  options: { revision: Revision; idempotencyKey: string },
): Promise<PlatformAccountRevocationView> {
  return api.post<PlatformAccountRevocationView>(
    `${PLATFORM_ACCOUNTS_PATH}/${paId}/revocations`,
    body,
    {
      headers: { 'If-Match': options.revision },
      idempotencyKey: options.idempotencyKey,
    },
  )
}

/** DS-07 同步策略：只登记频率/时刻/时区，不排产（需 If-Match）。 */
export function updateSyncPolicy(
  paId: string,
  body: SyncPolicyRequest,
  options: { revision: Revision; idempotencyKey: string },
): Promise<PlatformAccountView> {
  return api.patch<PlatformAccountView>(
    `${PLATFORM_ACCOUNTS_PATH}/${paId}/sync-policy`,
    body,
    {
      headers: { 'If-Match': options.revision },
      idempotencyKey: options.idempotencyKey,
    },
  )
}
