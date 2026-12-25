/**
 * 护栏：**前端提交的 `limit` 不得超过后端该端点的 `le` 上限**。
 *
 * ## 为什么需要这条
 *
 * `/data`（`IN-04` `metric-observations`）曾把 `limit` 写成 **500**，而后端是
 * `Query(default=50, ge=1, le=200)`。后果不是「少拿数据」，是**首屏直接 422**：
 * 页面一打开就是错误态，用户看到的是「数据加载失败」，排查方向会被引向
 * 「服务挂了 / 网络问题」，而真实原因是前端自己发明了一个合同外的取值。
 *
 * 这类错误有几个讨厌的特性：
 * - **TypeScript 拦不住**：`limit` 是 `number`，500 完全合法；
 * - **单元测试拦不住**：mock 的 `api.get` 不会校验 query 语义；
 * - **E2E 只能事后发现**：要跑到那一页、且看错误态才知道。
 *
 * 所以只能靠静态扫描：把前端字面量 `limit: N` 与后端 `le=` 对照。
 *
 * ## 扫描策略（宁可漏报，不可误报）
 *
 * 本仓前端调用点通过 `api.get(PATH, { query: {...} })` 形式发出。要精确把
 * 每个 `limit: N` 关联到「哪个后端端点」需要完整的调用图分析，成本过高且
 * 极易误报。这里采用**保守的全局上限**：
 *
 *   所有前端字面量 limit ≤ 全仓后端最大的 `le`（按端点集合取 max）
 *
 * 这不是「精确到端点」，而是「不可能超出任何一个端点」——只要前端 limit
 * 大于全仓最小上限，就可能有问题，用 `PER_CALL` 白名单逐条登记依据。
 *
 * 好处：新增一个超限的 limit 会当场红；且白名单强制写清「这个值对应哪个
 * 端点、该端点 le 是多少」，把隐式假设变成可审的文本。
 */

import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, sep } from 'node:path'

import { describe, expect, it } from 'vitest'

const REPO_ROOT = join(__dirname, '..', '..', '..')
const FRONTEND_SRC = join(REPO_ROOT, 'frontend', 'src')
const BACKEND_MODULES = join(REPO_ROOT, 'backend', 'src', 'sparkrise', 'modules')

/** 递归收集指定后缀的文件（跳过 node_modules / dist） */
function walk(dir: string, exts: string[], out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name === 'dist' || name === '__pycache__') continue
    const full = join(dir, name)
    const st = statSync(full)
    if (st.isDirectory()) {
      walk(full, exts, out)
    } else if (exts.some((e) => name.endsWith(e))) {
      out.push(full)
    }
  }
  return out
}

interface LiteralLimit {
  file: string
  line: number
  value: number
  /** 该行所在文件里的路径常量上下文，供人工核对 */
  snippet: string
}

function collectFrontendLimits(): LiteralLimit[] {
  const files = walk(FRONTEND_SRC, ['.ts', '.vue'])
  const found: LiteralLimit[] = []
  for (const file of files) {
    const text = readFileSync(file, 'utf8')
    text.split('\n').forEach((lineText, i) => {
      // 只认字面量，跳过变量（limit: pageSize / limit: LIMIT 等）
      const m = /\blimit:\s*(\d+)\b/.exec(lineText)
      if (m) {
        found.push({
          file: relative(REPO_ROOT, file).split(sep).join('/'),
          line: i + 1,
          value: Number(m[1]),
          snippet: lineText.trim().slice(0, 120),
        })
      }
    })
  }
  return found
}

/** 后端所有 `le=<N>`（来自 Query 约束）的取值集合 */
function collectBackendUpperBounds(): number[] {
  const files = walk(BACKEND_MODULES, ['.py'])
  const bounds = new Set<number>()
  for (const file of files) {
    const text = readFileSync(file, 'utf8')
    for (const m of text.matchAll(/\ble=(\d+)\b/g)) {
      bounds.add(Number(m[1]))
    }
  }
  return [...bounds].sort((a, b) => a - b)
}

/**
 * 已核对的调用点：`"文件:行" -> { value: 已核对的取值, why: 依据 }`。
 *
 * 只登记「值 > 全局最小 le」的情况；不超最小值的无需登记（不可能越界）。
 *
 * ## 为什么必须连 `value` 一起登记（这条是被变异测试逼出来的）
 *
 * 第一版只登记 `文件:行 -> 依据字符串`。结果把 `InsightPage` 的 limit 从
 * 200 改回 500（原 bug 值）后，**护栏依然全绿**——因为 `文件:行` 没变，
 * `REVIEWED` 照样命中，跳过检查。也就是说它只能防「新增调用点」，防不了
 * 「已有值被改大」，而后者恰恰是最容易发生的回归形式（复制粘贴、调参）。
 *
 * 现在同时核对取值：值变了就必须重新登记并说明理由，否则红。
 */
