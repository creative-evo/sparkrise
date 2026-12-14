/**
 * 三处**后端注册值域**的前端镜像（岗位码、console 动作键、模型可见性目标状态）。
 *
 * ## 为什么这里是硬编码，而不是像 MG-14 那样从后端取
 *
 * 配置目录（MG-14）不从数据库读，是**静态注册**；但这三个枚举连只读清单
 * 接口都没有：MG-14 的 `ConfigurationCatalog` 只描述 31 项 CFG
 * （cfg_id/config_key/owner/object_kind/scope/fields/wired…），
 * 不含 `ACTIONS` 的 21 个动作键，也不含 `PLATFORM_ROLES` 的四个岗位码；
 * `RuntimeSummary`（MG-13）同样只有计数与 guard 投影，没有版本 revision。
 * 所以前端只能镜像一份。
 *
 * ## 镜像怎么防止漂移
 *
 * `tests/unit/console-catalog.spec.ts` **直接解析后端源码**
 * （`backend/.../admin_catalog.py` 的 `ACTIONS` / `PLATFORM_ROLES`
 * 与 `admin_operations.py` 的 `_MODEL_STATUSES`），逐项断言与本文件一致。
 * 后端新增/改名一个动作键，这里会红——而不是等到用户提交后吃 422。
 * 这比「手抄 + 一条口头约定」强，但仍弱于后端出清单接口：
 * 若后端后续提供只读枚举端点（如 `/admin-catalog/actions`），应改用它。
 *
 * ## 为什么不在这份清单里做权限判断
 *
 * 谁能申请/审批由服务端的 `ActionSpec.apply_roles` / `approve_roles` 判定
 * （`27` §14.2）。这里只描述「有哪些值可选」，不参与授权。
 */

/** 平台四岗位（`31` §14：A/O/F/R）。 */
export const PLATFORM_ROLE_CODES = [
  'platform_admin',
  'platform_ops',
  'platform_finance',
  'platform_auditor',
] as const

export type PlatformRoleCode = (typeof PLATFORM_ROLE_CODES)[number]

/** 岗位码 → 显示名（只改「看起来是什么」，提交的永远是枚举键）。 */
export const PLATFORM_ROLE_LABELS: Record<PlatformRoleCode, string> = {
  platform_admin: 'A 平台管理',
  platform_ops: 'O 平台运营',
  platform_finance: 'F 平台财务',
  platform_auditor: 'R 平台审计',
}

/** 岗位码 → 一句职责说明（防止「都选上」）。 */
export const PLATFORM_ROLE_NOTES: Record<PlatformRoleCode, string> = {
  platform_admin: '最高权限岗位，可审批多数高风险动作',
  platform_ops: '日常运营与配置变更的申请方',
  platform_finance: '点数、价格与资金类动作',
  platform_auditor: '只读审计；不因是审计岗就自动可读全部正文',
}

/**
 * console 变更动作键（`admin_catalog.ACTIONS`，21 项）。
 *
 * 这是 `safety.pause_new_actions` 的 `blocked_actions` 唯一合法取值集合：
 * 后端只认已注册动作键，写入一个不存在的键会「看起来拦住了某个东西」
 * 而实际什么都没拦（`admin_operations._validate_blocked_actions`）。
 *
 * **已知缺口 `UE-perm-02`**：这份清单只含**管理端**动作。客户侧动作
 * （用户端发起的行为）不在 `ACTIONS` 里，所以暂停申请现在拦不到它们。
 * 界面必须如实写出来，不能让人以为「全平台都停了」。
 */
export const CONSOLE_ACTIONS = [
  'tenant.create',
  'tenant.suspend',
  'tenant.resume',
  'policy.create_draft',
  'policy.edit_draft',
  'policy.activate',
  'points.grant',
  'points.adjustment',
  'operator.bind',
  'operator.set_roles',
  'operator.suspend',
  'model_visibility.request_change',
  'config.create_draft',
  'config.edit_draft',
  'config.seal_draft',
  'config.publish',
  'config.revert',
  'safety.pause_new_actions',
  'payment.confirm_receipt',
  'payment.authorize_refund',
  'payment.reconcile_refund',
] as const

export type ConsoleActionKey = (typeof CONSOLE_ACTIONS)[number]

/**
 * 模型可见性目标状态（`31:702`，`admin_operations._MODEL_STATUSES`）。
 *
 * 只有这三个值。第四个值不存在——`active`/`disabled` 决定模型能不能被
 * 客户看见，认下一个没人定义的状态等于让上线/下线由一个字符串决定。
 */
export const MODEL_VISIBILITY_STATUSES = ['active', 'disabled', 'retired'] as const

export type ModelVisibilityStatus = (typeof MODEL_VISIBILITY_STATUSES)[number]

/** 目标状态的语义（radio 的说明文字）。 */
export const MODEL_VISIBILITY_NOTES: Record<ModelVisibilityStatus, string> = {
  active: '对客户可见：模型出现在可选用列表里',
  disabled: '不可见但保留配置：随时可以改回 active，不销毁任何配置',
  retired:
    '退役：从可用集合里移除。能否再启用由 owner 按能力证据判定，本页不假设可恢复',
}
