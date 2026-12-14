<script setup lang="ts">
/**
 * 单个 CFG 键的卡片：目录元数据 + 当前版本 + 受审草稿/发布/回退。
 *
 * ## `wired=false` 必须标「不可编辑」，不能给假按钮
 *
 * MG-16 对未接线的 owner 会明确 503（跨域直写被禁止）。所以卡片在目录阶段
 * 就把入口关掉并写明原因——放一个点了才报 503 的按钮，等于暗示「以后能用」，
 * 而实际上那是 owner adapter 没写。
 *
 * ## `document` 只做基础 JSON 校验
 *
 * 后端 `document` 是 `dict[str, Any]`，**没有 schema 校验**。这里只校验
 * 「能解析 + 是对象」，并在界面上说清楚「不是 schema 校验」，不假装我们
 * 验过字段。MG-14 的 `fields` 只是草稿动作的参数名（`document` 本身也在里面），
 * **不是 document 内部字段**——契约 `28:123` 要求的「字段/控件白名单、硬上限」
 * 尚未注册（台账 `UE-cfg-03`：单独立项，不属本项目范围），所以带 schema 生成表单这条路当前走不通。
 *
 * ## target 的 scope 与 tenant_id（`31` §18.4）
 *
 * `config.publish` / `config.revert` 的 target 是 `configuration`。平台作用域
 * **不塞 `tenant_id`**（契约：平台对象省略它）——多塞会让 `request_hash` 绑定
 * 一个无关租户；租户作用域必须带可信 `tenant_id`。
 * 后端 `b5807ee` 起按 `target.scope` 条件豁免（platform 免 tenant_id、tenant 仍必填），
 * 所以这里不需要也不应该再禁用发布按钮。
 */
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import type {
  ConfigurationCatalogItem,
  ConfigurationPreview,
  ConfigurationView,
  OperationView,
} from '@/shared/api/types'
import {
  createDraft,
  fetchChanges,
  fetchConfiguration,
  previewConfiguration,
} from '@/features/manage-configuration/api'
import ApplyOperationDialog from '@/features/apply-operation/ApplyOperationDialog.vue'
import type { ApplyTarget, FieldSpec } from '@/features/apply-operation/types'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

const props = defineProps<{ item: ConfigurationCatalogItem }>()

const session = useAdminSessionStore()

const expanded = ref(false)
const scopeKind = ref(props.item.scope_kinds.includes('platform') ? 'platform' : props.item.scope_kinds[0] ?? 'platform')
const tenantId = ref('')
const selectedVersionId = ref<string | null>(null)

const needsTenant = computed(() => scopeKind.value === 'tenant')
const scopeReady = computed(() => !needsTenant.value || tenantId.value.trim() !== '')

const viewQuery = useQuery({
  queryKey: computed(() => [
    ...adminQueryKey(
      session.state.operatorId,
      'configuration',
      props.item.config_key,
      scopeKind.value,
      tenantId.value.trim() || '-',
    ),
  ]),
  queryFn: () =>
    fetchConfiguration(props.item.config_key, {
      scope: scopeKind.value,
      ...(needsTenant.value ? { tenant_id: tenantId.value.trim() } : {}),
    }),
  enabled: computed(() => expanded.value && session.isAuthenticated && scopeReady.value),
})

const view = computed<ConfigurationView | null>(() => viewQuery.data.value ?? null)
const viewError = computed(() => {
  const value = viewQuery.error.value
  return value instanceof ApiError ? value : null
})

const changesQuery = useQuery({
  queryKey: computed(() => [
    ...adminQueryKey(
      session.state.operatorId,
      'configuration-changes',
      props.item.config_key,
      scopeKind.value,
      tenantId.value.trim() || '-',
    ),
  ]),
  queryFn: () =>
    fetchChanges(props.item.config_key, {
      scope: scopeKind.value,
      ...(needsTenant.value ? { tenant_id: tenantId.value.trim() } : {}),
    }),
  enabled: computed(
    () => expanded.value && session.isAuthenticated && scopeReady.value && props.item.wired,
  ),
})

const selectedVersion = computed(
  () => view.value?.versions.find((v) => v.version_id === selectedVersionId.value) ?? null,
)

