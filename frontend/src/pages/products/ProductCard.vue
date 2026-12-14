<script setup lang="ts">
/**
 * 一个成品（= 一个已完成出片的生产任务）的卡片。
 *
 * 卡片**只做展示与派发**，不直接发请求：能力判断和接口调用都留在页面，
 * 这样一个页面里四个动作的权限口径只有一份，测试也只需 mock 一处。
 *
 * **每个按钮各自判断能力**（`23` §3 P-012 原文把四件事分开列）：
 * 下载/导出要 `data_view_export`，归档要 `asset_manage`，编辑要 `content_edit`。
 * 因此这里没有任何「整卡禁用」——缺一个能力只灰掉对应的那一个按钮。
 */
import { computed } from 'vue'

import { formatDateTime } from '@/shared/lib/dates'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import Button from '@/shared/ui/Button/Button.vue'
import type { GenerationTaskSummary } from '@/shared/api/types'

/** 本次会话提交的导出记录（`<script setup>` 里不能有 ES 导出，故只做内联类型）。 */
interface ExportRecordView {
  recordId: string
  status: string
  formats: string[]
}

const props = defineProps<{
  task: GenerationTaskSummary
  canEdit: boolean
  canExport: boolean
  canManage: boolean
  downloading?: boolean
  exporting?: boolean
  archiving?: boolean
  /** 本次会话里已提交的导出记录（没有查询接口，只能显示「导出中」）。 */
  exportRecord?: ExportRecordView | null
}>()

const emit = defineEmits<{
  edit: [task: GenerationTaskSummary]
  download: [task: GenerationTaskSummary]
  export: [task: GenerationTaskSummary]
  archive: [task: GenerationTaskSummary]
  versions: [task: GenerationTaskSummary]
}>()

/**
 * 状态文案**不按枚举硬编码**：后端的状态机还在演进，写死 `succeeded` 之类的
 * 字符串会在后端加一个中间态时静默显示空白。只按「有没有成品 / 有没有错误」
 * 区分，原始 `status` 原样附在后面供支持核对。
 */
const stateLabel = computed(() => {
  if (props.task.has_output) {
    return '成品'
  }
  if (props.task.error_code) {
    return '生成失败'
  }
  return '进行中'
})

const hasOutput = computed(() => props.task.has_output)

const downloadReason = computed(() => {
  if (!hasOutput.value) {
    return '任务尚未产出成品，没有可下载的对象'
  }
  return props.canExport ? undefined : '当前角色没有数据查看/导出能力（data_view_export）'
})

const exportReason = computed(() => {
  if (!hasOutput.value) {
    return '任务尚未产出成品，没有可导出的对象'
  }
  return props.canExport ? undefined : '当前角色没有数据查看/导出能力（data_view_export）'
})

const archiveReason = computed(() => {
  if (!hasOutput.value) {
    return '任务尚未产出成品，无可归档的产物'
  }
  return props.canManage ? undefined : '当前角色没有素材管理能力（asset_manage）'
})

const editReason = computed(() =>
  props.canEdit ? undefined : '当前角色没有内容编辑能力（content_edit）',
)

const versionsReason = editReason

const shortId = (value: string | null): string => (value ? value.slice(0, 8) : '—')
</script>

<template>
  <article class="product" :aria-label="`成品 ${props.task.task_id}`">
    <header class="product__head">
      <div>
        <p class="product__title">任务 {{ shortId(props.task.task_id) }}</p>
        <p class="sr-muted product__sub">
          内容 {{ shortId(props.task.content_id) }} · {{ props.task.mode }} / {{ props.task.ratio }}
        </p>
      </div>
      <span class="sr-tag" :class="{ 'sr-tag--granted': hasOutput }">{{ stateLabel }}</span>
    </header>

    <!-- 未出片时把进度摆出来：这是「进行中」，不是「已完成」 -->
    <p v-if="!hasOutput && !props.task.error_code" class="product__progress">
      进度 {{ props.task.progress }}%（服务端状态：{{ props.task.status }}）
    </p>
    <p
      v-if="props.task.error_code"
      class="product__error"
      :title="'原码 ' + props.task.error_code"
    >
      失败原因 {{ errorCodeLabel(props.task.error_code) }}（原始状态：{{ props.task.status }}）
    </p>

    <dl class="sr-dl product__meta">
      <dt>产物</dt>
      <dd>{{ shortId(props.task.artifact_id) }}</dd>
      <dt>创建</dt>
      <dd>{{ formatDateTime(props.task.created_at) }}</dd>
      <dt>完成</dt>
      <dd>{{ props.task.finished_at ? formatDateTime(props.task.finished_at) : '—' }}</dd>
      <dt>消耗</dt>
      <dd>{{ props.task.cost_points }} 点</dd>
    </dl>

    <!-- 导出是异步 run：只能显示「导出中」，没有查询接口就不假装完成 -->
    <p v-if="props.exportRecord" class="product__export">
      导出中 · 记录 {{ shortId(props.exportRecord.recordId) }}（
      {{ props.exportRecord.formats.join(' / ') }}）· 状态 {{ props.exportRecord.status }}
    </p>

    <div class="sr-row product__actions">
      <Button
        :disabled="!props.canEdit"
        :disabled-reason="editReason"
        @click="emit('edit', props.task)"
      >
        编辑
      </Button>
      <Button
        :disabled="!props.canEdit"
        :disabled-reason="versionsReason"
        @click="emit('versions', props.task)"
      >
        版本
      </Button>
      <Button
        :disabled="Boolean(downloadReason)"
        :disabled-reason="downloadReason"
        :loading="props.downloading"
        @click="emit('download', props.task)"
      >
        下载
      </Button>
      <Button
        :disabled="Boolean(exportReason)"
        :disabled-reason="exportReason"
        :loading="props.exporting"
        @click="emit('export', props.task)"
      >
        导出
      </Button>
      <Button
        variant="danger"
        :disabled="Boolean(archiveReason)"
        :disabled-reason="archiveReason"
        :loading="props.archiving"
        @click="emit('archive', props.task)"
      >
        归档
      </Button>
    </div>
  </article>
</template>

<style scoped>
.product {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-md);
  background: var(--sr-color-surface);
  padding: var(--sr-space-3);
}

.product__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-2);
}

.product__title {
  margin: 0;
  font-weight: 600;
}

.product__sub {
  margin: 2px 0 0;
  font-size: 12px;
}

.product__meta {
  font-size: 13px;
}

.product__progress,
.product__export {
  margin: 0;
  font-size: 13px;
}

.product__export {
  padding: 6px 8px;
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface-muted, #f4f5f7);
}

.product__error {
  margin: 0;
  font-size: 13px;
  color: var(--sr-color-danger);
}

.product__actions {
  flex-wrap: wrap;
}
</style>
