<script setup lang="ts">
/**
 * 导入 / 同步（`IN-01` / `IN-03`）+ **重复窗口提示**。
 *
 * ## 为什么这里要复用 `features/upload-asset` 的编排
 *
 * `IN-01` 只要 `file_key` + `object_id`——也就是文件必须先在对象存储里。
 * 那是素材模块的私有直传（`AS-08/09`：intent → PUT → completion，含签名过期
 * 重申请）。重写一份等于把签名/重试/幂等逻辑复制第二遍，所以直接复用。
 * 代价：申请上传 intent 需要 `asset_manage`（后端 `scope.require`），
 * 因此**没有该能力时文件导入会禁用并说明原因**，而不是让它必然 403。
 *
 * ## 为什么 202 之后不能报「成功 N 行」
 *
 * `IN-01` 的响应只有 `import_id/status/revision/deduplicated/note`，
 * 成功/失败行数在库里但接口没暴露（`ImportView` 没这两个字段）。
 * 所以这里只报**真实可得的东西**：批次状态、去重标记、以及可展开的失败行
 * （`IN-02` 游标分页）。编一个「成功 987 行」是假信息。
 *
 * ## 重复窗口：不静默覆盖
 *
 * 同一平台同一窗口已有观察记录时，必须由用户显式勾选「确认覆盖」，
 * 并且提交时把 `mode` 切成 `correction`——后端只有这个模式才允许
 * 同 hash 再导一次（否则指标会翻倍）。
 */
import { computed, reactive, ref } from 'vue'

import { api } from '@/app/providers/http'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import type {
  MetricImportFormat,
  MetricImportView,
  MetricObservationView,
  MetricSyncView,
} from '@/shared/api/types'
import { createAssetUploader, describeUploadError } from '@/features/upload-asset/uploader'
import { statusLabel } from '@/shared/lib/statusLabels'
import Button from '@/shared/ui/Button/Button.vue'

import RowErrors from './RowErrors.vue'
import { findOverlappingObservations, parseWindowInput } from './metricRules'

const props = defineProps<{
  /** 已加载的当前口径观察（用于判重复窗口）。 */
  observations: MetricObservationView[]
  /** `data_view_export` + `plan_manage`：导入/同步是写动作。 */
  canImport: boolean
  /** `asset_manage`：申请私有直传 intent 需要它。 */
  canUpload: boolean
  libraryId: string | null
}>()

const emit = defineEmits<{
  /**
   * 导入批次已受理。
   *
   * 带出文件名与批次状态，是因为数据页要显示
   * 「已导入文件：<b>文件名</b>」这条提示条——文件名只存在于本组件内部，
   * 页面拿不到。**只带真实存在的东西**：没有成功行数（接口不给）。
   */
  imported: [
    detail: {
      fileName: string
      importId: string
      status: string
      deduplicated: boolean
      /** `03` §11 的 run 引用；旧版后端没有这两个字段时为 null */
      runId: string | null
      statusUrl: string | null
    },
  ]
  /** 同步任务已受理（202）。**不是「同步完成」**，见下方 `submitSync` 注释。 */
  synced: [detail: { syncId: string; status: string; acceptedAt: number }]
}>()

// ---------------------------------------------------------------------------
// 来源与口径（两个动作共用）
// ---------------------------------------------------------------------------

const source = reactive({
  platform: '',
  accountRef: '',
  caliberVersion: 'v1',
  schemaVersion: 'v1',
  windowStart: '',
  windowEnd: '',
})

/** 窗口输入不完整时不判重复（没窗口就无从比较，不假装比对过）。 */
const window = computed(() => {
  const start = parseWindowInput(source.windowStart)
  const end = parseWindowInput(source.windowEnd)
  if (start === null || end === null) {
    return null
  }
  return { start, end }
})

const windowInvalid = computed(() => Boolean(window.value && window.value.end <= window.value.start))

const overlapping = computed(() => {
  if (!window.value) {
    return []
  }
  const sameSource = source.platform
    ? props.observations.filter((item) => item.platform === source.platform)
    : props.observations
  return findOverlappingObservations(sameSource, window.value)
})

