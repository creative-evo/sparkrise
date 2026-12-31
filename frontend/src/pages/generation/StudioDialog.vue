<script setup lang="ts">
/**
 * B-studio 文生视频对话框（最小可用版）。
 *
 * 用户填：brand_id + 选题 + 产品资料 + 包装图（上传到 SR 对象存储）+ 时长，
 * 提交后服务端把包装图签成 BV 可达的预签名 URL 并代理 BV `/ai/studio`，
 * 前端轮询 job 状态直到出片。
 */
import { ref } from 'vue'
import { api } from '@/app/providers/http'
import { createAssetUploader } from '@/features/upload-asset/uploader'
import { submitStudioJob, getStudioJob, type StudioJobView } from '@/features/studio/api'
import { ApiError, toApiError } from '@/shared/api/errors'

const packshotUploader = createAssetUploader({ api })

const open = ref(false)
const brandId = ref('')
const topic = ref('')
const productDoc = ref('')
const duration = ref<15 | 30 | 60>(15)
const packshotFile = ref<File | null>(null)
const loading = ref(false)
const error = ref('')
const result = ref<StudioJobView | null>(null)
const jobId = ref('')

function onFile(e: Event) {
  const input = e.target as HTMLInputElement
  packshotFile.value = input.files?.[0] ?? null
}

async function submit() {
  loading.value = true
  error.value = ''
  result.value = null
  try {
    if (!packshotFile.value) throw new Error('请先选择包装图')
    // 只上传对象、不登记素材主档（不传 businessNodeId → asset=null）
    const up = await packshotUploader.upload(packshotFile.value, { purpose: 'packshot' })
    const objectId = up.intent.object_id
    result.value = await submitStudioJob({
      brand_id: brandId.value,
      topic: topic.value,
      product_doc_text: productDoc.value,
      packshot_object_id: objectId,
      duration_sec: Number(duration.value) as 15 | 30 | 60,
      command_id: `ui-studio-${Date.now()}`,
    })
    jobId.value = result.value.job_id
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    loading.value = false
  }
}

async function refresh() {
  if (!jobId.value) return
  loading.value = true
  error.value = ''
  try {
    result.value = await getStudioJob(jobId.value)
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div>
    <button type="button" class="btn-secondary" @click="open = true">文生视频</button>

    <dialog v-if="open" open>
      <div class="dialog-head">
        <h3>文生视频（BV /ai/studio）</h3>
        <button type="button" class="btn-text" @click="open = false">关闭</button>
      </div>

      <div class="form">
        <label>brand_id（品牌节点 ID）</label>
        <input v-model="brandId" placeholder="如 nod_xxx" />

        <label>选题 topic</label>
        <input v-model="topic" placeholder="如：学生党宿舍的一顿热饭" />

        <label>产品资料（卖点 / 禁用词 / 免责说明）</label>
        <textarea v-model="productDoc" rows="4" />

        <label>包装图（上传到 SR 对象存储）</label>
        <input type="file" accept="image/*" @change="onFile" />

        <label>时长</label>
        <select v-model.number="duration">
          <option :value="15">15 秒</option>
          <option :value="30">30 秒</option>
          <option :value="60">60 秒</option>
        </select>

        <div class="actions">
          <button type="button" class="btn-primary" :disabled="loading" @click="submit">
            {{ loading ? '提交中…' : '生成视频' }}
          </button>
          <button v-if="jobId" type="button" class="btn-secondary" :disabled="loading" @click="refresh">
            刷新状态
          </button>
        </div>
        <p v-if="error" class="error">{{ error }}</p>
      </div>

      <div v-if="result" class="result">
        <p>job_id：{{ result.job_id }} · status：{{ result.status || '-' }} · stage：{{ result.stage || '-' }}</p>
        <p v-if="result.progress != null">progress：{{ result.progress }}</p>
        <p v-if="result.error_message" class="error">{{ result.error_message }}</p>
        <pre v-if="result.output" class="hint">{{ JSON.stringify(result.output, null, 2) }}</pre>
      </div>
    </dialog>
  </div>
</template>
