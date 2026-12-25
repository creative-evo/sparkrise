<script setup lang="ts">
/**
 * 最终确认弹窗（63 §C1.2：按账号列出平台、唯一可辨识账号、版本与封面、
 * 完整可展开文案、当地时间 + 时区、执行方式与未通过项）。
 *
 * ## 为什么必须显式勾选
 *
 * 外发有外部副作用且平台侧删不掉：按钮「确认提交 N 项并准备 M 份素材」
 * 在用户勾选「明白外发后无法撤回」前保持禁用；失效/阻塞目标直接列出来，
 * 不静默剔除后继续提交。
 *
 * ## 只有导出目标时
 *
 * 所有目标均为导出/手机辅助时，按钮是「生成素材包」，只登记素材包导出
 * （AS-28），不调用 DS-03、不产生任何发布任务。
 */
import { computed, ref, watch } from 'vue'

import type { PublishCaption } from '@/shared/api/types'
import type { DeliveryMethod } from '@/features/connect-platform'
import { deliveryMethodLabel } from '@/features/connect-platform'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'

export interface ReviewTargetItem {
  paId: string
  targetKey: string
  platform: string
  platformLabel: string
  /** 脱敏后的账号标识 */
  accountLabel: string
  artifactRef: string
  coverRef: string | null
  caption: PublishCaption
  /** 墙上时间（datetime-local 原值）；空表示立即 */
  scheduleLocal: string
  scheduleTz: string
  /** 当地时间 + 时区的说明串（由调用方按所选时区给出） */
  scheduleText: string
  method: DeliveryMethod
  blockers: string[]
}

const props = withDefaults(
  defineProps<{
    open: boolean
    items: ReviewTargetItem[]
    /** 自动提交目标数（进 DS-03） */
    autoCount: number
    /** 需要准备素材包的目标数（手机辅助/仅导出） */
    exportCount: number
    /** 批次级阻塞项（能力/成品缺失等） */
    blockers?: string[]
    submitting?: boolean
    submitError?: string | null
  }>(),
  { blockers: () => [], submitting: false, submitError: null },
)

const emit = defineEmits<{
  'update:open': [boolean]
  confirm: []
}>()

const ack = ref(false)

watch(
  () => props.open,
  (open) => {
    if (open) {
      ack.value = false
    }
  },
)

const hasBlockers = computed(() => props.blockers.length > 0 || props.items.some((item) => item.blockers.length > 0))

const confirmLabel = computed(() => {
  if (props.autoCount === 0) {
    return '生成素材包'
  }
  if (props.exportCount > 0) {
    return `确认提交 ${props.autoCount} 项并准备 ${props.exportCount} 份素材`
  }
  return `确认提交 ${props.autoCount} 项`
})

const disabledReason = computed(() => {
  if (hasBlockers.value) {
    return '存在未通过的核对项，请返回修改后再核对'
  }
  if (!ack.value) {
    return '请先勾选上面的确认项'
  }
  return undefined
})

function close(): void {
  emit('update:open', false)
}
</script>

<template>
  <Dialog :open="props.open" title="核对并发布" @update:open="emit('update:open', $event)">
    <div data-testid="publish-review">
      <p class="review-summary">
        将向 <strong>{{ props.autoCount }}</strong> 个账号提交作品<template v-if="props.exportCount > 0">，并为 <strong>{{ props.exportCount }}</strong> 个账号准备素材</template>。平台接收后可能无法撤回。
      </p>

      <ul v-if="props.blockers.length" class="review-blockers" role="alert">
        <li v-for="blocker in props.blockers" :key="blocker">{{ blocker }}</li>
      </ul>

      <ul class="review-list">
        <li
          v-for="item in props.items"
          :key="item.paId"
          class="review-item"
          data-testid="review-target"
          :data-pa-id="item.paId"
          :data-target-key="item.targetKey"
        >
          <div class="review-item__head">
            <b>{{ item.platformLabel }}</b>
            <span class="muted"> · {{ item.accountLabel }}</span>
            <span class="chip" data-field="method">{{ deliveryMethodLabel(item.method) }}</span>
          </div>
          <div class="small muted">目标键：{{ item.targetKey }}</div>
          <div class="small muted">
            成品版本：{{ item.artifactRef || '（未选择成品）' }} · 封面：{{ item.coverRef || '随成片（自动）' }}
          </div>
          <div class="small muted" data-field="schedule">
            时间：{{ item.scheduleText || (item.scheduleLocal ? `未换算（时区 ${item.scheduleTz}）` : '立即发布') }}
          </div>
          <details class="review-caption">
            <summary>展开完整文案</summary>
            <div class="small">标题：{{ item.caption.title || '（无）' }}</div>
            <div class="small">正文：{{ item.caption.description || '（无）' }}</div>
            <div class="small">
              话题：{{ item.caption.tags && item.caption.tags.length ? item.caption.tags.join(' / ') : '（无）' }}
            </div>
          </details>
          <ul v-if="item.blockers.length" class="review-blockers" role="alert">
            <li v-for="blocker in item.blockers" :key="blocker">{{ blocker }}</li>
          </ul>
        </li>
      </ul>

      <p class="warn">
        外发不可撤回：内容一旦发出，本系统无法从平台删除，只能到平台侧人工处理。
        「已受理」不代表已发出，也不代表已公开；结果以发布记录里的平台证据为准。
      </p>
      <label class="checkline">
        <input v-model="ack" type="checkbox" data-testid="review-ack" />
        <span>我确认成品版本与各账号文案，明白外发后无法撤回</span>
      </label>
      <p v-if="props.submitError" class="warn" role="alert">{{ props.submitError }}</p>
    </div>

    <template #footer>
      <Button @click="close">返回修改</Button>
      <Button
        variant="danger"
        :loading="props.submitting"
        :disabled="Boolean(disabledReason)"
        :disabled-reason="disabledReason"
        @click="emit('confirm')"
      >
        {{ confirmLabel }}
      </Button>
    </template>
  </Dialog>
</template>

<style scoped>
.review-summary {
  margin: 0 0 8px;
  font-size: 14px;
}

.review-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 340px;
  overflow: auto;
}

.review-item {
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  padding: 8px 10px;
  background: var(--sr-color-surface);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.review-item__head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.review-caption {
  margin-top: 4px;
}

.review-caption summary {
  cursor: pointer;
  font-size: 12px;
  color: var(--sr-color-primary);
}

.review-blockers {
  margin: 4px 0 0;
  padding-left: 18px;
  color: var(--sr-color-danger);
  font-size: 12px;
}

.warn {
  margin: 10px 0 0;
  padding: 8px 10px;
  border: 1px solid var(--sr-color-warning-weak);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-warning-weak);
  color: var(--sr-color-warning);
  font-size: 12px;
  line-height: 1.6;
}

.checkline {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 10px;
  font-size: 13px;
}

.small {
  font-size: 12px;
  line-height: 1.6;
}

.muted {
  color: var(--sr-color-text-muted);
}
</style>
