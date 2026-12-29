<script setup lang="ts">
/**
 * 右侧「品牌档案」tab（原型 `SparkRise(2).html:1313-1343`）。
 *
 * 十个字段**逐个照抄**原型，但持久化能力必须按后端真实字段说话
 * （`BrandView` / `BrandUpsertRequest`，`asset/api/routes/brands.py`）：
 *
 * | 原型字段 | 后端 | 本组件做法 |
 * | --- | --- | --- |
 * | 品牌名称 * | 无独立列 | 存进 `logo_rules.name`（自由 JSON，合并写，不覆盖其它键） |
 * | Slogan | `slogan` | 直写 |
 * | 调性标签 * | `tone_tags` | 逗号切数组 |
 * | 目标人群 * | `target_audience` | 直写 |
 * | 品牌禁用词 * | `banned_words_zh` | 逗号切数组（英文按词边界另存，本页不动） |
 * | 品牌配色 | `brand_colors` | 写回原值数组形状：字符串项写字符串，对象项只改 `hex` |
 * | 字体规范 | `font_spec` | 直写 |
 * | 产品图片视图 | `asset_product_profile.product_views`（AS-37） | `patchNodeProfile(profile_kind='product')`，挂项目节点 |
 * | 产品价格 / 优惠 | `price_amount`+`currency`（AS-37） | 同上；识别不出金额则成对留空 |
 * | 消费场景 | `scenes`（AS-37） | 同上 |
 *
 * 三个产品级字段**不在** `asset_brand_profile` 里，DDL 把它们「从原 brand 字段移入」
 * `asset_product_profile`（`47` CHG 已裁决，`BrandsPage` 同款）。所以本组件照
 * `BrandsPage` 走 AS-37 `profile_kind='product'` 读写，且只能挂在**项目节点**上——
 * 品牌下没有项目时这三项置灰并说明，不猜节点、不写回品牌节点。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type { BrandView, BusinessNodeView, Revision } from '@/shared/api/types'
import { getNodeProfile, patchNodeProfile, upsertBrand } from '@/pages/brands/api'
import {
  amountFromProfile,
  buildProductFields,
  hasProductInput,
  parsePriceAmount,
  viewsFromProfile,
} from '@/features/brand-context/productProfile'

const props = defineProps<{
  brand: BrandView | null
  /**
   * 品牌真实名称（业务节点 `asset_business_node.display_name`）。
   *
   * 档案表没有 name 列，名称只存在两个地方：`logo_rules.name`（用户在本表单里
   * 显式填过的）与业务节点名。只读前者会让空 `logo_rules` 的品牌显示成空输入框，
   * 看起来像数据丢了——所以由父组件把节点名传进来兜底。
   */
  brandName?: string
  /** 读不到品牌（无 `brand_profile` 能力或没有品牌档案）时的说明。 */
  unavailableReason?: string
  treeRevision?: Revision | null
  /** 当前品牌下的项目节点——产品级三字段（AS-37 product 档案）的唯一合法落点。 */
  projects?: BusinessNodeView[]
}>()

const emit = defineEmits<{
  updated: [brand: BrandView]
  'dirty-change': [dirty: boolean]
}>()

const session = useSessionStore()
const context = useContextStore()

const canWrite = computed(
  () => session.hasCapability(CAPABILITY.BRAND_PROFILE) && !session.writeCredentialsMissing,
)

interface BrandForm {
  name: string
  slogan: string
  tone: string
  audience: string
  banned: string
  colors: string
  font: string
  productViews: '3' | '6'
  price: string
  scene: string
}

const emptyForm = (): BrandForm => ({
  name: '',
  slogan: '',
  tone: '',
  audience: '',
  banned: '',
  colors: '',
  font: '',
  productViews: '3',
  price: '',
  scene: '',
})

