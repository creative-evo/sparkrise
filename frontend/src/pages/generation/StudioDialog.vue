<script setup lang="ts">
/**
 * B-studio 文生视频对话框（完整流程）。
 *
 * 用户填：brand_id + 选题 + 产品资料 + 包装图（上传到 SR 对象存储）+ 时长/参数，
 * 提交后服务端把包装图签成 BV 可达的预签名 URL 并代理 BV `/ai/studio`，前端
 * 轮询 job 状态；门禁（needs_human）时可看关键帧、确认 resume（可调预算）、
 * 下载成片与字幕。
 */
import { onBeforeUnmount, ref } from 'vue'
import { api } from '@/app/providers/http'
import { createAssetUploader } from '@/features/upload-asset/uploader'
import {
  downloadStudioKeyframes,
  downloadStudioSubtitles,
  downloadStudioVideo,
  getStudioJob,
  resumeStudioJob,
  submitStudioJob,
  type StudioJobView,
  type StudioStopAfter,
} from '@/features/studio/api'
import { ApiError, toApiError } from '@/shared/api/errors'

const POLL_MS = 2000

const packshotUploader = createAssetUploader({ api })

const open = ref(false)
const brandId = ref('')
const topic = ref('')
const productDoc = ref('')
const duration = ref<15 | 30 | 60>(15)
const resolution = ref<'720p' | '1080p'>('720p')
const videoModel = ref<'seedance-2.6' | 'seedance-2.6-flash'>('seedance-2.6')
const maxVideoTokens = ref(500_000)
const stopAfter = ref<'' | StudioStopAfter>('')
const packshotRotate = ref<0 | 90 | 180 | 270>(0)
const extra = ref('')
const packshotFile = ref<File | null>(null)
const refFiles = ref<File[]>([])

const loading = ref(false)
const error = ref('')
const result = ref<StudioJobView | null>(null)
const jobId = ref('')
const commandId = ref('')

const keyframesUrl = ref('')
const keyframesLoading = ref(false)
const downloading = ref<'' | 'video' | 'subtitles'>('')
const resumeStopAfter = ref<'' | StudioStopAfter>('')
const resumeMaxTokens = ref<string | number>('')

let pollTimer: number | null = null

function onFile(e: Event) {
  const input = e.target as HTMLInputElement
  packshotFile.value = input.files?.[0] ?? null
}

function onRefFiles(e: Event) {
  const input = e.target as HTMLInputElement
  refFiles.value = Array.from(input.files ?? []).slice(0, 3)
}

function isActive(status: string | null | undefined): boolean {
  return status === 'queued' || status === 'running'
}

function stopPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

function startPolling() {
  stopPolling()
  pollTimer = window.setInterval(() => {
    void refresh(true)
  }, POLL_MS)
}

function revokeKeyframes() {
  if (keyframesUrl.value) {
    URL.revokeObjectURL(keyframesUrl.value)
    keyframesUrl.value = ''
  }
}

function closeDialog() {
  stopPolling()
  revokeKeyframes()
  open.value = false
}

onBeforeUnmount(() => {
  stopPolling()
  revokeKeyframes()
})

