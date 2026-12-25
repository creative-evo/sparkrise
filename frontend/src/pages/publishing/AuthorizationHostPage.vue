<script setup lang="ts">
/**
 * P-015 平台授权宿主（`23` §3 `/auth`）。
 *
 * 页面形态照原型 `SparkRise(2).html:2193` 的「授权管理」：
 * 平台卡片网格（授权状态 · 有效期）+ 每张卡「重新授权 / 配置」
 * + 底部「Token 加密存储、权限隔离；授权过期将停止拉取并提醒」。
 *
 * `23` §3 原文：`/auth` 与 `/publish?auth=1` **共用同一个 `AuthorizationDialog`**。
 * 所以这一页自己不做授权交互——点任意入口都是把同一个 dialog 打开。
 *
 * ## 多账号（P-W1）
 *
 * 同一平台可能绑定多个账号：卡片里**列出全部账号**（不再只取首个），
 * 每个账号行给出「管理 / 撤销此账号」入口（带 `preselectPaId` 精确打开
 * 该账号所在平台的明细），撤权按 `pa_id` 精确提交；「续权 / 重新授权」
 * 打开同一 dialog 的绑定表单。账号刷新使发布页重新预检。
 */
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import { useSessionStore } from '@/app/providers/session'
import { CAPABILITY } from '@/shared/api/types'
import {
  AuthorizationDialog,
  PLATFORM_LABELS,
  accountCapabilityHint,
  accountSelectability,
  authStatusLabel,
  maskAccountId,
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
    const list = accounts.value.filter((item) => item.platform === platform)
    const primary = list.find((item) => accountSelectability(item).selectable) ?? list[0] ?? null
    const state = primary ? accountSelectability(primary) : null
    return {
      platform,
      label: platformLabel(platform),
      accounts: list,
      accountId: primary?.external_account_id ?? '',
      statusText: primary ? authStatusLabel(primary.auth_status) : '未授权',
      expireText: primary?.auth_expire ? `有效期 ${primary.auth_expire.slice(0, 10)}` : '有效期 —',
      selectable: state?.selectable ?? false,
      reason: state?.reason ?? '还没有登记该平台的授权账号',
    }
  }),
)

const open = ref(false)
const preselectPlatform = ref('')
const preselectPaId = ref('')

function openDialog(platform = ''): void {
  preselectPlatform.value = platform
  preselectPaId.value = ''
  open.value = true
}

/** 精确选择某个账号（同平台第二个账号也不会被当成首个）。 */
function openAccountDialog(platform: string, paId: string): void {
  preselectPlatform.value = platform
  preselectPaId.value = paId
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
        <p class="page-sub">查看各平台授权状态与有效期，同平台多账号分别管理（撤销 / 续权）</p>
      </div>
      <Button
        variant="ghost"
        :loading="accountsQuery.query.isFetching.value"
        @click="accountsQuery.query.refetch()"
      >
        刷新账号
      </Button>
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
        <section
          v-for="card in platformCards"
          :key="card.platform"
          class="panel auth-card"
          :data-platform-card="card.platform"
        >
          <b>{{ card.label }}</b>
          <div class="small muted">
            授权状态：{{ card.statusText }} · {{ card.expireText }}
          </div>

          <ul v-if="card.accounts.length > 0" class="auth-acct-list">
            <li
              v-for="account in card.accounts"
              :key="account.pa_id"
              class="auth-acct"
              :data-pa-id="account.pa_id"
              :data-platform="account.platform"
            >
              <div class="small">
                <b>{{ maskAccountId(account.external_account_id) }}</b>
                <span class="muted"> · {{ authStatusLabel(account.auth_status) }}</span>
                <span v-if="account.auth_expire" class="muted">
                  · 到期 {{ account.auth_expire.slice(0, 10) }}
                </span>
              </div>
              <div class="small muted">{{ accountCapabilityHint(account) }}</div>
              <div v-if="!accountSelectability(account).selectable" class="small muted">
                {{ accountSelectability(account).reason }}
              </div>
              <div class="auth-acct__actions">
                <button
                  type="button"
                  class="link-btn"
                  :data-manage-pa="account.pa_id"
                  @click="openAccountDialog(card.platform, account.pa_id)"
                >
                  管理 / 撤销此账号
                </button>
                <button
                  type="button"
                  class="link-btn"
                  :data-renew-pa="account.pa_id"
                  @click="openDialog(card.platform)"
                >
                  续权 / 重新授权
                </button>
              </div>
            </li>
          </ul>
          <div v-else class="small muted">{{ card.reason }}</div>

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
      :preselect-pa-id="preselectPaId"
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

.auth-acct-list {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
}

.auth-acct {
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  padding: 6px 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  box-sizing: border-box;
}

.auth-acct__actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 2px;
}

.link-btn {
  border: 0;
  background: none;
  padding: 0;
  color: var(--sr-color-primary);
  font: inherit;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  text-decoration: underline;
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
