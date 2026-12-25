/**
 * 新建品牌时的「素材库自动准备」（纯前端编排，不改后端契约）。
 *
 * ## 为什么需要它
 *
 * 用户口径：「点新建品牌应该直接能新增品牌，而不是先要新增素材库；多个品牌在
 * 同一个素材库下」。后端的事实是：
 *
 * - 写接口全部要求会话里有 `workspace_id`（`asset/api/routes/shared.py:
 *   workspace_of`），品牌节点与品牌档案还要 `library_id`；
 * - `POST /api/v1/asset/libraries`（`AS-04`）建库时**同事务**建容器与唯一根，
 *   返回 `library_id + root_node_id + tree_revision`——所以「建库」这一步
 *   天生就能带出「往哪挂品牌节点」所需的两个值，不需要再查一次业务树；
 * - 注册时（`account/api/routes/registrations.py`）已经给每个新租户建过默认库，
 *   但登录会话不带 `library_id`（`auth.py` 的 `sessions.issue()` 不传），
 *   前端只有「自动选中唯一库」这一条路能把它补回来。
 *
 * 所以本模块只做三件事，且**不猜**：
 *
 * 1. 会话里已有库 → 直接用，一个请求都不发；
 * 2. 没有库 → 先看库里到底有没有可用的：
 *    - 恰好 1 个 → **复用它**（注册建的那个），绝不建第二个；
 *    - 0 个 → 建一个默认库（`AS-04`，撞名 409 时先重查再换名重试）；
 *    - 多个 → 报错让用户去「素材库」页点选，**不替用户挑**（挑错库 = 素材
 *      建到别人看不见的库里）；
 * 3. 把「往哪个库写、挂哪个父节点、带哪个树版本」三件事打成一个 `BrandLibrary`。
 *
 * ## 为什么默认库名是固定一串
 *
 * 库是多个品牌共用的容器（`03` §2：库不隶属品牌，`POST /libraries` 也不接收
 * `brand_id`），所以不能叫「XXX 品牌库」——那会让第二个品牌看起来「跑到了别人
 * 的库里」。名称对用户不可见，固定、可读、便于运维辨认即可。
 */

import { ApiError } from '@/shared/api/errors'
import type { LibraryView, Revision } from '@/shared/api/types'
import { listAllBusinessNodes } from '@/features/manage-business-tree'
import { createLibrary, listLibraries } from '@/pages/libraries/api'

/** 自动建库用的名字（同租户内唯一键 = 归一后的名字，撞了才换名重试）。 */
export const DEFAULT_LIBRARY_NAME = '默认素材库'

/** `AS-04` 单页上限（`limit<=200`）；库的数量是「个位数到几十」，5 页足够兜底。 */
const LIBRARY_PAGE_LIMIT = 200
const LIBRARY_PAGE_MAX = 5
/** 撞名重试次数（第 n 次用「默认素材库 n」）。 */
const NAME_ATTEMPT_MAX = 3

/** 编排期**可预期**的失败：文案本身就是给人看的话，不走 `ApiError` 那套码表。 */
export class BrandLibraryError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'BrandLibraryError'
  }
}

/** 一次新建品牌要用到的素材库坐标。 */
export interface BrandLibrary {
  libraryId: string
  libraryName: string
  /** 库根节点：品牌节点必须挂它下面（`parent` 为空的节点每库只允许一个）。 */
  rootNodeId: string
  /** 建节点必填的库级树版本（`expected_tree_revision`，后端 `ge=1`）。 */
  treeRevision: Revision
  /** `true` = 本次调用新建了库，会话里的「当前库」还需要切过去。 */
  created: boolean
}

/** 页面手里已有的会话状态（`session.libraryId` + 本页已缓存的业务树）。 */
export interface ExistingLibrary {
  libraryId: string | null
  rootNodeId: string | null
  treeRevision: Revision | null
}

function enabledOnly(libraries: readonly LibraryView[]): LibraryView[] {
  // 停用的库不可选（`AC-05` 会 403），不能拿来建品牌
  return libraries.filter((library) => library.status === 'enabled')
}

/**
 * `AS-04`：拉全本租户的**可用**素材库。
 *
 * 游标原样回传、`next_cursor === null` 即止（不解析游标内容）；页数有上限，
 * 到顶就停——库的数量本就是个位数到几十，翻不完说明数据异常，此时按已读到的
 * 列表判断比死循环好。
 */
