/**
 * BrandVault 镜头卡（BV `GET /ai/assets/{uid}/shotcards` 代理）请求封装。
 *
 * `asset_uid` 是 BV 素材 UID（`ast_<sha256[:32]>`），**不是** SR 的 `asset_id`。
 * SR 素材详情里只有 `sha256_hex`，按 BV 内容寻址契约推导（见后端
 * `brandvault_sync.asset_uid_for`：`"ast_" + sha256[:32]`）。
 */
import { api } from '@/app/providers/http'

export interface ShotcardsView {
  asset_uid: string
  shots: number
  files: Record<string, string>
}

/** 由素材 sha256（64 位 hex）推导 BV 素材 UID；不合法返回 null。 */
export function bvAssetUidOf(sha256Hex: string | null | undefined): string | null {
  const hex = (sha256Hex ?? '').trim().toLowerCase()
  return /^[0-9a-f]{64}$/.test(hex) ? `ast_${hex.slice(0, 32)}` : null
}

/** 镜头卡（供脚本生成用的镜头描述）：`files` 的值是相对路径。 */
export function getAssetShotcards(assetUid: string, signal?: AbortSignal): Promise<ShotcardsView> {
  return api.get<ShotcardsView>(`/api/v1/ai/assets/${encodeURIComponent(assetUid)}/shotcards`, { signal })
}
