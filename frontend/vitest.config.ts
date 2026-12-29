import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

// —— Node 20.14（< ES2024）缺 Map.groupBy / Object.groupBy ——
// vitest 5 的 reporter（cli-api）在打印失败/重试详情时调用它们；一旦有测试失败，
// reporter 会先崩、把真正的失败详情吞掉。这里在 vitest 装配 reporter 之前补齐，
// 让失败信息在旧 Node 上也能完整打印（不必强求升级 Node 22+）。
// eslint-disable-next-line @typescript-eslint/no-explicit-any
if (typeof (Map as any).groupBy !== 'function') {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  ;(Map as any).groupBy = (items: Iterable<any>, key: (item: any, i: number) => any) => {
    const groups = new Map()
    let i = 0
    for (const item of items) {
      const k = key(item, i++)
      const bucket = groups.get(k)
      if (bucket) bucket.push(item)
      else groups.set(k, [item])
    }
    return groups
  }
}
// eslint-disable-next-line @typescript-eslint/no-explicit-any
if (typeof (Object as any).groupBy !== 'function') {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  ;(Object as any).groupBy = (items: Iterable<any>, key: (item: any, i: number) => any) => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const groups: Record<any, any[]> = {}
    let i = 0
    for (const item of items) {
      const k = key(item, i++)
      ;(groups[k] ??= []).push(item)
    }
    return groups
  }
}

/**
 * 测试配置与构建配置分开：
 * 测试需要 jsdom（`23` §7：Vitest/VTU 测真实输入事件与状态），
 * 构建不需要。共用一份会让人误以为构建也依赖 jsdom。
 */
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  test: {
    // 用 happy-dom 而非 jsdom：jsdom 31 的传递依赖（@exodus/bytes、@csstools/css-calc
    // 等 ESM-only 包）在本机 Node 20.14 的 require() 下会 ERR_REQUIRE_ESM，worker 起不来。
    // happy-dom 是纯 ESM，Vitest 用 import 加载，无这条 CommonJS require 链。
    environment: 'happy-dom',
    include: ['tests/**/*.spec.ts'],
    globals: false,
    setupFiles: ['tests/setup.ts'],
  },
})
