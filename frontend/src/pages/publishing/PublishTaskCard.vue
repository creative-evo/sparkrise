<script setup lang="ts">
/**
 * 单条发布子任务（**一个平台一张卡**）。
 *
 * 这一层刻意不聚合：`unknown` 的卡片永远只出现「待确认」和两个安全动作
 * （查单 / 转导出），不出现「已发布」「失败」这种结论性文案。
 */
import { computed } from 'vue'

import type { PublishTaskView } from '@/shared/api/types'
import { describeOutcome, describeTask } from '@/features/schedule-publish'
import { safePublishedUrl, taskStatusLabel } from '@/features/publish/rules'
import Button from '@/shared/ui/Button/Button.vue'

const props = withDefaults(
  defineProps<{
    task: PublishTaskView
    busy?: boolean
    /** 是否知道原命令号（查单要用它；否则要用户补） */
    commandKnown?: boolean
  }>(),
  { busy: false, commandKnown: false },
)

const emit = defineEmits<{ reconcile: []; export: [] }>()

const outcome = computed(() => describeOutcome(props.task))
const title = computed(() => describeTask(props.task))
/** 只把通过安全校验的 http(s) 地址渲染成外链（拒绝 javascript:/data: 等）。 */
const safeUrl = computed(() => safePublishedUrl(props.task))

const reconcileReason = computed(() =>
  props.commandKnown ? undefined : '需要原命令号：查单对话框里可以补填',
)
</script>

<template>
  <li class="ptask" :class="`ptask--${outcome.tone}`">
    <div class="ptask__head">
      <strong>{{ title }}</strong>
      <span class="ptask__badge">{{ outcome.label }}</span>
    </div>

    <p class="sr-muted ptask__explain">{{ outcome.explanation }}</p>

    <p class="sr-muted ptask__meta">
      任务 {{ props.task.publish_id }} · 本地状态 {{ taskStatusLabel(props.task.status) }}
    </p>

    <p v-if="props.task.published_url" class="ptask__url">
      平台地址：
      <a
        v-if="safeUrl"
        :href="safeUrl"
        target="_blank"
        rel="noopener noreferrer nofollow"
      >{{ props.task.published_url }}</a>
      <span v-else>{{ props.task.published_url }}（地址未通过安全校验，未渲染为链接）</span>
    </p>

    <div class="sr-row">
      <Button
        v-if="outcome.canReconcile"
        :loading="props.busy"
        :disabled-reason="reconcileReason"
        @click="emit('reconcile')"
      >
        查单
      </Button>
      <Button v-if="outcome.canExport" :disabled="props.busy" @click="emit('export')">
        转为手动导出
      </Button>
      <span v-if="outcome.tone === 'pending'" class="sr-muted">
        或先等待：稍后点「刷新列表」看回执；期间不要重新提交同一平台。
      </span>
      <span v-else-if="!outcome.canReconcile && !outcome.canExport" class="sr-muted">
        无需进一步操作
      </span>
    </div>
  </li>
</template>

<style scoped>
.ptask {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  padding: var(--sr-space-3);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-md);
  background: var(--sr-color-surface);
}

.ptask--pending {
  border-color: #e6c88a;
  background: #fdf7e8;
}

.ptask--failed,
.ptask--rejected {
  border-color: #f2b9b9;
}

.ptask__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-2);
  flex-wrap: wrap;
}

.ptask__badge {
  font-size: 13px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid currentcolor;
}

.ptask__explain,
.ptask__meta,
.ptask__url {
  margin: 0;
  font-size: 13px;
}

.ptask__url {
  word-break: break-all;
}
</style>
