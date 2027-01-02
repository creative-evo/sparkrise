<script setup lang="ts">
/**
 * 右侧粘性面板（原型 `SparkRise(2).html:1306-1343`，两个 tab）。
 *
 * - tab1「素材详情」：AI 标签、解析状态、版本记录 + 元数据编辑
 * - tab2「品牌档案」：`BrandProfileTab`（十个字段，三个缺口字段只读）
 *
 * 这个面板同时是**脏守卫的登记者**：素材元数据与品牌档案各注册一个
 * `context.registerDirty`，切范围 / 离开路由 / 切换选中素材时由页面统一询问。
 * 面板自己不弹第二次确认——两处都问会变成「问两次才算切」。
 *
 * 详情页**不显示 `asset_id`**：`ast_df...` 是后端标识，不是给人看的名字
 * （展示名取 `file_key` 的 basename，见 `display.ts`）。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import { api } from '@/app/providers/http'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError, toApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { CAPABILITY } from '@/shared/api/types'
import type {
  AssetPatchRequest,
  AssetVersionView,
  AssetView,
  BrandView,
  BusinessNodeView,
  CategoryView,
  Page,
  Revision,
} from '@/shared/api/types'
import { bvAssetUidOf, getAssetShotcards, type ShotcardsView } from '@/features/shotcard/api'
import { formatBytes } from '@/features/upload-asset/validate'
import { createAssetUploader, describeUploadError } from '@/features/upload-asset/uploader'
import { formatDateTime } from '@/shared/lib/dates'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

import BrandProfileTab from './BrandProfileTab.vue'
import { assetName, is3d, isAvatar, rightsLabel, statusLabel, statusTone, typeLabel } from './display'

const props = defineProps<{
  asset: AssetView | null
  categories: CategoryView[]
  brand: BrandView | null
  /** 品牌真实名称（业务节点 `display_name`）：档案表没有 name 列，靠它兜底。 */
  brandName?: string
  brandUnavailableReason?: string
  treeRevision?: Revision | null
  /** 打开时先落在哪个 tab（原型 `?tab=brand` 别名）。 */
  initialTab?: 'detail' | 'brand'
  /** 可勾选的项目标签候选（来自本页已加载素材的汇总，不在前端编造词表）。 */
  allProjectTags?: string[]
  /** 当前品牌下的项目节点——品牌档案里产品级三字段的唯一合法落点。 */
  projects?: BusinessNodeView[]
}>()

const emit = defineEmits<{
  updated: [asset: AssetView]
  'brand-updated': [brand: BrandView]
  'dirty-change': [dirty: boolean]
  'request-reload': []
  /** 请求页面弹出「移入回收站」二次确认（面板自己不问，避免两处各问一次）。 */
  'request-delete': [asset: AssetView]
  /** 内容的不可变版本变化了（新版本 / 替换素材）：页面要重取详情与列表。 */
  changed: []
}>()

const session = useSessionStore()
const context = useContextStore()

const canManage = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))
const writeBlocked = computed(() => session.writeCredentialsMissing)

const tab = ref<'detail' | 'brand'>(props.initialTab ?? 'detail')
watch(
  () => props.initialTab,
  (value) => {
    if (value) {
      tab.value = value
    }
  },
)

// ---------------------------------------------------------------------------
// 元数据表单：只发真正变过的键（发全部会把「改标签」变成「清空授权到期」）
// ---------------------------------------------------------------------------

function toLocalInput(iso: string | null): string {
  if (!iso) {
    return ''
  }
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  const pad = (value: number) => String(value).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  )
}

