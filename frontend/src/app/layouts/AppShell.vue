<script setup lang="ts">
/**
 * 应用外壳：**左侧 84px 图标导轨** + 顶部范围条 + 会话区。
 *
 * 视觉结构逐项对齐原型 `docs/materials/SparkRise(2).html:23-33,509-513`：
 * - `.rail` 固定左侧 84px 白底，顶部 40×40 logo（锥形渐变 `.swirl`）
 * - 导航项 68px 宽、18px 图标 + 10.5px 文字、圆角 12px；
 *   选中态 `background:--sr-color-soft2` + `color:--sr-color-primary` + 800
 * - 底部：设置齿轮 + 头像（原型 `renderRail` 有）；另加「AI 对话」入口
 *   （原型没有这一项，但 `/agent` 是已上线功能，藏掉等于砍功能 → 放进底部图标区）
 *
 * 三条不变约束（保留原有注释结论，未改动行为）：
 * 1. 导航可见性只读 `capabilities`（服务端核验值），**不读 roles**。
 * 2. 公开页面（`meta.chrome === false`）不套外壳。
 * 3. **范围面板跟着 chrome 走，不跟着某条路由走**（P0 缺陷修复）。
 *    面板从「左侧 240px 常驻栏」改成「顶部『切换范围』打开的抽屉」，
 *    但**始终挂载在 DOM 里**（CSS 收起），所以「有 chrome 就有面板」的不变量不变。
 */
import { computed, ref } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'

import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { NAV_ITEMS } from '@/app/router/routes'
import Button from '@/shared/ui/Button/Button.vue'

import ScopePanel from './ScopePanel.vue'
import { RAIL_ICONS } from './railIcons'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const context = useContextStore()

const showChrome = computed(() => route.meta.chrome !== false && session.authenticated)
const loggingOut = ref(false)

/** 能看到哪些导航项：能力码过滤（后端已核验）。 */
const visibleNav = computed(() =>
  NAV_ITEMS.filter((item) => !item.capability || session.hasCapability(item.capability)),
)

/** 手写高亮判定：`/viral/report` 这类子页面也应点亮「爆款」。 */
function isActive(path: string): boolean {
  return route.path === path || route.path.startsWith(`${path}/`)
}

const canUseAgent = computed(() => session.hasCapability('conversation_use'))

/** 被守卫拦下时带过来的能力码（体验提示，不是权限结论）。 */
const deniedCapability = computed(() =>
  typeof route.query.denied === 'string' ? route.query.denied : null,
)

const displayName = computed(
  () => session.displayName || session.accountName || session.accountId || '已登录用户',
)

const avatarText = computed(() => {
  const name = (session.displayName || session.accountName || '营').trim()
  return name.slice(0, 1) || '营'
})

/** 顶部范围条：显示 AC-04 的**已核验**范围（不是前端记忆的选择）。 */
const scopeCrumbs = computed(() => [
  session.tenantName || '未选择租户',
  session.workspaceName || '未选择工作空间',
  session.libraryId || '未选择素材库',
])

/** 范围抽屉：默认收起（顶部范围条已显示当前范围，需要切换时再展开）。 */
const scopeOpen = ref(false)

