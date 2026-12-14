<script setup lang="ts">
/**
 * 管理端外壳：顶栏 + 导航 + 当前工作人员摘要 + 退出。
 *
 * 三条约束：
 * 1. 导航只看服务端返回的 `capabilities`（隐藏入口），**不写死角色名**；
 *    真正能不能用由每个请求的后端判定。
 * 2. 公开页（`meta.chrome === false`）不套外壳——登录页不该出现「退出登录」。
 * 3. `writeCredentialsMissing` 必须显式提示：会话在但 CSRF 丢了，
 *    用户点任何写按钮都会 403；提前说清楚，别让人以为是系统坏了。
 */
import { computed, ref } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { ADMIN_NAV_ITEMS } from '@/app/router/routes'
import { queryClient } from '@/app/providers/query'
import Button from '@/shared/ui/Button/Button.vue'

const route = useRoute()
const router = useRouter()
const session = useAdminSessionStore()

const showChrome = computed(() => route.meta.chrome !== false && session.isAuthenticated)
const loggingOut = ref(false)

/** 可见导航：能力码过滤（后端已核验的能力列表）。 */
const visibleNav = computed(() =>
  ADMIN_NAV_ITEMS.filter((item) => !item.capability || session.hasCapability(item.capability)),
)

/** 被守卫拦下时带过来的能力码（体验提示，不是权限结论）。 */
const deniedCapability = computed(() =>
  typeof route.query.denied === 'string' ? route.query.denied : null,
)

const displayName = computed(
  () => session.state.displayName || session.state.operatorId || '平台工作人员',
)

const roleLabel = computed(() => session.state.roles.join(' / ') || '未分配岗位')

async function handleLogout() {
  loggingOut.value = true
  try {
    await session.logout()
    // 身份变化：清掉所有服务端状态缓存，避免下一个工作人员看到上一个人的列表
    queryClient.clear()
    await router.replace({ path: '/login' })
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <div v-if="!showChrome" class="sr-shell sr-shell--bare">
    <main class="sr-shell__main">
      <RouterView />
    </main>
  </div>

  <div v-else class="sr-shell">
    <a class="sr-skip" href="#sr-admin-main">跳到主要内容</a>

    <header class="sr-shell__header">
      <RouterLink to="/tenants" class="sr-shell__brand">SparkRise 运营后台</RouterLink>

      <nav class="sr-nav" aria-label="管理导航">
        <RouterLink
          v-for="item in visibleNav"
          :key="item.name"
          :to="{ name: item.name }"
          class="sr-nav__link"
          active-class="is-active"
        >
          {{ item.label }}
        </RouterLink>
      </nav>

      <div class="sr-shell__user">
        <span class="sr-user__name">{{ displayName }}</span>
        <span class="sr-tag" :title="`岗位码：${roleLabel}`">{{ roleLabel }}</span>
        <Button variant="ghost" :loading="loggingOut" @click="handleLogout">退出</Button>
      </div>
    </header>

    <div class="sr-shell__body">
      <main id="sr-admin-main" class="sr-shell__main">
        <div class="sr-page sr-stack">
          <!-- 被守卫拦下：说明原因，不谎称「页面不存在」 -->
          <p v-if="deniedCapability" class="sr-banner sr-banner--warning" role="status">
            当前岗位缺少 <code>{{ deniedCapability }}</code> 能力，未展示该页；如需使用请由管理员调整岗位。
          </p>

          <!-- 会话在、写凭据不在：刷新页面后若 MG-03 未补发 CSRF 会出现 -->
          <p v-if="session.writeCredentialsMissing" class="sr-banner sr-banner--warning" role="status">
            当前会话没有写操作凭据（CSRF 未下发）：读取正常，但任何申请/审批都会被拒绝。
            请退出后重新通过平台单点登录进入以恢复。
          </p>

          <RouterView />
        </div>
      </main>
    </div>
  </div>
</template>

<style scoped>
.sr-shell--bare .sr-shell__main {
  min-height: 100vh;
}

.sr-user__name {
  font-weight: 600;
  color: var(--sr-color-text);
}
</style>
