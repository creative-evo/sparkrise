/**
 * 爆款导入的纯逻辑（不碰 DOM、不发请求），单独放这里是为了能直接单测。
 *
 * ## 为什么「授权声明」是这一层的核心而不是装饰
 *
 * `03` VR-01 的输入要点是「受控 URL / 验证文件 / 文本**及权利声明**」。
 * 后端 `ImportItemRequest.rights_declaration` 是 required，空字典直接 400。
 * 但只靠后端拦是不够的：用户点一下提交、收到 400、再回来补，中间那一步
 * 素材已经「看起来导入过了」。所以**前端先拦**：没选授权来源、没勾确认，
 * 提交按钮就是不可点的，并且按钮下面写着为什么不可点（`23` §6）。
 *
 * ## 为什么导入要记「来源」
 *
 * `23` §1 的主路径是「爆款输入 → 可追溯仿写修订 → 交接生产，不直接搬运」。
 * 「可追溯」的第一颗钉子就在导入：来源（URL / 文件名 / 文本）与授权状态
 * 必须跟内容一起落库。只存内容不存来源，后面所有版本都说不清“改写自哪里、
 * 有没有权利改”，合规链断在第一步。
 */

import type { ImportViralItemRequest, ViralImportType } from '@/shared/api/types'

/** 三种导入方式。`file` 走 `source_object_id`（已上传对象），`text` 走 `source_text`。 */
export type ImportMode = 'url' | 'text' | 'file'

/**
 * `VR-01` 请求里 `model_version_id` 的最小合法占位。
 *
 * 本站尚未开放「爆款导入」的模型选择与 `viral.import` 报价流程（D3：试点先不
 * 向客户扣点），但 `31:155` 已把两者列入必填。待 AC-12 报价/模型目录接入后，
 * 这里换成页面真实选择，不在前端编造点数。
 */
// TODO(W2)：AC-12 模型目录/报价流接入前的最小占位（D1 试点）；接入后由
export const VIRAL_IMPORT_MODEL_VERSION_ID = 'viral-analyze-default'

/** `VR-01` 的 `quote` 最小形状（试点 0 点；服务端验签接入后替换）。 */
export function viralImportQuote(): Record<string, unknown> {
  return { quote_id: 'viral-import', action: 'viral.import', cost_points: 0 }
}

/** 授权依据：后端只校验「非空」，语义由前端固定这几个值，便于审计检索。 */
export type RightsBasis =
  | ''
  | 'self_owned'
  | 'licensed'
  | 'public'
  | 'compliance_acknowledged'

export interface ImportDraft {
  mode: ImportMode
  sourceUrl: string
  sourceText: string
  /** 已上传对象的 `object_id`（`mode='file'` 时必填，对应 `source_object_id`）。 */
  sourceObjectId: string
  /** 上传的本地文件名（作为 source_key，帮后端识别同一份文件重复导入）。 */
  fileName: string
  businessNodeId: string
  rightsBasis: RightsBasis
  /** 授权方 / 凭证说明：选「已获授权」时必填。 */
  rightsNote: string
  /** 我确认上面填的授权情况属实（授权声明必填的显式一步）。 */
  rightsConfirmed: boolean
  /** 我有权对该内容进行改写（对应后端的 compliance_confirmed）。 */
  rewritePermitted: boolean
}

export function emptyImportDraft(): ImportDraft {
  return {
    mode: 'url',
    sourceUrl: '',
    sourceText: '',
    sourceObjectId: '',
    fileName: '',
    businessNodeId: '',
    rightsBasis: '',
    rightsNote: '',
    rightsConfirmed: false,
    rewritePermitted: false,
  }
}

const IMPORT_TYPE_LABELS: Record<string, string> = {
  url: '链接',
  text: '文本',
  object: '上传对象',
  file: '上传文件',
}

export function importTypeLabel(importType: string): string {
  return IMPORT_TYPE_LABELS[importType] ?? importType
}

/**
 * 素材状态。`structuring/adapting` 都是**异步进行中**，UI 不能显示成完成。
 */
const ITEM_STATUS_LABELS: Record<string, string> = {
  imported: '已导入（待拆解）',
  structuring: '结构拆解中',
  structured: '已拆解',
  adapting: '仿写中',
  adapted: '已仿写',
  failed: '处理失败',
  archived: '已归档',
}

export function itemStatusLabel(status: string): string {
  return ITEM_STATUS_LABELS[status] ?? status
}

export function resultHref(viralId: string): string {
  return `/viral/result?viral_id=${encodeURIComponent(viralId)}`
}

/**
 * 组请求体（`31:155`）。
 *
 * `rights_declaration` 是**结构化声明**而不是一个布尔：后端只存不解析，
 * 但审计时要能说清「凭什么说有权」——依据 + 授权方 + 声明时间 + 声明入口。
 * `compliance_confirmed` 来自用户的改写许可勾选：后端 VR-03 会用它挡改写。
 * `model_version_id` / `quote` 为合同必填：这里用试点最小占位（见文件上方常量）。
 */
export function buildImportRequest(draft: ImportDraft): ImportViralItemRequest {
  const importType: ViralImportType = draft.mode
  const body: ImportViralItemRequest = {
    import_type: importType,
    business_node_id: (draft.businessNodeId ?? '').trim(),
    rights_declaration: {
      basis: draft.rightsBasis,
      note: draft.rightsNote.trim(),
      declared_via: 'customer_ui',
      declared_at: new Date().toISOString(),
    },
    model_version_id: VIRAL_IMPORT_MODEL_VERSION_ID,
    quote: viralImportQuote(),
    compliance_confirmed: draft.rewritePermitted,
  }
  if (draft.mode === 'url') {
    body.source_url = draft.sourceUrl.trim()
  } else if (draft.mode === 'file') {
    body.source_object_id = draft.sourceObjectId.trim()
    // 上传的文件带上文件名，帮后端按「同一份来源」做幂等
    if (draft.fileName) {
      body.source_key = draft.fileName
    }
  } else {
    body.source_text = draft.sourceText.trim()
  }
  return body
}

/** 列表里展示来源：链接优先，文本给一段摘要，避免把长文塞进列表。 */
export function sourceLabel(item: { import_type: string; source_url: string | null }, fallbackText = ''): string {
  if (item.source_url) {
    return item.source_url
  }
  if (fallbackText) {
    return fallbackText
  }
  return importTypeLabel(item.import_type)
}
