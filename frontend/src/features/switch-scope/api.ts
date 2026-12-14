/**
 * 「切换范围」所需的三份可选项数据（`AC-06` / `AC-05` / `AS-04`）。
 *
 * ## 为什么可选项要单独取，而不是从会话里读
 *
 * 会话里的 `tenant_id` / `workspace_id` / `library_id` 是**已核验的当前选择**，
 * 不是「我还能选什么」。要渲染下拉，必须知道整个候选集合，所以：
 *
 * | 层 | 来源 | 说明 |
 * | --- | --- | --- |
 * | 租户 | `AC-06 GET /account/tenants` | 只读；列表与上下文代数无关 |
 * | 工作空间 | `AC-05` 响应的 `available.workspaces` | 后端**没有**只读的 workspace 列表接口 |
 * | 素材库 | `AS-04 GET /asset/libraries` | 按认证上下文里的 tenant 过滤，需要 `asset_manage` |
 *
 * ## `probeAvailableWorkspaces` 会**写**会话，不是只读查询
 *
 * `AC-05` 的语义就是「选择」：后端（`session_context.py` 调
 * `sessions.update_scope`）会把 body 里的三层值**真的写进 Redis 会话**。
 * 因此本函数：
 *
 * 1. **必须**把会话里的**当前完整三层值**原样回传（`tenantId` +
 *    `workspaceId` + `libraryId`），写回的就是同一份值——语义上的空操作。
 * 2. **绝不能**用 `null` 代替「我不知道」：body 里 `workspace_id = null`
 *    等价于「只选租户」，后端会把会话里的 workspace/library **清空**
 *    （`backend/tests/unit/test_ac05_context_selection.py::
 *    test_switch_tenant_without_workspace_clears_workspace` 断言的正是
 *    「同租户只传 tenant 也会清空」）。一次「探测」传 null 会静默清掉
 *    用户已选的库。
 * 3. **不得**用于渲染期预取。候选集的**权威来源**是每次真正切换时
 *    `switchScope` 回包里的 `available`（免费、无副作用、就是服务端结果）；
 *    只有在「范围不完整、必须靠候选集判断能否自动选中」或用户显式点击
 *    「切换…」时，才允许调用本函数。
 *
 * 残留风险（已知，不在前端消除）：若本请求在途期间别处并发了 `AC-05`
 * （例如素材库页点选另一个库），本请求写回的是**发送时**的旧值，会把那次
 * 选择覆盖回去。彻底解决要给 `AC-05` 加 `dry_run` 之类只读参数（改契约，
 * 需走 `deliverables/03` + `31` 冻结流程）。所以调用点做了三件事：
 * 探测期间禁用本面板下拉、回包前校验 `epoch`、拿到权威候选集后不再探测。
 */

import { api, ENDPOINTS } from '@/app/providers/http'
import type { ContextSelectionResult, LibraryView, Page, TenantSummary } from '@/shared/api/types'

/** `AS-04` 路径（与 `pages/libraries/api.ts` 同一个后端路由）。 */
const LIBRARIES = '/api/v1/asset/libraries'

/**
 * `AC-06`：当前账号是成员的租户。
 *
 * `next_cursor` 恒为 `null`（后端 `list_my_tenants` 注释：成员关系是
 * 「个位数到几十条」），所以这里取一页就够，不做翻页状态。
 */
export function listMyTenants(): Promise<Page<TenantSummary>> {
  return api.get<Page<TenantSummary>>(ENDPOINTS.tenants, {
    query: { limit: 50 },
    // 租户列表与上下文代数无关：切范围不该让它被丢弃
    skipEpochGuard: true,
  })
}

/**
 * `AC-05`：用**会话当前完整选择**换回该租户的候选工作空间。
 *
 * 会写一次会话（见文件头）；写回的是同一份值，所以是幂等空操作。
 * 三个字段都必填，是为了逼调用方把「会话里的当前值是什么」显式写出来，
 * 不给「顺手传个 null」的机会——那会清空用户已选的工作空间与库。
 */
export function probeAvailableWorkspaces(input: {
  tenantId: string
  workspaceId: string | null
  libraryId: string | null
}): Promise<ContextSelectionResult> {
  return api.post<ContextSelectionResult>(
    ENDPOINTS.contextSelections,
    {
      tenant_id: input.tenantId,
      workspace_id: input.workspaceId,
      library_id: input.libraryId,
      business_node_id: null,
    },
    // epoch 守卫关掉：回包是否采纳由调用方按 epoch 判断（见文件头残留风险）
    { skipEpochGuard: true },
  )
}

/**
 * `AS-04`：本租户的素材库（下拉用，只取第一页 200 条）。
 *
 * 后端要求 `asset_manage` 能力，所以**没有这个能力的账号会拿到 403**——
 * 调用方必须先 `session.hasCapability('asset_manage')` 再调它，
 * 否则会把「无权限」误报成「没有素材库」。
 */
export async function listSelectableLibraries(limit = 200): Promise<LibraryView[]> {
  const page = await api.get<Page<LibraryView>>(LIBRARIES, { query: { limit } })
  return page.items
}