const overwriteConfirmed = ref(false)

function onWindowChange(): void {
  overwriteConfirmed.value = false
}

// ---------------------------------------------------------------------------
// 文件导入
// ---------------------------------------------------------------------------

const file = ref<File | null>(null)
const importing = ref(false)
const importPhase = ref('')
const importError = ref<string | null>(null)
const importTraceId = ref<string | null>(null)
const importResult = ref<MetricImportView | null>(null)
const rowErrorsOpen = ref(false)

/** 一个业务意图一个幂等键；失败重试复用同一个（不能凭空产生第二批）。 */
let importCommandId = newIdempotencyKey()

const PHASE_TEXT: Record<string, string> = {
  validating: '校验文件…',
  hashing: '计算内容指纹…',
  'requesting-intent': '申请上传地址…',
  uploading: '上传文件…',
  completing: '服务端核对对象…',
  'awaiting-parse': '已上传，正在登记导入批次…',
}

const FORMAT_BY_EXT: Readonly<Record<string, MetricImportFormat>> = {
  csv: 'csv',
  xlsx: 'xlsx',
  json: 'json',
}

function detectFormat(name: string): MetricImportFormat | null {
  const ext = name.split('.').pop()?.toLowerCase() ?? ''
  return FORMAT_BY_EXT[ext] ?? null
}

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  file.value = input.files?.[0] ?? null
  importError.value = null
  importResult.value = null
  rowErrorsOpen.value = false
}

const importDisabledReason = computed(() => {
  if (!props.canImport) {
    return '导入需要 data_view_export + plan_manage'
  }
  if (!props.canUpload) {
    return '文件导入需要 asset_manage（上传走素材对象存储），可改用平台同步'
  }
  return undefined
})

async function submitImport(): Promise<void> {
  importError.value = null
  importTraceId.value = null
  if (importDisabledReason.value) {
    return
  }
  if (!file.value) {
    importError.value = '请选择要导入的文件（csv / xlsx / json）'
    return
  }
  const format = detectFormat(file.value.name)
  if (!format) {
    importError.value = '只支持 csv / xlsx / json 三种文件'
    return
  }
  if (!source.platform.trim() || !source.caliberVersion.trim() || !source.schemaVersion.trim()) {
    importError.value = '来源平台、口径版本、schema 版本都是必填'
    return
  }
  if (windowInvalid.value) {
    importError.value = '窗口结束时间必须晚于开始时间'
    return
  }
  if (overlapping.value.length > 0 && !overwriteConfirmed.value) {
    importError.value = `该窗口已有 ${overlapping.value.length} 条指标数据，需先确认覆盖`
    return
  }

  importing.value = true
  importPhase.value = ''
  const authCommandId = importCommandId
  try {
    const uploader = createAssetUploader({ api })
    const uploaded = await uploader.upload(file.value, {
      purpose: 'metric_import',
      libraryId: props.libraryId,
      onProgress: (detail) => {
        importPhase.value = PHASE_TEXT[detail.phase] ?? detail.phase
      },
    })
    const body = {
      file_key: uploaded.intent.object_key,
      object_id: uploaded.completion.object_id,
      format,
      schema_version: source.schemaVersion.trim(),
      source_platform: source.platform.trim(),
      source_account_ref: source.accountRef.trim() || null,
      caliber_version: source.caliberVersion.trim(),
      // 只有用户明确确认覆盖才用 correction：这个模式允许同 hash 再导
      mode: overwriteConfirmed.value ? 'correction' : 'incremental',
      command_id: authCommandId,
    } as const
    // `03` §11：202 会带 run 引用（run_id/status_url）。老版本没有这两个字段，
    // 所以在这里就地声明可选，**不把它们当成一定存在**。
    const view = await api.post<
      MetricImportView & { run_id?: string | null; status_url?: string | null }
    >('/api/v1/insight/metric-imports', body, {
      idempotencyKey: authCommandId,
    })
    importResult.value = view
    // 失败行默认展开：这正是「不要只说导入失败」的落点
    rowErrorsOpen.value = true
    importCommandId = newIdempotencyKey()
    emit('imported', {
      fileName: file.value.name,
      importId: view.import_id,
      status: view.status,
      deduplicated: view.deduplicated,
      runId: view.run_id ?? null,
      statusUrl: view.status_url ?? null,
    })
  } catch (error) {
    importError.value = describeUploadError(error)
    if (error instanceof ApiError) {
      importTraceId.value = error.traceId || null
    }
  } finally {
    importing.value = false
    importPhase.value = ''
  }
}

