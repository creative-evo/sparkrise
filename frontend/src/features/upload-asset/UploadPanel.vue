<script setup lang="ts">
/**
 * 上传面板（每文件一行、独立进度、独立重试）。
 *
 * 三条刻意的措辞约束（`23` §5）：
 * 1. 进度条只反映 `loadedBytes / sizeBytes`——「已传字节」，不是「已处理」；
 * 2. 传完的文案是「已上传，等待解析」，**绝不写「已完成/已入库」**：
 *    completion 只返回 202（服务端受理），解析由 `AS-16` 另行接单；
 * 3. 有签名过期的情况要明说「正在重新获取上传链接」，不能让进度条
 *    无声地退回 0 重来。
 */
import { computed, ref } from 'vue'

import Button from '@/shared/ui/Button/Button.vue'
import { formatBytes } from '@/features/upload-asset/validate'
import type { UploadPhase } from '@/features/upload-asset/uploader'
import type { UploadRow } from '@/features/upload-asset/useUploadQueue'

const props = defineProps<{
  rows: UploadRow[]
  /** 没有 `asset_manage` 时按钮要解释原因（`23` §6）。 */
  canManage: boolean
  /**
   * 素材将挂在哪个业务节点（页面当前选中的那个）。
   *
   * 必须显示出来：上传落点决定素材进哪个项目的计数，用户看不见就会以为
   * 「传了但数量没变」是 bug（实际是挂到了别的节点）。不传则不显示这行。
   */
  targetLabel?: string | null
}>()

const emit = defineEmits<{
  pick: [files: File[]]
  retry: [id: string]
  remove: [id: string]
  clearFinished: []
}>()

const inputRef = ref<HTMLInputElement | null>(null)

const PHASE_LABEL: Record<UploadPhase, string> = {
  validating: '准备中',
  hashing: '计算校验值',
  'requesting-intent': '获取上传链接',
  uploading: '上传中',
  completing: '服务端校验',
  registering: '登记素材',
  'awaiting-parse': '已上传，准备解析',
  ingesting: '提交 AI 解析',
  parsing: 'AI 解析中',
  parsed: 'AI 解析完成',
  'parse-failed': 'AI 解析失败',
  duplicate: '内容重复，未重复登记',
  'register-failed': '字节已上传，素材未登记',
  rejected: '已拒绝（本地校验未通过）',
  failed: '上传未完成',
}

function openPicker(): void {
  if (!props.canManage) {
    return
  }
  inputRef.value?.click()
}

function onPicked(event: Event): void {
  const input = event.target as HTMLInputElement | null
  const files = input?.files ? Array.from(input.files) : []
  if (files.length > 0) {
    emit('pick', files)
  }
  // 允许再次选择同一个文件（否则 change 不会再触发）
  if (input) {
    input.value = ''
  }
}

/** 进度百分比：只用于画条，不给用户看（避免「99% 卡住」被读成处理进度）。 */
function percent(row: UploadRow): number {
  if (row.sizeBytes <= 0) {
    return 0
  }
  return Math.min(100, Math.round((row.loadedBytes / row.sizeBytes) * 100))
}

const hasFinished = computed(() =>
  props.rows.some(
    (row) =>
      row.phase === 'awaiting-parse' ||
      row.phase === 'parsed' ||
      row.phase === 'parse-failed' ||
      row.phase === 'duplicate' ||
      row.phase === 'register-failed' ||
      row.phase === 'failed' ||
      row.phase === 'rejected',
  ),
)

defineExpose({ openPicker })
</script>

