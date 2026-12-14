/**
 * 左侧导轨图标（内联 SVG，逐字取自原型 `SparkRise(2).html:424-433` 的 `ICON` 对象）。
 *
 * 为什么内联而不是图标库：
 * - 原型就是一组 24×24、`stroke-width:1.8`、`fill:none`、圆头圆角的线性图标；
 *   引入整套图标库只为 9 个图标不值，而且尺寸/线宽会跟原型对不上。
 * - 值是**作者手写的静态字符串**，只通过 `v-html` 注入，不含任何用户输入。
 *
 * `brand` 图标原型在 `SparkRise(2).html:1037` 追加（`NAV.unshift({id:'brands'…})`）。
 */

const svg = (d: string): string =>
  `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`

export const RAIL_ICONS: Record<string, string> = {
  brand: svg(
    '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>' +
      '<rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  ),
  home: svg('<path d="M3 10.8 12 3l9 7.8"/><path d="M5.5 9.5V21h13V9.5"/>'),
  assets: svg(
    '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="8.5" cy="10" r="1.5"/>' +
      '<path d="m4 17 5-5 4 4 3-3 4 4"/>',
  ),
  plan: svg(
    '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 10h18"/>' +
      '<path d="M8 14h3M8 17h7"/>',
  ),
  produce: svg(
    '<path d="m12 3 1.9 5.6L19.5 10l-5.6 1.9L12 17.5l-1.9-5.6L4.5 10l5.6-1.4L12 3Z"/>' +
      '<path d="M18 16.5 19 19l2.5 1-2.5 1-1 2.5"/>' +
      '<path d="M5 17l.7 2 2 .8-2 .8L5 22.5l-.7-2-2-.8 2-.8L5 17Z"/>',
  ),
  edit: svg(
    '<path d="M4 7h16M4 12h16M4 17h16"/><circle cx="9" cy="7" r="2" fill="white"/>' +
      '<circle cx="15" cy="12" r="2" fill="white"/><circle cx="8" cy="17" r="2" fill="white"/>',
  ),
  publish: svg('<path d="m21 3-9 18-2.5-7.5L2 11l19-8Z"/><path d="m9.5 13.5 5-5"/>'),
  data: svg('<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>'),
  viral: svg(
    '<path d="M12 22c4 0 7-2.8 7-6.5 0-4.5-4-6-4-10.5-2 1.3-2.5 3-2.5 4.5C11 7 9.5 5 9.5 3 7 5 5 8 5 15.5 5 19.2 8 22 12 22Z"/>' +
      '<path d="M12 22c2 0 3.5-1.5 3.5-3.5S13 15 12 12"/>',
  ),
  agent: svg(
    '<path d="M21 11.5a8.4 8.4 0 0 1-8.5 8.3 9 9 0 0 1-3.7-.8L3 21l1.9-5.1A8 8 0 0 1 4 11.5 8.4 8.4 0 0 1 12.5 3 8.4 8.4 0 0 1 21 11.5Z"/>' +
      '<path d="M8.5 11.5h.01M12 11.5h.01M15.5 11.5h.01"/>',
  ),
  settings: svg(
    '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-2.8 2.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.6v.2h-4v-.2a1.7 1.7 0 0 0-1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1L4.2 17l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.6-1H3v-4h.2a1.7 1.7 0 0 0 1.6-1 1.7 1.7 0 0 0-.3-1.9L4.2 7 7 4.2l.1.1a1.7 1.7 0 0 0 1.9.3 1.7 1.7 0 0 0 1-1.6V3h4v.2a1.7 1.7 0 0 0 1 1.6 1.7 1.7 0 0 0 1.9-.3l.1-.1L19.8 7l-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.6 1h.2v4h-.2a1.7 1.7 0 0 0-1.6 1Z"/>',
  ),
}
