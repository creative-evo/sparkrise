/**
 * 素材库页的展示映射（页面内共用，不属于 public API）。
 *
 * 为什么要单独一个文件：素材卡的「中文状态」「类型名」「缩略图底色」在
 * 卡片、详情面板、解析任务表三处都要用到，复制三份必然会漂。
 *
 * ## 这里**不做**的两件事
 *
 * 1. **不显示 `asset_id`**（`ast_df...`）：那是后端标识，不是给人看的名字。
 *    展示名从 `file_key` 的 basename 取——那是唯一与文件对应的字段。
 * 2. **不伪造预览图**：`AS-27` 短签名预览链路不在本页范围内，所以缩略图
 *    是**类型角标 + 按 asset_id 稳定生成的渐变色块**，绝不画成「一张图」。
 *    渐变由 id 哈希决定（同一个素材每次颜色一致），只为让网格不是一片灰。
 */
import type { AssetView } from '@/shared/api/types'

/** `asset_asset.status` → 中文（后端枚举见 `asset/domain/entities.py`）。 */
const STATUS_LABEL: Record<string, string> = {
  pending: '解析中',
  ready: '成功',
  failed: '失败',
  deleted: '已删除',
  unknown: '未知',
}

/** 未确认的状态值不臆造，原样显示，避免「新状态」被渲染成空白。 */
export function statusLabel(status: string): string {
  return STATUS_LABEL[status] ?? status
}

/** 原型 `chipByStatus` 的配色：成功绿 / 解析中黄 / 失败红。 */
export function statusTone(status: string): 'g' | 'y' | 'r' | 'n' {
  if (status === 'ready') {
    return 'g'
  }
  if (status === 'pending') {
    return 'y'
  }
  if (status === 'failed') {
    return 'r'
  }
  return 'n'
}

const RIGHTS_LABEL: Record<string, string> = {
  unknown: '权利未知',
  cleared: '已清权',
  restricted: '受限',
  expired: '已过期',
}

export function rightsLabel(rights: string): string {
  return RIGHTS_LABEL[rights] ?? rights
}

const TYPE_LABEL: Record<string, string> = {
  image: '图片',
  video: '视频',
  audio: '音频',
  logo: 'LOGO',
  model3d: '3D展示',
  '3d': '3D展示',
  avatar: '数字人',
  document: '文档',
}

export function typeLabel(assetType: string): string {
  return TYPE_LABEL[assetType] ?? assetType
}

/**
 * 分类 tab（原型 `:1300-1303` 七项）。
 *
 * `value` 是**后端 `asset_type` 原值**：列表接口的 `asset_type` 过滤下推到
 * SQL（`assets.py: list_assets`），所以切 tab 是真重查，不是前端挑数据。
 * `logo` / `model3d` / `avatar` 是本案约定的类型码（上传器只推导
 * image/video/audio/document，其余由建库侧写入）；库里没有这类素材时
 * 计数为 0，不做假数据。
 */
export const CAT_TABS: readonly { key: string; value: string }[] = [
  { key: '全部', value: '' },
  { key: '图片', value: 'image' },
  { key: '视频', value: 'video' },
  { key: '音频', value: 'audio' },
  { key: 'LOGO', value: 'logo' },
  { key: '3D展示', value: 'model3d' },
  { key: '数字人', value: 'avatar' },
]

/** 后端 `status` 过滤值（中文标签只用于展示）。 */
export const STATUS_OPTIONS: readonly { label: string; value: string }[] = [
  { label: '全部状态', value: '' },
  { label: '成功', value: 'ready' },
  { label: '解析中', value: 'pending' },
  { label: '失败', value: 'failed' },
]

/**
 * 展示名：优先 `file_key` 的 basename（去掉查询串）。
 *
 * 但**对象键常以 sha256 命名**（上传器落库的 key 就是内容指纹，例如
 * `0ecfd0f1….png`），把指纹当标题等于给用户看一串乱码——那和显示
 * `ast_df...` 一样没用。所以：basename 的主干若是长十六进制串，就改用
 * 「类型素材 · 首个标签」，一个标签都没有时退回「类型素材」。
 */
export function assetName(asset: AssetView): string {
  const key = asset.file_key ?? ''
  const clean = key.split('?')[0] ?? ''
  const base = clean.split('/').filter(Boolean).pop() ?? ''
  const stem = base.replace(/\.[^.]+$/, '')
  const hashed = /^[0-9a-f]{16,}$/i.test(stem)
  const type = typeLabel(asset.asset_type)
  if (base !== '' && !hashed) {
    return base
  }
  const firstTag = asset.ai_tags[0] ?? asset.tags[0]
  return firstTag ? `${type}素材 · ${firstTag}` : `${type}素材`
}

/** 3D 展示形态：类型码或 `angles_3d` 有值。 */
export function is3d(asset: AssetView): boolean {
  return asset.asset_type === 'model3d' || asset.asset_type === '3d' || asset.angles_3d.length > 0
}

export function isAvatar(asset: AssetView): boolean {
  return asset.asset_type === 'avatar'
}

/** 缩略图底色：按 asset_id 稳定取色（同一素材每次一样）。 */
const THUMB_TONES: readonly string[] = [
  'linear-gradient(140deg,#d9d2ff,#8f7bf0 60%,#4a34a8)',
  'linear-gradient(140deg,#ffe0c7,#ff9a5b 60%,#b1502a)',
  'linear-gradient(140deg,#cdf0e2,#3fc1a0 60%,#1c5a48)',
  'linear-gradient(140deg,#cfdcff,#5a7fd6 60%,#243b7a)',
  'linear-gradient(140deg,#ffd3e2,#e45b8e 60%,#762550)',
  'linear-gradient(140deg,#e6e4f5,#8b8b9a 60%,#3a3a48)',
]

export function thumbTone(seed: string): string {
  let hash = 0
  for (let index = 0; index < seed.length; index += 1) {
    hash = (hash * 31 + seed.charCodeAt(index)) % 100000
  }
  return THUMB_TONES[hash % THUMB_TONES.length] ?? THUMB_TONES[0] ?? ''
}

/** 卡片与表格里的标签行：AI 标签在前、手动标签在后（原型 `:1249`）。 */
export function tagText(asset: AssetView): string {
  const parts = [...asset.ai_tags, ...asset.tags]
  return parts.length > 0 ? parts.join(' · ') : '暂无标签'
}

/** 搜索用的匹配文本（后端没有全文检索参数，只能对已加载数据做本地匹配）。 */
export function matchText(asset: AssetView): string {
  return [assetName(asset), ...asset.ai_tags, ...asset.tags, ...asset.project_tags]
    .join(' ')
    .toLowerCase()
}
