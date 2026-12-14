<!--
  ⚠️ 已不被 `/edit` 使用：重做后的编辑页按原型 `SparkRise(2).html:227-239` 的
  `.timeline/.track/.clip` 结构直接渲染（见 `pages/editing/EditingPage.vue`），
  这里保留是为了不在别人分支上删文件。新代码请勿引用。
-->
<script setup lang="ts">
/**
 * 时间轴可视化：**不引第三方画布库**（fabric/konva 会增加 ~200KB 并且
 * 让我们必须为它维护一套交互状态）。轨道就是「一个相对定位的行 + 绝对定位
 * 的块」，CSS 足够，而且打印/缩放/读屏都天然是 DOM 语义。
 *
 * 坐标统一为**秒**（`23` §6：统一 schema/秒数坐标），像素换算只发生在这里。
 */
import { computed } from 'vue'

import type { TimelineClipView, TimelineTrackView } from './timeline'
import { formatSeconds } from './timeline'

const props = defineProps<{
  tracks: TimelineTrackView[]
  selected: { trackIndex: number; clipIndex: number } | null
}>()

const emit = defineEmits<{
  select: [payload: { trackIndex: number; clipIndex: number }]
}>()

const timelineSeconds = computed(() => {
  const end = props.tracks.reduce((max, track) => Math.max(max, track.endSeconds), 0)
  return end > 0 ? end : 1
})

const ticks = computed(() => [0, 0.25, 0.5, 0.75, 1])

function positionStyle(clip: TimelineClipView): Record<string, string> {
  const total = timelineSeconds.value
  return {
    left: `${(clip.startSeconds / total) * 100}%`,
    width: `${Math.max((clip.durationSeconds / total) * 100, 0.5)}%`,
  }
}

function isSelected(trackIndex: number, clipIndex: number): boolean {
  return props.selected?.trackIndex === trackIndex && props.selected?.clipIndex === clipIndex
}
</script>

<template>
  <div class="tl">
    <div class="tl__ruler" aria-hidden="true">
      <span
        v-for="tick in ticks"
        :key="tick"
        class="tl__tick"
        :style="{ left: `${tick * 100}%` }"
      >
        {{ formatSeconds(tick * timelineSeconds) }}
      </span>
    </div>

    <p v-if="!props.tracks.length" class="tl__empty">
      这个版本还没有轨道。可以先在下方「时间轴 JSON」里补，或基于它另存一个版本。
    </p>

    <div v-for="track in props.tracks" :key="track.trackIndex" class="tl__track">
      <div class="tl__label">
        <strong>{{ track.trackId }}</strong>
        <span class="tl__kind">{{ track.kind }}</span>
      </div>
      <div class="tl__lane" :class="`tl__lane--${track.kind}`">
        <span
          v-for="clip in track.clips"
          :key="`${track.trackIndex}-${clip.clipIndex}`"
          class="tl__clip"
          :class="{ 'tl__clip--selected': isSelected(track.trackIndex, clip.clipIndex) }"
          :style="positionStyle(clip)"
          role="button"
          tabindex="0"
          :title="`${clip.clipId} · ${formatSeconds(clip.startSeconds)} 起 ${formatSeconds(clip.durationSeconds)}`"
          @click="emit('select', { trackIndex: track.trackIndex, clipIndex: clip.clipIndex })"
          @keydown.enter.prevent="emit('select', { trackIndex: track.trackIndex, clipIndex: clip.clipIndex })"
          @keydown.space.prevent="emit('select', { trackIndex: track.trackIndex, clipIndex: clip.clipIndex })"
        >
          <span class="tl__clip-id">{{ clip.clipId }}</span>
          <span class="tl__clip-time">{{ formatSeconds(clip.durationSeconds) }}</span>
        </span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.tl {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  overflow-x: auto;
}

.tl__ruler {
  position: relative;
  height: 1.25rem;
  margin-left: 8.5rem;
  border-bottom: 1px solid var(--sr-color-border);
}

.tl__tick {
  position: absolute;
  transform: translateX(-50%);
  font-size: 0.6875rem;
  color: var(--sr-color-muted);
}

.tl__track {
  display: flex;
  align-items: stretch;
  gap: var(--sr-space-2);
}

.tl__label {
  display: flex;
  flex-direction: column;
  justify-content: center;
  flex: 0 0 8rem;
  font-size: 0.75rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tl__kind {
  color: var(--sr-color-muted);
  font-size: 0.6875rem;
}

.tl__lane {
  position: relative;
  flex: 1 1 auto;
  min-width: 18rem;
  height: 2.75rem;
  background: var(--sr-color-surface-alt, #f4f5f7);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
}

.tl__clip {
  position: absolute;
  top: 4px;
  bottom: 4px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 2px;
  padding: 0 6px;
  overflow: hidden;
  font-size: 0.6875rem;
  line-height: 1.2;
  color: #fff;
  background: #3f6fd8;
  border-radius: var(--sr-radius-sm);
  cursor: pointer;
  white-space: nowrap;
}

.tl__lane--audio .tl__clip {
  background: #2f9e7e;
}

.tl__lane--subtitle .tl__clip {
  background: #8a5cd6;
}

.tl__lane--overlay .tl__clip {
  background: #c07a1f;
}

.tl__clip--selected {
  outline: 2px solid var(--sr-color-primary, #1f56c4);
  outline-offset: 1px;
}

.tl__clip-time {
  opacity: 0.85;
}

.tl__empty {
  color: var(--sr-color-muted);
  font-size: 0.8125rem;
}
</style>