<template>
  <section class="sr-card upload" aria-labelledby="upload-title">
    <header class="upload__head">
      <h2 id="upload-title" class="sr-card__title">上传素材</h2>
      <div class="sr-row">
        <Button variant="primary" :disabled="!canManage" :disabled-reason="canManage ? undefined : '当前角色没有素材管理能力'" @click="openPicker">
          选择文件
        </Button>
        <Button v-if="hasFinished" variant="ghost" @click="emit('clearFinished')">清除已结束</Button>
      </div>
    </header>

    <p class="sr-muted upload__hint">
      上传是私有直传：浏览器拿到短签名地址后直接把文件发给对象存储，文件不经过应用服务器。
      这里的进度只表示**已传字节**；登记为素材后会自动提交 AI 解析，解析结果以任务状态为准。
    </p>

    <p v-if="props.targetLabel" class="sr-muted upload__target">
      素材将挂到：<b>{{ props.targetLabel }}</b>（素材归属与计数按这个节点算；要换节点请先在页面上切换「项目」筛选）
    </p>

    <input
      ref="inputRef"
      class="upload__input"
      type="file"
      multiple
      aria-label="选择要上传的素材文件"
      @change="onPicked"
    />

    <p v-if="props.rows.length === 0" class="sr-muted">还没有选择文件。</p>

    <ul v-else class="upload__list">
      <li v-for="row in props.rows" :key="row.id" class="upload__row">
        <div class="upload__meta">
          <span class="upload__name" :title="row.name">{{ row.name }}</span>
          <span class="sr-muted upload__size">{{ formatBytes(row.sizeBytes) }}</span>
        </div>

        <progress
          v-if="row.phase === 'uploading' || row.phase === 'completing' || row.phase === 'registering'"
          class="upload__bar"
          :value="percent(row)"
          max="100"
          :aria-label="`${row.name} 已传字节`"
        />
        <progress
          v-else-if="row.phase === 'parsing'"
          class="upload__bar"
          :value="row.parseProgress ?? 0"
          max="100"
          :aria-label="`${row.name} 解析进度`"
        />
        <div class="upload__progress-text">
          <span v-if="row.phase === 'uploading'">
            已传 {{ formatBytes(row.loadedBytes) }} / {{ formatBytes(row.sizeBytes) }}
          </span>
          <span v-else-if="row.phase === 'hashing' || row.phase === 'requesting-intent' || row.phase === 'validating'">
            {{ PHASE_LABEL[row.phase] }}…
          </span>
          <span v-else-if="row.phase === 'completing'">服务端比对大小与指纹…</span>
          <span v-else-if="row.phase === 'registering'">登记素材主档…</span>
          <span v-else-if="row.phase === 'awaiting-parse'">
            已上传并登记为素材，准备提交 AI 解析（服务端校验依据：{{ row.verifiedSource || '未回报' }}）
          </span>
          <span v-else-if="row.phase === 'ingesting'">正在提交 AI 解析任务…</span>
          <span v-else-if="row.phase === 'parsing'">
            AI 解析中{{ row.parseStage ? ` · ${row.parseStage}` : '' }}{{ typeof row.parseProgress === 'number' ? ` · ${row.parseProgress}%` : '' }}
          </span>
          <span v-else-if="row.phase === 'parsed'" class="upload__done">
            AI 解析完成（服务端校验依据：{{ row.verifiedSource || '未回报' }}）
          </span>
          <span v-else-if="row.phase === 'duplicate'" class="sr-muted">
            已上传，但内容与该节点下已有素材相同，未重复登记
          </span>
          <span v-else class="upload__error">{{ row.errorMessage || PHASE_LABEL[row.phase] }}</span>
        </div>

        <p v-if="row.note" class="upload__note">{{ row.note }}</p>
        <p v-if="row.attempt > 1" class="sr-muted upload__attempt">
          第 {{ row.attempt }} 次尝试（签名过期后重新申请了上传链接）
        </p>

        <div class="sr-row upload__actions">
          <Button
            v-if="row.phase === 'failed' || row.phase === 'rejected' || row.phase === 'register-failed' || row.phase === 'parse-failed'"
            @click="emit('retry', row.id)"
          >
            {{ row.phase === 'register-failed' ? '只重试登记' : row.phase === 'parse-failed' ? '重试解析' : '重试' }}
          </Button>
          <Button
            v-if="row.phase === 'awaiting-parse' || row.phase === 'parsed' || row.phase === 'parse-failed' || row.phase === 'duplicate' || row.phase === 'register-failed' || row.phase === 'failed' || row.phase === 'rejected'"
            variant="ghost"
            @click="emit('remove', row.id)"
          >
            移除
          </Button>
        </div>
      </li>
    </ul>
  </section>
</template>


<style scoped>
.upload__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
}

.upload__hint {
  font-size: 13px;
  margin: var(--sr-space-2) 0 var(--sr-space-3);
}

.upload__target {
  font-size: 13px;
  margin: 0 0 var(--sr-space-3);
}

.upload__input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}

.upload__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.upload__row {
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  padding: var(--sr-space-3);
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-1);
}

.upload__meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sr-space-3);
}

.upload__name {
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.upload__size {
  font-size: 12px;
  flex: none;
}

.upload__bar {
  width: 100%;
  height: 6px;
}

.upload__progress-text {
  font-size: 13px;
}

.upload__done {
  color: var(--sr-color-warning);
}

.upload__error {
  color: var(--sr-color-danger);
}

.upload__note {
  margin: 0;
  font-size: 12px;
  color: var(--sr-color-warning);
}

.upload__attempt {
  margin: 0;
  font-size: 12px;
}

.upload__actions {
  margin-top: var(--sr-space-1);
}
</style>