const splitList = (value: string) =>
  value
    .split(/[、,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean)

/** `brand_colors` 是 `list[Any]`：可能是 `"#6C4CF6"`，也可能是 `{name,hex}`。 */
function colorValue(item: unknown): string {
  if (typeof item === 'string') {
    return item
  }
  if (item && typeof item === 'object' && 'hex' in item) {
    const hex = (item as { hex?: unknown }).hex
    return typeof hex === 'string' ? hex : ''
  }
  return ''
}

function formOf(brand: BrandView | null): BrandForm {
  if (!brand) {
    return emptyForm()
  }
  const rules = brand.logo_rules ?? {}
  // 顺序不能反：`logo_rules.name` 是用户在档案里显式填过的，属于用户意图，
  // 不能被节点名覆盖；只有它为空时才回落到节点名（否则空输入框像数据丢了）
  const explicitName = typeof rules.name === 'string' ? rules.name.trim() : ''
  const name = explicitName || props.brandName?.trim() || ''
  const colors = brand.brand_colors.map(colorValue).filter(Boolean).join(', ')
  return {
    name,
    slogan: brand.slogan ?? '',
    tone: brand.tone_tags.join('、'),
    audience: brand.target_audience ?? '',
    banned: brand.banned_words_zh.join('、'),
    colors,
    font: brand.font_spec ?? '',
    productViews: '3',
    price: '',
    scene: '',
  }
}

const form = reactive<BrandForm>(emptyForm())
const baseline = ref<BrandForm>(emptyForm())

const dirty = computed(() =>
  (Object.keys(form) as (keyof BrandForm)[]).some((key) => form[key] !== baseline.value[key]),
)

watch(dirty, (value) => emit('dirty-change', value), { immediate: true })

// 也要盯 `brandName`：品牌档案与业务节点是两个请求，节点名常常后到；
// 只盯 `brand` 会让「品牌名称」输入框一直空着（就是本次修的现象）。
watch(
  [() => props.brand, () => props.brandName],
  ([brand]) => {
    const next = formOf(brand)
    // 产品三字段（productViews/price/scene）不在品牌档案里，`formOf` 返回的是空值；
    // 这里只重置品牌字段，产品字段由下面的产品 watch / 档案回填接管。否则品牌保存后
    // 父组件 refetch 触发本 watch，会把用户刚存的产品字段清空。
    const prevProduct = {
      productViews: form.productViews,
      price: form.price,
      scene: form.scene,
    }
    Object.assign(form, next)
    Object.assign(form, prevProduct)
    baseline.value = { ...next, ...prevProduct }
  },
  { immediate: true },
)

const dirtyChecker = () => dirty.value
onMounted(() => context.registerDirty('品牌档案', dirtyChecker))
onBeforeUnmount(() => {
  context.unregisterDirty('品牌档案')
  emit('dirty-change', false)
})

const saving = ref(false)
const saveError = ref<string | null>(null)
const saveNotice = ref<string | null>(null)
const productNotice = ref<string | null>(null)

// ---------------------------------------------------------------------------
// 产品级三字段（图片视图 / 价格 / 消费场景）：AS-37 `asset_product_profile`
//
// 这三个字段在后端**不在** `asset_brand_profile` 里，而在 `asset_product_profile`
// （AS-37 `profile_kind='product'`，主键是项目 `node_id`，DDL「从原brand字段移入」）。
// 所以只能挂在当前品牌下的项目节点上：品牌下没有项目就置灰并说明，不猜节点。
// ---------------------------------------------------------------------------

const productNodeId = ref<string | null>(null)
const productLoading = ref(false)
const productLoadError = ref<string | null>(null)
const productProfileRevision = ref<Revision>('0')

const formProjectNodes = computed<BusinessNodeView[]>(() => props.projects ?? [])

const productFieldsEnabled = computed(
  () => formProjectNodes.value.length > 0 && canWrite.value,
)

/** 价格原文识别不出金额时给一行轻提示，不阻塞保存。 */
const priceHint = computed<string | null>(() =>
  form.price.trim() !== '' && parsePriceAmount(form.price) === null
    ? '未识别到金额，保存时不写入价格'
    : null,
)

/** 上一次「从档案回填」之后的三字段快照：等于快照 = 用户没动过，可被回填覆盖。 */
let productSnapshot = ''

function productFieldsNow(): string {
  return JSON.stringify([form.productViews, form.price, form.scene])
}

function applyProductFields(fields: Record<string, unknown>): void {
  form.productViews = viewsFromProfile(fields.product_views)
  const amount = amountFromProfile(fields.price_amount)
  form.price = amount === '' ? '' : `¥${amount}`
  form.scene = Array.isArray(fields.scenes) ? fields.scenes.map(String).join(' / ') : ''
  productSnapshot = productFieldsNow()
  // 回填属于「从后端读到的已存状态」，同步 baseline，避免回填被误判成脏
  baseline.value = {
    ...baseline.value,
    productViews: form.productViews,
    price: form.price,
    scene: form.scene,
  }
}

async function loadProductProfile(nodeId: string): Promise<void> {
  // 用户已经手填过就不回填：手填的值才是他要保存的
  const touched = productFieldsNow() !== productSnapshot
  productLoading.value = true
  productLoadError.value = null
  try {
    const view = await getNodeProfile(nodeId, 'product')
    productProfileRevision.value = view.revision
    if (!touched) {
      applyProductFields(view.fields)
    }
  } catch (error) {
    // 404 = 该项目还没有产品档案：首次写入，`If-Match` 必须是 0
    if (error instanceof ApiError && error.httpStatus === 404) {
      productProfileRevision.value = '0'
      if (!touched) {
        applyProductFields({})
      }
      return
    }
    productLoadError.value = error instanceof ApiError ? error.message : '读取产品档案失败'
  } finally {
    productLoading.value = false
  }
}

/** 切换归属项目：没动过就换成新项目的数据，动过就保留用户输入。 */
function selectProductNode(nodeId: string | null): void {
  if (productNodeId.value === nodeId) {
    return
  }
  productNodeId.value = nodeId
  productLoadError.value = null
  productProfileRevision.value = '0'
  if (nodeId === null) {
    if (productFieldsNow() === productSnapshot) {
      applyProductFields({})
    }
    return
  }
  void loadProductProfile(nodeId)
}

function onProjectSelect(event: Event): void {
  const value = (event.target as HTMLSelectElement).value
  selectProductNode(value === '' ? null : value)
}

/** 上次处理的品牌 id：品牌切换时重置产品字段绑定（避免带旧品牌项目/快照）。 */
let lastBrandId: string | undefined = undefined

// 单项目自动选中；项目被删/切品牌时清掉失效绑定
watch(
  [formProjectNodes, () => props.brand?.brand_id],
  ([nodes, brandId]) => {
    const brandChanged = brandId !== lastBrandId
    lastBrandId = brandId
    if (brandChanged) {
      productNodeId.value = null
      productProfileRevision.value = '0'
      productLoadError.value = null
      productNotice.value = null
      // 清空产品三字段，避免旧品牌的值在新品牌下闪一下；baseline 同步清
      form.productViews = '3'
      form.price = ''
      form.scene = ''
      baseline.value = {
        ...baseline.value,
        productViews: '3',
        price: '',
        scene: '',
      }
      productSnapshot = productFieldsNow()
    }
    if (nodes.length === 1) {
      selectProductNode(nodes[0]!.node_id)
    } else if (
      productNodeId.value !== null &&
      !nodes.some((node) => node.node_id === productNodeId.value)
    ) {
      selectProductNode(null)
    }
  },
  { immediate: true },
)

/** 色卡预览点：从输入里抽 `#RGB(A)` / `#RRGGBB(AA)`。 */
const swatches = computed(() => form.colors.match(/#[0-9a-fA-F]{3,8}/g) ?? [])

/** 输入里没有 hex 时保留原有项（不让一次保存把配色清空）。 */
function nextColors(): unknown[] {
  const original = props.brand?.brand_colors ?? []
  const typed = splitList(form.colors)
  const hexes = typed.filter((item) => /^#[0-9a-fA-F]{3,8}$/.test(item))
  if (hexes.length === 0) {
    return original
  }
  // 保留原数组里的对象项（如 {name,hex}），按顺序换 hex；多出来的写字符串
  const out: unknown[] = []
  let cursor = 0
  for (const item of original) {
    const hex = hexes[cursor]
    if (hex === undefined) {
      out.push(item)
      continue
    }
    if (typeof item === 'string') {
      out.push(hex)
    } else if (item && typeof item === 'object' && 'hex' in item) {
      out.push({ ...(item as Record<string, unknown>), hex })
    } else {
      out.push(hex)
    }
    cursor += 1
  }
  for (; cursor < hexes.length; cursor += 1) {
    out.push(hexes[cursor])
  }
  return out
}

/**
 * 写产品级三字段到归属项目节点（AS-37）。
 *
 * 两种情况跳过：没选归属项目、三项全空（没有可写的东西）。
 * 写失败**不往外抛**：品牌那段已经存下了，抛出去会让页面显示「保存失败」——
 * 那是谎话。改成 `productNotice` 说清「品牌存了、产品级没存」。
 */
async function saveProductProfile(): Promise<void> {
  const nodeId = productNodeId.value
  const input = { productViews: form.productViews, priceInfo: form.price, scene: form.scene }
  if (nodeId === null || !hasProductInput(input)) {
    return
  }
  // 读不到档案行就拿不到它真实的 revision，盲写会覆盖别人的改动——宁可不写
  if (productLoadError.value !== null) {
    productNotice.value = `品牌档案已保存，但读不到该项目的产品档案，为免覆盖已跳过：${productLoadError.value}`
    return
  }
  try {
    const view = await patchNodeProfile(
      nodeId,
      { profile_kind: 'product', fields: buildProductFields(input) },
      { libraryId: session.libraryId, revision: productProfileRevision.value },
    )
    productProfileRevision.value = view.revision
  } catch (error) {
    productNotice.value = `品牌档案已保存，但产品级资料写入失败：${
      error instanceof ApiError ? error.message : '请稍后重试'
    }`
  }
}

async function save(): Promise<void> {
  const brand = props.brand
  if (!brand || saving.value) {
    return
  }
  saving.value = true
  saveError.value = null
  saveNotice.value = null
  productNotice.value = null
  try {
    const updated = await upsertBrand(
      {
        brand_id: brand.brand_id,
        slogan: form.slogan || null,
        target_audience: form.audience || null,
        tone_tags: splitList(form.tone),
        banned_words_zh: splitList(form.banned),
        // 英文禁用词本页不展示，原样带回，避免一次保存把它清空
        banned_words_en: brand.banned_words_en,
        brand_colors: nextColors(),
        font_spec: form.font || null,
        // 只合并 name，其它 logo 规则键原样保留（不要整块覆盖）
        logo_rules: { ...(brand.logo_rules ?? {}), name: form.name },
        auth_channels: brand.auth_channels,
        industry: brand.industry,
      },
      props.treeRevision ?? null,
    )
    // 产品三字段不在品牌档案里，`formOf` 会把它们清空；先记下用户已填值再回写，
    // 并同步 baseline 与快照，避免「刚保存完就显示未保存 / 下次切换误判手填过」。
    const savedViews = form.productViews
    const savedPrice = form.price
    const savedScene = form.scene
    const next = formOf(updated)
    Object.assign(form, next)
    form.productViews = savedViews
    form.price = savedPrice
    form.scene = savedScene
    baseline.value = {
      ...next,
      productViews: savedViews,
      price: savedPrice,
      scene: savedScene,
    }
    productSnapshot = productFieldsNow()
    emit('updated', updated)
    // 产品级三字段走 AS-37：品牌已成功后单独写，失败只在 productNotice 提示
    await saveProductProfile()
    saveNotice.value = `已保存（revision ${updated.revision}）`
  } catch (error) {
    saveError.value =
      error instanceof ApiError ? error.message : '保存未完成，请稍后重试'
  } finally {
    saving.value = false
  }
}

function reset(): void {
  const next = formOf(props.brand)
  Object.assign(form, next)
  baseline.value = { ...next }
  saveError.value = null
  saveNotice.value = null
}

/** 同步状态 chip：未保存 / 已同步 / 待确认。 */
const syncChip = computed(() => {
  if (dirty.value) {
    return { label: '未保存', tone: 'y' as const }
  }
  if (saveNotice.value) {
    return { label: '已同步', tone: 'g' as const }
  }
  return { label: '待确认', tone: 'n' as const }
})
</script>

<template>
  <div class="brand-tab">
    <div class="panel-head">
      <div>
        <h3>品牌档案</h3>
        <div class="sub">
          {{ props.brand ? '保存后规划 / 生成 / 仿写统一调用' : '当前范围没有可编辑的品牌档案' }}
        </div>
      </div>
      <span class="chip" :class="syncChip.tone === 'n' ? '' : syncChip.tone">{{ syncChip.label }}</span>
    </div>

    <p v-if="!props.brand" class="notice">
      {{ props.unavailableReason ?? '没有读到品牌档案。' }}
    </p>

    <template v-else>
      <p v-if="!canWrite" class="notice">
        当前角色没有品牌档案写权限，或登录状态已过期；只能查看。
      </p>

      <div class="field">
        <label for="bp-name">品牌名称 <span class="req">*</span></label>
        <input id="bp-name" v-model="form.name" :disabled="!canWrite" placeholder="例如：晨野咖啡" />
      </div>

      <div class="field">
        <label for="bp-slogan">Slogan</label>
        <input id="bp-slogan" v-model="form.slogan" :disabled="!canWrite" placeholder="一句话品牌主张" />
      </div>

      <div class="field">
        <label for="bp-tone">调性标签 <span class="req">*</span></label>
        <input id="bp-tone" v-model="form.tone" :disabled="!canWrite" placeholder="逗号分隔，如：自然、克制、专业" />
      </div>

      <div class="field">
        <label for="bp-audience">目标人群 <span class="req">*</span></label>
        <input id="bp-audience" v-model="form.audience" :disabled="!canWrite" placeholder="例如：25-35 岁一线城市白领" />
      </div>

      <div class="field">
        <label for="bp-banned">品牌禁用词（逗号分隔）<span class="req">*</span></label>
        <input id="bp-banned" v-model="form.banned" :disabled="!canWrite" placeholder="例如：最、第一、永久" />
      </div>

      <div class="form-grid">
        <div class="field">
          <label for="bp-color">品牌配色</label>
          <input id="bp-color" v-model="form.colors" :disabled="!canWrite" placeholder="#6C4CF6, #FF9A5B" />
          <div class="swatch-row">
            <span
              v-for="color in swatches.slice(0, 4)"
              :key="color"
              class="swatch-dot"
              :style="{ background: color }"
              :title="color"
            ></span>
            <span class="small muted">色卡预览</span>
          </div>
        </div>
        <div class="field">
          <label for="bp-font">字体规范</label>
          <input id="bp-font" v-model="form.font" :disabled="!canWrite" placeholder="例如：思源黑体 / 字重 700" />
        </div>
      </div>

      <!-- 产品级三字段：AS-37 `asset_product_profile`，只能挂在当前品牌下的项目节点 -->
      <div v-if="formProjectNodes.length > 1" class="field">
        <label for="bp-project">产品级字段归属项目</label>
        <select
          id="bp-project"
          :value="productNodeId ?? ''"
          :disabled="!canWrite || productLoading"
          @change="onProjectSelect"
        >
          <option value="">（未选择）</option>
          <option v-for="node in formProjectNodes" :key="node.node_id" :value="node.node_id">
            {{ node.display_name?.trim() || node.node_id }}
          </option>
        </select>
      </div>

      <p v-if="formProjectNodes.length === 0 && !productLoading" class="small muted">
        产品级字段（图片视图 / 价格 / 消费场景）挂在项目节点上；当前品牌下没有项目，暂时不可填写。
      </p>
      <p v-if="productLoadError" class="small muted">{{ productLoadError }}</p>

      <div class="field">
        <label>产品图片视图</label>
        <div class="mini-seg">
          <button
            type="button"
            :class="{ active: form.productViews === '3' }"
            :disabled="!productFieldsEnabled"
            @click="form.productViews = '3'"
          >
            3 视图
          </button>
          <button
            type="button"
            :class="{ active: form.productViews === '6' }"
            :disabled="!productFieldsEnabled"
            @click="form.productViews = '6'"
          >
            6 视图
          </button>
        </div>
      </div>

      <div class="field">
        <label for="bp-price">产品价格 / 优惠信息</label>
        <input
          id="bp-price"
          v-model="form.price"
          :disabled="!productFieldsEnabled"
          placeholder="例如：¥29.9 起 · 第二件半价"
        />
        <p v-if="priceHint" class="small muted gap-note">{{ priceHint }}</p>
      </div>

      <div class="field">
        <label for="bp-scene">消费场景</label>
        <input
          id="bp-scene"
          v-model="form.scene"
          :disabled="!productFieldsEnabled"
          placeholder="例如：通勤 / 办公室"
        />
      </div>

      <p v-if="saveError" class="field-error">{{ saveError }}</p>
      <p v-if="productNotice" class="small muted warn-text">{{ productNotice }}</p>
      <p v-if="saveNotice" class="small muted">{{ saveNotice }}</p>

      <div class="row brand-actions">
        <button v-if="dirty" type="button" class="btn-ghost btn-sm" @click="reset">撤销</button>
        <button
          type="button"
          class="btn-primary btn-sm"
          style="flex: 1"
          :disabled="!canWrite || !dirty || saving"
          @click="save"
        >
          {{ saving ? '保存中…' : '保存品牌档案' }}
        </button>
      </div>
    </template>
  </div>
</template>