const canDraft = computed(() => props.item.wired && scopeReady.value)

// ---------------------------------------------------------------------------
// 草稿（MG-16）
// ---------------------------------------------------------------------------

type DraftAction = 'create' | 'edit' | 'seal'
const draftAction = ref<DraftAction | null>(null)
const draftDocument = ref('')
const draftError = ref<string | null>(null)
const draftOk = ref<string | null>(null)
const draftBusy = ref(false)

const DRAFT_LABEL: Record<DraftAction, string> = {
  create: '新建草稿',
  edit: '基于选中版本编辑',
  seal: '封存选中版本',
}

function openDraft(action: DraftAction) {
  draftAction.value = action
  draftError.value = null
  draftOk.value = null
  draftDocument.value =
    action === 'edit' && view.value?.document
      ? JSON.stringify(view.value.document, null, 2)
      : ''
}

function closeDraft() {
  if (!draftBusy.value) {
    draftAction.value = null
  }
}

/**
 * 把 `JSON.parse` 的报错翻译成「第几行第几列」。
 *
 * 各引擎文案不一致：Node 20+/Chrome 是
 * `Expected ',' or '}' after property value in JSON at position 42 (line 3 column 5)`，
 * 老 V8 只有 `Unexpected token } in JSON at position 42`，Safari 干脆没有位置。
 * 所以先认 `line L column C`，再退回 `position N` 自己换算；**两者都没有就不编位置**
 * ——报一个假列号，等于让人去改错地方。
 */
function describeJsonError(error: unknown, raw: string): string {
  const message = error instanceof Error ? error.message : ''
  let where = ''
  const lineCol = /line (\d+) column (\d+)/i.exec(message)
  const position = /position (\d+)/i.exec(message)
  if (lineCol) {
    where = `第 ${lineCol[1]} 行第 ${lineCol[2]} 列`
  } else if (position) {
    const index = Math.min(Number(position[1]), raw.length)
    const before = raw.slice(0, index)
    const line = before.split('\n').length
    const column = index - before.lastIndexOf('\n')
    where = `第 ${line} 行第 ${column} 列`
  }
  return where ? `JSON 解析失败（${where}）` : 'JSON 解析失败，请检查括号与引号'
}

/**
 * 基础校验：能解析 + 是对象。**不是 schema 校验**——后端也没注册 schema
 * （契约 `31:687` / `26:5672` JS-20 要求「document 按该 CFG 严格 schema」，
 * 实现缺失，见台账 `UE-cfg-03`）。所以这里只说清「语法对不对」，
 * 绝不冒充「字段对不对」，否则用户会以为通过了就是发布安全。
 */
function parseDocument(): Record<string, unknown> | null {
  const raw = draftDocument.value.trim()
  if (raw === '') {
    draftError.value = 'create/edit 必须提供 document'
    return null
  }
  try {
    const parsed: unknown = JSON.parse(raw)
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      draftError.value = 'document 必须是 JSON 对象（不是数组 / 标量 / null）'
      return null
    }
    return parsed as Record<string, unknown>
  } catch (error) {
    draftError.value = describeJsonError(error, raw)
    return null
  }
}

