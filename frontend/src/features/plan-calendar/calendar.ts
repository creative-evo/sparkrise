/**
 * 日历格子的纯函数（无 Vue、无请求）。
 *
 * 为什么不引日历库：`23` §7 只要「月/周视图 + 格子里放卡片」，
 * 手写 CSS Grid 就够了；拉一个 40KB 的日历库换来的是要按它的
 * 内部模型（locale/事件对象/时区）再包一层，反而更难对齐后端
 * 的 `schedule_date`（一个**日期字符串**，没有时刻、没有时区）。
 *
 * ## 一律用 `YYYY-MM-DD` 字符串做键
 *
 * `schedule_date` 是 `date` 类型，后端不存时刻。若用 `Date` 对象当
 * Map 键，同一天的两个 `Date` 实例互不相等；若用 `new Date('2026-03-01')`
 * 再 `toLocaleDateString()`，西半球时区会把它显示成 2 月 28 日。
 * 所以：键 = 字符串，构造 = 本地年月日三参数（`new Date(y, m, d)`），
 * 二者都不经过 UTC 换算。
 */

/** 一个格子的信息。`inMonth === false` 的是补齐用的空位（不是数据）。 */
export interface CalendarCell {
  /** `YYYY-MM-DD` */
  key: string
  day: number
  inMonth: boolean
}

export type CalendarViewMode = 'month' | 'week'

const pad = (n: number): string => String(n).padStart(2, '0')

/** 本地日期 → `YYYY-MM-DD`。 */
export function toDateKey(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

/** `YYYY-MM-DD` → 本地日期（**不用** `new Date(str)`，那会按 UTC 解析）。 */
export function parseDateKey(key: string): Date {
  const [y, m, d] = key.split('-').map(Number)
  return new Date(y, (m ?? 1) - 1, d ?? 1)
}

export function daysInMonth(year: number, month1: number): number {
  // month1 是 1~12；第 0 天 = 上个月最后一天
  return new Date(year, month1, 0).getDate()
}

/** 周一为一周之首（中文日历习惯），返回 0~6。 */
function mondayOffset(date: Date): number {
  return (date.getDay() + 6) % 7
}

/**
 * 月视图：返回**整周补齐**的格子序列。
 *
 * 长度是 7 的倍数（28/35/42），不强行画 6 行——2 月刚好 4 周时
 * 多出来的两行空白只会让人以为「这个月还有内容没显示」。
 */
export function buildMonthCells(year: number, month1: number): CalendarCell[] {
  const total = daysInMonth(year, month1)
  const first = new Date(year, month1 - 1, 1)
  const lead = mondayOffset(first)
  const length = Math.ceil((lead + total) / 7) * 7

  const cells: CalendarCell[] = []
  for (let i = 0; i < length; i += 1) {
    const date = new Date(year, month1 - 1, 1 - lead + i)
    cells.push({
      key: toDateKey(date),
      day: date.getDate(),
      // 只有落在本月的才标 inMonth：跨月格是补位，不该被当成「这个月的排期」
      inMonth: date.getMonth() === month1 - 1,
    })
  }
  return cells
}

/** 周视图：以 `anchor` 所在周（周一~周日）的 7 格。 */
export function buildWeekCells(anchor: string | Date): CalendarCell[] {
  const date = typeof anchor === 'string' ? parseDateKey(anchor) : anchor
  const start = new Date(date.getFullYear(), date.getMonth(), date.getDate() - mondayOffset(date))
  return Array.from({ length: 7 }, (_, i) => {
    const day = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i)
    return { key: toDateKey(day), day: day.getDate(), inMonth: true }
  })
}

/** 当前视图覆盖的区间——交给 `GET /content-items` 的 `date_from`/`date_to`。 */
export function viewRange(
  mode: CalendarViewMode,
  anchor: Date,
): { from: string; to: string } {
  if (mode === 'week') {
    const cells = buildWeekCells(anchor)
    return { from: cells[0].key, to: cells[cells.length - 1].key }
  }
  const cells = buildMonthCells(anchor.getFullYear(), anchor.getMonth() + 1)
  return { from: cells[0].key, to: cells[cells.length - 1].key }
}

/** 月份加减（跨年安全）。 */
export function shiftMonth(anchor: Date, delta: number): Date {
  return new Date(anchor.getFullYear(), anchor.getMonth() + delta, 1)
}

/** 周加减。 */
export function shiftWeek(anchor: Date, delta: number): Date {
  return new Date(anchor.getFullYear(), anchor.getMonth(), anchor.getDate() + delta * 7)
}

const WEEKDAY_LABELS = ['一', '二', '三', '四', '五', '六', '日'] as const

export function weekdayLabels(): readonly string[] {
  return WEEKDAY_LABELS
}

/** 标题：「2026 年 12 月」或「2026-12-07 ~ 12-13」。 */
export function rangeLabel(mode: CalendarViewMode, anchor: Date): string {
  if (mode === 'month') {
    return `${anchor.getFullYear()} 年 ${anchor.getMonth() + 1} 月`
  }
  const cells = buildWeekCells(anchor)
  const head = cells[0].key
  const tail = cells[cells.length - 1].key
  return `${head} ~ ${tail.slice(5)}`
}

/** 今天（本地）。 */
export function todayKey(): string {
  return toDateKey(new Date())
}
