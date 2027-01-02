<script setup lang="ts">
/**
 * B11/B12 批量变体出片对话框（最小可用版）。
 *
 * 不建复杂槽位编辑器：直接用 JSON 文本区填 B11 的 `slots` + 参数，
 * 提交后展示 batch_id 与变体清单（B12 刷新）。
 */
import { computed, ref } from 'vue'
import { submitEditBatch, getEditBatch, type EditBatchView } from '@/features/batch/api'
import { ApiError, toApiError } from '@/shared/api/errors'

const open = ref(false)
const brandId = ref('')
const loading = ref(false)
const error = ref('')
const result = ref<EditBatchView | null>(null)
const batchId = ref('')

const slotsText = ref(
  JSON.stringify(
    [
      { name: '开场', query: '开场画面', max_candidates: 3, captions: ['开场文案'] },
      { name: '过渡', query: '产品特写', max_candidates: 3, captions: ['过渡文案'] },
    ],
    null,
    2,
  ),
)
const variantCount = ref(2)
const channel = ref('douyin')

const payload = computed(() => {
  let slots: unknown
  try {
    slots = JSON.parse(slotsText.value)
  } catch {
    throw new Error('slots JSON 解析失败')
  }
  return {
    brand_id: brandId.value,
    slots,
    variant_count: variantCount.value,
    channel: channel.value || null,
    command_id: `ui-batch-${Date.now()}`,
  }
})

async function submit() {
  loading.value = true
  error.value = ''
  result.value = null
  try {
    result.value = await submitEditBatch(payload.value as never)
    batchId.value = result.value.batch_id
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    loading.value = false
  }
}

async function refresh() {
  if (!batchId.value) return
  loading.value = true
  error.value = ''
  try {
    result.value = await getEditBatch(batchId.value)
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div>
    <button type="button" class="btn-secondary" @click="open = true">批量变体</button>

    <dialog v-if="open" open>
      <div class="dialog-head">
        <h3>批量变体出片（B11/B12）</h3>
        <button type="button" class="btn-text" @click="open = false">关闭</button>
      </div>

      <div class="form">
        <label>brand_id（品牌节点 ID）</label>
        <input v-model="brandId" placeholder="如 nod_xxx" />

        <label>variant_count</label>
        <input v-model.number="variantCount" type="number" min="1" max="100" />

        <label>channel</label>
        <input v-model="channel" placeholder="douyin" />

        <label>slots（JSON · 每槽 query 或 candidates 二选一；candidates 用 chunk_id 或非空 asset_uid）</label>
        <textarea v-model="slotsText" rows="10" />

        <div class="actions">
          <button type="button" class="btn-primary" :disabled="loading" @click="submit">
            {{ loading ? '提交中…' : '提交批量' }}
          </button>
          <button v-if="batchId" type="button" class="btn-secondary" :disabled="loading" @click="refresh">
            刷新
          </button>
        </div>
        <p v-if="error" class="error">{{ error }}</p>
      </div>

      <div v-if="result" class="result">
        <p>batch_id：{{ result.batch_id }} · generated：{{ result.generated }}</p>
        <p v-if="result.shortfall_reason" class="hint">{{ result.shortfall_reason }}</p>
        <p v-if="result.status_counts && Object.keys(result.status_counts).length">
          状态统计：
          <span v-for="(count, status) in result.status_counts" :key="status">{{ status }}={{ count }} </span>
        </p>
        <ul>
          <li v-for="v in result.variants" :key="v.index">
            #{{ v.index }} — edit_id：{{ v.edit_id || '（未提交）' }} · status：{{ v.status || '-' }}
          </li>
        </ul>
        <template v-if="result.rejected_candidates && result.rejected_candidates.length">
          <h4>被拒候选（{{ result.rejected_candidates.length }} 条）</h4>
          <ul>
            <li v-for="(item, index) in result.rejected_candidates" :key="index">
              槽位 {{ item.slot ?? '-' }} · {{ item.clip_key ?? '-' }}：{{ item.reason ?? '' }}
            </li>
          </ul>
        </template>
      </div>
    </dialog>
  </div>
</template>
