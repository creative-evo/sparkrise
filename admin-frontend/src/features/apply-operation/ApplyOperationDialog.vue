<script setup lang="ts">
/**
 * 受审操作申请对话框（MG-09）。
 *
 * 一个对话框服务所有「申请类」动作：字段由 `fields` 描述、值从 `initial`
 * 预填（通常是服务端返回的 revision 等只读值）。
 *
 * 三条与其它页面一致的红线：
 * 1. **不判断「我能不能申请」**：提交由服务端返回 `AUTH_SCOPE_MISSING` /
 *    `AUTH_MFA_REQUIRED`，这里只按 reason 给出「该找谁重验」的提示；
 * 2. **一次意图一个幂等键**：重试时复用同一个键（对话框每次打开生成一次），
 *    否则后端会当成两次意图；
 * 3. **409 CAS 冲突只给「刷新并关闭」**：用同一份 expected_revision 重试
 *    逻辑上必然再冲突，给重试按钮等于把人往死胡同引。
 */
import { computed, reactive, ref, watch } from 'vue'

import { api, ENDPOINTS } from '@/app/providers/http'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { parseRevisionOrNull } from '@/shared/api/revision'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import { REASON } from '@/shared/api/types'
import type { OperationView } from '@/shared/api/types'
import type { ApplyRequest, ApplyTarget, FieldSpec } from './types'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'

const props = defineProps<{
  open: boolean
  title: string
  actionKey: string
  target: ApplyTarget
  fields: readonly FieldSpec[]
  /** 预填值（只读字段一般来自服务端行数据）。 */
  initial?: Record<string, string>
  /** 顶部说明（例如「批准前请核对参数」）。 */
  intro?: string
  /**
   * 阻塞原因：例如「取不到点数账户 revision」。
   * 有值时**禁用提交并显示原因**——绝不退回「可手填 CAS 值」，
   * 因为用户不可能知道正确的版本号，手填等于让他编一个。
   */
  blockedReason?: string
  /**
   * 跨字段闸门：返回字符串表示「现在不能提交」并显示原因，返回 null 表示放行。
   *
   * 为什么放在对话里而不是各页面各写一遍提交按钮：`safety.pause_new_actions`
   * 要求「至少真的暂停点东西」（`31:708`）。三项都不选就提交，等于拿一次
   * 双人审批和一条审计事件换一份什么都没停的暂停——后端会 422，但用户已经
   * 走完了整个表单。闸门在这里，是**提前**让人看见而不是事后吃 422。
   * 后端仍会再校验（前端校验从不代替服务端）。
   */
  guard?: (parameters: Record<string, unknown>) => string | null
}>()

const emit = defineEmits<{
  'update:open': [boolean]
  /** 申请成功：父级据此刷新列表。 */
  applied: [OperationView]
  /** CAS 冲突：父级应刷新数据（对话框自行关闭）。 */
  conflict: []
}>()

const values = reactive<Record<string, string>>({})
/** multiselect 的值（数组：role_codes / blocked_actions）。 */
const lists = reactive<Record<string, string[]>>({})
/**
 * checkbox 的值：只有 `true` / `false` 两种内存状态。
 * 提交时 `true` 才写进 payload，`false` **整个字段不出现**——
 * 与「`false` 是合法的否」区分开（后端：pause_* 若提供只能为 true）。
 */
const flags = reactive<Record<string, boolean>>({})
const issues = ref<Record<string, string>>({})
const submitting = ref(false)
const errorMessage = ref<string | null>(null)
const traceId = ref<string | null>(null)
const conflict = ref(false)
const result = ref<OperationView | null>(null)
/** 一次「打开 → 关闭」算一次业务意图：键在此范围内复用。 */
let idempotencyKey = ''

