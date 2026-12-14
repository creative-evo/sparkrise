<script setup lang="ts">
/**
 * 导出申请对话框（AS-28）。
 *
 * 这里只做表单，不发请求：接口调用留在页面，方便集中判断能力与展示结果。
 *
 * `business_node_id` 是服务端**必填**字段（导出记录的归属节点），但任务列表
 * 投影里没有它——只有产物详情（AS-26）带。所以能取到就预填，取不到就让
 * 用户手填，而不是偷偷填 `undefined` 让请求 422。
 *
 * 另外：导出是**异步 run**，提交成功只等于「已受理」，本对话框不承诺完成。
 */
import { computed, ref, watch } from 'vue'

import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'

const props = defineProps<{
  open: boolean
  artifactLabel: string
  /** 从产物详情取到的节点（没有就空串） */
  defaultBusinessNodeId: string
  /** 取产物详情中 / 是否因此给了「无法自动带出」的解释 */
  resolving?: boolean
  submitting?: boolean
  error?: string | null
}>()

const emit = defineEmits<{
  'update:open': [boolean]
  submit: [payload: { businessNodeId: string; formats: string[] }]
}>()

const businessNodeId = ref('')
const formatsText = ref('pdf')
const localError = ref<string | null>(null)

watch(
  () => props.open,
  (open) => {
    if (!open) {
      return
    }
    businessNodeId.value = props.defaultBusinessNodeId
    formatsText.value = 'pdf'
    localError.value = null
  },
  { immediate: true },
)

// 详情是异步取回来的，打开后才填得上
watch(
  () => props.defaultBusinessNodeId,
  (value) => {
    if (props.open && value) {
      businessNodeId.value = value
    }
  },
)

const formats = computed(() =>
  formatsText.value
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean),
)

function submit(): void {
  if (!businessNodeId.value.trim()) {
    localError.value = '业务节点是导出记录的必填归属，请填写或让有素材管理能力的同事核对节点 ID'
    return
  }
  localError.value = null
  emit('submit', {
    businessNodeId: businessNodeId.value.trim(),
    formats: formats.value.length ? formats.value : ['pdf'],
  })
}
</script>

<template>
  <Dialog :open="props.open" title="申请导出" @update:open="emit('update:open', $event)">
    <p class="sr-muted export__hint">
      产物 {{ props.artifactLabel }} · 导出是异步任务，提交后只进入「导出中」；
      服务端暂未提供导出状态查询接口，完成后需重新下载。
    </p>

    <label class="sr-field">
      <span class="sr-field__label">业务节点（business_node_id）</span>
      <input v-model="businessNodeId" class="sr-input" type="text" placeholder="节点 ID" />
    </label>
    <p v-if="props.resolving" class="sr-muted export__note">正在从产物详情带出业务节点…</p>
    <p v-else-if="!props.defaultBusinessNodeId" class="sr-muted export__note">
      当前角色没有素材管理能力（asset_manage），无法列出/读取业务节点，请手填。
    </p>

    <label class="sr-field">
      <span class="sr-field__label">格式（逗号分隔，服务端默认 pdf）</span>
      <input v-model="formatsText" class="sr-input" type="text" placeholder="pdf, mp4" />
    </label>

    <p v-if="localError || props.error" class="sr-field__error">{{ localError ?? props.error }}</p>

    <template #footer>
      <Button @click="emit('update:open', false)">取消</Button>
      <Button variant="primary" :loading="props.submitting" @click="submit">提交导出</Button>
    </template>
  </Dialog>
</template>

<style scoped>
.export__hint {
  margin-top: 0;
  font-size: 13px;
}

.export__note {
  margin: -4px 0 var(--sr-space-3);
  font-size: 12px;
}
</style>
