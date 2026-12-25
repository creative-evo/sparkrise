<script setup lang="ts">
/**
 * 证据徽章（`EvidenceBadge`）：来源、采集时间、许可、过期、口径与样本提示。
 *
 * 过期或来源授权不足时明确写「已失效」文字（不只变灰/变红）；warning 只显示
 * 注册枚举对应的安全文案，绝不渲染 `evidence.warning_code` 之外的原文。
 */
import { computed } from 'vue'

import type { MarketEvidenceRef } from '@/shared/api/types'

import {
  evidenceInvalidReason,
  evidenceLines,
  evidenceProviderLabel,
  warningText,
} from '../marketRules'

const props = defineProps<{
  evidence: MarketEvidenceRef
  /** 可注入固定时间（测试过期判定）；默认当前时间。 */
  now?: number
}>()

const resolvedNow = computed(() => props.now ?? Date.now())
const lines = computed(() => evidenceLines(props.evidence, resolvedNow.value))
const invalidReason = computed(() => evidenceInvalidReason(props.evidence, resolvedNow.value))
const notice = computed(() => warningText(props.evidence.warning_code))
const groupLabel = computed(() => `证据：${evidenceProviderLabel(props.evidence.provider)}`)
</script>

<template>
  <section class="evidence-badge" :aria-label="groupLabel" :data-evidence-id="props.evidence.evidence_id">
    <header class="evidence-badge__head">
      <span class="evidence-badge__title">{{ groupLabel }}</span>
      <span v-if="invalidReason" class="evidence-badge__invalid" role="status">
        已失效：{{ invalidReason }}
      </span>
      <span v-else class="evidence-badge__valid">证据有效</span>
    </header>

    <dl class="evidence-badge__lines">
      <div v-for="line in lines" :key="line.key" class="evidence-badge__line">
        <dt>{{ line.label }}</dt>
        <dd>{{ line.text }}</dd>
      </div>
    </dl>

    <p v-if="notice" class="evidence-badge__notice" role="note">
      {{ notice.label }}：{{ notice.detail }}
    </p>
  </section>
</template>

<style scoped>
.evidence-badge {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
  padding: var(--sr-space-2, 8px) var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
  background: var(--sr-color-surface, #fff);
  font-size: 12px;
}

.evidence-badge__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-2, 8px);
}

.evidence-badge__title {
  font-weight: 600;
}

.evidence-badge__invalid {
  padding: 1px 6px;
  border: 1px solid var(--sr-color-danger, #c0392b);
  border-radius: var(--sr-radius-sm, 6px);
  color: var(--sr-color-danger, #c0392b);
}

.evidence-badge__valid {
  color: var(--sr-color-text-weak, #6b6b80);
}

.evidence-badge__lines {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: var(--sr-space-2, 8px);
  margin: 0;
}

.evidence-badge__line {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.evidence-badge__line dt {
  color: var(--sr-color-text-weak, #6b6b80);
}

.evidence-badge__line dd {
  margin: 0;
}

.evidence-badge__notice {
  margin: 0;
  color: var(--sr-color-text-weak, #6b6b80);
}
</style>
