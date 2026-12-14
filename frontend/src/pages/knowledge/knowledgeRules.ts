/**
 * 知识页的纯函数（校验 / 游标），与 SFC 分开是为了能直接单测。
 *
 * 为什么「许可」在客户端也拦一次：
 * `03` AS-17 把知识来源定义为「来源文本 / 已验证对象 / 许可」三件套，
 * 许可是法律声明而不是备注。后端只在 `rights_status='cleared'` 时校验
 * 证据对象，但用户会先看到表单——等 422 回包再提示体验很差，且
 * 用户填了正文才被拒。所以这里先拦「声明有权使用却没有证据」。
 */

import type { KnowledgeCreateRequest, Page } from '@/shared/api/types'

/** 新建表单的本地草稿（tags/channels 用逗号串，提交前才拆）。 */
export interface KnowledgeDraft {
  business_node_id: string
  title: string
  content: string
  source_type: string
  rights_status: '' | 'unknown' | 'cleared' | 'restricted' | 'expired'
  license_evidence_object_id: string
  tagsText: string
}

export type FieldErrors = Record<string, string>

export function emptyKnowledgeDraft(): KnowledgeDraft {
  return {
    business_node_id: '',
    title: '',
    content: '',
    source_type: 'text',
    rights_status: '',
    license_evidence_object_id: '',
    tagsText: '',
  }
}

export function isKnowledgeDraftDirty(draft: KnowledgeDraft): boolean {
  return (
    draft.business_node_id !== '' ||
    draft.title.trim() !== '' ||
    draft.content.trim() !== '' ||
    draft.rights_status !== '' ||
    draft.license_evidence_object_id.trim() !== '' ||
    draft.tagsText.trim() !== ''
  )
}

export function validateKnowledgeDraft(draft: KnowledgeDraft): FieldErrors {
  const errors: FieldErrors = {}
  if (!draft.business_node_id.trim()) {
    errors.business_node_id = '请选择所属业务节点'
  }
  if (!draft.title.trim()) {
    errors.title = '请填写标题'
  }
  if (!draft.content.trim()) {
    errors.content = '请填写来源正文'
  }
  if (!draft.rights_status) {
    errors.rights_status = '请选择许可状态（知识来源必须带许可信息）'
  }
  if (draft.rights_status === 'cleared' && !draft.license_evidence_object_id.trim()) {
    errors.license_evidence_object_id =
      '声明「有权使用」必须填写许可证据对象 ID（版权声明需可验证）'
  }
  return errors
}

/** 草稿 → 请求体。`source_revision` 不在体内：版本号由服务端递增。 */
export function toKnowledgeCreateRequest(draft: KnowledgeDraft): KnowledgeCreateRequest {
  const evidence = draft.license_evidence_object_id.trim()
  return {
    business_node_id: draft.business_node_id.trim(),
    title: draft.title.trim(),
    content: draft.content,
    source_type: draft.source_type.trim() || 'text',
    tags: draft.tagsText
      .split(/[,，]/)
      .map((tag) => tag.trim())
      .filter(Boolean),
    license_evidence_object_id: evidence === '' ? null : evidence,
    rights_status: draft.rights_status === '' ? 'unknown' : draft.rights_status,
    license_snapshot: {},
  }
}

/**
 * `next_cursor === null` 就是没有下一页——不另算 `has_more`。
 * 返回 `undefined` 是 Vue Query `getNextPageParam` 的「没有更多」约定。
 */
export function nextPageCursor(page: Page<unknown>): string | undefined {
  return page.next_cursor ?? undefined
}
