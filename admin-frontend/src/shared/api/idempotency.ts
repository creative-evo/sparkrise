/**
 * 幂等键生成（`03` §1 / `31` §1：写命令要求 `Idempotency-Key`）。
 *
 * 管理端的写动作（MG-09 POST /operations、MG-11 审批）全部要求该头。
 * 规则只有一条要记：**一次业务意图一个键**——网络超时后先查原单，
 * 带同一个键重试；换个键重发会被后端当成两次意图（同键异 hash 则 409 E0010）。
 */

/** 生成一个幂等键。优先 `crypto.randomUUID`，旧环境退回 getRandomValues。 */
export function newIdempotencyKey(): string {
  const cryptoObj = globalThis.crypto
  if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
    return cryptoObj.randomUUID()
  }
  const bytes = new Uint8Array(16)
  cryptoObj.getRandomValues(bytes)
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}
