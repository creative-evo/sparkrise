<script setup lang="ts">
/**
 * B-briefs 脚本规划对话框（BV `/ai/briefs/plan` 代理）。
 *
 * 一句话需求 → 多候选脚本 + 审批卡（guardrails / 库存 / rubric / 推荐）。
 * plan 状态存 BV，SR 不落库；前端轮询到 done/failed，card / candidates 原样展示。
 */
import { onBeforeUnmount, ref } from 'vue'
import {
  getBriefPlan,
  submitBriefPlan,
  type BriefPlanCandidate,
  type BriefPlanView,
} from '@/features/brief-plan/api'
import { ApiError, toApiError } from '@/shared/api/errors'

const POLL_MS = 2000

const open = ref(false)
const brandId = ref('')
const brief = ref('')
const n = ref(3)
const platform = ref('')
const durationSec = ref('')
const assetUidsText = ref('')

const loading = ref(false)
const error = ref('')
const result = ref<BriefPlanView | null>(null)
const planId = ref('')
const commandId = ref('')
let pollTimer: number | null = null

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

function closeDialog() {
  stopPolling()
  open.value = false
}

onBeforeUnmount(stopPolling)

function candidates(): BriefPlanCandidate[] {
  return result.value?.candidates ?? []
}

function formatValue(value: unknown): string {
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

async function submit() {
  error.value = ''
  if (!brandId.value.trim() || !brief.value.trim()) {
    error.value = '请填写 brand_id 与 brief'
    return
  }
  loading.value = true
  try {
    if (!commandId.value) {
      commandId.value = `ui-brief-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
    }
    const assetUids = assetUidsText.value
      .split(',')
      .map((item) => item.trim())
      .filter((item) => item !== '')
    const seconds = Number(durationSec.value)
    result.value = await submitBriefPlan({
      brand_id: brandId.value.trim(),
      brief: brief.value.trim(),
      n: Number(n.value),
      platform: platform.value.trim() || null,
      duration_sec: Number.isFinite(seconds) && seconds > 0 ? seconds : null,
      asset_uids: assetUids.length ? assetUids : null,
      command_id: commandId.value,
    })
    commandId.value = ''
    planId.value = result.value.plan_id
    if (isActive(result.value.status)) startPolling()
  } catch (e) {
    error.value = toApiError(e as ApiError).message
  } finally {
    loading.value = false
  }
}

async function refresh(silent = false) {
  if (!planId.value) return
  if (!silent) loading.value = true
  if (!silent) error.value = ''
  try {
    const view = await getBriefPlan(planId.value)
    result.value = view
    if (!isActive(view.status)) stopPolling()
  } catch (e) {
    if (!silent) error.value = toApiError(e as ApiError).message
  } finally {
    if (!silent) loading.value = false
  }
}
</script>

<template>
  <div>
    <button type="button" class="btn-secondary" @click="open = true">脚本规划</button>

    <dialog v-if="open" open>
      <div class="dialog-head">
        <h3>脚本规划（BV /ai/briefs/plan）</h3>
        <button type="button" class="btn-text" @click="closeDialog">关闭</button>
      </div>

      <div class="form">
        <label>brand_id（品牌节点 ID）</label>
        <input v-model="brandId" placeholder="如 nod_xxx" />

        <label>一句话需求 brief</label>
        <textarea v-model="brief" rows="3" placeholder="如：住校大学生晚自习后 10 分钟吃上热饭，评论区领券" />

        <label>候选条数 n（1–5）</label>
        <input v-model.number="n" type="number" min="1" max="5" />

        <label>平台 platform（可选）</label>
        <input v-model="platform" placeholder="如 douyin / xiaohongshu" />

        <label>时长 duration_sec（可选）</label>
        <input v-model="durationSec" type="number" min="1" max="600" placeholder="如 15 / 30" />

        <label>限定素材 asset_uids（可选，逗号分隔；留空 = 该品牌全部已入库素材）</label>
        <input v-model="assetUidsText" placeholder="ast_xxx, ast_yyy" />

        <div class="actions">
          <button type="button" class="btn-primary" :disabled="loading" @click="submit">
            {{ loading ? '提交中…' : '生成脚本候选' }}
          </button>
          <button v-if="planId" type="button" class="btn-secondary" :disabled="loading" @click="refresh()">
            刷新状态
          </button>
        </div>
        <p v-if="error" class="error">{{ error }}</p>
      </div>

      <div v-if="result" class="result">
        <p>plan_id：{{ result.plan_id }} · status：{{ result.status || '-' }}</p>
        <p v-if="result.retryable">该错误可重试</p>
        <p v-if="result.error_message" class="error">{{ result.error_message }}</p>

        <template v-if="result.card">
          <h4>审批卡（card）</h4>
          <pre class="hint">{{ JSON.stringify(result.card, null, 2) }}</pre>
        </template>

        <template v-if="candidates().length">
          <h4>候选脚本（{{ candidates().length }} 条）</h4>
          <article v-for="(item, index) in candidates()" :key="item.id || index" class="result">
            <p>
              <b>{{ item.title || `候选 ${index + 1}` }}</b>
              <span v-if="item.angle"> · 角度：{{ item.angle }}</span>
              <span v-if="item.verdict"> · 评审：{{ item.verdict }}</span>
              <span v-if="item.score != null"> · 分数：{{ item.score }}</span>
              <span v-if="item.failed"> · 未通过</span>
            </p>
            <pre v-if="item.text" class="hint">{{ formatValue(item.text) }}</pre>
          </article>
        </template>
      </div>
    </dialog>
  </div>
</template>
