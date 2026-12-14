import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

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
    environment: 'jsdom',
    include: ['tests/**/*.spec.ts'],
    globals: false,
  },
})