async function handleLogout() {
  loggingOut.value = true
  try {
    await session.logout()
    // 身份变化 → 作废所有范围缓存与在途响应（context_epoch 递增）
    context.invalidate()
    await router.replace({ path: '/login' })
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <div v-if="!showChrome" class="sr-shell">
    <main class="sr-shell__main">
      <RouterView />
    </main>
  </div>

  <div v-else class="sr-shell">
    <a class="sr-skip" href="#sr-main">跳到主要内容</a>

    <!-- 左侧导轨（原型 .rail） -->
    <aside class="rail">
      <RouterLink to="/brands" class="rail-logo" title="灵感引擎 · SparkRise" aria-label="回到品牌">
        <span class="swirl" aria-hidden="true" />
      </RouterLink>

      <nav class="rail-nav" aria-label="主导航">
        <RouterLink
          v-for="item in visibleNav"
          :key="item.path"
          :to="item.path"
          class="rail-item"
          :class="{ 'is-active': isActive(item.path), 'is-hot': item.hot }"
          :title="item.label"
          :aria-current="isActive(item.path) ? 'page' : undefined"
        >
          <span class="rail-icon" aria-hidden="true" v-html="RAIL_ICONS[item.icon]" />
          <span class="rail-label">{{ item.label }}</span>
        </RouterLink>
      </nav>

      <div class="rail-bottom">
        <RouterLink
          v-if="canUseAgent"
          to="/agent"
          class="rail-item"
          :class="{ 'is-active': isActive('/agent') }"
          title="AI 对话"
          aria-label="AI 对话"
        >
          <span class="rail-icon" aria-hidden="true" v-html="RAIL_ICONS.agent" />
        </RouterLink>
        <RouterLink
          :to="{ path: '/settings', query: { from: route.fullPath } }"
          class="rail-item"
          :class="{ 'is-active': isActive('/settings') }"
          title="设置"
          aria-label="设置"
        >
          <span class="rail-icon" aria-hidden="true" v-html="RAIL_ICONS.settings" />
        </RouterLink>
        <span class="avatar" :title="`${displayName}（${session.tenantName || '未选择租户'}）`">
          {{ avatarText }}
        </span>
      </div>
    </aside>

    <div class="sr-app">
      <header class="sr-topbar">
        <div class="sr-topbar__scope">
          <span class="sr-topbar__label">当前范围</span>
          <template v-for="(crumb, index) in scopeCrumbs" :key="crumb + index">
            <span v-if="index > 0" class="sr-topbar__sep" aria-hidden="true">›</span>
            <span class="sr-topbar__crumb" :title="crumb">{{ crumb }}</span>
          </template>
        </div>

        <div class="sr-topbar__right">
          <button
            class="sr-chip"
            type="button"
            :aria-expanded="scopeOpen"
            aria-controls="sr-scope-panel"
            @click="scopeOpen = !scopeOpen"
          >
            {{ scopeOpen ? '收起范围' : '切换范围' }}
          </button>
          <span class="sr-topbar__user" :title="displayName">{{ displayName }}</span>
          <Button variant="ghost" :loading="loggingOut" @click="handleLogout">退出</Button>
        </div>
      </header>

      <main id="sr-main" class="sr-shell__main">
        <!-- 范围面板：始终挂载（关闭时仅 CSS 移出视口），带 chrome 的页面一定有 -->
        <div id="sr-scope-panel" class="sr-drawer" :class="{ 'is-open': scopeOpen }">
          <ScopePanel />
          <button class="sr-drawer__close" type="button" @click="scopeOpen = false">收起面板</button>
        </div>

        <div v-if="deniedCapability" class="sr-page">
          <div class="sr-banner sr-banner--warning" role="alert">
            当前会话没有 <code>{{ deniedCapability }}</code> 能力，已返回主页。
            能力由租户管理员配置，如需开通请联系管理员。
          </div>
        </div>

        <div v-if="session.writeCredentialsMissing" class="sr-page">
          <div class="sr-banner sr-banner--warning" role="alert">
            会话已恢复，但写操作凭证（CSRF token）只随登录下发一次。
            当前可以浏览，提交类操作会失败——请重新登录后再提交。
          </div>
        </div>

        <div v-if="session.notice" class="sr-page">
          <div class="sr-banner sr-banner--warning" role="status">{{ session.notice }}</div>
        </div>

        <RouterView />
      </main>
    </div>
  </div>
</template>

<style scoped>
.sr-skip {
  position: absolute;
  left: -9999px;
}

.sr-skip:focus {
  left: calc(var(--sr-rail-width) + var(--sr-space-2));
  top: var(--sr-space-2);
  z-index: 50;
  background: var(--sr-color-surface);
  padding: var(--sr-space-2);
  border: 1px solid var(--sr-color-primary);
}

.rail-icon {
  display: inline-flex;
  width: 18px;
  height: 18px;
}

.rail-icon :deep(svg) {
  width: 18px;
  height: 18px;
}
</style>
