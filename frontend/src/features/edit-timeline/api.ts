/**
 * **已迁移**：编辑版本的请求实现搬到 `features/edit-version/api.ts`
 * （`/edit` 整页重做时按 `plan-calendar/api.ts` 的写法重写）。
 *
 * 这里只做转出，保持 `features/regenerate-shot` 等既有调用点不动，
 * 同时让「接口路径」在全仓**只有一处定义**。
 */

export {
  SHOT_REGEN_ACTION,
  createEditVersion,
  getEditVersion,
  patchEditVersion,
  requestEditConfirmation,
  requestShotRegeneration,
  requestShotRegenQuote,
} from '@/features/edit-version/api'
