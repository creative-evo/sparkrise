/**
 * 行修订号 / 序号的字符串工具（`31:8` §1、`31:27`、`26`）。
 *
 * 为什么需要这一层：
 * - `26` 中 `revision` / `*_revision` 是 `BIGINT UNSIGNED`（上限 2^64-1），
 *   `31:8` 规定 JSON 线格式一律十进制字符串；
 * - JS `Number` 只有 IEEE-754 双精度：`"9007199254740992"` 与
 *   `"9007199254740993"` 解析成 number 后是同一个值，回传 `If-Match` /
 *   `expected_*_revision` 时 CAS 就无法区分相邻版本；
 * - 所以这里只做「原样保留字符串 / 仅接受安全整数 number」与 `BigInt` 比较，
 *   绝不把 revision 转成浮点参与运算。
 *
 * 与 `admin-frontend/src/shared/api/revision.ts` 同构：两端 shared 目录不能
 * 互相 import，修改规则时两边必须同步。
 */
import type { Revision } from './types'

/** `BIGINT UNSIGNED` 上限（`26`）：18446744073709551615。 */
const UINT64_MAX = 18446744073709551615n

/** 线格式十进制：无符号、无前导零（`0` 本身允许，与后端 `revision.py` 对齐）。 */
const DECIMAL_RE = /^(0|[1-9][0-9]*)$/

/** 正十进制整数（`^[1-9][0-9]*$`）：表单与 `expected_*_revision` 只接受 >= 1。 */
const POSITIVE_DECIMAL_RE = /^[1-9][0-9]*$/

function assertDecimalInRange(raw: string): void {
  if (!DECIMAL_RE.test(raw)) {
    throw new RangeError(`revision 必须是十进制字符串（无符号、无前导零）: ${raw}`)
  }
  if (BigInt(raw) > UINT64_MAX) {
    throw new RangeError(`revision 超出 BIGINT UNSIGNED 范围: ${raw}`)
  }
}

/**
 * 把服务端 / 兼容窗口的 revision 规范为十进制字符串。
 *
 * - string：原样返回（不做 `Number()`，相邻大整数仍可区分）；
 * - number：只有 `Number.isSafeInteger` 且非负才 `String(value)`；
 *   超安全整数（如 `9007199254740993` 在 JS 里已变成 `9007199254740992`）
 *   会抛错——宁可直接拒绝，也不把丢了精度的数字伪装成精确修订号。
 */
export function normalizeRevision(value: unknown): Revision {
  if (typeof value === 'string') {
    assertDecimalInRange(value)
    return value
  }
  if (typeof value === 'number') {
    if (!Number.isSafeInteger(value) || value < 0) {
      throw new RangeError(
        `revision 拒绝不安全的 number（超过 2^53-1 已丢精度或为负数）: ${String(value)}`,
      )
    }
    return String(value)
  }
  throw new TypeError('revision 必须是十进制字符串或安全整数')
}

function toBigInt(value: unknown): bigint {
  return BigInt(normalizeRevision(value))
}

/** 用 `BigInt` 比较两个修订号：`-1` 小于、`0` 相等、`1` 大于；非法输入抛错。 */
export function compareRevision(a: unknown, b: unknown): -1 | 0 | 1 {
  const left = toBigInt(a)
  const right = toBigInt(b)
  return left < right ? -1 : left > right ? 1 : 0
}

/**
 * 校验表单输入的修订号；合法返回原字符串，否则返回 `null`。
 *
 * 规则与 `31:27` 的正十进制字符串一致（`^[1-9][0-9]*$` 且 <= uint64）：
 * 拒绝空白、`0`、负数、前导零、小数点、科学计数法、超出 BIGINT UNSIGNED 的值。
 * 调用方先 `trim()` 再传入，并原样提交返回值，不要再 `Number()`。
 */
export function parseRevisionOrNull(value: unknown): Revision | null {
  if (typeof value === 'number') {
    return Number.isSafeInteger(value) && value >= 1 ? String(value) : null
  }
  if (typeof value !== 'string') {
    return null
  }
  if (!POSITIVE_DECIMAL_RE.test(value)) {
    return null
  }
  if (BigInt(value) > UINT64_MAX) {
    return null
  }
  return value
}

/** 原样展示修订号：不做千分位、不做数值格式化；空值显示空串。 */
export function formatRevision(value: Revision | null | undefined): string {
  return value ?? ''
}