// ---------------------------------------------------------------------------
// 平台同步（202）
// ---------------------------------------------------------------------------

const syncType = ref('daily')
const syncing = ref(false)
const syncError = ref<string | null>(null)
const syncTraceId = ref<string | null>(null)
const syncResult = ref<MetricSyncView | null>(null)
let syncCommandId = newIdempotencyKey()

const syncDisabledReason = computed(() =>
  props.canImport ? undefined : '同步需要 data_view_export + plan_manage',
)

async function submitSync(): Promise<void> {
  syncError.value = null
  syncTraceId.value = null
  if (syncDisabledReason.value) {
    return
  }
  if (!source.platform.trim() || !source.accountRef.trim()) {
    syncError.value = '平台与平台账号引用都是必填'
    return
  }
  if (!window.value) {
    syncError.value = '请填写同步窗口（开始/结束）'
    return
  }
  if (windowInvalid.value) {
    syncError.value = '窗口结束时间必须晚于开始时间'
    return
  }
  if (overlapping.value.length > 0 && !overwriteConfirmed.value) {
    syncError.value = `该窗口已有 ${overlapping.value.length} 条指标数据，需先确认覆盖`
    return
  }
  syncing.value = true
  const commandId = syncCommandId
  try {
    const view = await api.post<MetricSyncView>(
      '/api/v1/insight/metric-sync-requests',
      {
        platform: source.platform.trim(),
        platform_account_ref: source.accountRef.trim(),
        sync_type: syncType.value,
        window_start: new Date(window.value.start).toISOString(),
        window_end: new Date(window.value.end).toISOString(),
        command_id: commandId,
      },
      { idempotencyKey: commandId },
    )
    syncResult.value = view
    syncCommandId = newIdempotencyKey()
    emit('synced', { syncId: view.sync_id, status: view.status, acceptedAt: Date.now() })
  } catch (error) {
    syncError.value = error instanceof ApiError ? error.message : '同步请求未提交'
    if (error instanceof ApiError) {
      syncTraceId.value = error.traceId || null
    }
  } finally {
    syncing.value = false
  }
}
</script>