function fromLocalInput(value: string): string | null {
  if (!value) {
    return null
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? null : date.toISOString()
}

const splitList = (value: string) =>
  value
    .split(',')
    .map((item) => item.trim())
    .filter((item) => item !== '')

interface MetadataForm {
  license: string
  authExpire: string
  tags: string
  channels: string
  projectTags: string[]
}

const emptyForm = (): MetadataForm => ({
  license: '',
  authExpire: '',
  tags: '',
  channels: '',
  projectTags: [],
})

function formFrom(asset: AssetView | null): MetadataForm {
  if (!asset) {
    return emptyForm()
  }
  return {
    license: asset.license ?? '',
    authExpire: toLocalInput(asset.auth_expire),
    tags: asset.tags.join(', '),
    channels: asset.channels.join(', '),
    projectTags: [...asset.project_tags],
  }
}

const form = reactive<MetadataForm>(emptyForm())
const baseline = ref<MetadataForm>(emptyForm())

/**
 * 本次选过的手工新增标签。**取消勾选 ≠ 标签不存在**：候选池只由
 * `allProjectTags`（已加载素材的汇总）和「当前选中」拼出来时，候选为空
 * （库里还没有任何素材带标签）的情况下取消勾选会让 chip 直接消失，
 * 想再选回来只能重打一遍字。这里留一份「见过就还在」的记忆，`resetTo` 时清空。
 *
 * 声明位置必须在 `resetTo` 之前：`watch(..., { immediate: true })` 在 setup
 * 期间就会调用 `resetTo`，`const` 声明晚于它使用会直接 TDZ 报错。
 */
const seenCustomTags = ref<string[]>([])

/** 数组比较只比内容与顺序（引用不同但值相同的两次快照不能算「改过」）。 */
const sameTags = (a: string[], b: string[]): boolean =>
  a.length === b.length && a.every((item, index) => item === b[index])

const metaDirty = computed(
  () =>
    form.license !== baseline.value.license ||
    form.authExpire !== baseline.value.authExpire ||
    form.tags !== baseline.value.tags ||
    form.channels !== baseline.value.channels ||
    !sameTags(form.projectTags, baseline.value.projectTags),
)

const brandDirty = ref(false)

watch(
  () => metaDirty.value || brandDirty.value,
  (value) => emit('dirty-change', value),
  { immediate: true },
)

/**
 * 把表单重置到某个素材的真实值（切换素材 / 保存成功 / 放弃修改都走这里）。
 *
 * **必须逐字段拷贝**：`Object.assign(form, next)` 会让 `form.projectTags` 与
 * `next.projectTags` 指向同一个数组，于是 `baseline` 与被编辑的表单共享引用，
 * 往表单里 push 标签时基线一起变——`metaDirty` 永远为 false，保存按钮永不亮。
 */
function resetTo(asset: AssetView | null): void {
  const next = formFrom(asset)
  seenCustomTags.value = []
  form.license = next.license
  form.authExpire = next.authExpire
  form.tags = next.tags
  form.channels = next.channels
  form.projectTags = [...next.projectTags]
  baseline.value = { ...next, projectTags: [...next.projectTags] }
}

watch(() => props.asset, (asset) => resetTo(asset), { immediate: true })

// 镜头卡（BrandVault）：切换选中素材时清空上一次结果，避免把 A 的镜头卡展示给 B。
const shotcards = ref<ShotcardsView | null>(null)
const shotcardsLoading = ref(false)
const shotcardsError = ref('')
watch(
  () => props.asset?.asset_id,
  () => {
    shotcards.value = null
    shotcardsError.value = ''
  },
)

async function loadShotcards() {
  const uid = props.asset?.brandvault_asset_uid || bvAssetUidOf(props.asset?.sha256_hex)
  if (!uid) {
    shotcardsError.value = '该素材缺少 sha256，无法定位 BrandVault 镜头卡'
    return
  }
  shotcardsLoading.value = true
  shotcardsError.value = ''
  try {
    shotcards.value = await getAssetShotcards(uid)
  } catch (e) {
    shotcardsError.value = toApiError(e as ApiError).message
  } finally {
    shotcardsLoading.value = false
  }
}

const dirtyChecker = () => metaDirty.value || brandDirty.value
onMounted(() => context.registerDirty('素材详情与品牌档案', dirtyChecker))
onBeforeUnmount(() => {
  context.unregisterDirty('素材详情与品牌档案')
  emit('dirty-change', false)
})

const saving = ref(false)
const saveError = ref<string | null>(null)
const saveNotice = ref<string | null>(null)
const conflict = ref(false)

function buildPatch(): AssetPatchRequest {
  const patch: AssetPatchRequest = {}
  if (form.license !== baseline.value.license) {
    const license = form.license.trim()
    patch.license = license === '' ? null : license
  }
  if (form.authExpire !== baseline.value.authExpire) {
    patch.auth_expire = fromLocalInput(form.authExpire)
  }
  if (form.tags !== baseline.value.tags) {
    patch.tags = splitList(form.tags)
  }
  if (form.channels !== baseline.value.channels) {
    patch.channels = splitList(form.channels)
  }
  if (!sameTags(form.projectTags, baseline.value.projectTags)) {
    // 项目标签的写入需要后端 `AssetPatchRequest` DTO 与仓储白名单
    // `_ASSET_METADATA_COLUMNS` 同步放开（台账 UE-asset-02）。前端已按最终契约发送：
    // 后端未放开前会被 `extra="forbid"` 422 拒掉——宁可报错，也不静默丢弃用户的选择。
    patch.project_tags = [...form.projectTags]
  }
  return patch
}

async function save(): Promise<void> {
  const asset = props.asset
  if (!asset || saving.value) {
    return
  }
  const patch = buildPatch()
  if (Object.keys(patch).length === 0) {
    saveNotice.value = '没有需要保存的修改'
    return
  }
  saving.value = true
  saveError.value = null
  saveNotice.value = null
  conflict.value = false
  try {
    const updated = await api.patch<AssetView>(`/api/v1/asset/assets/${asset.asset_id}`, patch, {
      headers: { 'If-Match': asset.revision },
      idempotencyKey: true,
    })
    emit('updated', updated)
    resetTo(updated)
    saveNotice.value = '已保存'
  } catch (error) {
    if (error instanceof ApiError) {
      saveError.value = error.message
      // E0009 = 修订冲突：不能静默覆盖，也不能自动重发
      conflict.value = error.code === 'E0009'
      if (conflict.value) {
        saveError.value = '素材已被修改，请先刷新详情再对比修改（本次修改未提交）'
      }
    } else {
      saveError.value = '保存未完成，请稍后重试'
    }
  } finally {
    saving.value = false
  }
}

function discard(): void {
  resetTo(props.asset)
  saveError.value = null
  saveNotice.value = null
}

// ---------------------------------------------------------------------------
// 版本列表（游标分页，`next_cursor === null` 即到底）
// ---------------------------------------------------------------------------

const versionsQuery = useInfiniteQuery({
  queryKey: computed(() =>
    props.asset
      ? scopedQueryKey(context.scopeKey, 'asset', 'versions', props.asset.asset_id)
      : scopedQueryKey(context.scopeKey, 'asset', 'versions', 'none'),
  ),
  queryFn: ({ pageParam, signal }) => {
    const asset = props.asset
    if (!asset) {
      return Promise.resolve<Page<AssetVersionView>>({ items: [], next_cursor: null })
    }
    return api.get<Page<AssetVersionView>>(`/api/v1/asset/assets/${asset.asset_id}/versions`, {
      query: { cursor: pageParam, limit: 10 },
      signal,
    })
  },
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage: Page<AssetVersionView>) => lastPage.next_cursor,
  enabled: computed(() => Boolean(props.asset)),
})

