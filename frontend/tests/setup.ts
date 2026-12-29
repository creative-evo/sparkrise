/**
 * 测试环境 setup（happy-dom 兼容补丁）。
 *
 * happy-dom 未实现浏览器对话框 API（`window.confirm` / `alert` / `prompt`），
 * 而测试里 `vi.spyOn(window, 'confirm')` 需要真实函数（否则 Received undefined）。
 * 这里在测试前补成 no-op 函数，让 `vi.spyOn` 有东西可 spy。
 */
import { beforeAll } from 'vitest'

// —— 挡真实网络（必须模块级、早于测试文件加载执行）——
// happy-dom 的 window.location 默认是 http://localhost:3000（vitest 环境默认 URL），
// 而它的 fetch 会把相对 URL 拼到该地址真发请求。任何漏 mock 的 fetch 都该立刻
// 炸出来，而不是悄悄打到 3000 端口（慢、且依赖本机恰好没监听，还会在跑全量时
// 打出 socket hang up / ECONNREFUSED 噪声）。
function blockedFetch(): Promise<Response> {
  throw new Error(
    '测试里出现真实网络请求（fetch）。请 mock 传输层（@/app/providers/http 或 @/app/providers/sse），或用 vi.stubGlobal("fetch", …) 替换。',
  )
}
const fetchGuard = blockedFetch as unknown as typeof fetch
;(globalThis as unknown as { fetch?: unknown }).fetch = fetchGuard
if (typeof window !== 'undefined') {
  ;(window as unknown as { fetch?: unknown }).fetch = fetchGuard
}

beforeAll(() => {
  const win = window as unknown as Record<string, unknown>
  const stubs: Array<[string, (...args: unknown[]) => unknown]> = [
    ['confirm', () => true],
    ['alert', () => undefined],
    ['prompt', () => null],
  ]
  for (const [name, impl] of stubs) {
    if (typeof win[name] !== 'function') {
      Object.defineProperty(win, name, {
        value: impl,
        writable: true,
        configurable: true,
      })
    }
  }
})
