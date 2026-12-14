/**
 * `/operators`（AD-006）已知 HTTP 契约缺口的**唯一文案来源**。
 *
 * 为什么抽成常量而不是写在页面里：这段文案是本页唯一「阻断但给出出口」的
 * 说明，页面与测试都要用它，且它必须与后端契约字段名逐字对应
 * （`revision` / `expected_revision`）。文案散落在 template 里，改一次就漏一处，
 * 最后只剩一句「暂不可用」——那不是缺口说明，是把人堵死。
 *
 * ## 这个缺口是什么
 *
 * `operator.set_roles` 注册参数里 `expected_revision` 是**必填**
 * （`admin_catalog.py:263-274`，`31:700`「expected_revision!」），
 * 但 MG-04 的 `OperatorSummary` 只有 `permission_version`
 * （`admin_routes.py:112-123`），没有行 `revision`。
 *
 * 于是前端只有两条路：手填一个 CAS 版本号（等于让用户编造乐观锁值，
 * 后端会当成另一份意图，而且他根本猜不对），或者**明确阻断并说明出口**。
 * 选后者：入口保留（岗位变更本来就是本页该有的能力）、提交禁用、文案写清
 * 「缺哪个字段、谁补、补完解除」。
 */
export const SET_ROLES_BLOCKED_REASON =
  '缺 HTTP 契约字段：MG-04 `OperatorSummary` 无 `revision` → `operator.set_roles` 的 `expected_revision` 无来源。后端补 `revision` 后解除。'
