<script setup lang="ts">
/**
 * P-019 爆款分析报告 + 仿写设置（`VR-02` 读 / `VR-03` 发起改写）。
 *
 * ## 入口必须带 `viral_id`
 *
 * 与 `/script` 同一条规则（`23` §2/§3）：缺 ID 显示**可恢复错误**，
 * 不请求列表、更不回落到「列表第一条」——猜一条等于让用户在一份
 * 他没选过的爆款上发起改写。
 *
 * ## 仿写是「可追溯的修订」，不是「原创」
 *
 * `23` §1 原文要求「可追溯仿写修订」。本页把三件事摆在一起：基于哪个素材、
 * 基于它的哪次输入（`source_revision` / `source_hash`）、用什么设置改写。
 * 发起后显示的是「已受理，后台仿写中」——`VR-03` 是 202，
 * 把 202 说成「已生成」会让人在结果还不存在时就去找结果页。
 */
import { computed, reactive, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { useRoute } from 'vue-router'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type { ViralItemView, ViralRewriteAccepted } from '@/shared/api/types'
import { formatDateTime } from '@/shared/lib/dates'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

import { resultHref } from '@/features/import-viral/viralImport'
import { itemStatusLabel } from '@/features/viral/rules'
import {
  WRITE_STYLE_OPTIONS,
  buildRewriteRequest,
  emptyRewriteSettings,
  evidenceSections,
  hasRewriteErrors,
  rewriteIdempotencyKey,
  validateRewriteSettings,
} from '@/features/rewrite-viral/viralRewrite'
import type { RewriteErrors, RewriteSettings } from '@/features/rewrite-viral/viralRewrite'

const ITEMS_PATH = '/api/v1/viral/viral-items'

const route = useRoute()
const session = useSessionStore()
const context = useContextStore()

const canEdit = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))

const viralId = computed<string | null>(() => {
  const raw = route.query.viral_id
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' && value.trim() ? value.trim() : null
})

const itemQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'viral', 'item', viralId.value ?? 'none')),
  queryFn: ({ signal }) =>
    api.get<ViralItemView>(`${ITEMS_PATH}/${viralId.value}`, { signal }),
  // 缺 viral_id 时 zero request：enabled 为 false，连 queryFn 都不会跑
  enabled: computed(() => Boolean(viralId.value) && session.authenticated && canEdit.value),
})

const item = computed<ViralItemView | null>(() => itemQuery.data.value ?? null)
const itemError = computed(() => {
  const value = itemQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const sections = computed(() => (item.value ? evidenceSections(item.value) : []))

// ---------------------------------------------------------------------------
// 仿写设置
// ---------------------------------------------------------------------------

const settings = reactive<RewriteSettings>(emptyRewriteSettings())
const errors = ref<RewriteErrors>({})
const busy = ref(false)
const actionError = ref<string | null>(null)
const accepted = ref<ViralRewriteAccepted | null>(null)

/** 切素材时重置设置：别把上一个爆款的风格带到这一条上。 */
watch(viralId, () => {
  Object.assign(settings, emptyRewriteSettings())
  errors.value = {}
  accepted.value = null
  actionError.value = null
})

/**
 * 未确认合规/未声明授权的素材，后端 VR-03 会 409。
 * 这里先禁用并说明原因，而不是让用户点了再吃一个错误。
 */
const rewriteBlockedReason = computed<string | null>(() => {
  const current = item.value
  if (!current) {
    return '素材尚未加载完成'
  }
  if (!current.rights_declared) {
    return '该素材缺少授权声明，不能发起仿写'
  }
  if (!current.compliance_confirmed) {
    return '该素材未完成合规确认，不能发起仿写'
  }
  if (current.status === 'adapting') {
    return '该素材已有仿写任务在进行中'
  }
  return null
})

function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    const reason = error.reason ? `（reason=${error.reason}）` : ''
    return `${error.message}${reason}`
  }
  return '操作失败，请稍后重试'
}