async function submit() {
  error.value = ''
  if (!packshotFile.value) {
    error.value = '请先选择包装图'
    return
  }
  loading.value = true
  try {
    // 同一业务意图复用 command_id：超时重试不会创建第二个 BV 任务。
    if (!commandId.value) {
      commandId.value = `ui-studio-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
    }
    // 只上传对象、不登记素材主档（不传 businessNodeId → asset=null）
    const packshot = await packshotUploader.upload(packshotFile.value, { purpose: 'packshot' })
    const refIds: string[] = []
    for (const file of refFiles.value) {
      const up = await packshotUploader.upload(file, { purpose: 'ref' })
      refIds.push(up.intent.object_id)
    }
    result.value = await submitStudioJob({
      brand_id: brandId.value,
      topic: topic.value,
      product_doc_text: productDoc.value,
      packshot_object_id: packshot.intent.object_id,
      duration_sec: Number(duration.value) as 15 | 30 | 60,
      resolution: resolution.value,
      video_model: videoModel.value,
      max_video_tokens: Number(maxVideoTokens.value),
      stop_after: stopAfter.value || null,
      packshot_rotate: packshotRotate.value,
      ref_object_ids: refIds,
      extra: extra.value.trim() || undefined,
      command_id: commandId.value,
    })
    commandId.value = ''
    jobId.value = result.value.job_id
    revokeKeyframes()
    if (isActive(result.value.status)) startPolling()
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    loading.value = false
  }
}

async function refresh(silent = false) {
  if (!jobId.value) return
  if (!silent) loading.value = true
  if (!silent) error.value = ''
  try {
    const view = await getStudioJob(jobId.value)
    result.value = view
    if (!isActive(view.status)) stopPolling()
  } catch (e) {
    if (!silent) error.value = toApiError(e as ApiError).message
  } finally {
    if (!silent) loading.value = false
  }
}

async function resume() {
  if (!jobId.value) return
  loading.value = true
  error.value = ''
  try {
    const payload: { stop_after?: StudioStopAfter; max_video_tokens?: number } = {}
    if (resumeStopAfter.value) payload.stop_after = resumeStopAfter.value
    const rawTokens = resumeMaxTokens.value
    const tokens = Number(rawTokens)
    if (String(rawTokens).trim() !== '' && Number.isFinite(tokens) && tokens > 0) {
      payload.max_video_tokens = tokens
    }
    result.value = await resumeStudioJob(jobId.value, payload)
    if (isActive(result.value.status)) startPolling()
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    loading.value = false
  }
}

async function showKeyframes() {
  if (!jobId.value) return
  keyframesLoading.value = true
  error.value = ''
  try {
    const blob = await downloadStudioKeyframes(jobId.value)
    revokeKeyframes()
    keyframesUrl.value = URL.createObjectURL(blob)
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    keyframesLoading.value = false
  }
}

function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 0)
}

async function download(kind: 'video' | 'subtitles') {
  if (!jobId.value) return
  downloading.value = kind
  error.value = ''
  try {
    const blob =
      kind === 'video' ? await downloadStudioVideo(jobId.value) : await downloadStudioSubtitles(jobId.value)
    saveBlob(blob, kind === 'video' ? `studio-${jobId.value}.mp4` : `studio-${jobId.value}.srt`)
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    downloading.value = ''
  }
}

function formatJson(value: Record<string, unknown> | null | undefined): string {
  return value ? JSON.stringify(value, null, 2) : ''
}
</script>

<template>
  <div>
    <button type="button" class="btn-secondary" @click="open = true">文生视频</button>

    <dialog v-if="open" open>
      <div class="dialog-head">
        <h3>文生视频（BV /ai/studio）</h3>
        <button type="button" class="btn-text" @click="closeDialog">关闭</button>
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

        <label>参考视频（可选，最多 3 条）</label>
        <input type="file" accept="video/*" multiple @change="onRefFiles" />

        <label>时长</label>
        <select v-model.number="duration">
          <option :value="15">15 秒</option>
          <option :value="30">30 秒</option>
          <option :value="60">60 秒</option>
        </select>

        <label>分辨率</label>
        <select v-model="resolution">
          <option value="720p">720p</option>
          <option value="1080p">1080p</option>
        </select>

        <label>视频模型</label>
        <select v-model="videoModel">
          <option value="seedance-2.6">seedance-2.6</option>
          <option value="seedance-2.6-flash">seedance-2.6-flash</option>
        </select>

        <label>视频预算 max_video_tokens（硬上限 200 万）</label>
        <input v-model.number="maxVideoTokens" type="number" min="1" max="2000000" />

        <label>人工门禁 stop_after（建议选「关键帧」：先看关键帧再出片）</label>
        <select v-model="stopAfter">
          <option value="">不设（一次跑到完成）</option>
          <option value="keyframes">关键帧（keyframes）</option>
          <option value="script">脚本（script）</option>
          <option value="facts">事实（facts）</option>
          <option value="refs">参考（refs）</option>
          <option value="video">视频（video）</option>
        </select>

        <label>包装图旋转</label>
        <select v-model.number="packshotRotate">
          <option :value="0">0°</option>
          <option :value="90">90°</option>
          <option :value="180">180°</option>
          <option :value="270">270°</option>
        </select>

        <label>额外要求 extra（可选）</label>
        <input v-model="extra" placeholder="如：目标人群：住校大学生；平台：抖音" />

        <div class="actions">
          <button type="button" class="btn-primary" :disabled="loading" @click="submit">
            {{ loading ? '提交中…' : '生成视频' }}
          </button>
          <button v-if="jobId" type="button" class="btn-secondary" :disabled="loading" @click="refresh()">
            刷新状态
          </button>
        </div>
        <p v-if="error" class="error">{{ error }}</p>
      </div>

      <div v-if="result" class="result">
        <p>
          job_id：{{ result.job_id }} · status：{{ result.status || '-' }} · stage：{{ result.stage || '-' }}
        </p>
        <p v-if="result.progress != null">progress：{{ result.progress }}%</p>
        <p v-if="result.estimated_video_tokens != null || result.spent_video_tokens != null">
          预计 / 已花视频 token：{{ result.estimated_video_tokens ?? '—' }} / {{ result.spent_video_tokens ?? '—' }}
          （预算上限 {{ result.max_video_tokens ?? '—' }}）
        </p>
        <div v-if="result.needs_human" class="gate">
          <p class="gate-title">需人工确认：{{ result.needs_human }}</p>
          <p class="gate-desc">当前阶段：{{ result.stage || '-' }} · 已暂停，等待人工放行</p>
          <p class="gate-next">下一步：先点下方「查看关键帧」核对画面，再选择门禁（默认沿用），点「继续生成（resume）」后才继续出片；已花预算不会重复消耗。</p>
        </div>
        <div v-if="result.script_problems && result.script_problems.length">
          <p class="error">脚本问题：</p>
          <ul>
            <li v-for="(problem, index) in result.script_problems" :key="index">{{ problem }}</li>
          </ul>
        </div>
        <p v-if="result.retryable">该错误可重试</p>
        <p v-if="result.error_message" class="error">{{ result.error_message }}</p>

        <template v-if="result.qa">
          <h4>质检结论（qa）</h4>
          <pre class="hint">{{ formatJson(result.qa) }}</pre>
        </template>
        <template v-if="result.manifest">
          <h4>出片凭证（manifest）</h4>
          <pre class="hint">{{ formatJson(result.manifest) }}</pre>
        </template>
        <template v-if="result.output">
          <h4>产物（output）</h4>
          <pre class="hint">{{ formatJson(result.output) }}</pre>
        </template>

        <div class="actions">
          <button v-if="jobId" type="button" class="btn-secondary" :disabled="keyframesLoading" @click="showKeyframes">
            {{ keyframesLoading ? '加载关键帧…' : '查看关键帧' }}
          </button>
          <button
            v-if="jobId && result.status === 'done'"
            type="button"
            class="btn-secondary"
            :disabled="downloading === 'video'"
            @click="download('video')"
          >
            {{ downloading === 'video' ? '下载中…' : '下载成片' }}
          </button>
          <button
            v-if="jobId && result.status === 'done'"
            type="button"
            class="btn-secondary"
            :disabled="downloading === 'subtitles'"
            @click="download('subtitles')"
          >
            {{ downloading === 'subtitles' ? '下载中…' : '下载字幕' }}
          </button>
        </div>
        <img v-if="keyframesUrl" :src="keyframesUrl" alt="关键帧拼图" style="max-width: 100%" />

        <div v-if="jobId && (result.status === 'needs_human' || result.status === 'failed')" class="actions">
          <label>继续 / 调预算</label>
          <select v-model="resumeStopAfter">
            <option value="">沿用原门禁（不额外停）</option>
            <option value="keyframes">停到关键帧</option>
            <option value="script">停到脚本</option>
            <option value="facts">停到事实</option>
            <option value="refs">停到参考</option>
            <option value="video">停到视频</option>
          </select>
          <input v-model="resumeMaxTokens" type="number" min="1" max="2000000" placeholder="可选：调高 max_video_tokens" />
          <button type="button" class="btn-primary" :disabled="loading" @click="resume">
            {{ loading ? '提交中…' : '继续生成（resume）' }}
          </button>
        </div>
      </div>
    </dialog>
  </div>
</template>