const REVIEWED: Record<string, { value: number; why: string }> = {
  'frontend/src/pages/home/HomePage.vue:337': {
    value: 200,
    why: '业务节点列表 GET /asset/business-nodes → hierarchy.py:402 list_business_nodes（`limit: int = Query(default=50, ge=1, le=200)`）le=200；首页取品牌节点 display_name',
  },
  'frontend/src/pages/insight/InsightPage.vue:128': {
    value: 200,
    why: 'IN-04 metric-observations → metrics.py:465（`limit: int = Query(default=50, ge=1, le=200)`）le=200；W4 行业对标区新增 import 后调用点移动到 :128',
  },
  // 分发页重做后取业务节点改成**手写翻页、命中即停**（`features/publish#getRootNodeId`，
  // limit 用常量 `PAGE_LIMIT`），不再有 `limit: 200` 字面量，所以不需要登记条目。
  //
  // 为什么翻页而不是「取一页 200 条」：`AS-32` 按 `created_at DESC` 排序，
  // 库大了根节点会被后建节点挤到后面；取一页找不到根就返回 `null`，
  // 页面会误判「成品不可解析」并禁用外发，看起来还像权限问题。
  // 为什么不用 `fetchAllPages`：这里只要一个根，不要全量。
  'frontend/src/pages/agent/AgentPage.vue:453': {
    value: 100,
    why: 'asset business-nodes 列表 → le=200；100 在界内',
  },
  'frontend/src/pages/avatars/AvatarsPage.vue:115': {
    value: 100,
    why: 'AS business-nodes 列表 → le=200；100 在界内（`toLocalDateTimeValue` 移入 avatarRules 复用以供素材页配置弹窗共用，行号 +1；C11 引入 Revision 类型导入再 +1）',
  },
  'frontend/src/pages/knowledge/KnowledgePage.vue:90': {
    value: 100,
    why: 'asset knowledge 列表 → knowledge.py:163 le=200；100 在界内（C11 引入 Revision 类型导入，行号 +1）',
  },
  // 爆款页重做后不再自带 `limit: 100` 字面量：业务节点改走
  // `features/manage-business-tree#listAllBusinessNodes`（PAGE_LIMIT=200），
  // 素材列表走 `features/viral/api.ts`（同样 200），故原登记条目删除。
}

describe('前端 limit 不得超过后端 le 上限', () => {
  it('扫描本身有效（能读到前端的 limit 与后端的 le）', () => {
    const limits = collectFrontendLimits()
    const bounds = collectBackendUpperBounds()

    // 扫不到东西的测试永远绿——先证明两边都真的读到了
    expect(limits.length, '未扫到任何前端字面量 limit，扫描逻辑失效').toBeGreaterThan(5)
    expect(bounds.length, '未扫到任何后端 le 上限，扫描逻辑失效').toBeGreaterThan(1)
    expect(bounds).toContain(200)
  })

  it('每个字面量 limit 要么在最小上限内，要么已逐条登记依据', () => {
    const limits = collectFrontendLimits()
    const bounds = collectBackendUpperBounds()
    const minBound = Math.min(...bounds)

    const offenders: string[] = []
    for (const item of limits) {
      if (item.value <= minBound) continue
      const key = `${item.file}:${item.line}`

      const reviewed = REVIEWED[key]
      if (!reviewed) {
        offenders.push(
          `${key} limit=${item.value}（最小后端上限 ${minBound}）— 未登记\n    ${item.snippet}`,
        )
        continue
      }

      // 登记过但**取值变了**：必须重新核对，不能靠旧条目放行
      if (reviewed.value !== item.value) {
        offenders.push(
          `${key} limit=${item.value}，但 REVIEWED 记录的是 ${reviewed.value} — ` +
            `取值已变，请重新核对端点上限\n    ${item.snippet}`,
        )
      }
    }

    expect(
      offenders,
      offenders.length
        ? `以下 limit 超出后端最小上限且未登记/登记值不符：\n  ${offenders.join('\n  ')}\n` +
            '若确认该端点上限更大，请在 REVIEWED 里写清「端点 file:line + le=N + value」。'
        : '',
    ).toEqual([])
  })

  it('REVIEWED 里没有过期条目（行号漂移会让人核对到错的地方）', () => {
    const limits = collectFrontendLimits()
    const live = new Set(limits.map((l) => `${l.file}:${l.line}`))

    const stale = Object.keys(REVIEWED).filter((key) => !live.has(key))
    expect(
      stale,
      stale.length
        ? `以下 REVIEWED 条目的文件:行 已不存在（代码改动导致行号漂移），` +
            `请重新核对并更新：\n  ${stale.join('\n  ')}`
        : '',
    ).toEqual([])
  })
})