export async function listEnabledLibraries(): Promise<LibraryView[]> {
  const out: LibraryView[] = []
  let cursor: string | null = null
  for (let page = 0; page < LIBRARY_PAGE_MAX; page += 1) {
    const result = await listLibraries({ cursor, limit: LIBRARY_PAGE_LIMIT })
    out.push(...enabledOnly(result.items))
    if (result.next_cursor === null) {
      break
    }
    cursor = result.next_cursor
  }
  return out
}

/** 某个库的「根节点 + 树版本」（复用一个已有库时用；新建库直接拿返回值，不走这里）。 */
async function rootAndRevision(
  libraryId: string,
): Promise<{ rootNodeId: string; treeRevision: Revision }> {
  const nodes = await listAllBusinessNodes(libraryId)
  const root = nodes.find((node) => node.parent_node_id === null) ?? null
  const treeRevision = nodes[0]?.tree_revision ?? null
  if (root === null || treeRevision === null) {
    throw new BrandLibraryError('读取素材库结构失败：没有可用的根节点，请刷新后重试。')
  }
  return { rootNodeId: root.node_id, treeRevision }
}

function tooManyLibraries(count: number): BrandLibraryError {
  return new BrandLibraryError(
    `当前有 ${count} 个可用的素材库，系统不会替你选：请先到「素材库」页点选要用的那个（会标成「当前库」），再回来新建品牌。`,
  )
}

function reused(library: LibraryView, rootNodeId: string, treeRevision: Revision): BrandLibrary {
  return {
    libraryId: library.library_id,
    libraryName: library.library_name,
    rootNodeId,
    treeRevision,
    created: false,
  }
}

/**
 * 解析「这次新建品牌要写到哪个素材库」。
 *
 * 三条分支见文件头；任何一条都不做「悄悄挑一个」这种事：
 * 多个可用库时抛 `BrandLibraryError`（页面直接展示 `message`），
 * 其它非预期错误原样抛出（交给页面的 `humanMessage` 走码表）。
 */
export async function resolveLibraryForNewBrand(
  existing: ExistingLibrary,
): Promise<BrandLibrary> {
  // 1. 会话已选中库：沿用页面里已经拉到的业务树（根节点 + 树版本）
  if (existing.libraryId !== null) {
    if (existing.rootNodeId === null || existing.treeRevision === null) {
      throw new BrandLibraryError('取不到业务树根节点或库树版本，请刷新后重试。')
    }
    return {
      libraryId: existing.libraryId,
      libraryName: '',
      rootNodeId: existing.rootNodeId,
      treeRevision: existing.treeRevision,
      created: false,
    }
  }

  const enabled = await listEnabledLibraries()
  if (enabled.length > 1) {
    throw tooManyLibraries(enabled.length)
  }
  // 2. 正好有 1 个可用库（注册时建的那个）→ 复用它，不建第二个
  if (enabled.length === 1) {
    const library = enabled[0]!
    const tree = await rootAndRevision(library.library_id)
    return reused(library, tree.rootNodeId, tree.treeRevision)
  }

  // 3. 一个可用库都没有 → 建默认库；同名冲突（409）时先确认是不是别人刚建好
  for (let attempt = 0; attempt < NAME_ATTEMPT_MAX; attempt += 1) {
    const libraryName =
      attempt === 0 ? DEFAULT_LIBRARY_NAME : `${DEFAULT_LIBRARY_NAME} ${attempt + 1}`
    try {
      const created = await createLibrary({ library_name: libraryName })
      // 建库响应自带同事务建出的根节点与树版本，直接拿来建 brand 节点
      return {
        libraryId: created.library_id,
        libraryName: created.library_name,
        rootNodeId: created.root_node_id,
        treeRevision: created.tree_revision,
        created: true,
      }
    } catch (error) {
      if (!(error instanceof ApiError) || error.httpStatus !== 409) {
        throw error
      }
      // 撞名：可能是另一个标签页/成员刚建好了同名库 → 重查，能用就用
      const again = await listEnabledLibraries()
      if (again.length > 1) {
        throw tooManyLibraries(again.length)
      }
      if (again.length === 1) {
        const library = again[0]!
        const tree = await rootAndRevision(library.library_id)
        return reused(library, tree.rootNodeId, tree.treeRevision)
      }
      // 有同名库但不可用（例如已停用，占着唯一键）：换个名字再试
    }
  }

  throw new BrandLibraryError(
    `创建素材库失败：「${DEFAULT_LIBRARY_NAME}」等名称已被占用，请到「素材库」页确认后再试。`,
  )
}
