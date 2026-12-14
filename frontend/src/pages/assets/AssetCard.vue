<script setup lang="ts">
/**
 * 素材网格里的一张卡（原型 `SparkRise(2).html:1244-1257` + `:1360-1367`）。
 *
 * 四个形态（`renderAssetThumb`）：
 * - 有预览地址 → `<img>`（**本页拿不到**：`AS-27` 短签名链路未实现，见下）
 * - 3D 展示 → `360°` 角标 + 旋转环
 * - 数字人 → 「数字人」角标 + 头像圆
 * - 其他 → 类型角标 + 稳定渐变色块
 *
 * **为什么不画假缩略图**：预览地址要后端按 `AS-27` 重新授权签发，本页没有
 * 这条链路。用占位图「假装有预览」会让用户以为已经能看图。所以缩略图区
 * 是**类型角标 + 按 id 稳定生成的渐变**，形状在、内容不假装。
 *
 * 状态一律中文（`pending`→解析中 / `ready`→成功 / `failed`→失败），
 * 且**不显示 `asset_id`**（`ast_df...` 不是给人看的名字）。
 */
import { computed } from 'vue'

import type { AssetView } from '@/shared/api/types'
import { formatBytes } from '@/features/upload-asset/validate'
import Button from '@/shared/ui/Button/Button.vue'

import {
  assetName,
  is3d,
  isAvatar,
  statusLabel,
  statusTone,
  tagText,
  thumbTone,
  typeLabel,
} from './display'

const props = defineProps<{
  asset: AssetView
  selected: boolean
  /** 被选为「创作目标」时打的标（原型 `thumb-flag`）。 */
  marked?: boolean
  /** 有 `asset_manage` 才显示「移入回收站」——没有权限就不给按钮，不给死按钮。 */
  canDelete?: boolean
}>()

const emit = defineEmits<{
  select: [assetId: string]
  'request-delete': [asset: AssetView]
}>()

const name = computed(() => assetName(props.asset))
const type = computed(() => typeLabel(props.asset.asset_type))
const tone = computed(() => statusTone(props.asset.status))
const label = computed(() => statusLabel(props.asset.status))
const tags = computed(() => tagText(props.asset))
const thumb = computed(() => thumbTone(props.asset.asset_id))
</script>

<template>
  <!--
    外壳是 `<div>` 而不是把卡本身就当按钮：删除入口必须是独立的 `<button>`，
    而按钮不能嵌套按钮（嵌套后键盘与读屏都会只认外层）。
    外壳承担网格项职责，卡片本身的 `.asset` 样式与点击行为完全不变。
  -->
  <div class="asset-shell">
    <button
      type="button"
      class="asset"
      :class="{ selected: props.selected }"
      :aria-pressed="props.selected"
      :title="name"
      @click="emit('select', props.asset.asset_id)"
    >
      <span class="thumb" :style="{ background: thumb }">
        <span v-if="isAvatar(props.asset)" class="thumb-badge">数字人</span>
        <i v-if="is3d(props.asset)" class="spin" aria-hidden="true"></i>
        <span v-if="isAvatar(props.asset)" class="avatar-badge" aria-hidden="true">人</span>
        <span v-if="is3d(props.asset)" class="thumb-badge b360">360°</span>
        <span v-if="!isAvatar(props.asset) && !is3d(props.asset)" class="thumb-badge">{{ type }}</span>
        <span v-if="props.marked" class="thumb-flag">已选目标</span>
      </span>

      <span class="info">
        <span class="info-main">
          <b class="info-title" :title="name">{{ name }}</b>
          <small class="info-tags" :title="tags">{{ tags }}</small>
        </span>
        <span class="info-foot">
          <span class="chip" :class="tone">{{ label }}</span>
          <span>v{{ props.asset.version }} · {{ formatBytes(props.asset.size_bytes) }}</span>
        </span>
      </span>
    </button>

    <Button
      v-if="props.canDelete"
      variant="ghost"
      class="asset-del"
      :title="`把「${name}」移入回收站（可在回收站彻底删除）`"
      @click="emit('request-delete', props.asset)"
    >
      移入回收站
    </Button>
  </div>
</template>

<style scoped>
.asset-shell {
  /* 网格项现在是外壳：用 flex 让内部卡片撑满，行高与相邻卡片对齐 */
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

/* 同一行卡片等高：卡片吃掉剩余高度，操作入口贴在自己下面 */
.asset-shell > .asset {
  flex: 1;
}

.asset-del {
  align-self: flex-start;
  opacity: 0.72;
}

.asset-del:hover,
.asset-del:focus-within {
  opacity: 1;
}

/* 卡片本身高度较高，操作文字保持小号，避免抢走缩略图的视觉重量 */
.asset-del :deep(.sr-button) {
  padding: 2px 6px;
  border: none;
  background: transparent;
  font-size: 11px;
  font-weight: 600;
  color: var(--sr-color-text-muted);
}

.asset-del :deep(.sr-button:hover:not(:disabled)) {
  color: var(--sr-color-danger);
}
</style>
