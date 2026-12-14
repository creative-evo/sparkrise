<script setup lang="ts">
/**
 * P-025 邀请领取（AC-17，`POST /api/v1/account/invitation-claims`）。
 *
 * 三条纪律都写在 `features/claim-invitation/invitation.ts` 的注释里：
 * fragment 读入 → 立刻 `replaceState` 清地址 → 只留内存副本。
 *
 * 本页**不伪造成功**：服务端说 `requires_login` 就显示「去登录」，
 * 说 409 就显示「已被领取」，不做「大概已经领到了」的乐观提示。
 */
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'

import { api } from '@/app/providers/http'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type { InvitationClaimResult } from '@/shared/api/types'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import {
  captureInvitationToken,
  clearPendingInvitationToken,
  validateNewPassword,
  type PasswordIssue,
} from '@/features/claim-invitation/invitation'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const CLAIM_ENDPOINT = '/api/v1/account/invitation-claims'

const session = useSessionStore()

/**
 * 同步读 + 同步清：这里**不能有 await**，否则 token 会在地址栏多待一个 tick，
 * 足以被截图或被打点 SDK 抓走（`23` §12）。
 */
const token = ref<string | null>(captureInvitationToken())

const password = ref('')
const confirm = ref('')
const submitting = ref(false)
const failure = ref<ApiError | null>(null)
const result = ref<InvitationClaimResult | null>(null)
const issues = ref<PasswordIssue[]>([])

const requiresLogin = computed(() => result.value?.requires_login === true)
const claimed = computed(() => Boolean(result.value) && !requiresLogin.value)
const canClaimWithSession = computed(() => session.authenticated)

/** 登录引导：returnTo 回本页；token 仍在内存，回来即可继续。 */
const loginHref = computed(() => ({ path: '/login', query: { returnTo: '/invite' } }))

function issueOf(field: PasswordIssue['field']): string | undefined {
  return issues.value.find((item) => item.field === field)?.message
}

async function claim(proofKind: 'password' | 'session'): Promise<void> {
  const current = token.value
  if (!current) {
    return
  }
  failure.value = null
  issues.value = []
  if (proofKind === 'password') {
    const found = validateNewPassword(password.value, confirm.value)
    issues.value = found
    if (found.length > 0) {
      return
    }
  }

  submitting.value = true
  try {
    const payload = await api.post<InvitationClaimResult>(
      CLAIM_ENDPOINT,
      {
        token: current,
        proof_kind: proofKind,
        // 口令只在本次请求体里出现一次，不写 ref 之外的任何地方
        ...(proofKind === 'password' ? { password: password.value } : {}),
      },
      // 领取与会话范围无关（未登录也能调），不做 epoch 守卫
      { skipEpochGuard: true },
    )
    result.value = payload
    password.value = ''
    confirm.value = ''
    if (!payload.requires_login) {
      // 成功了就没有再用的理由：一次性凭证用完即弃
      clearPendingInvitationToken()
    }
  } catch (error) {
    failure.value = error instanceof ApiError ? error : null
  } finally {
    submitting.value = false
  }
}

onMounted(() => {
  // 地址里已经没有 token 了，但内存还留着：说明是「登录后回来」。
  // 已登录就直接用会话身份领，省掉用户再点一次。
  if (session.authenticated && token.value && !result.value) {
    void claim('session')
  }
})

</script>

<template>
  <div class="invite">
    <div class="invite__card sr-card">
      <h1 class="invite__title">领取团队邀请</h1>

      <!-- 没有 token：链接被截断 / 已用过 / 用户手输地址 -->
      <States
        v-if="!token"
        kind="error"
        title="这个链接里没有邀请凭证"
        description="邀请链接里的 # 后面的部分就是凭证，粘贴时很容易被截断。请向邀请你的管理员再要一条新链接。"
      />

      <template v-else>
        <States
          v-if="claimed"
          kind="success"
          title="邀请已领取"
          :description="`账号 ${result?.account_name} 已加入租户 ${result?.tenant_id}（状态 ${result?.status}）。`"
        />

        <div v-else-if="requiresLogin" class="sr-stack">
          <div class="sr-banner sr-banner--warning" role="alert">
            <p style="margin: 0">
              这条邀请对应一个<strong>既有账号</strong>（{{ result?.account_name }}），
              需要先登录该账号才能领取。
            </p>
            <p class="sr-muted" style="margin: 0">
              服务端已经确认身份不匹配，**没有**做出任何绑定——登录后回到本页即可继续。
            </p>
          </div>
          <div class="sr-row">
            <RouterLink v-if="!canClaimWithSession" class="sr-link" :to="loginHref">
              去登录（登录后回到本页）
            </RouterLink>
            <Button v-else variant="primary" :loading="submitting" @click="claim('session')">
              以当前身份领取
            </Button>
            <RouterLink class="sr-link" to="/">返回首页</RouterLink>
          </div>
        </div>

        <div v-else class="sr-stack">
          <p class="sr-muted">
            领取后会为你创建账号并加入邀请里的租户。口令由你自己设定，服务端只保存哈希。
          </p>

          <form class="sr-stack" novalidate @submit.prevent="claim('password')">
            <div class="sr-field">
              <label class="sr-field__label" for="invite-password">设置口令</label>
              <input
                id="invite-password"
                v-model="password"
                class="sr-input"
                type="password"
                autocomplete="new-password"
                :aria-invalid="Boolean(issueOf('password'))"
                :disabled="submitting"
              />
              <p v-if="issueOf('password')" class="sr-field__error">{{ issueOf('password') }}</p>
            </div>

            <div class="sr-field">
              <label class="sr-field__label" for="invite-confirm">再输一次</label>
              <input
                id="invite-confirm"
                v-model="confirm"
                class="sr-input"
                type="password"
                autocomplete="new-password"
                :aria-invalid="Boolean(issueOf('confirm'))"
                :disabled="submitting"
              />
              <p v-if="issueOf('confirm')" class="sr-field__error">{{ issueOf('confirm') }}</p>
            </div>

            <Button type="submit" variant="primary" :loading="submitting">领取邀请</Button>
          </form>

          <p v-if="canClaimWithSession" class="sr-muted">
            当前已登录 {{ session.displayName || session.accountName || '其他账号' }}；
            若这条邀请本就属于该账号，服务端会自动走「既有账号」分支。
          </p>
        </div>

        <!-- 失败统一展示：分支判断看 error 码，不解析 message 文案 -->
        <div v-if="failure" class="sr-banner sr-banner--danger" role="alert">
          <p style="margin: 0">{{ failure.message }}</p>
          <p class="sr-muted" style="margin: 0">
            原因（排查用）：<code :title="'原码 ' + failure.code">{{ errorCodeLabel(failure.code) }}</code>
            <template v-if="failure.reason"> · reason=<code>{{ failure.reason }}</code></template>
            <template v-if="failure.traceId"> · 追踪编号 <code>{{ failure.traceId }}</code></template>
          </p>
        </div>

        <div class="invite__foot">
          <RouterLink class="sr-link" to="/login">已有账号？去登录</RouterLink>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.invite {
  display: flex;
  justify-content: center;
  padding: var(--sr-space-8) var(--sr-space-4);
}

.invite__card {
  width: min(520px, 100%);
}

.invite__title {
  font-size: 20px;
  margin: 0 0 var(--sr-space-3);
}

.invite__foot {
  margin-top: var(--sr-space-4);
  font-size: 13px;
}
</style>