function reset() {
  for (const key of Object.keys(values)) {
    delete values[key]
  }
  for (const key of Object.keys(lists)) {
    delete lists[key]
  }
  for (const key of Object.keys(flags)) {
    delete flags[key]
  }
  for (const field of props.fields) {
    values[field.name] = props.initial?.[field.name] ?? ''
    lists[field.name] = []
    flags[field.name] = false
  }
  issues.value = {}
  errorMessage.value = null
  traceId.value = null
  conflict.value = false
  result.value = null
  idempotencyKey = newIdempotencyKey()
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      reset()
    }
  },
  { immediate: true },
)

/**
 * 只读预填值可能比对话框晚到：`safety.pause_new_actions` 的
 * `expected_revision` 来自 MG-15 的当前生效版本，用户完全可能在请求还没回来
 * 时就把对话框打开了。早到就落空，晚到的值必须补上——但只补**空着的只读字段**，
 * 绝不覆盖用户已经改过的内容。
 */
watch(
  () => props.initial,
  (next) => {
    if (!props.open || !next) {
      return
    }
    for (const field of props.fields) {
      if (field.readonly && (values[field.name] ?? '') === '') {
        values[field.name] = next[field.name] ?? ''
      }
    }
  },
  { deep: true },
)

/**
 * 条件字段是否可见（`when` 未设则恒可见）。
 * 校验与提交都基于**可见字段**：隐藏的字段既不校验也不发送，
 * 否则 unknown 的退款对账会被逼着填不存在的银行流水号。
 */
/**
 * 修订号字段（`expected_revision` / `expected_account_revision` / `expected_binding_revision` …）。
 * 后端 `26` 对应列是 `BIGINT UNSIGNED`，`31:27` 要求正十进制字符串（`^[1-9][0-9]*$` 且 <= uint64）。
 * 只按字段名识别，值始终按字符串提交，绝不 `Number()`。
 */
function isRevisionField(field: FieldSpec): boolean {
  return /(^|_)revision$/.test(field.name)
}

function isVisible(field: FieldSpec): boolean {
  if (!field.when) {
    return true
  }
  const current = (values[field.when.field] ?? '').trim()
  return field.when.equals.includes(current)
}

const visibleFields = computed(() => props.fields.filter(isVisible))

/** 必填校验 + 类型校验（JSON 必须能解析成对象，整数/小数不做浮点换算）。 */
function validate(): boolean {
  const next: Record<string, string> = {}
  for (const field of visibleFields.value) {
    // 组控件没有「文本值」，必填检查看自己的容器
    if (field.kind === 'multiselect') {
      if (field.required && (lists[field.name] ?? []).length === 0) {
        next[field.name] = '至少选一项'
      }
      continue
    }
    if (field.kind === 'checkbox') {
      if (field.required && !flags[field.name]) {
        next[field.name] = '必须勾选'
      }
      continue
    }
    const raw = (values[field.name] ?? '').trim()
    if (field.required && raw === '') {
      next[field.name] = '必填'
      continue
    }
    if (raw === '') {
      continue
    }
    // 有 options 的字段只能是其中之一：手打/程序化塞进来的值在这里挡掉，
    // 不让它变成一次「服务端才知道非法」的申请
    if (field.options && !field.options.includes(raw)) {
      next[field.name] = '只能从给定选项中选择'
      continue
    }
    if (isRevisionField(field)) {
      if (parseRevisionOrNull(raw) === null) {
        next[field.name] = '必须是 ≥ 1 的十进制修订号（不超过 18446744073709551615）'
      }
      continue
    }
    if (field.kind === 'json') {
      try {
        const parsed: unknown = JSON.parse(raw)
        if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
          next[field.name] = '必须是 JSON 对象（不是数组/标量）'
        }
      } catch {
        next[field.name] = 'JSON 解析失败，请检查括号与引号'
      }
    }
    if (field.ascii && !/^[\x20-\x7E]*$/.test(raw)) {
      next[field.name] = '只接受可打印 ASCII（注册安全码，如 OPS_REQUEST）'
    }
    if (field.maxLength && raw.length > field.maxLength) {
      next[field.name] = `不超过 ${field.maxLength} 个字符`
    }
    if (field.kind === 'integer' && !/^-?\d+$/.test(raw)) {
      next[field.name] = '必须是整数（十进制字符串）'
    }
    if (field.kind === 'decimal' && !/^-?\d+(\.\d{1,2})?$/.test(raw)) {
      next[field.name] = '必须是精确到分的小数（如 12.30）'
    }
  }
  issues.value = next
  return Object.keys(next).length === 0
}

