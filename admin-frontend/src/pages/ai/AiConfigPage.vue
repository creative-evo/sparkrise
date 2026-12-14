<script setup lang="ts">
/**
 * AD-009 模型与 Prompt（MG-14 ~ MG-18 配置族）。
 *
 * 只声明「本域包含哪些 CFG 键」，其余全部由 MG-14 目录驱动
 * （owner / object_kind / scope / 审批 / 字段 / wired 都来自后端）。
 * 共用主体见 `features/manage-configuration/ConfigurationDomain.vue`。
 *
 * 另外挂一个 `model_visibility.request_change` 申请入口：
 * 目录里的 `ai.model_catalog` 是**配置**（一份目录文档），而可见性变更
 * 作用于具体的 `model_version`。两者不是同一类对象，所以单独一段，不硬塞进
 * 目录卡片里。后端参数是 4 个必填（expected_revision / requested_status /
 * preview_token / reason_code），比只看 `requested_status` 想象的多两个——
 * 按后端为准，而不是按「看起来该有几个」。
 */
import { ref } from 'vue'

import type { OperationView } from '@/shared/api/types'
import ApplyOperationDialog from '@/features/apply-operation/ApplyOperationDialog.vue'
import type { ApplyTarget, FieldSpec } from '@/features/apply-operation/types'
import {
  MODEL_VISIBILITY_NOTES,
  MODEL_VISIBILITY_STATUSES,
} from '@/shared/contracts/console-catalog'
import ConfigurationDomain from '@/features/manage-configuration/ConfigurationDomain.vue'
import Button from '@/shared/ui/Button/Button.vue'

/** `28` §5 的 AD-009 键集合（顺序与契约表一致）。 */
const CONFIG_KEYS = [
  'ai.model_catalog',
  'ai.provider_budget',
  'ai.prompt_versions',
  'ai.workflow_versions',
  'ai.prompt_bindings',
  'ai.routing_policy',
] as const

// ---------------------------------------------------------------------------
// 模型可见性变更申请（model_visibility.request_change）
// ---------------------------------------------------------------------------

const visibilityOpen = ref(false)
const visibilityError = ref<string | null>(null)

/**
 * 值域来自后端 `_MODEL_STATUSES`（三值），用 radio 而不是文本框：
 * `active` 与 `disabled` 决定模型能不能被客户看见，自由输入等于让
 * 上线/下线由一个没人定义的字符串决定。
 */
const visibilityFields: readonly FieldSpec[] = [
  {
    name: 'tenant_id',
    label: '目标租户 ID',
    required: true,
    targetField: 'tenant_id',
    hint: '模型版本挂在租户下（后端要求可信 tenant_id）；可从「租户」页复制 tenant_id。',
  },
  {
    name: 'model_version_id',
    label: '模型版本 ID（target.resource_id）',
    required: true,
    targetField: 'resource_id',
    hint: '控制台目前没有模型版本只读列表（MG-14 只有配置目录），此值需按变更工单粘贴，不要手编。',
  },
  {
    name: 'expected_revision',
    label: '期望修订号（模型版本行 revision）',
    required: true,
    hint: '同样来自工单/模型版本记录；用于乐观锁，填错会 409 而不是静默覆盖。',
  },
  {
    name: 'requested_status',
    label: '目标可见性状态',
    required: true,
    kind: 'radio',
    options: MODEL_VISIBILITY_STATUSES,
    optionLabels: {
      active: '对客户可见（active）',
      disabled: '不可见但保留配置（disabled）',
      retired: '退役（retired）',
    },
    optionNotes: MODEL_VISIBILITY_NOTES,
    hint: '只有这三个值。取值之间的合法转换由服务端按能力证据判定，本页不做判断。',
  },
  {
    name: 'preview_token',
    label: '预览凭证 preview_token（MG-17，10 分钟）',
    required: true,
    hint: '后端把 preview_token 列为必填。模型可见性的预检入口尚未接线，需粘贴工单里已取得的 token。',
  },
  {
    name: 'reason_code',
    label: '原因码（注册安全码）',
    required: true,
    ascii: true,
    maxLength: 64,
    hint: '仅可打印 ASCII，≤64 字符，如 MODEL_VISIBILITY。',
  },
]

const visibilityTarget: ApplyTarget = { resource_type: 'model_version' }

function openVisibility() {
  visibilityError.value = null
  visibilityOpen.value = true
}

async function onVisibilityApplied(_operation: OperationView) {
  // 申请已落库，审批在「运维操作」；这里没有列表可刷新（模型版本无只读端点）
  visibilityError.value = null
}

function onVisibilityConflict() {
  visibilityError.value = '模型版本已被他人变更（REVISION_CONFLICT）：请重新取最新 revision 后再申请'
}
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>模型与 Prompt</h1>
      <p class="sr-muted">模型目录/供应商预算/Prompt 与工作流版本/绑定与路由策略。草稿与发布都走受审操作；未接线的 owner 明确标不可编辑。</p>
    </header>

    <ConfigurationDomain :config-keys="CONFIG_KEYS" />

    <section class="sr-card" aria-labelledby="mv-title">
      <h2 id="mv-title" class="sr-card__title">模型可见性变更（申请）</h2>
      <p class="sr-muted">
        `model_visibility.request_change` 作用于具体模型版本，需第二人审批（MG-11）。
        目标状态只有 <code>active</code> / <code>disabled</code> / <code>retired</code> 三值——
        这是「客户能不能看到它」的开关，不接受自定义状态字符串。
      </p>
      <p class="sr-banner sr-banner--warning" role="status">
        已知缺口：控制台还没有「模型版本只读列表」接口，所以租户/模型版本/修订号
        需按工单粘贴，页面无法替你选。粘贴错一个 ID，审批人看到的就是另一条模型
        的申请——请对照工单核对。
      </p>
      <p v-if="visibilityError" class="sr-banner sr-banner--danger" role="alert">
        {{ visibilityError }}
      </p>
      <div class="sr-row">
        <Button variant="primary" @click="openVisibility">申请模型可见性变更</Button>
      </div>
    </section>

    <ApplyOperationDialog
      :open="visibilityOpen"
      title="申请模型可见性变更"
      action-key="model_visibility.request_change"
      :target="visibilityTarget"
      :fields="visibilityFields"
      intro="可见性变更会改变客户能否调用该模型，需另一位有资格人员审批；提交后不会立即生效。"
      @update:open="(open) => (visibilityOpen = open)"
      @applied="onVisibilityApplied"
      @conflict="onVisibilityConflict"
    />
  </div>
</template>
