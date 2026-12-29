// Scope is intentionally limited to approved W1 interactions.
export const homeEntries = [
  ['创作视频', '创作 →', '/generate', '内容生产引擎'],
  ['营销规划', '打开规划工作台 →', '/plan', '营销策略与内容规划 Agent'],
  ['爆款仿写', '进入爆款工坊 →', '/viral', '爆款仿写 Agent'],
] as const
export const assetControls = { filter: '按解析状态筛选', search: '搜索素材', clear: '清空搜索' }
export const regions = ['关键计数', '告警（按严重度）', '操作状态分布'] as const
