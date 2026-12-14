<script setup lang="ts">
/**
 * 日历网格（`23` §3「大日历」、§7「周/月视图」）。
 *
 * 只用 CSS Grid，不引日历库：格子里放的是我们自己渲染的卡片，日历库
 * 的拖拽/事件模型反而要先转成它的形状再转回来。`grid-template-columns`
 * 固定 7 列，行数由格子数量决定（月视图 4~6 行，周视图 1 行大格）。
 *
 * 月视图下跨月补位格（`inMonth === false`）**点不开**：在那个日期上
 * 加条目会落到相邻月份，用户看到的是「我点的格子变了」。
 */
import { computed } from 'vue'

import type { ContentItemView } from '@/shared/api/types'
import type { CalendarCell, CalendarViewMode } from './calendar'
import { weekdayLabels } from './calendar'

const props = defineProps<{
  cells: CalendarCell[]
  items: ContentItemView[]
  mode: CalendarViewMode
  selectedId: string | null
  /** 今天（`YYYY-MM-DD`），用于高亮；测试可注入固定值。 */
  today: string
}>()

const emit = defineEmits<{
  select: [contentId: string]
  add: [dateKey: string]
}>()

/** `schedule_date` 就是键，一条内容只属于一天（不做跨天区间）。 */
const itemsByDate = computed(() => {
  const map = new Map<string, ContentItemView[]>()
  for (const item of props.items) {
    const list = map.get(item.schedule_date)
    if (list) {
      list.push(item)
    } else {
      map.set(item.schedule_date, [item])
    }
  }
  return map
})

function itemsOf(key: string): ContentItemView[] {
  return itemsByDate.value.get(key) ?? []
}

/** 卡片上最该被看见的状态：未确认 > 生产/其他。 */
function itemTag(item: ContentItemView): string {
  if (item.requires_reconfirmation) {
    return '待确认'
  }
  if (item.confirmed_script_revision_id) {
    return '已确认'
  }
  return '草稿'
}
</script>

<template>
  <div class="cal" :class="`cal--${props.mode}`">
    <div class="cal__weekdays" role="row">
      <span v-for="label in weekdayLabels()" :key="label" class="cal__weekday" role="columnheader">
        周{{ label }}
      </span>
    </div>

    <div class="cal__grid" role="grid" :aria-label="props.mode === 'month' ? '月历' : '周历'">
      <div
        v-for="cell in props.cells"
        :key="cell.key"
        class="cal__cell"
        :class="{
          'cal__cell--muted': !cell.inMonth,
          'cal__cell--today': cell.key === props.today,
        }"
        role="gridcell"
        :data-date="cell.key"
        :data-in-month="cell.inMonth ? 'true' : 'false'"
      >
        <header class="cal__cell-head">
          <span class="cal__day">{{ cell.day }}</span>
          <button
            v-if="cell.inMonth"
            type="button"
            class="cal__add"
            :aria-label="`在 ${cell.key} 新增内容`"
            @click="emit('add', cell.key)"
          >
            +
          </button>
        </header>

        <ul class="cal__items">
          <li v-for="item in itemsOf(cell.key)" :key="item.content_id">
            <button
              type="button"
              class="cal__item"
              :class="{
                'cal__item--selected': item.content_id === props.selectedId,
                'cal__item--pending': item.requires_reconfirmation,
              }"
              :data-content-id="item.content_id"
              @click="emit('select', item.content_id)"
            >
              <span class="cal__item-title">{{ item.title || '未命名内容' }}</span>
              <span class="cal__item-meta">
                <span class="cal__type">{{ item.content_type }}</span>
                <span class="cal__tag">{{ itemTag(item) }}</span>
              </span>
            </button>
          </li>
        </ul>
      </div>
    </div>
  </div>
</template>

<style scoped>
.cal {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
  min-width: 0;
}

.cal__weekdays,
.cal__grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: var(--sr-space-1);
}

.cal__weekday {
  text-align: center;
  font-size: 12px;
  color: var(--sr-color-text-muted);
  padding: var(--sr-space-1) 0;
}

.cal__cell {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-1);
  min-height: 104px;
  padding: var(--sr-space-2);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface);
  overflow: hidden;
}

/* 周视图：每天一个更大的格子（`23` §7「单周大格子」） */
.cal--week .cal__cell {
  min-height: 420px;
}

.cal__cell--muted {
  background: transparent;
  border-style: dashed;
  opacity: 0.55;
}

.cal__cell--today {
  border-color: var(--sr-color-primary);
  box-shadow: inset 0 0 0 1px var(--sr-color-primary);
}

.cal__cell-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sr-space-1);
}

.cal__day {
  font-size: 13px;
  font-weight: 600;
  color: var(--sr-color-text-muted);
}

.cal__add {
  border: 1px solid var(--sr-color-border);
  background: var(--sr-color-surface);
  border-radius: var(--sr-radius-sm);
  width: 20px;
  height: 20px;
  line-height: 1;
  cursor: pointer;
  color: var(--sr-color-text-muted);
}

.cal__items {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  overflow-y: auto;
}

.cal__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  text-align: left;
  padding: 4px 6px;
  border: 1px solid transparent;
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface-weak, rgba(0, 0, 0, 0.03));
  font: inherit;
  cursor: pointer;
}

.cal__item--selected {
  border-color: var(--sr-color-primary);
  background: var(--sr-color-primary-weak, rgba(58, 110, 240, 0.12));
}

.cal__item--pending {
  border-left: 3px solid var(--sr-color-warning, #d69e2e);
}

.cal__item-title {
  font-size: 12px;
  line-height: 1.3;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cal__item-meta {
  display: flex;
  gap: 4px;
  font-size: 11px;
  color: var(--sr-color-text-muted);
}

.cal__tag {
  border: 1px solid var(--sr-color-border);
  border-radius: 999px;
  padding: 0 4px;
}
</style>
