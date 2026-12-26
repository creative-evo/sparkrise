/**
 * 品牌列表全量分页读取（`GET /api/v1/asset/brands`）。
 *
 * 为什么要共享这一个函数：`/assets` 与 `useBrandProjectData`（顶栏/品牌上下文）
 * 用同一个 queryKey —— 两边 queryFn 必须返回**同一种形状**。此前一处返回
 * `Page<BrandView>`、一处返回 `BrandView[]`，共享缓存下谁先挂载谁赢：
 * `AssetsPage` 拿到 Page 对象后 `list.some` 直接抛 `e.some is not a function`，
 * `/assets` 与 `/brand` 整页白屏。所以统一到这里，谁都不许各写一份。
 */
import { api } from '@/app/providers/http'
import type { BrandView, Page } from '@/shared/api/types'

const BRAND_PAGE_LIMIT = 200
const BRAND_MAX_PAGES = 25

export class BrandPageLimitError extends Error {
  constructor() {
    super(`品牌超过 ${BRAND_MAX_PAGES} 页仍未取完，请缩小范围后重试`)
    this.name = 'BrandPageLimitError'
  }
}

/** 分页取完当前库的全部品牌，返回纯数组（`Page` 形状不再外泄给 query 缓存）。 */
export async function listAllBrands(
  libraryId: string | null | undefined,
  signal: AbortSignal,
): Promise<BrandView[]> {
  const items: BrandView[] = []
  let cursor: string | null = null
  for (let i = 0; i < BRAND_MAX_PAGES; i++) {
    signal.throwIfAborted()
    const page: Page<BrandView> = await api.get<Page<BrandView>>('/api/v1/asset/brands', {
      query: { library_id: libraryId ?? undefined, cursor, limit: BRAND_PAGE_LIMIT },
      signal,
    })
    signal.throwIfAborted()
    items.push(...page.items)
    cursor = page.next_cursor
    if (!cursor) return items
  }
  throw new BrandPageLimitError()
}