/** 按字段描述组装 parameters：空的可选字段不发送（后端 extra=forbid）。 */
function buildParameters(): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const field of visibleFields.value) {
    if (field.targetField) {
      // target 的组成部分不进 parameters（后端参数白名单是 extra=forbid）
      continue
    }
    if (field.kind === 'multiselect') {
      const list = lists[field.name] ?? []
      // 空数组不发：可选组留空时后端看到的是「没提这件事」，
      // 而不是「提了一个空集合」（后者会被 422：必须非空）
      if (list.length > 0) {
        out[field.name] = [...list]
      }
      continue
    }
    if (field.kind === 'checkbox') {
      // 只有勾上才发 true；不勾**整个字段不出现**。
      // 发 false 会让 safety.pause_new_actions 变成「声明不暂停」→ 422，
      // 更糟的是它长得像一条暂停记录。
      if (flags[field.name]) {
        out[field.name] = true
      }
      continue
    }
    const raw = (values[field.name] ?? '').trim()
    if (raw === '') {
      continue
    }
    if (isRevisionField(field)) {
      // 原样提交十进制字符串（validate 已用 parseRevisionOrNull 校验）
      const revision = parseRevisionOrNull(raw)
      if (revision !== null) {
        out[field.name] = revision
      }
      continue
    }
    if (field.kind === 'json') {
      out[field.name] = JSON.parse(raw) as unknown
    } else if (field.kind === 'boolean') {
      // 后端参数是 JSON boolean，不能把 "true" 当字符串提交
      out[field.name] = raw === 'true'
    } else {
      out[field.name] = raw
    }
  }
  return out
}

/** 提交前的整单闸门（例如 safety.pause 的「至少一项」）。空串当没有。 */
const guardMessage = computed<string | null>(() => {
  const message = props.guard?.(buildParameters()) ?? null
  return message && message.trim() !== '' ? message : null
})

/** 最终 target：父级给的静态部分 + 表单里收集的部分（如 model_version_id）。 */
function buildTarget(): ApplyTarget {
  const merged: ApplyTarget = { ...props.target }
  for (const field of visibleFields.value) {
    if (!field.targetField) {
      continue
    }
    const raw = (values[field.name] ?? '').trim()
    if (raw !== '') {
      merged[field.targetField] = raw
    }
  }
  return merged
}

async function submit() {
  if (!validate()) {
    return
  }
  submitting.value = true
  errorMessage.value = null
  traceId.value = null
  conflict.value = false
  try {
    const request: ApplyRequest = {
      action_key: props.actionKey,
      target: buildTarget(),
      parameters: buildParameters(),
    }
    const created = await api.post<OperationView>(ENDPOINTS.operations, request, {
      idempotencyKey,
    })
    result.value = created
    emit('applied', created)
  } catch (error) {
    if (error instanceof ApiError) {
      conflict.value = error.reason === REASON.revisionConflict
      errorMessage.value = conflict.value
        ? '数据已被他人变更（reason=REVISION_CONFLICT），请刷新后重新发起'
        : describeAdminError(error)
      traceId.value = error.traceId || null
    } else {
      errorMessage.value = '申请未完成，请稍后重试'
    }
  } finally {
    submitting.value = false
  }
}

function close() {
  if (submitting.value) {
    return
  }
  emit('update:open', false)
}

function refreshAndClose() {
  emit('update:open', false)
  emit('conflict')
}

