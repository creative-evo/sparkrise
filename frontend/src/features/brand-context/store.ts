/**
 * 当前品牌 / 项目：**前端视图选择态**（不是会话范围）。
 *
 * ## 为什么不是「范围」
 *
 * `AC-05`（`POST /api/v1/account/context-selections`）只接受
 * `tenant_id / workspace_id / library_id / business_node_id`，**不认 brand / project
 * 维度**；会话里的 `scope.library_id` 为空时素材接口直接 400。所以「当前品牌 /
 * 当前项目」只能是**前端只读展示**与页面内筛选，不能写进 session，也不能假装
 * 切了它就换了数据范围。
 *
 * ## 为什么放在 store 而不是各页面自己的 ref
 *
 * 顶栏（`AppShell` 里的 `GlobalBrandBar`，所有业务页都在）与 `/assets` 的
 * 品牌下拉 / 项目 chip 必须指向同一个品牌、同一个项目——否则顶栏说「春季上新」
 * 而页面在筛「全部项目」，又变成「数字和列表对不上」那类缺陷。
 *
 * 本 store 只存**选择**（三个 id/flag），服务端数据仍由 vue-query 缓存
 * （见 `useBrandProjectData.ts`，queryKey 与 `/assets` 完全同源，不二次请求）。
 *
 * 不依赖 router / 不依赖组件：任何地方都能读写。
 */
import { ref } from 'vue'
import { defineStore } from 'pinia'

export const useBrandProjectStore = defineStore('brandProject', () => {
  /** 当前选中的品牌（`BrandView.brand_id`，等于品牌业务节点的 `node_id`）。 */
  const selectedBrandId = ref('')
  /** 当前选中的项目节点（`BusinessNodeView.node_id`，空 = 全部项目）。 */
  const selectedProjectId = ref('')
  /**
   * 品牌是用户自己选的（而不是默认回落）。
   *
   * 用来解决「品牌与项目对不上」时该让谁让路：深链进来（`?business_node_id=`）
   * 要让品牌跟项目走；用户手动切品牌则把项目重置为「全部项目」。
   */
  const brandPickedByUser = ref(false)

  /**
   * 这份选择属于哪个素材库。换库必须清空——否则会把 A 库的品牌 / 项目带到 B 库，
   * 上传落点与「共 N 个」都会指向一个不属于本库的节点。
   */
  const boundLibraryId = ref<string | null>(null)

  /** 跟随当前素材库：库变了就作废旧选择（同库重复调用是空操作）。 */
  function bindLibrary(libraryId: string | null): void {
    if (libraryId === boundLibraryId.value) {
      return
    }
    boundLibraryId.value = libraryId
    selectedBrandId.value = ''
    selectedProjectId.value = ''
    brandPickedByUser.value = false
  }

  function setSelectedBrand(brandId: string): void {
    selectedBrandId.value = brandId ?? ''
  }

  function setSelectedProject(projectId: string): void {
    selectedProjectId.value = projectId ?? ''
  }

  function setBrandPickedByUser(picked: boolean): void {
    brandPickedByUser.value = picked
  }

  /** 退出登录 / 身份变化：整份选择作废（库 id 也清，下次进来自动重绑）。 */
  function reset(): void {
    boundLibraryId.value = null
    selectedBrandId.value = ''
    selectedProjectId.value = ''
    brandPickedByUser.value = false
  }

  return {
    selectedBrandId,
    selectedProjectId,
    brandPickedByUser,
    boundLibraryId,
    bindLibrary,
    setSelectedBrand,
    setSelectedProject,
    setBrandPickedByUser,
    reset,
  }
})