async function submitDraft() {
  const action = draftAction.value
  if (!action) {
    return
  }
  draftError.value = null
  const needsDocument = action === 'create' || action === 'edit'
  const document = needsDocument ? parseDocument() : null
  if (needsDocument && !document) {
    return
  }
  if (action !== 'create' && !selectedVersion.value) {
    draftError.value = '请先在版本列表里选中一个版本'
    return
  }
  draftBusy.value = true
  try {
    await createDraft({
      key: props.item.config_key,
      scope: scopeKind.value,
      action,
      ...(document ? { document } : {}),
      ...(action !== 'create' && selectedVersion.value
        ? { resource_id: selectedVersion.value.version_id, expected_revision: selectedVersion.value.revision }
        : {}),
      ...(needsTenant.value ? { tenant_id: tenantId.value.trim() } : {}),
    })
    draftOk.value = '已记录草稿操作（低风险，无需第二人审批）；见下方版本列表与变更历史。'
    await viewQuery.refetch()
    await changesQuery.refetch()
  } catch (error) {
    if (error instanceof ApiError) {
      draftError.value = describeAdminError(error)
      if (error.traceId) {
        draftError.value += `（追踪编号 ${error.traceId}）`
      }
    } else {
      draftError.value = '草稿未保存，请稍后重试'
    }
  } finally {
    draftBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// 预览 + 发布/回退（MG-17 → MG-09）
// ---------------------------------------------------------------------------

const preview = ref<ConfigurationPreview | null>(null)
const previewError = ref<string | null>(null)
const previewBusy = ref(false)
const applyKind = ref<'publish' | 'revert' | null>(null)

/**
 * 换作用域/换租户就丢掉已选版本与预检结果。
 *
 * 视图查询在 `scopeReady=false` 时会停用，但 vue-query 会把上一次的 `data`
 * 留在缓存里——不清理的话，切到租户作用域且没填租户 ID 时，界面上还挂着
 * **平台作用域**的版本并能点发布，提交的却是 `scope=tenant` 且无 `tenant_id`
 * 的 target（必 422）。版本号跨作用域不通用，所以这里直接清空。
 */
watch([scopeKind, tenantId], () => {
  selectedVersionId.value = null
  preview.value = null
  previewError.value = null
})

const publishFields = computed<readonly FieldSpec[]>(() => [
  {
    name: 'expected_revision',
    label: '版本 revision（服务端返回）',
    required: true,
    readonly: true,
  },
  {
    name: 'preview_token',
    label: '预览凭证（MG-17，10 分钟）',
    required: true,
    readonly: true,
  },
  ...(props.item.requires_binding_revision
    ? [
        {
          name: 'expected_binding_revision',
          label: '绑定 revision（服务端返回）',
          required: true,
          readonly: true,
        } satisfies FieldSpec,
      ]
    : []),
  {
    name: 'reason_code',
    label: '原因码（注册安全码）',
    required: true,
    // 与 MG-09 的格式闸门一致（≤64 可打印 ASCII，不校验值域）：
    // 配置发布/回退的原因码同样由 ApplyOperationDialog 提交，别在这里漏掉
    ascii: true,
    maxLength: 64,
    hint: '仅可打印 ASCII，≤64 字符，如 CFG_PUBLISH。',
  },
])

const applyInitial = computed<Record<string, string>>(() => ({
  expected_revision: selectedVersion.value?.revision ?? '',
  preview_token: preview.value?.preview_token ?? '',
  expected_binding_revision: view.value?.binding_revision ?? '',
  reason_code: '',
}))

const applyTarget = computed<ApplyTarget>(() => ({
  resource_type: 'configuration',
  resource_id: selectedVersion.value?.version_id ?? null,
  config_key: props.item.config_key,
  scope: scopeKind.value,
  ...(needsTenant.value ? { tenant_id: tenantId.value.trim() } : {}),
}))

async function requestPreview(kind: 'publish' | 'revert') {
  previewError.value = null
  preview.value = null
  if (!selectedVersion.value) {
    previewError.value = '请先选中一个版本'
    return
  }
  if (props.item.requires_binding_revision && !view.value?.binding_revision) {
    previewError.value = '该通用配置尚无绑定版本（binding_revision 为空），无法预检影响'
    return
  }
  previewBusy.value = true
  try {
    const result = await previewConfiguration({
      key: props.item.config_key,
      scope: scopeKind.value,
      resource_id: selectedVersion.value.version_id,
      expected_revision: selectedVersion.value.revision,
      ...(props.item.requires_binding_revision
        ? { expected_binding_revision: view.value?.binding_revision ?? null }
        : {}),
      ...(needsTenant.value ? { tenant_id: tenantId.value.trim() } : {}),
    })
    preview.value = result
    if (result.blocked) {
      // 未知高危影响不可「填 0 后通过」，所以到此为止
      previewError.value = `预检被阻断：${result.blocked_reason ?? '存在无法计算的高危影响'}`
      return
    }
    applyKind.value = kind
  } catch (error) {
    previewError.value = error instanceof ApiError ? describeAdminError(error) : '预检失败'
  } finally {
    previewBusy.value = false
  }
}

function onApplied(_operation: OperationView) {
  void viewQuery.refetch()
  void changesQuery.refetch()
}

function onConflict() {
  void viewQuery.refetch()
}

function formatTime(value: string | null): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}
</script>

<template>
  <section class="sr-card" :aria-labelledby="`cfg-${props.item.config_key}`">
    <header class="cfg-head">
      <div>
        <h2 :id="`cfg-${props.item.config_key}`" class="sr-card__title">
          <code>{{ props.item.config_key }}</code>
        </h2>
        <p class="sr-muted">
          {{ props.item.cfg_id }} · owner {{ props.item.owner_code }} ·
          {{ props.item.object_kind }} · {{ props.item.phase }}
        </p>
      </div>
      <span v-if="props.item.wired" class="sr-tag sr-tag--status-executed">adapter 已接线</span>
      <span v-else class="sr-tag sr-tag--status-expired">未接线 · 不可编辑</span>
    </header>

    <dl class="sr-dl">
      <dt>允许作用域</dt>
      <dd class="sr-mono">{{ props.item.scope_kinds.join(' / ') }}</dd>
      <dt>草稿动作</dt>
      <dd class="sr-mono">{{ props.item.draft_actions.length ? props.item.draft_actions.join(' / ') : '无（无 draft 状态）' }}</dd>
      <dt>生效方式</dt>
      <dd class="sr-mono">{{ props.item.effect_mode }}</dd>
      <dt>审批</dt>
      <dd>
        <template v-if="props.item.approval.dual_control">
          需第二人审批（审批岗位：<code>{{ props.item.approval.approve_roles.join(' / ') }}</code>）
        </template>
        <template v-else>低风险，无需第二人</template>
      </dd>
      <!-- MG-14 的 `fields` 是草稿动作的参数名（document/expected_revision/reason_code），
           不是 document 内部字段。原来写「字段白名单」会让人以为 document 已按 schema 校验过。 -->
      <dt>草稿参数</dt>
      <dd>
        <span class="sr-mono">{{ props.item.fields.length ? props.item.fields.join('、') : '（无注册参数）' }}</span>
        <span class="sr-muted">
          —— 只是草稿动作的参数名；document 内部字段/硬界尚未注册（台账 <code>UE-cfg-03</code>）
        </span>
      </dd>
    </dl>

    <p v-if="!props.item.wired" class="sr-banner sr-banner--warning" role="status">
      该 key 的 owner（{{ props.item.owner_code }}）**adapter 未接线**：后端会明确 503，
      因此本页不提供草稿/发布入口（不是空白，也不是假按钮）。接线后自动可用。
    </p>

    <template v-else>
      <div class="sr-toolbar">
        <div class="sr-field">
          <label class="sr-field__label" :for="`scope-${props.item.config_key}`">作用域</label>
          <!--
            可选值直接取该 key 的 `allowed_scopes`（MG-14 已投影为 `scope_kinds`，
            见 `admin_configurations.py:350`）。不在这里硬编码 027/028 的差异：
            单一来源之下，`028` 只剩 `platform`，用 `scope=tenant` 发布的错配
            从选项层面就不存在，用不着等后端 422 再解释。
          -->
          <select
            :id="`scope-${props.item.config_key}`"
            v-model="scopeKind"
            class="sr-select"
          >
            <option v-for="kind in props.item.scope_kinds" :key="kind" :value="kind">{{ kind }}</option>
          </select>
        </div>
        <div v-if="needsTenant" class="sr-field">
          <label class="sr-field__label" :for="`tenant-${props.item.config_key}`">租户 ID</label>
          <input :id="`tenant-${props.item.config_key}`" v-model="tenantId" class="sr-input" />
        </div>
        <Button @click="expanded = !expanded">{{ expanded ? '收起' : '查看版本' }}</Button>
      </div>

      <template v-if="expanded">
        <States v-if="!scopeReady" kind="empty" title="租户作用域需要填写租户 ID" />
        <States v-else-if="viewQuery.isPending.value" kind="loading" title="正在读取配置版本…" />
        <States
          v-else-if="viewError"
          kind="error"
          :title="describeAdminError(viewError)"
          :description="`error=${viewError.code}${viewError.reason ? ` / reason=${viewError.reason}` : ''}`"
          :trace-id="viewError.traceId"
          retryable
          @retry="viewQuery.refetch()"
        />
        <template v-else-if="view">
          <p class="sr-muted">
            当前生效 v{{ view.active_version_no ?? '—' }}（{{ view.status ?? '无生效版本' }}），
            绑定 revision {{ view.binding_revision ?? '—' }}。
          </p>

          <p v-if="view.document_redacted" class="sr-banner sr-banner--warning" role="status">
            当前岗位不能读取该配置原文（含财务/成本字段，仅 F/A 可读）；只返回
            <code>document_redacted=true</code> 与 hash。
          </p>
          <pre v-else-if="view.document" class="cfg-json">{{ JSON.stringify(view.document, null, 2) }}</pre>
          <p v-else class="sr-muted">该作用域暂无生效版本。</p>

          <h3 class="sr-card__title">版本与变更</h3>
          <div class="sr-table-wrap">
            <table class="sr-table">
              <caption class="sr-visually-hidden">配置版本列表</caption>
              <thead>
                <tr>
                  <th scope="col">选择</th>
                  <th scope="col">版本</th>
                  <th scope="col">状态</th>
                  <th scope="col">revision</th>
                  <th scope="col">创建 / 激活</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="version in view.versions" :key="version.version_id">
                  <td>
                    <input
                      type="radio"
                      :name="`ver-${props.item.config_key}`"
                      :value="version.version_id"
                      :aria-label="`选择版本 v${version.version_no}`"
                      :checked="selectedVersionId === version.version_id"
                      @change="selectedVersionId = version.version_id"
                    />
                  </td>
                  <td class="sr-mono">v{{ version.version_no }}</td>
                  <td><span class="sr-tag">{{ version.status }}</span></td>
                  <td class="sr-mono">{{ version.revision }}</td>
                  <td>
                    {{ formatTime(version.created_at) }}
                    <div class="sr-muted">{{ formatTime(version.activated_at) }}</div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="view.versions.length === 0" class="sr-muted">
            还没有任何版本：先「新建草稿」。
          </p>

          <div class="sr-toolbar">
            <Button :disabled="!canDraft" @click="openDraft('create')">新建草稿</Button>
            <Button
              :disabled="!canDraft || !selectedVersion"
              :disabled-reason="selectedVersion ? undefined : '先选中一个版本'"
              @click="openDraft('edit')"
            >
              基于选中版本编辑
            </Button>
            <Button
              :disabled="!canDraft || !selectedVersion || props.item.object_kind === 'business_policy'"
              :disabled-reason="
                props.item.object_kind === 'business_policy'
                  ? 'business_policy 没有 sealed 状态'
                  : selectedVersion ? undefined : '先选中一个版本'
              "
              @click="openDraft('seal')"
            >
              封存选中版本
            </Button>
            <Button
              variant="primary"
              :disabled="!scopeReady || !selectedVersion || previewBusy"
              :disabled-reason="
                !scopeReady ? '租户作用域需要填写租户 ID' : selectedVersion ? undefined : '先选中一个版本'
              "
              :loading="previewBusy"
              @click="requestPreview('publish')"
            >
              预览并申请发布
            </Button>
            <Button
              :disabled="!scopeReady || !selectedVersion || previewBusy"
              :disabled-reason="
                !scopeReady ? '租户作用域需要填写租户 ID' : selectedVersion ? undefined : '先选中一个版本'
              "
              @click="requestPreview('revert')"
            >
              预览并申请回退
            </Button>
          </div>

          <p v-if="previewError" class="sr-banner sr-banner--danger" role="alert">{{ previewError }}</p>

          <div v-if="preview" class="sr-banner" role="status">
            <div>
              <p style="margin: 0">
                预检完成：风险 <code>{{ preview.risk_level }}</code>，过期时间
                {{ formatTime(preview.expires_at) }}
              </p>
              <ul class="sr-tags" style="margin-top: var(--sr-space-2)">
                <li v-for="impact in preview.impacts" :key="impact.name">
                  <span class="sr-tag" :class="impact.status === 'unknown' ? 'sr-tag--status-unknown' : ''">
                    {{ impact.name }}：{{ impact.status }}
                  </span>
                </li>
              </ul>
            </div>
          </div>

          <h3 class="sr-card__title">变更历史（MG-18，安全 diff）</h3>
          <p v-if="changesQuery.data.value?.items?.length" class="sr-muted">
            <span v-for="change in changesQuery.data.value.items" :key="change.version_id" class="cfg-change">
              v{{ change.version_no }} [{{ change.status }}]
              {{ change.changed_fields.length ? change.changed_fields.join('、') : '（无字段差异记录）' }}
            </span>
          </p>
          <p v-else class="sr-muted">暂无变更记录。</p>
        </template>
      </template>
    </template>

    <!-- 草稿（MG-16） -->
    <Dialog :open="draftAction !== null" :title="draftAction ? DRAFT_LABEL[draftAction] : '草稿'" @update:open="closeDraft">
      <div class="sr-stack">
        <p class="sr-muted">
          {{ props.item.config_key }} · {{ scopeKind }}<template v-if="needsTenant"> · {{ tenantId }}</template>
        </p>
        <div v-if="draftAction !== 'seal'" class="sr-field">
          <label class="sr-field__label" for="cfg-doc">document（JSON 对象）</label>
          <!--
            常驻提示（不是 tooltip、不是折叠说明）：这一段要一直贴在输入框上方。
            用户填错字段时不会收到任何警告——不给这个提示，等于让人误以为平台验过。
          -->
          <p class="sr-banner sr-banner--warning" role="note" :data-owner="props.item.owner_code">
            此字段由平台<strong>原样写入，不做字段校验</strong>：字段名、类型、取值范围都不会被检查，
            **不是 schema 校验**（契约要求的 per-key schema 尚未注册，见台账 <code>UE-cfg-03</code>）。
            写进去由 owner <code class="doc-owner">{{ props.item.owner_code }}</code> 在运行时读取——
            填错了崩的是它的运行时，核对字段请找该 owner。
          </p>
          <textarea id="cfg-doc" v-model="draftDocument" class="sr-input cfg-textarea" rows="10" spellcheck="false" />
          <p class="sr-field__hint">
            本页唯一的硬校验：必须能解析成 JSON <strong>对象</strong>（不是数组 / 标量 / null）——
            与后端 Pydantic 的 <code>dict[str, Any]</code> 一致，提前拦能省一次 422。
            语法错会报出行/列；语法对但字段错，这里不会拦。
            下列是草稿动作的参数名，不是 document 内部字段：
            <code>{{ props.item.fields.join('、') || '（无）' }}</code>
          </p>
        </div>
        <p v-if="draftAction !== 'create' && selectedVersion" class="sr-muted">
          基于版本 v{{ selectedVersion.version_no }}（revision {{ selectedVersion.revision }}）
        </p>
        <p v-if="draftError" class="sr-banner sr-banner--danger" role="alert">{{ draftError }}</p>
        <p v-if="draftOk" class="sr-banner sr-banner--success" role="status">{{ draftOk }}</p>
      </div>
      <template #footer>
        <Button :disabled="draftBusy" @click="closeDraft">关闭</Button>
        <Button variant="primary" :loading="draftBusy" @click="submitDraft">提交草稿</Button>
      </template>
    </Dialog>

    <!-- 发布 / 回退（MG-09，审批后生效） -->
    <ApplyOperationDialog
      :open="applyKind !== null"
      :title="applyKind === 'revert' ? '申请回退配置版本' : '申请发布配置版本'"
      :action-key="applyKind === 'revert' ? 'config.revert' : 'config.publish'"
      :target="applyTarget"
      :fields="publishFields"
      :initial="applyInitial"
      intro="发布/回退都需第二人审批；preview_token 来自刚完成的 MG-17 预检（10 分钟有效）。"
      @update:open="(open) => { if (!open) applyKind = null }"
      @applied="onApplied"
      @conflict="onConflict"
    />
  </section>
</template>

<style scoped>
.cfg-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
}

.cfg-json {
  margin: 0;
  padding: var(--sr-space-3);
  background: var(--sr-color-surface-muted);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  font-family: var(--sr-font-mono);
  font-size: 12px;
  overflow: auto;
  max-height: 320px;
}

.cfg-textarea {
  font-family: var(--sr-font-mono);
  font-size: 12px;
  resize: vertical;
}

.cfg-change {
  display: block;
  font-family: var(--sr-font-mono);
  font-size: 12px;
}
</style>
