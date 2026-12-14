/// <reference types="vite/client" />
/**
 * 全局环境类型（Vite 注入的 import.meta.env）。
 * 注意：本文件必须是**全局脚本**（有 import/export 就会变成模块）。
 */

interface ImportMetaEnv {
  readonly VITE_API_BASE?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
