/**
 * 配置族（MG-14 ~ MG-18）的薄 API 层。
 *
 * 为什么抽成 feature 而不是写在 5 个页面里：AD-009~013 是**同一套交互**，
 * 只是 CFG 键集合不同。五个页面各写一遍 MG-14/15/16/17 的调用与错误映射，
 * 就会出现五份「wired 判断」「blocked 判断」各自漂移。
 *
 * 所有请求都走 `shared/api/client`（CSRF/幂等/401 分流在那层），
 * 这里只负责路径与参数形状。
 */

import { api, ENDPOINTS } from '@/app/providers/http'
import type {
  ConfigurationCatalogItem,
  ConfigurationChange,
  ConfigurationPreview,
  ConfigurationView,
  Page,
} from '@/shared/api/types'

/** MG-14：目录按 config_key 字典序切片；limit 上限 100，31 项一次取完。 */
export const CATALOG_PAGE_SIZE = 100

export function fetchCatalog(cursor: string | null): Promise<Page<ConfigurationCatalogItem>> {
  return api.get<Page<ConfigurationCatalogItem>>(ENDPOINTS.configurationCatalog, {
    query: { limit: CATALOG_PAGE_SIZE, cursor },
  })
}

export interface ScopeParams {
  scope: string
  tenant_id?: string | null
  workspace_id?: string | null
  library_id?: string | null
}

/** MG-15：单个 key 的实体视图（含当前生效 document 与版本列表）。 */
export function fetchConfiguration(
  configKey: string,
  scope: ScopeParams,
  cursor: string | null = null,
): Promise<ConfigurationView> {
  return api.get<ConfigurationView>(ENDPOINTS.configuration(configKey), {
    query: { ...scope, limit: 20, cursor },
  })
}

/** MG-18：变更历史（只有 changed_fields，没有正文）。 */
export function fetchChanges(
  configKey: string,
  scope: ScopeParams,
  cursor: string | null = null,
): Promise<Page<ConfigurationChange>> {
  return api.get<Page<ConfigurationChange>>(ENDPOINTS.configurationChanges, {
    query: { config_key: configKey, ...scope, limit: 20, cursor },
  })
}

export interface DraftRequest {
  key: string
  scope: string
  action: 'create' | 'edit' | 'seal'
  document?: Record<string, unknown>
  resource_id?: string
  expected_revision?: string
  tenant_id?: string | null
}

/**
 * MG-16：记录一条低风险草稿操作并路由 owner adapter。
 *
 * 注意 `wired=false` 的 key 会被后端 **503 NOT_IMPLEMENTED**（跨域直写禁止），
 * 所以页面在调用前就用目录里的 `wired` 关掉入口，而不是让用户点了才看到 503。
 */
export function createDraft(body: DraftRequest): Promise<ConfigurationView> {
  return api.post<ConfigurationView>(ENDPOINTS.configurationDrafts, { ...body }, {
    idempotencyKey: true,
  })
}

export interface PreviewRequest {
  key: string
  scope: string
  resource_id?: string
  expected_revision: string
  expected_binding_revision?: string | null
  document?: Record<string, unknown>
  tenant_id?: string | null
}

/** MG-17：十分钟预览/风险/影响，返回发布所需的 preview_token。 */
export function previewConfiguration(body: PreviewRequest): Promise<ConfigurationPreview> {
  return api.post<ConfigurationPreview>(ENDPOINTS.configurationPreviews, { ...body })
}

/** 把 scope_key（`platform` / `tenant:<id>`）还原成 MG-15 需要的 scope 参数。 */
export function scopeParamsFromKey(
  scopeKind: string,
  scopeKey: string,
  tenantId?: string,
): ScopeParams {
  if (scopeKind === 'tenant' && tenantId) {
    return { scope: 'tenant', tenant_id: tenantId }
  }
  if (scopeKey.startsWith('tenant:')) {
    return { scope: 'tenant', tenant_id: scopeKey.slice('tenant:'.length) }
  }
  return { scope: scopeKind }
}
