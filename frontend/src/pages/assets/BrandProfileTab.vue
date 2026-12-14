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
 * | 产品图片视图 | **无字段**（缺口 P1-7） | 保留 UI，**禁用**并标注 |
 * | 产品价格 / 优惠 | **无字段** | 同上 |
 * | 消费场景 | **无字段** | 同上 |
 *
 * 三个缺口字段**不做假保存**：输入框禁用 + 行内说明，保存按钮只提交后端
 * 真能收下的键。硬塞进 `logo_rules` 会是「看起来存上了、规划/生成读不到」
 * 的静默失败，比明说缺口更糟。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type { BrandView } from '@/shared/api/types'
import { upsertBrand } from '@/pages/brands/api'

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
  treeRevision?: number | null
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
    Object.assign(form, next)
    baseline.value = { ...next }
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

async function save(): Promise<void> {
  const brand = props.brand
  if (!brand || saving.value) {
    return
  }
  saving.value = true
  saveError.value = null
  saveNotice.value = null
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
    const next = formOf(updated)
    Object.assign(form, next)
    baseline.value = { ...next }
    emit('updated', updated)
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
        当前角色没有品牌档案写权限（brand_profile）或缺少 CSRF 凭据，只能查看。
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

      <div class="field">
        <label>产品图片视图</label>
        <div class="mini-seg">
          <button
            type="button"
            :class="{ active: form.productViews === '3' }"
            :disabled="!canWrite"
            @click="form.productViews = '3'"
          >
            3 视图
          </button>
          <button
            type="button"
            :class="{ active: form.productViews === '6' }"
            :disabled="!canWrite"
            @click="form.productViews = '6'"
          >
            6 视图
          </button>
        </div>
        <p class="small muted gap-note">后端品牌档案暂无该字段，选择不会保存（缺口 P1-7）。</p>
      </div>

      <div class="field">
        <label for="bp-price">产品价格 / 优惠信息</label>
        <input
          id="bp-price"
          v-model="form.price"
          disabled
          placeholder="例如：¥29.9 起 · 第二件半价"
        />
        <p class="small muted gap-note">后端暂无该字段，输入不会保存（缺口 P1-7）。</p>
      </div>

      <div class="field">
        <label for="bp-scene">消费场景</label>
        <input id="bp-scene" v-model="form.scene" disabled placeholder="例如：通勤 / 办公室" />
        <p class="small muted gap-note">后端暂无该字段，输入不会保存（缺口 P1-7）。</p>
      </div>

      <p v-if="saveError" class="field-error">{{ saveError }}</p>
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
