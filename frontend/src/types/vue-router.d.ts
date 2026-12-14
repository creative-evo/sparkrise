/**
 * vue-router 的 RouteMeta 扩展（模块增强，**不是**模块声明）。
 * 有 `import 'vue-router'` 才是 augmentation；否则会覆盖掉整个模块类型。
 */
import 'vue-router'

declare module 'vue-router' {
  interface RouteMeta {
    /** 页面标题（afterEach 用于 document.title） */
    title?: string
    /** 公开路由：无需会话 */
    public?: boolean
    /** false 表示不渲染 AppShell 外壳（登录/落地页） */
    chrome?: boolean
    /** 仅用于隐藏导航入口的能力码，**不是授权依据** */
    capability?: string
  }
}