async function requestRewrite(): Promise<void> {
  const current = item.value
  if (!current || busy.value || rewriteBlockedReason.value) {
    return
  }
  actionError.value = null
  accepted.value = null
  const found = validateRewriteSettings(settings)
  errors.value = found
  if (hasRewriteErrors(found)) {
    return
  }

  busy.value = true
  try {
    const body = buildRewriteRequest(current, settings)
    const result = await api.post<ViralRewriteAccepted>(
      `${ITEMS_PATH}/${current.viral_id}/rewrite-requests`,
      body,
      // 同一素材同一输入复用同一个键：连点不会排两次队
      { idempotencyKey: rewriteIdempotencyKey(current, settings) },
    )
    accepted.value = result
    await itemQuery.refetch()
  } catch (error) {
    actionError.value = describeError(error)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="sr-page sr-stack">
    <!-- 1) 缺 viral_id：可恢复错误，零请求 -->
    <template v-if="!viralId">
      <States
        kind="error"
        title="缺少 viral_id，无法打开爆款报告"
        description="本页必须绑定到一条具体素材。请回到爆款导入页选择一条后进入，本页不会替你猜测是哪一个。"
      />
      <div class="sr-row">
        <RouterLink to="/viral">返回爆款导入页选择素材</RouterLink>
      </div>
    </template>

    <States
      v-else-if="!canEdit"
      kind="permission"
      title="当前角色没有内容编辑能力"
      description="查看分析报告与发起仿写需要 content_edit 能力，请联系租户管理员调整授权。"
    />

    <States v-else-if="itemQuery.isPending.value" kind="loading" />

    <States
      v-else-if="itemError"
      kind="error"
      :title="itemError.message"
      :description="`error=${itemError.code}${itemError.reason ? ` / reason=${itemError.reason}` : ''}`"
      :trace-id="itemError.traceId"
      retryable
      @retry="itemQuery.refetch()"
    >
    </States>
    <div v-if="viralId && itemError" class="sr-row">
      <RouterLink to="/viral">返回爆款导入页</RouterLink>
    </div>

    <template v-else-if="item">
      <header class="report__head">
        <div>
          <h1>爆款分析报告</h1>
          <p class="sr-muted">
            素材 <code>{{ item.viral_id }}</code> · {{ item.source_url || `${item.import_type} 输入` }} ·
            状态 {{ itemStatusLabel(item.status) }} · 导入于 {{ formatDateTime(item.created_at) }}
          </p>
          <p class="sr-muted">
            输入版本 <code>r{{ item.source_revision }}</code> ·
            输入指纹 <code>{{ item.source_hash ? item.source_hash.slice(0, 8) : '—' }}</code> ·
            当前版本 {{ item.current_version_id || '暂无' }}
          </p>
        </div>
        <div class="sr-row">
          <RouterLink to="/viral">返回导入页</RouterLink>
          <RouterLink :to="resultHref(item.viral_id)">查看仿写结果</RouterLink>
        </div>
      </header>

      <p v-if="!item.rights_declared" class="report__banner" role="alert">
        这条素材<strong>没有授权声明</strong>：只能看分析结果，不能发起仿写。
      </p>
      <p v-else-if="!item.compliance_confirmed" class="report__banner" role="alert">
        授权已声明但<strong>合规未确认</strong>：发起仿写前需要先完成合规确认。
      </p>

      <div class="report__layout">
        <main class="report__main">
          <section
            v-for="section in sections"
            :key="section.key"
            class="sr-card"
            :aria-labelledby="`sec-${section.key}`"
          >
            <h2 :id="`sec-${section.key}`" class="sr-card__title">{{ section.title }}</h2>
            <dl v-if="section.fields.length" class="sr-dl report__facts">
              <template v-for="field in section.fields" :key="field.label">
                <dt>{{ field.label }}</dt>
                <dd>{{ field.value }}</dd>
              </template>
            </dl>
            <p v-else class="sr-muted">{{ section.emptyHint ?? '暂无内容。' }}</p>
            <p v-if="section.fields.length && section.emptyHint" class="sr-muted report__hint">
              {{ section.emptyHint }}
            </p>
          </section>
        </main>

        <aside class="report__aside sr-stack">
          <section class="sr-card" aria-labelledby="rewrite-title">
            <h2 id="rewrite-title" class="sr-card__title">仿写设置</h2>
            <p class="sr-muted report__hint">
              这是<strong>可追溯仿写</strong>：新版本会记录「基于素材
              <code>{{ item.viral_id }}</code> 的输入版本 r{{ item.source_revision }}」与本次设置，
              不是原创。
            </p>

            <label class="sr-field">
              <span class="sr-field__label">仿写风格（必填）</span>
              <input v-model="settings.writeStyle" class="sr-input" type="text" maxlength="32" list="write-styles" />
              <datalist id="write-styles">
                <option v-for="style in WRITE_STYLE_OPTIONS" :key="style" :value="style" />
              </datalist>
              <span v-if="errors.writeStyle" class="sr-field__error">{{ errors.writeStyle }}</span>
            </label>

            <label class="sr-field">
              <span class="sr-field__label">目标平台 / 投放位（必填）</span>
              <input v-model="settings.targetPlatform" class="sr-input" type="text" maxlength="512" />
              <span v-if="errors.targetPlatform" class="sr-field__error">{{ errors.targetPlatform }}</span>
            </label>

            <label class="sr-field">
              <span class="sr-field__label">生成版本数</span>
              <input v-model.number="settings.variantsCount" class="sr-input" type="number" min="1" max="10" />
              <span class="sr-field__error" v-if="errors.variantsCount">{{ errors.variantsCount }}</span>
            </label>

            <label class="sr-field">
              <span class="sr-field__label">指定模型版本（可选）</span>
              <input v-model="settings.modelVersionId" class="sr-input" type="text" maxlength="150" />
            </label>

            <p v-if="actionError" class="report__error" role="alert">{{ actionError }}</p>

            <p v-if="accepted" class="report__notice" role="status">
              已受理（202）：后台正在仿写 {{ accepted.variants_count }} 个版本，服务端状态「{{ itemStatusLabel(accepted.status) }}」。
              受理号 <code>{{ accepted.request_id }}</code>。状态可查
              <a :href="accepted.status_url">状态地址</a>，完成后到
              <RouterLink :to="resultHref(item.viral_id)">仿写结果</RouterLink> 挑选版本。
            </p>

            <Button
              variant="primary"
              block
              :loading="busy"
              :disabled="Boolean(rewriteBlockedReason)"
              :disabled-reason="rewriteBlockedReason ?? undefined"
              @click="requestRewrite"
            >
              发起仿写
            </Button>
            <p class="sr-muted report__hint">
              提交后是「已受理」而非「已生成」：正式文案由后台产出为新版本，需要你在结果页逐一确认。
            </p>
          </section>
        </aside>
      </div>
    </template>
  </div>
</template>

<style scoped>
.report__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  flex-wrap: wrap;
}

