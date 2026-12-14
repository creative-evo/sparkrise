/**
 * 幂等键生成（`03` §1：写命令要求 `Idempotency-Key` + 规范 request_hash）。
 *
 * 规则（`03` §19 / `23` §5）：
 * - **一次业务意图一个键**：用户点「提交」生成键，网络超时后**先查原单**，
 *   带着同一个键重试；不能点一次生成一个新键，否则后端会当成两次生成。
 * - 同键异 hash → 后端 409 E0010，前端必须保留原记录，不能自动换键重发。
 *
 * 这里只提供「生成」与「复用」两个原语，重试策略由调用方决定
 * （默认不自动重试：mutation retry=false）。
 */

/** 生成一个幂等键。优先用 `crypto.randomUUID`，旧环境退回 getRandomValues。 */
export function newIdempotencyKey(): string {
  const cryptoObj = globalThis.crypto
  if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
    return cryptoObj.randomUUID()
  }
  const bytes = new Uint8Array(16)
  cryptoObj.getRandomValues(bytes)
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

/**
 * 同一次业务意图的重试包装：**复用**第一次的键。
 * 用法：`const retryable = withIdempotencyKey(submitRun)`，用户重试时调用
 * `retryable()` 仍拿同一个键。
 */
export function withIdempotencyKey<TArgs extends unknown[], TResult>(
  fn: (key: string, ...args: TArgs) => Promise<TResult>,
  key: string = newIdempotencyKey(),
): (...args: TArgs) => Promise<TResult> {
  return (...args: TArgs) => fn(key, ...args)
}
