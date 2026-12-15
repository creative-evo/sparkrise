<script setup lang="ts">
/**
 * P-015 平台授权宿主（`23` §3 `/auth`）。
 *
 * 页面形态照原型 `SparkRise(2).html:2193` 的「授权管理」：
 * 平台卡片网格（授权状态 · 有效期）+ 每张卡「重新授权 / 配置」
 * + 底部「Token 加密存储、权限隔离；授权过期将停止拉取并提醒」。
 *
 * `23` §3 原文：`/auth` 与 `/publish?auth=1` **共用同一个 `AuthorizationDialog`**。
 * 所以这一页自己不做授权交互——点任意一张卡的「重新授权 / 配置」都是把同一个
 * dialog 打开并预选该平台。写两份 UI 就会有一份漏掉确认，而授权是有外部副作用的动作。
 *
 * `/publish` 的「去授权」带 `?platform=xxx` 进来：直接打开对话框并预选该平台，
 * 用户不用再点一次。
 */
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import { useSessionStore } from '@/app/providers/session'
import { CAPABILITY } from '@/shared/api/types'
import {
  AuthorizationDialog,
  PLATFORM_LABELS,
  accountSelectability,
  authStatusLabel,
  platformLabel,
  usePlatformAccounts,
} from '@/features/connect-platform'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const route = useRoute()
const session = useSessionStore()
const canPublish = computed(() => session.hasCapability(CAPABILITY.PUBLISH))

const accountsQuery = usePlatformAccounts()
const accounts = computed(() => accountsQuery.accounts.value)

/** 平台取展示白名单（与授权对话框里的下拉同源），不伪造「已授权」。 */
/** 原型 `PLATFORMS` 展示顺序（5 个主力平台），其余平台追加在后。 */
const CARD_ORDER = ['douyin', 'xiaohongshu', 'shipinhao', 'kuaishou', 'bilibili']

const orderedPlatforms = computed(() => {
  const all = Object.keys(PLATFORM_LABELS)
  const head = CARD_ORDER.filter((platform) => all.includes(platform))
  const tail = all.filter((platform) => !head.includes(platform))
  return [...head, ...tail]
})

const platformCards = computed(() =>
  orderedPlatforms.value.map((platform) => {
    const account = accounts.value.find((item) => item.platform === platform) ?? null
    const state = account ? accountSelectability(account) : null
    return {
      platform,
      label: platformLabel(platform),
      accountId: account?.external_account_id ?? '',
      statusText: account ? authStatusLabel(account.auth_status) : '未授权',
      expireText: account?.auth_expire ? `有效期 ${account.auth_expire.slice(0, 10)}` : '有效期 —',
      selectable: state?.selectable ?? false,
      reason: state?.reason ?? '还没有登记该平台的授权账号',
    }
  }),
)

const open = ref(false)
const preselectPlatform = ref('')

function openDialog(platform = ''): void {
  preselectPlatform.value = platform
  open.value = true
}

// `/publish` 的「去授权」带 `?platform=` 进来：直接开对话框并预选该平台
watch(
  () => route.query.platform,
  (platform) => {
    if (typeof platform === 'string' && platform !== '') {
      openDialog(platform)
    }
  },
  { immediate: true },
)
</script>

<template>
  <div class="sr-page auth-host">
    <header class="page-head">
      <div>
        <h1>授权管理</h1>
        <p class="page-sub">查看各平台授权状态与有效期，重新授权或调整同步配置</p>
      </div>
    </header>

    <States
      v-if="!canPublish"
      kind="permission"
      title="没有发布权限"
      description="授权入口属于发布链路，需要发布能力；能力由租户管理员配置。"
    />

    <template v-else>
      <p v-if="accountsQuery.query.isPending.value" class="sr-muted">正在加载平台账号…</p>

      <States
        v-else-if="accountsQuery.error.value"
        kind="error"
        :title="accountsQuery.error.value.message"
        :trace-id="accountsQuery.error.value.traceId"
        retryable
        @retry="accountsQuery.query.refetch()"
      />

      <div v-else class="auth-grid" data-testid="auth-platform-grid">
        <section v-for="card in platformCards" :key="card.platform" class="panel auth-card">
          <b>{{ card.label }}</b>
          <div class="small muted">
            授权状态：{{ card.statusText }} · {{ card.expireText }}
          </div>
          <div v-if="card.accountId" class="small muted">平台账号：{{ card.accountId }}</div>
          <div v-if="!card.selectable" class="small muted">{{ card.reason }}</div>
          <Button
            class="auth-card__btn"
            variant="ghost"
            :data-platform="card.platform"
            @click="openDialog(card.platform)"
          >
            重新授权 / 配置
          </Button>
        </section>
      </div>

      <p class="notice auth-host__notice">
        Token 加密存储、权限隔离；授权过期将停止拉取并提醒。
      </p>

    </template>

    <AuthorizationDialog
      :open="open"
      :accounts="accounts"
      :loading="accountsQuery.query.isPending.value"
      :error="accountsQuery.error.value"
      :can-manage="session.hasCapability(CAPABILITY.ACCOUNT_MANAGE)"
      :preselect-platform="preselectPlatform"
      @update:open="open = $event"
      @refresh="accountsQuery.query.refetch()"
    />
  </div>
</template>

<style scoped>
/* 全局样式里 .panel / .page-head / .sr-muted / .small 等只在各自页面作用域
   （.sr-plan/.sr-assets…）下定义；本页不在那些作用域里，照搬 class 名会变成
   裸样式（用户反馈「点击授权管理，样式还是乱的」）。这里显式补齐。 */
.sr-page {
  padding: var(--sr-space-5);
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-4);
  margin-bottom: var(--sr-space-4);
}

.page-head h1 {
  margin: 0;
  font-size: 24px;
  font-weight: 800;
}

.page-sub {
  margin: 6px 0 0;
  color: var(--sr-color-text-muted);
  font-size: 13px;
  line-height: 1.6;
}

.small {
  font-size: 12px;
  line-height: 1.5;
}

.muted {
  color: var(--sr-color-text-muted);
}

.sr-muted {
  color: var(--sr-color-text-muted);
  font-size: 13px;
  line-height: 1.6;
}

.auth-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sr-space-3);
}

.panel {
  background: var(--sr-color-surface);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-md);
  padding: var(--sr-space-4);
  min-width: 0;
}

.auth-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: flex-start;
}

.auth-card b {
  font-size: 14px;
  font-weight: 800;
}

.auth-card__btn {
  margin-top: 8px;
}

.notice {
  margin: var(--sr-space-3) 0 0;
  padding: 8px 10px;
  border: 1px solid var(--sr-color-warning-weak);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-warning-weak);
  color: var(--sr-color-warning);
  font-size: 12px;
  line-height: 1.6;
}

.auth-host__notice {
  margin-top: var(--sr-space-3);
}

@media (max-width: 720px) {
  .auth-grid {
    grid-template-columns: 1fr;
  }
}
</style>