const versions = computed<AssetVersionView[]>(
  () => versionsQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)

const versionsError = computed(() => {
  const value = versionsQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

// ---------------------------------------------------------------------------
// 替换素材（`AS-08/09` 直传 + `AS-12` 登记新版本）
//
// 只上传对象、**不建新素材主档**：不给 `businessNodeId`，uploader 就跳过
// `AS-40`。拿到 `upload_intent_id` 后交给 `AS-12`——它会先验清单 status 是
// `active`，所以必须走完整「申请签名 → PUT → completion」三步，不能直接
// 提交一个自己编的 id（那是「假装传好了」）。
// ---------------------------------------------------------------------------

const versionUploader = createAssetUploader({ api })
const replaceInput = ref<HTMLInputElement | null>(null)
const replacing = ref(false)
const replaceError = ref<string | null>(null)
const replaceNotice = ref<string | null>(null)

const replaceBlockedReason = computed(() => {
  if (!canManage.value) {
    return '当前角色没有素材管理能力'
  }
  if (writeBlocked.value) {
    return '当前登录状态已过期，请重新登录后再试'
  }
  if (!props.asset) {
    return '请先选中一个素材'
  }
  return undefined
})

function pickReplacement(): void {
  if (replacing.value || replaceBlockedReason.value) {
    return
  }
  replaceError.value = null
  replaceNotice.value = null
  replaceInput.value?.click()
}

async function onReplacementPicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  // 清空 value：同一个文件再选一次也要触发 change（否则第二次点没反应）
  input.value = ''
  const asset = props.asset
  if (!file || !asset || replacing.value) {
    return
  }
  replacing.value = true
  replaceError.value = null
  replaceNotice.value = null
  try {
    const uploaded = await versionUploader.upload(file, {
      purpose: 'asset',
      libraryId: session.libraryId,
    })
    const created = await api.post<AssetVersionView>(
      `/api/v1/asset/assets/${asset.asset_id}/versions`,
      { upload_intent_id: uploaded.completion.upload_intent_id, command_id: newIdempotencyKey() },
      { idempotencyKey: true },
    )
    replaceNotice.value = `已登记新版本 v${created.version_no}`
    await versionsQuery.refetch()
    emit('changed')
  } catch (error) {
    replaceError.value = describeUploadError(error)
  } finally {
    replacing.value = false
  }
}

// ---------------------------------------------------------------------------
// 项目标签：可勾选 chip（候选来自已加载素材的汇总 + 一个自定义输入）
// ---------------------------------------------------------------------------

const customTag = ref('')

const projectTagOptions = computed(() => {
  const set = new Set<string>(props.allProjectTags ?? [])
  // 原始标签即使被取消勾选也留在候选里（未选中态），否则用户没法「撤回」
  for (const tag of baseline.value.projectTags) {
    set.add(tag)
  }
  for (const tag of seenCustomTags.value) {
    set.add(tag)
  }
  for (const tag of form.projectTags) {
    set.add(tag)
  }
  return [...set]
})

function toggleProjectTag(tag: string): void {
  const index = form.projectTags.indexOf(tag)
  if (index >= 0) {
    form.projectTags.splice(index, 1)
    return
  }
  form.projectTags.push(tag)
}

function addProjectTag(): void {
  const value = customTag.value.trim()
  if (value === '') {
    return
  }
  if (!form.projectTags.includes(value)) {
    form.projectTags.push(value)
  }
  if (!seenCustomTags.value.includes(value)) {
    seenCustomTags.value.push(value)
  }
  customTag.value = ''
}

const categoryName = computed(() => {
  const asset = props.asset
  if (!asset?.category_id) {
    return null
  }
  return (
    props.categories.find((item) => item.category_id === asset.category_id)?.name ?? '已分类（分类名未加载）'
  )
})

const isCurrentVersion = (version: AssetVersionView): boolean =>
  props.asset?.current_version_id === version.version_id

const detailName = computed(() => (props.asset ? assetName(props.asset) : ''))
const detailTone = computed(() => (props.asset ? statusTone(props.asset.status) : 'n'))
const detailStatus = computed(() => (props.asset ? statusLabel(props.asset.status) : ''))
const shape = computed(() => {
  const asset = props.asset
  if (!asset) {
    return ''
  }
  if (isAvatar(asset)) {
    return '数字人'
  }
  if (is3d(asset)) {
    return '3D展示'
  }
  return typeLabel(asset.asset_type)
})
</script>

<template>
  <div class="inspector">
    <div class="insp-tabs" role="tablist" aria-label="右侧面板切换">
      <button
        type="button"
        role="tab"
        :aria-selected="tab === 'detail'"
        :class="{ active: tab === 'detail' }"
        @click="tab = 'detail'"
      >
        素材详情
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="tab === 'brand'"
        :class="{ active: tab === 'brand' }"
        @click="tab = 'brand'"
      >
        品牌档案<i v-if="brandDirty" class="insp-dot" title="有未保存更改"></i>
      </button>
    </div>

    <!-- ---------------- tab 2：品牌档案 ---------------- -->
    <BrandProfileTab
      v-if="tab === 'brand'"
      :brand="props.brand"
      :brand-name="props.brandName"
      :unavailable-reason="props.brandUnavailableReason"
      :tree-revision="props.treeRevision"
      :projects="props.projects"
      @updated="(brand) => emit('brand-updated', brand)"
      @dirty-change="(value) => (brandDirty = value)"
    />

    <!-- ---------------- tab 1：素材详情 ---------------- -->
    <template v-else>
      <States
        v-if="!props.asset"
        kind="empty"
        title="暂无选中素材"
        description="在左侧点击任意素材，这里显示 AI 标签、解析状态与版本记录。"
      />

      <template v-else>
        <header class="insp-head">
          <div class="insp-title">
            <b :title="detailName">{{ detailName }}</b>
            <div class="sub">{{ shape }} · 版本 v{{ props.asset.version }}</div>
          </div>
          <span class="chip" :class="detailTone">{{ detailStatus }}</span>
        </header>

        <!-- 删除入口：二次确认由页面统一弹（这里只发出请求，避免两处各问一次） -->
        <div v-if="canManage" class="insp-danger">
          <Button
            variant="danger"
            :disabled="writeBlocked"
            :disabled-reason="writeBlocked ? '当前登录状态已过期，请重新登录后再试' : undefined"
            @click="emit('request-delete', props.asset)"
          >
            移入回收站
          </Button>
          <span class="small muted">移入后可在回收站彻底删除</span>
        </div>

        <!-- 权利与许可：用户要为「这张图能不能商用」负责，必须平铺在顶部 -->
        <div class="rights-box" :class="`rights--${props.asset.rights_status}`">
          <p class="rights-title">权利状态：{{ rightsLabel(props.asset.rights_status) }}</p>
          <dl>
            <div><dt>许可</dt><dd>{{ props.asset.license || '未登记' }}</dd></div>
            <div><dt>授权到期</dt><dd>{{ formatDateTime(props.asset.auth_expire) }}</dd></div>
            <div><dt>可商用</dt><dd>{{ props.asset.commercial ? '是' : '否 / 未确认' }}</dd></div>
            <div>
              <dt>投放渠道</dt>
              <dd>{{ props.asset.channels.length ? props.asset.channels.join('、') : '未登记' }}</dd>
            </div>
          </dl>
        </div>

        <dl class="meta-dl">
          <div><dt>类型</dt><dd>{{ typeLabel(props.asset.asset_type) }}</dd></div>
          <div><dt>分类</dt><dd>{{ categoryName || '未分类' }}</dd></div>
          <div><dt>大小</dt><dd>{{ formatBytes(props.asset.size_bytes) }}</dd></div>
          <div>
            <dt>时长</dt>
            <dd>{{ props.asset.duration_sec ? `${props.asset.duration_sec.toFixed(1)} 秒` : '—' }}</dd>
          </div>
          <div><dt>创建</dt><dd>{{ formatDateTime(props.asset.created_at) }}</dd></div>
          <div><dt>更新</dt><dd>{{ formatDateTime(props.asset.updated_at) }}</dd></div>
        </dl>

        <!-- 镜头卡（BrandVault）：给脚本生成用的镜头描述；BV 未配置时接口 503，如实显示 -->
        <section class="insp-section">
          <div class="insp-section-head">
            <h4>镜头卡（BrandVault）</h4>
            <Button variant="ghost" :loading="shotcardsLoading" @click="loadShotcards">
              {{ shotcardsLoading ? '读取中…' : '查看镜头卡' }}
            </Button>
          </div>
          <p v-if="shotcardsError" class="field-error">{{ shotcardsError }}</p>
          <template v-if="shotcards">
            <p class="small muted">共 {{ shotcards.shots }} 个镜头 · {{ shotcards.asset_uid }}</p>
            <ul v-if="Object.keys(shotcards.files).length">
              <li v-for="(path, name) in shotcards.files" :key="name">{{ name }}：{{ path }}</li>
            </ul>
          </template>
        </section>

        <!-- 三类标签分开：手工 / AI / 项目，不能混成一个池子 -->
        <div class="tags-block">
          <p>
            <span class="tag-label">AI 标签</span>
            <span v-if="props.asset.ai_tags.length === 0" class="small muted">无</span>
            <span v-for="tag in props.asset.ai_tags" :key="`a-${tag}`" class="sr-tag">{{ tag }}</span>
          </p>
          <p>
            <span class="tag-label">手工标签</span>
            <span v-if="props.asset.tags.length === 0" class="small muted">无</span>
            <span v-for="tag in props.asset.tags" :key="`t-${tag}`" class="sr-tag">{{ tag }}</span>
          </p>
          <p>
            <span class="tag-label">项目标签</span>
            <span v-if="props.asset.project_tags.length === 0" class="small muted">无</span>
            <span v-for="tag in props.asset.project_tags" :key="`p-${tag}`" class="sr-tag">{{ tag }}</span>
          </p>
        </div>

        <p v-if="props.asset.error_code" class="notice danger">
          最近一次解析报错：{{ errorCodeLabel(props.asset.error_code) }}{{ props.asset.degraded ? '（降级可用）' : '' }}
        </p>

        <!-- 版本 -->
        <section class="insp-section">
          <div class="insp-section-head">
            <h4>版本记录</h4>
            <template v-if="canManage">
              <input
                ref="replaceInput"
                type="file"
                class="sr-visually-hidden"
                aria-label="选择要替换的新文件"
                :disabled="replacing || Boolean(replaceBlockedReason)"
                @change="onReplacementPicked"
              />
              <Button
                variant="ghost"
                :loading="replacing"
                :disabled="Boolean(replaceBlockedReason)"
                :disabled-reason="replaceBlockedReason"
                @click="pickReplacement"
              >
                {{ replacing ? '上传中…' : '替换素材（上传新版本）' }}
              </Button>
            </template>
          </div>
          <p v-if="replaceError" class="field-error">{{ replaceError }}</p>
          <p v-if="replaceNotice" class="notice ok">{{ replaceNotice }}</p>
          <States v-if="versionsQuery.isPending.value" kind="loading" />
          <States
            v-else-if="versionsError"
            kind="error"
            :title="versionsError.message"
            :description="`失败原因：${errorCodeLabel(versionsError.code)}`"
            :trace-id="versionsError.traceId"
            retryable
            @retry="versionsQuery.refetch()"
          />
          <p v-else-if="versions.length === 0" class="small muted">还没有登记不可变版本。</p>
          <ul v-else class="version-list">
            <li v-for="version in versions" :key="version.version_id">
              <div class="row">
                <strong>v{{ version.version_no }}</strong>
                <span v-if="isCurrentVersion(version)" class="chip g">当前版本</span>
                <span class="small muted">{{ version.mime }} · {{ formatBytes(version.size_bytes) }}</span>
              </div>
              <p class="small muted">
                {{ formatDateTime(version.created_at) }}
                <template v-if="version.note"> · {{ version.note }}</template>
              </p>
            </li>
          </ul>
          <button
            v-if="versionsQuery.hasNextPage.value"
            type="button"
            class="btn-ghost btn-sm"
            :disabled="versionsQuery.isFetchingNextPage.value"
            @click="versionsQuery.fetchNextPage()"
          >
            加载更多版本
          </button>
        </section>

        <!-- 元数据编辑：脏守卫 + If-Match -->
        <section v-if="canManage" class="insp-section">
          <h4>编辑元数据</h4>
          <p v-if="writeBlocked" class="notice">
            当前登录状态已过期，请重新登录后再编辑。
          </p>

          <div class="field">
            <label for="as-license">许可说明</label>
            <input id="as-license" v-model="form.license" placeholder="如：自有版权 / CC-BY-4.0" />
          </div>
          <div class="field">
            <label for="as-expire">授权到期</label>
            <input id="as-expire" v-model="form.authExpire" type="datetime-local" />
          </div>
          <div class="field">
            <label for="as-tags">手工标签（逗号分隔）</label>
            <input id="as-tags" v-model="form.tags" />
          </div>
          <div class="field">
            <label for="as-channels">投放渠道（逗号分隔）</label>
            <input id="as-channels" v-model="form.channels" />
          </div>

          <div class="field">
            <span class="field-label">项目标签（可多选）</span>
            <div class="tag-pick" role="group" aria-label="项目标签">
              <span v-if="projectTagOptions.length === 0" class="small muted">
                还没有可选的标签，用下面的输入框新建
              </span>
              <button
                v-for="tag in projectTagOptions"
                :key="tag"
                type="button"
                class="chip-btn"
                :class="{ active: form.projectTags.includes(tag) }"
                :aria-pressed="form.projectTags.includes(tag)"
                @click="toggleProjectTag(tag)"
              >
                {{ tag }}
              </button>
            </div>
            <div class="tag-custom">
              <input
                v-model="customTag"
                placeholder="自定义标签，回车添加"
                aria-label="自定义项目标签"
                @keydown.enter.prevent="addProjectTag"
              />
              <button type="button" class="btn-ghost btn-sm" :disabled="!customTag.trim()" @click="addProjectTag">
                添加
              </button>
            </div>
            <p class="small muted">已选：{{ form.projectTags.length ? form.projectTags.join('、') : '无' }}</p>
          </div>

          <p v-if="metaDirty" class="notice">有未保存的修改，离开或切换素材前会先确认。</p>
          <p v-if="saveError" class="field-error">{{ saveError }}</p>
          <p v-if="saveNotice" class="small muted">{{ saveNotice }}</p>

          <div class="row insp-actions">
            <button
              type="button"
              class="btn-primary btn-sm"
              :disabled="!metaDirty || writeBlocked || saving"
              @click="save"
            >
              {{ saving ? '保存中…' : '保存元数据' }}
            </button>
            <button type="button" class="btn-ghost btn-sm" :disabled="!metaDirty" @click="discard">
              放弃修改
            </button>
            <button v-if="conflict" type="button" class="btn-ghost btn-sm" @click="emit('request-reload')">
              重新取回详情
            </button>
          </div>
          <p class="small muted">
            PATCH 带 <code>If-Match: {{ props.asset.revision }}</code>，服务端发现修订已变会拒绝，
            不会静默覆盖别人的修改。
          </p>
        </section>

        <p v-else class="small muted">当前角色没有素材管理能力，只能查看。</p>
      </template>
    </template>
  </div>
</template>

<style scoped>
/* 删除入口：与「权利状态」同层，但视觉上不与主编辑动作混排 */
.insp-danger {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

/* 版本区标题与「替换素材」同排 */
.insp-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.insp-section-head :deep(.sr-button) {
  padding: 4px 9px;
  font-size: 11.5px;
}

/* 项目标签是 chip 组，不是文本框：`label` 的 `for` 无对应控件，故用 span + 同款排版 */
.field-label {
  display: block;
  font-size: 11.5px;
  color: var(--sr-color-text-muted);
  font-weight: 700;
  margin-bottom: 5px;
}

.tag-pick {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}

.tag-custom {
  display: flex;
  align-items: center;
  gap: 6px;
}

.tag-custom input {
  flex: 1;
  min-width: 0;
}

.notice.ok {
  background: var(--sr-color-success-weak);
  border-color: var(--sr-color-success);
  color: var(--sr-color-success);
}
</style>
