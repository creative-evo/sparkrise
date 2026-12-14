/**
 * 受审操作的申请表单描述（`MG-09` POST /operations 的 `parameters` 白名单）。
 *
 * 为什么用「字段描述表」而不是每个动作手写一份表单：
 * 后端每个动作的参数白名单是静态注册的（`admin_catalog.ACTIONS`），
 * payment.confirm_receipt 一个动作就有 11 个必填参数。手写 5 个表单会产生
 * 大量重复的 label/校验/错误提示，且**漏一个必填参数就变成 422**——
 * 用一张表驱动渲染，字段集合与后端注册逐项对应，加动作只是加一行。
 *
 * 注意：这里只描述「字段长什么样」，**不描述「谁可以申请」**。岗位与 MFA
 * 一律由服务端判定（`27` §14.2），前端复制一份判断必然漂移。
 */

/**
 * 字段渲染种类。
 *
 * `multiselect` / `radio` / `checkbox` 是为「值域由后端注册」的三个动作补的
 * （`operator.*` 的 role_codes、`model_visibility` 的 requested_status、
 * `safety.pause_new_actions` 的 pause_* 与 blocked_actions）：
 * 这些参数一旦允许自由输入，就能写进 `platform_root` 这种未注册岗位，
 * 或把「不暂停」伪装成一条暂停申请。三种控件都**只能从后端枚举里选**。
 */
export type FieldKind =
  | 'text'
  | 'json'
  | 'integer'
  | 'decimal'
  | 'datetime'
  | 'select'
  | 'boolean'
  /** 复选框组：值是一个数组（如 role_codes / blocked_actions）。 */
  | 'multiselect'
  /** 单选组：值是 options 里的某一项（如 requested_status）。 */
  | 'radio'
  /**
   * 单个复选框，语义是「勾选 = `true`，不勾 = **不发送该字段**」。
   *
   * 为什么不是 boolean（`true`/`false` 两个值）：`safety.pause_new_actions`
   * 契约写明 `pause_*` 若提供只能为 `true`，传 `false` 等于把「不暂停」
   * 写进一条暂停申请。所以这里没有「false」这个状态，只有「没说」。
   */
  | 'checkbox'

/**
 * 所有字段共有的属性。
 *
 * 下面把 `FieldSpec` 做成**判别联合**（按 `kind` 分派），核心目的只有一个：
 * 让「声明 `kind:'select'` 却忘了传 `options`」在**编译期**就报错。
 * 之前它是可选属性，于是这种字段会渲染成一个空下拉——TS 不报、用户没得选、
 * 提交时只能拿到「必填」的红字，排查方向完全错。
 */
interface FieldBase {
  /** 后端参数名（snake_case，原样透传，不做 camelCase 映射）。 */
  name: string
  label: string
  required: boolean
  hint?: string
  /**
   * 候选值的显示文案（默认显示选项原值）。
   * 值仍是后端枚举本身，只改「看起来是什么」——`platform_ops` 显示成「O 平台运营」，
   * 但提交的永远是枚举键。
   */
  optionLabels?: Record<string, string>
  /**
   * 候选值的语义说明（radio / multiselect / checkbox 渲染在选项下方）。
   * `disabled` 与 `retired` 只差一个词，却决定模型「暂时下架」还是「退役」；
   * 让人看着单词猜语义，选错一次就是一次真实的状态迁移。
   */
  optionNotes?: Record<string, string>
  /**
   * 只读字段：值来自服务端数据（如行 revision），显示但不可编辑。
   * 只读比「预填但可改」安全——手改一个 CAS 版本号没有任何意义。
   */
  readonly?: boolean
  /** 最大长度（如 `reason_code` 的 31:687「≤64 ASCII」）。 */
  maxLength?: number
  /**
   * 只接受可打印 ASCII（0x20–0x7E）。
   *
   * 后端 `MG-09` 对 `reason_code` 有格式闸门，**但不校验值域**（全仓没有
   * 注册码清单）。前端把格式拦在本地，是为了让「中文原因码」当场可见，
   * 而不是提交后才收到 422。
   */
  ascii?: boolean
  /**
   * 条件字段：只有当另一个字段取到指定值时才出现且必填。
   *
   * 为什么需要：`payment.reconcile_refund` 的必填证据随 `outcome` 变化
   * （`31` §20.2：confirmed 要 7 项银行证据、not_sent 要 2 项、unknown 只要
   * 原因码）。把所有字段一律展示成必填，会让 unknown 也必须编造流水号；
   * 一律选填，则 confirmed 会 422。只有按 outcome 联动才与契约一致。
   */
  when?: { field: string; equals: readonly string[] }
  /**
   * 该字段的值写进 **target** 而不是 `parameters`。
   *
   * 为什么需要：`model_visibility.request_change` 的目标是某个
   * `model_version`，而控制台没有「模型版本列表」可点（MG-14 只给配置目录），
   * 于是 `tenant_id` / 模型版本 ID 只能在表单里收集。它们是 target 的组成
   * 部分，若混进 `parameters` 会被后端 extra=forbid 拒掉（422）。
   */
  targetField?: 'resource_id' | 'tenant_id' | 'config_key' | 'scope'
}

/**
 * 申请表单字段。
 *
 * 分三支（判别联合，判别键是 `kind`）：
 * - **自由输入**：`text` / `json` / `integer` / `decimal` / `datetime`（`kind` 省略即 text）
 * - **值域受控**：`select` / `radio` / `multiselect` / `boolean` —— **`options` 必填**
 * - **单个复选框**：`checkbox` —— 语义是「勾选=true，不勾=不发送该字段」，没有 false 状态
 *
 * `options?: never` 出现在非受控分支上，是为了让「给 text 传 options」也报错：
 * 那种字段会看起来像下拉，实际渲染成输入框（值域校验仍然生效），是一个
 * 「UI 与校验不一致」的隐患，早报比晚报好。
 */
export type FieldSpec =
  | (FieldBase & {
      kind?: 'text' | 'json' | 'integer' | 'decimal' | 'datetime'
      options?: never
    })
  | (FieldBase & {
      kind: 'select' | 'radio' | 'multiselect' | 'boolean'
      options: readonly string[]
    })
  | (FieldBase & {
      kind: 'checkbox'
      options?: never
    })

export interface ApplyTarget {
  resource_type: string
  resource_id?: string | null
  tenant_id?: string | null
  config_key?: string | null
  scope?: string | null
}

export interface ApplyRequest {
  action_key: string
  target: ApplyTarget
  parameters: Record<string, unknown>
}
