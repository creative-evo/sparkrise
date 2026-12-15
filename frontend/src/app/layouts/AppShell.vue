<script setup lang="ts">
/**
 * 应用外壳：**左侧 84px 图标导轨** + 顶部全局品牌条 + 会话区。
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
 *    面板始终挂载在 DOM 里，所以「有 chrome 就有面板」的不变量不变。
 *
 * ## 顶栏改成原型 globalbar（`renderGlobalbar:1122-1132`）
 *
 * 原型顶栏只有「当前品牌 + 当前项目 · N 素材 + 品牌项目管理」，**没有**任何
 * 「切换范围」入口。所以顶栏换成 `GlobalBrandBar`（只读展示）+ 显示名/退出。
 *
 * 那范围由谁保证？——面板还在：`ScopePanel` 继续挂载在这份外壳里，只是放进
 * `hidden` 容器（`hidden` 会让它离开 tab 序与无障碍树，渲染上不可见）。面板里的
 * `ScopeSwitcher` 仍会在挂载后做一次探测与「只有一个候选就自动选中」，这是
 * 「登录后不给用户一堆下拉也能把 `session.library_id` 填上」的唯一机制，
 * 不能因为按钮没了就把它一起删掉（删掉就会退回「`/assets` 停在未选素材库、
 * 没有任何自助路径」那个 P0）。手动改库的入口在 `/libraries` 的「设为当前库」。
 */
import { computed, ref } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'

import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { NAV_ITEMS } from '@/app/router/routes'
import Button from '@/shared/ui/Button/Button.vue'

import ScopePanel from './ScopePanel.vue'
import GlobalBrandBar from './GlobalBrandBar.vue'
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

/** 顶部范围条已移除（原型 globalbar 只有当前品牌 / 项目），顶栏不再渲染范围面包屑。 */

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
        <!-- 原型 globalbar：当前品牌 + 当前项目 · N 素材（只读，不写会话范围） -->
        <GlobalBrandBar />

        <div class="sr-topbar__right">
          <RouterLink class="sr-gb__action" to="/brands">品牌项目管理</RouterLink>
          <span class="sr-topbar__user" :title="displayName">{{ displayName }}</span>
          <Button variant="ghost" :loading="loggingOut" @click="handleLogout">退出</Button>
        </div>
      </header>

      <main id="sr-main" class="sr-shell__main">
        <!--
          范围面板：**仍在 DOM 里**（`hidden` 只让它不可见、不可聚焦），
          因为面板里的 `ScopeSwitcher` 承担「挂载后探测 + 单候选自动选中」，
          是把 `session.library_id` 填上的唯一机制（见文件头第 3 条）。
        -->
        <div id="sr-scope-panel" class="sr-scope-host" hidden aria-hidden="true">
          <ScopePanel />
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
