/**
 * 品牌禁用词的**本地前置提示**（规划环节的唯一承接点）。
 *
 * ## 为什么这里是「提示」而不是「合规检查」
 *
 * 原型 `plan-banned-modal` 会在命中品牌禁用词时拦住计划并给「返回修改 /
 * 去品牌档案」两个出口。真实的服务端判定是 `AI-06`：`POST /api/v1/ai/compliance/check`
 * 已是**真异步受理**（202 + run，判定走 `GET /api/v1/ai/tasks/{task_id}`），
 * 客户端见 `complianceClient.ts`。
 *
 * 它替代不了本地提示，有两个原因：
 * 1. 服务端检查是异步的（提交 → 轮询），而这里要的是「改一个字就能立刻看到」；
 * 2. 当前部署 `SERVER_ACTION_POINTS` 为空（合规动作没有服务端定价），受理在
 *    **建 run 之前**就返回 503 `E0011`——即一个 run 都不会建（见 `ai_paths.py:
 *    _require_compliance_price`）。
 *
 * 所以这里只做一件事：把品牌档案里**用户自己维护的**禁用词，按
 * `/brands` 表单上写明的规则（中文子串 / 英文词边界）在待提交文本里找一遍。
 *
 * 界面上必须如实标注「本地提示，不是服务端合规结论」，且**不许**把它当成
 * 「合规已通过」——真实判定属于服务端 `AI-06`（台账 `UE-compliance-01`）。
 *
 * ## 匹配规则为什么和 `/brands` 表单一致
 *
 * `BrandsPage.vue` 的两个输入框 label 就是契约：
 * - 「中文禁用词（子串匹配）」→ `text.includes(word)`
 * - 「英文禁用词（词边界匹配）」→ `best` 命中 `say best`，但**不**命中
 *   `bestseller`（否则「best」会把整批 bestseller 文案全判违规）
 *
 * 英文侧大小写不敏感。中文侧同样按小写做子串（中文没有大小写，混排的
 * 拉丁品牌词才不会漏），这是超集，不会漏报。
 */

/** 品牌档案里的两组禁用词（后端分两个数组存，不合并 —— 匹配规则不同）。 */
export interface BannedWords {
  zh: readonly string[]
  en: readonly string[]
}

/** 命中结果：`hit` 只是 `zh`/`en` 非空的便捷判断，不改变语义。 */
export interface ComplianceResult {
  hit: boolean
  /** 命中的中文禁用词（按词表顺序，去重）。 */
  zh: string[]
  /** 命中的英文禁用词（原样保留词表大小写，便于用户对照档案）。 */
  en: string[]
}

/** 待检查文本的来源字段（与规划页表单一一对应）。 */
export interface PlanCheckFields {
  selling?: string
  style?: string
  scene?: string
  sceneCustom?: string
  audience?: string
  /** 提示词脚本（本地合成或手改后的文本）。 */
  promptScript?: string
}

/** 只保留非空词，并去掉首尾空白；空串会把 `includes('')` 变成恒真。 */
function usable(words: readonly string[]): string[] {
  return words.map((word) => word.trim()).filter((word) => word !== '')
}

/** ASCII 字母/数字/下划线算「词内字符」（与 `\w` 的口径一致）。 */
function isAsciiWordChar(char: string | undefined): boolean {
  return char !== undefined && /[A-Za-z0-9_]/.test(char)
}

/**
 * 英文词按**词边界**匹配。
 *
 * 不用 `\b` 正则：`best-seller`、`C++` 这类非字母开头的词，正则写法要么
 * 依赖 lookbehind（Safari 16.4 以前直接抛 SyntaxError），要么边界判断失真。
 * 这里手工扫所有出现位置，逐个检查左右邻字符，确定性且可测。
 */
function matchesEnglishWord(haystack: string, word: string): boolean {
  const needle = word.toLowerCase()
  if (needle === '') {
    return false
  }
  let from = 0
  for (;;) {
    const index = haystack.indexOf(needle, from)
    if (index < 0) {
      return false
    }
    const before = index === 0 ? undefined : haystack[index - 1]
    const after = haystack[index + needle.length]
    if (!isAsciiWordChar(before) && !isAsciiWordChar(after)) {
      return true
    }
    from = index + 1
  }
}

/**
 * 在 `text` 里找禁用词。
 *
 * @param text 待检查文本（各字段拼接后的整段，见 `collectPlanCheckText`）
 * @param words 品牌档案里的两组禁用词（空表 → 必然无命中）
 */
export function checkBannedWords(text: string, words: BannedWords): ComplianceResult {
  const haystack = text.toLowerCase()
  const zh = usable(words.zh).filter((word) => haystack.includes(word.toLowerCase()))
  const en = usable(words.en).filter((word) => matchesEnglishWord(haystack, word))
  return { hit: zh.length + en.length > 0, zh: dedupe(zh), en: dedupe(en) }
}

function dedupe(words: string[]): string[] {
  return [...new Set(words)]
}

/**
 * 把规划表单里会被「写进产出」的文本拼成一段待检查文本。
 *
 * 顺序固定（卖点 → 风格 → 场景 → 自定义场景 → 人群 → 提示词脚本），
 * 纯函数无随机：同一份表单永远得到同一段文本，便于复现命中位置。
 */
export function collectPlanCheckText(fields: PlanCheckFields): string {
  return [
    fields.selling,
    fields.style,
    fields.scene,
    fields.sceneCustom,
    fields.audience,
    fields.promptScript,
  ]
    .map((value) => (typeof value === 'string' ? value.trim() : ''))
    .filter((value) => value !== '')
    .join('\n')
}

/** 命中总数（告警标题与禁用原因都要这个数）。 */
export function hitCount(result: ComplianceResult): number {
  return result.zh.length + result.en.length
}

/**
 * 「确认规划并进入生产」的禁用原因。
 *
 * 措辞里必须保留后半句：这是**本地提示**，不是服务端合规结论。
 */
export function complianceBlockReason(result: ComplianceResult): string {
  const count = hitCount(result)
  return `命中了 ${count} 个品牌禁用词，请先修改（这是本地提示，不是服务端合规结论）`
}
