/**
 * 市场数据的唯一请求封装（`IN-09` / `IN-10` / `IN-11`，CHG-013）。
 *
 * 全部走 `app/providers/http` 的 `api`（CSRF / epoch 守卫 / 401 回调 / 纯读重试
 * 都在那一层），这里只负责「路径 + 查询参数 + 幂等键」三件与市场契约相关的事。
 *
 * ## 范围（scope）为什么不在这里带
 *
 * `31:340` 规定市场查询不接收客户端自报的 tenant/account/workspace，也不接受
 * 供应商/端点/URL 自选；范围只来自服务端认证上下文（会话 Cookie）。前端照现有
 * 所有 api 封装的约定：**不传 scope 参数**，切范围由 `context.epoch` + 客户端
 * 守卫丢弃旧响应，缓存键由 `scopedQueryKey` 隔离。
 *
 * ## 为什么 POST 不自动重试、幂等键必须由调用方给
 *
 * `IN-09` 是付费/配额类写命令：超时后可能已受理，重发必须先核对原单
 * （`03` §19）。`api.post` 本身不重试；同一业务意图重试时**复用同一个键**
 * （键由 `useMarketQuery` 生成并保留），换键会被后端当成两次查询。
 * 空键会被后端 400/422 拒绝，这里提前拦下。
 */

import { api } from '@/app/providers/http'
import type {
  MarketCapabilitiesView,
  MarketPurpose,
  MarketQueryAccepted,
  MarketQueryRequest,
  MarketQueryView,
} from '@/shared/api/types'

const BASE = '/api/v1/insight'

/** `IN-11` 能力矩阵（纯读，不外呼）。 */
export const MARKET_CAPABILITIES_PATH = `${BASE}/market-capabilities`

/** `IN-09` 受理 / `IN-10` 查询详情。 */
export const MARKET_QUERIES_PATH = `${BASE}/market-queries`

/** 报价动作名：与后端 `application/market/router.py: MARKET_QUOTE_ACTION` 一致。 */
export const MARKET_QUOTE_ACTION = 'insight.market_query'

/** `Idempotency-Key` 长度上限（后端 `market.py: _command_id` 为 255）。 */
export const MARKET_IDEMPOTENCY_KEY_MAX_LENGTH = 255

/**
 * `IN-11`：当前 scope/purpose 下可用的市场能力。
 *
 * `purpose` 必须显式给出（后端只认 discovery/benchmark/assistant）。
 * GET 路径命中 `/api/v1/insight/` 纯读前缀：只对 network/E0007 做受控重试，
 * 401/403/409/422/429 不重试。
 */
export function getMarketCapabilities(
  purpose: MarketPurpose,
  signal?: AbortSignal,
): Promise<MarketCapabilitiesView> {
  return api.get<MarketCapabilitiesView>(MARKET_CAPABILITIES_PATH, {
    query: { purpose },
    signal,
  })
}

/**
 * `IN-09`：受理一次市场查询（202 资源型回执，**无 run/SSE**）。
 *
 * - `idempotencyKey` 由调用方生成并**按业务意图稳定复用**：网络失败后重连
 *   必须带同一个键（同键同参数回原回执，不重复扣费/预占）；参数变了才是新意图。
 * - `signal` 只用于客户端停止等待（切范围/卸载）：**中止 HTTP 不等于服务端取消**，
 *   服务端可能已受理，因此重连必须先用同一键重放或 GET 查原单。
 */
export async function createMarketQuery(
  body: MarketQueryRequest,
  idempotencyKey: string,
  signal?: AbortSignal,
): Promise<MarketQueryAccepted> {
  const key = idempotencyKey.trim()
  if (key.length === 0 || key.length > MARKET_IDEMPOTENCY_KEY_MAX_LENGTH) {
    throw new RangeError(
      `市场查询需要 1~${MARKET_IDEMPOTENCY_KEY_MAX_LENGTH} 字符的稳定 Idempotency-Key`,
    )
  }
  return api.post<MarketQueryAccepted>(MARKET_QUERIES_PATH, body, {
    idempotencyKey: key,
    signal,
  })
}

/**
 * `IN-10`：读取查询状态与安全结果投影（**纯读**，不推进任务、不外呼）。
 *
 * 路径命中 `/api/v1/insight/` 纯读前缀，网络抖动由 `readRetry` 在授权预算内
 * 重取；它不会改变服务端状态，所以重复 GET 是安全的。
 */
export async function getMarketQuery(queryId: string, signal?: AbortSignal): Promise<MarketQueryView> {
  const id = queryId.trim()
  if (id.length === 0) {
    // 首次刚受理时可能暂时没有资源 ID：调用方应先判断，不要发空路径请求
    throw new RangeError('市场查询 ID 不能为空')
  }
  return api.get<MarketQueryView>(`${MARKET_QUERIES_PATH}/${encodeURIComponent(id)}`, { signal })
}