const canSubmit = computed(
  () =>
    !submitting.value &&
    result.value === null &&
    !props.blockedReason &&
    guardMessage.value === null,
)
</script>

<template>
  <Dialog :open="props.open" :title="props.title" @update:open="close">
    <!--
      关闭时整块不渲染：否则一张没打开的申请表仍把「提交申请」和所有可选值
      放在 DOM 里（原生 <dialog> 只是视觉隐藏），读屏/页内查找会摸到不存在
      的表单，测试也会把隐藏字段当成页面内容。
    -->
    <div v-if="props.open" class="sr-stack">
      <p v-if="props.intro" class="sr-muted">{{ props.intro }}</p>

      <p v-if="props.blockedReason" class="sr-banner sr-banner--danger" role="alert">
        {{ props.blockedReason }}
      </p>

      <p class="sr-muted">
        提交后状态为 <code>pending_approval</code>；需另一位有资格的人员审批（不能自批），
        岗位与 MFA 由服务端校验。
      </p>

      <div v-if="result" class="sr-banner sr-banner--success" role="status">
        <div>
          <p style="margin: 0">
            已提交申请：操作号 <code>{{ result.operation_id }}</code>，状态
            <code>{{ result.status }}</code>。
          </p>
          <p class="sr-muted" style="margin: 0">
            请到「运维操作」核对参数并审批；在此之前不会产生任何副作用。
          </p>
        </div>
      </div>

      <template v-else>
        <p v-if="guardMessage" class="sr-banner sr-banner--warning" role="status">
          {{ guardMessage }}
        </p>

        <div v-for="field in visibleFields" :key="field.name" class="sr-field">
          <!-- 复选框组：数组值，只能选给定枚举 -->
          <template v-if="field.kind === 'multiselect'">
            <span :id="`apply-${field.name}-label`" class="sr-field__label">
              {{ field.label }}<span v-if="field.required" aria-hidden="true"> *</span>
            </span>
            <div class="sr-choices" role="group" :aria-labelledby="`apply-${field.name}-label`">
              <label
                v-for="option in field.options ?? []"
                :key="option"
                class="sr-choice"
              >
                <input
                  :id="`apply-${field.name}-${option}`"
                  v-model="lists[field.name]"
                  type="checkbox"
                  :value="option"
                  :disabled="submitting"
                />
                <span class="sr-choice__body">
                  <span class="sr-choice__label">
                    {{ field.optionLabels?.[option] ?? option }}
                    <code v-if="field.optionLabels?.[option]" class="sr-choice__code">{{
                      option
                    }}</code>
                  </span>
                  <span v-if="field.optionNotes?.[option]" class="sr-choice__note">{{
                    field.optionNotes[option]
                  }}</span>
                </span>
              </label>
            </div>
          </template>

          <!-- 单选组：三选一之类，值是枚举本身 -->
          <template v-else-if="field.kind === 'radio'">
            <span :id="`apply-${field.name}-label`" class="sr-field__label">
              {{ field.label }}<span v-if="field.required" aria-hidden="true"> *</span>
            </span>
            <div class="sr-choices" role="radiogroup" :aria-labelledby="`apply-${field.name}-label`">
              <label v-for="option in field.options ?? []" :key="option" class="sr-choice">
                <input
                  :id="`apply-${field.name}-${option}`"
                  v-model="values[field.name]"
                  type="radio"
                  :value="option"
                  :disabled="submitting"
                />
                <span class="sr-choice__body">
                  <span class="sr-choice__label">
                    {{ field.optionLabels?.[option] ?? option }}
                    <code v-if="field.optionLabels?.[option]" class="sr-choice__code">{{
                      option
                    }}</code>
                  </span>
                  <span v-if="field.optionNotes?.[option]" class="sr-choice__note">{{
                    field.optionNotes[option]
                  }}</span>
                </span>
              </label>
            </div>
          </template>

          <!-- 单个复选框：勾上 = true，不勾 = 不发这个字段 -->
          <template v-else-if="field.kind === 'checkbox'">
            <label class="sr-choice">
              <input
                :id="`apply-${field.name}`"
                v-model="flags[field.name]"
                type="checkbox"
                :disabled="submitting"
              />
              <span class="sr-choice__body">
                <span class="sr-choice__label">
                  {{ field.label }}<span v-if="field.required" aria-hidden="true"> *</span>
                </span>
                <span v-if="field.optionNotes?.['true']" class="sr-choice__note">{{
                  field.optionNotes['true']
                }}</span>
              </span>
            </label>
          </template>

          <template v-else>
            <label class="sr-field__label" :for="`apply-${field.name}`">
              {{ field.label }}<span v-if="field.required" aria-hidden="true"> *</span>
            </label>

            <select
              v-if="field.kind === 'select'"
              :id="`apply-${field.name}`"
              v-model="values[field.name]"
              class="sr-select"
              :disabled="submitting || field.readonly"
            >
              <option v-for="option in field.options ?? []" :key="option" :value="option">
                {{ option }}
              </option>
            </select>

            <textarea
              v-else-if="field.kind === 'json'"
              :id="`apply-${field.name}`"
              v-model="values[field.name]"
              class="sr-input sr-textarea"
              rows="8"
              spellcheck="false"
              :disabled="submitting"
            />

            <input
              v-else
              :id="`apply-${field.name}`"
              v-model="values[field.name]"
              class="sr-input"
              :class="{ 'sr-input--readonly': field.readonly }"
              :readonly="field.readonly"
              :maxlength="field.maxLength"
              :disabled="submitting"
              :inputmode="isRevisionField(field) ? 'numeric' : field.kind === 'integer' || field.kind === 'decimal' ? 'decimal' : undefined"
            />
          </template>

          <p v-if="issues[field.name]" class="sr-field__error">{{ issues[field.name] }}</p>
          <p v-else-if="field.hint" class="sr-field__hint">{{ field.hint }}</p>
        </div>
      </template>

      <div v-if="errorMessage" class="sr-banner sr-banner--danger" role="alert">
        <div class="sr-stack" style="gap: var(--sr-space-2)">
          <p style="margin: 0">
            {{ errorMessage }}
            <template v-if="traceId">（追踪编号 <code>{{ traceId }}</code>）</template>
          </p>
          <!-- 冲突只能靠刷新取新版本；重试同一份参数必然再冲突 -->
          <div v-if="conflict">
            <Button @click="refreshAndClose">刷新数据并关闭</Button>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <template v-if="props.open">
        <Button v-if="result" variant="primary" @click="close">关闭</Button>
        <template v-else>
          <Button :disabled="submitting" @click="close">取消</Button>
          <Button variant="primary" :loading="submitting" :disabled="!canSubmit" @click="submit">
            提交申请
          </Button>
        </template>
      </template>
    </template>
  </Dialog>
</template>

<style scoped>
.sr-textarea {
  font-family: var(--sr-font-mono);
  font-size: 12px;
  resize: vertical;
}

.sr-input--readonly {
  background: var(--sr-color-surface-muted);
  color: var(--sr-color-text-muted);
}

/* 组控件：选项竖排，每个选项带一句语义说明（选错一次就是一次真实迁移） */
.sr-choices {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  margin-top: var(--sr-space-1);
}

.sr-choice {
  display: flex;
  align-items: flex-start;
  gap: var(--sr-space-2);
  cursor: pointer;
}

.sr-choice__body {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.sr-choice__label {
  display: inline-flex;
  align-items: baseline;
  gap: var(--sr-space-1);
}

.sr-choice__code {
  font-family: var(--sr-font-mono);
  font-size: 11px;
  color: var(--sr-color-text-muted);
}

.sr-choice__note {
  font-size: 12px;
  color: var(--sr-color-text-muted);
}
</style>
