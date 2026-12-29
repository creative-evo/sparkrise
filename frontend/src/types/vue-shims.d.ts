/**
 * `.vue` 导入的兜底类型声明：让不原生解析 SFC 的 TypeScript 工具（纯 `tsc`、
 * 编辑器/插件里基于 `tsc` 的类型检查）也能把 `import X from '*.vue'` 解析成组件。
 *
 * `vue-tsc`（本项目的 `typecheck` 脚本）会优先按真实 `.vue` 文件推导精确类型，
 * 本声明只在「文件解析不到」时兜底，不会覆盖 `vue-tsc` 的精确类型。
 *
 * 单独成文件：`env.d.ts` 必须保持全局脚本（有 import/export 会退化成模块，
 * 破坏 `import.meta.env` 的类型注入），所以这里不并进去。
 */
declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent<{}, {}, any>
  export default component
}