<template>
  <section class="sr-card import" aria-labelledby="import-title">
    <h2 id="import-title" class="sr-card__title">导入与同步</h2>

    <div class="import__grid">
      <label class="sr-field">
        <span class="sr-field__label">来源平台</span>
        <input v-model="source.platform" class="sr-input" type="text" placeholder="如 douyin" />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">平台账号引用（可选）</span>
        <input v-model="source.accountRef" class="sr-input" type="text" placeholder="账号外部引用" />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">口径版本</span>
        <input v-model="source.caliberVersion" class="sr-input" type="text" />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">schema 版本</span>
        <input v-model="source.schemaVersion" class="sr-input" type="text" />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">窗口开始（用于判重复）</span>
        <input
          v-model="source.windowStart"
          class="sr-input"
          type="datetime-local"
          @change="onWindowChange"
        />
      </label>
      <label class="sr-field">
        <span class="sr-field__label">窗口结束</span>
        <input
          v-model="source.windowEnd"
          class="sr-input"
          type="datetime-local"
          @change="onWindowChange"
        />
      </label>
    </div>

    <p v-if="windowInvalid" class="sr-banner sr-banner--danger">
      窗口结束时间必须晚于开始时间，否则拉到的是空集（后端也会 400）。
    </p>

    <!-- 重复窗口：不静默覆盖 -->
    <div v-if="overlapping.length > 0" class="sr-banner sr-banner--warning" role="alert">
      <p class="import__warning-title">
        该窗口已有 {{ overlapping.length }} 条指标数据（{{ source.platform || '全部平台' }}）
      </p>
      <p>
        继续导入会<strong>覆盖/合并</strong>这些窗口的数据，不会累加。
        确认后本批次将以 <code>mode=correction</code> 提交。
      </p>
      <label class="import__confirm">
        <input v-model="overwriteConfirmed" type="checkbox" />
        <span>我确认覆盖该窗口已有数据</span>
      </label>
    </div>

    <div class="import__actions">
      <div class="import__block">
        <h3 class="import__subtitle">文件导入</h3>
        <input class="sr-input" type="file" accept=".csv,.xlsx,.json" @change="onFileChange" />
        <p class="sr-muted import__hint">
          文件先走私有直传进对象存储，再登记导入批次（202）。解析在后台跑，
          失败行可展开查看。
        </p>
        <Button
          variant="primary"
          :loading="importing"
          :disabled="Boolean(importDisabledReason)"
          :disabled-reason="importDisabledReason"
          @click="submitImport()"
        >
          导入文件
        </Button>
        <p v-if="importing && importPhase" class="sr-muted">{{ importPhase }}</p>
        <p v-if="importError" class="sr-banner sr-banner--danger">
          {{ importError }}
          <template v-if="importTraceId">（追踪编号 {{ importTraceId }}）</template>
        </p>

        <div v-if="importResult" class="import__result">
          <p class="sr-banner" :class="importResult.deduplicated ? 'sr-banner--warning' : 'sr-banner--success'">
            批次 <code>{{ importResult.import_id }}</code>：状态
            <strong>{{ statusLabel(importResult.status) }}</strong>，revision {{ importResult.revision }}。
            <template v-if="importResult.deduplicated">
              服务端判定为<strong>重复导入</strong>，已返回原批次（未新建）。
            </template>
            {{ importResult.note }}
          </p>
          <p class="sr-muted import__hint">
            行数说明：接口只暴露批次状态与失败行，<strong>成功行数不可得</strong>
            （后端未在响应里返回 success_rows）。下面展开的是真实失败行。
          </p>
          <Button @click="rowErrorsOpen = !rowErrorsOpen">
            {{ rowErrorsOpen ? '收起失败行' : '展开失败行' }}
          </Button>
          <RowErrors :import-id="importResult.import_id" :open="rowErrorsOpen" />
        </div>
      </div>

      <div class="import__block">
        <h3 class="import__subtitle">从平台同步</h3>
        <label class="sr-field">
          <span class="sr-field__label">同步类型</span>
          <select v-model="syncType" class="sr-input">
            <option value="daily">daily</option>
            <option value="hourly">hourly</option>
            <option value="manual">manual</option>
          </select>
        </label>
        <p class="sr-muted import__hint">
          只登记同步任务（202），拉数在后台执行；本页不假装「已同步」。
        </p>
        <Button
          :loading="syncing"
          :disabled="Boolean(syncDisabledReason)"
          :disabled-reason="syncDisabledReason"
          @click="submitSync()"
        >
          发起同步
        </Button>
        <p v-if="syncError" class="sr-banner sr-banner--danger">
          {{ syncError }}
          <template v-if="syncTraceId">（追踪编号 {{ syncTraceId }}）</template>
        </p>
        <p v-if="syncResult" class="sr-banner sr-banner--success">
          已受理：同步任务 <code>{{ syncResult.sync_id }}</code>，状态
          <strong>{{ statusLabel(syncResult.status) }}</strong>。完成后指标才会出现在下方列表。
        </p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.import {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.import__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--sr-space-3);
}

.import__actions {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: var(--sr-space-3);
}

.import__block {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sr-space-2);
}

.import__subtitle {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}

.import__hint {
  margin: 0;
  font-size: 12px;
}

.import__warning-title {
  margin: 0;
  font-weight: 600;
}

.import__confirm {
  display: flex;
  align-items: center;
  gap: var(--sr-space-2);
}

.import__result {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sr-space-2);
  width: 100%;
}
</style>
