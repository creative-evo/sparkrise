import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { config as loadEnv } from 'dotenv'

// 加载 e2e/.env（相对本文件定位，不依赖 CWD）。测试凭据不入库，本地 .env 提供真实值。
const here = dirname(fileURLToPath(import.meta.url))
loadEnv({ path: resolve(here, '..', '.env'), quiet: true })

/** 读取必需的环境变量；缺失时抛清晰错误（凭据不再硬编码入库）。 */
export function requiredEnv(name: string): string {
  const value = process.env[name]
  if (!value) {
    throw new Error(
      `缺少环境变量 ${name}：e2e 测试凭据已迁出仓库，请在 e2e/.env 配置（参考 e2e/.env.example）`,
    )
  }
  return value
}
