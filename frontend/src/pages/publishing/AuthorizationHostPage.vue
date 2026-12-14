<script setup lang="ts">
/**
 * P-015 平台授权宿主（`23` §3 `/auth`）。
 *
 * `23` §3 原文：`/auth` 与 `/publish?auth=1` **共用同一个 `AuthorizationDialog`**。
 * 所以这一页不做任何授权交互——它只是「把同一个 dialog 以页面形态打开」的宿主：
 * 同一个组件、同一套校验、同一段确认文案。写两份 UI 就会有一份漏掉确认，
 * 而授权是有外部副作用的动作。
 *
 * 关闭对话框不跳走：页面留下账号状态总览与「重新打开」入口，避免用户在
 * 授权未完成时被甩回上一页而不自知。
 */
import { computed, ref } from 'vue'

import { useSessionStore } from '@/app/providers/session'
import { CAPABILITY } from '@/shared/api/types'
import {
  AuthorizationDialog,
  accountSelectability,
  authStatusLabel,
  platformLabel,
  usePlatformAccounts,
} from '@/features/connect-platform'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const session = useSessionStore()
const canPublish = computed(() => session.hasCapability(CAPABILITY.PUBLISH))

const accountsQuery = usePlatformAccounts()
const accounts = computed(() => accountsQuery.accounts.value)

/** 进页面即打开（深链目的就是来授权的）；关掉后可用按钮重开。 */
const open = ref(true)
</script>

<template>
  <div class="sr-page auth-host">
    <header>
      <h1>平台授权</h1>
      <p class="sr-muted">
        授权用于「能不能把内容发到该平台」。凭据由密钥系统托管，本页只登记凭据引用。
        发布页（/publish）里「去授权」打开的是同一个对话框。
      </p>
    </header>

    <States
      v-if="!canPublish"
      kind="permission"
      title="没有发布权限"
      description="授权入口属于发布链路，需要 publish 能力。"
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

      <States
        v-else-if="accounts.length === 0"
        kind="empty"
        title="还没有绑定平台账号"
        description="登记一条平台授权后，后台会校验凭据可用性与授权范围。"
      />

      <ul v-else class="auth-host__list">
        <li v-for="account in accounts" :key="account.pa_id">
          <strong>{{ platformLabel(account.platform) }}</strong>
          <span class="sr-muted"> · {{ account.external_account_id }}</span>
          <p class="sr-muted">
            {{ authStatusLabel(account.auth_status) }}
            <template v-if="!accountSelectability(account).selectable">
              · {{ accountSelectability(account).reason }}
            </template>
          </p>
        </li>
      </ul>

      <div class="sr-row">
        <Button variant="primary" @click="open = true">打开授权对话框</Button>
      </div>
    </template>

    <AuthorizationDialog
      :open="open"
      :accounts="accounts"
      :loading="accountsQuery.query.isPending.value"
      :error="accountsQuery.error.value"
      :can-manage="session.hasCapability(CAPABILITY.ACCOUNT_MANAGE)"
      @update:open="open = $event"
      @refresh="accountsQuery.query.refetch()"
    />
  </div>
</template>

<style scoped>
.auth-host__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
}

.auth-host__list p {
  margin: 2px 0 0;
  font-size: 13px;
}
</style>