.report__head h1 {
  margin: 0 0 var(--sr-space-1);
  font-size: 20px;
}

.report__head p {
  margin: 0;
  font-size: 13px;
}

.report__banner {
  margin: 0;
  padding: var(--sr-space-2) var(--sr-space-3);
  border: 1px solid #f0c36d;
  border-radius: var(--sr-radius-md);
  background: #fff7e6;
  font-size: 13px;
}

.report__layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(300px, 380px);
  gap: var(--sr-space-4);
  align-items: start;
}

.report__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.report__facts {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--sr-space-1) var(--sr-space-3);
  margin: 0;
  font-size: 13px;
}

.report__facts dt {
  color: var(--sr-color-text-muted);
  white-space: nowrap;
}

.report__facts dd {
  margin: 0;
  word-break: break-word;
}

.report__hint {
  font-size: 12px;
  margin: var(--sr-space-2) 0;
}

.report__notice {
  margin: 0;
  padding: var(--sr-space-2) var(--sr-space-3);
  border: 1px solid #b7e0c4;
  border-radius: var(--sr-radius-md);
  background: #f0faf3;
  font-size: 13px;
}

.report__error {
  margin: 0;
  color: #b42318;
  font-size: 13px;
}

.report__aside .sr-field {
  margin-bottom: var(--sr-space-2);
}

@media (max-width: 1100px) {
  .report__layout {
    grid-template-columns: 1fr;
  }
}
</style>
