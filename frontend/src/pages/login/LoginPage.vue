<script setup lang="ts">
/**
 * P-022 登录页（AC-01）。
 *
 * 只做一件事：把凭据交给后端换取同源 Cookie 会话，然后回到安全 returnTo。
 * 三条纪律：
 * - 口令不落任何持久存储，也不预填（浏览器自动填充由用户自己决定）
 * - 错误提示直接用后端的受审 message；**不区分**「账号不存在/口令错」（后端已统一）
 * - 登录成功后先 `context.invalidate()`：换身份必须作废旧范围缓存与在途响应
 */
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { ApiError } from '@/shared/api/errors'
import { sanitizeReturnTo, validateLoginForm } from '@/shared/lib/validation'
import Button from '@/shared/ui/Button/Button.vue'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const context = useContextStore()

const accountName = ref('')
const password = ref('')
const submitting = ref(false)
const fieldIssues = ref<Record<string, string>>({})
const errorMessage = ref<string | null>(null)
const retryAfter = ref<number | null>(null)

// 无 returnTo 时落地到「品牌」（原型 `SparkRise(2).html:1039` `state.view='brands'`）
const returnTo = computed(() => sanitizeReturnTo(route.query.returnTo, '/brands'))
const canSubmit = computed(() => !submitting.value)

/**
 * 自助注册成功后会把账号名带在 `?account=` 上（口令永不进 URL、不进任何存储），
 * 这里只预填账号名，省用户再敲一遍。
 */
const initialAccount = typeof route.query.account === 'string' ? route.query.account.trim() : ''
if (initialAccount !== '') {
  accountName.value = initialAccount
}

async function onSubmit() {
  errorMessage.value = null
  retryAfter.value = null

  const issues = validateLoginForm({ accountName: accountName.value, password: password.value })
  fieldIssues.value = Object.fromEntries(issues.map((i) => [i.field, i.message]))
  if (issues.length > 0) {
    return
  }

  submitting.value = true
  try {
    await session.login({ accountName: accountName.value, password: password.value })
    // 身份变了：递增 context_epoch，清旧缓存，丢弃旧在途响应
    context.invalidate()
    await router.replace(returnTo.value)
  } catch (error) {
    if (error instanceof ApiError) {
      errorMessage.value = error.message
      retryAfter.value = error.retryAfterSeconds ?? null
    } else {
      errorMessage.value = '登录未完成，请稍后重试'
    }
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="login">
    <div class="login__card sr-card">
      <h1 class="login__title">登录 SparkRise</h1>
      <p class="sr-muted">使用租户账号登录，会话保存在同源 HttpOnly Cookie 中。</p>

      <form class="sr-stack" novalidate @submit.prevent="onSubmit">
        <div class="sr-field">
          <label class="sr-field__label" for="account-name">账号</label>
          <input
            id="account-name"
            v-model="accountName"
            class="sr-input"
            name="account_name"
            autocomplete="username"
            :aria-invalid="Boolean(fieldIssues.accountName)"
            :aria-describedby="fieldIssues.accountName ? 'account-name-error' : undefined"
            :disabled="submitting"
          />
          <p v-if="fieldIssues.accountName" id="account-name-error" class="sr-field__error">
            {{ fieldIssues.accountName }}
          </p>
        </div>

        <div class="sr-field">
          <label class="sr-field__label" for="password">口令</label>
          <input
            id="password"
            v-model="password"
            class="sr-input"
            type="password"
            name="password"
            autocomplete="current-password"
            :aria-invalid="Boolean(fieldIssues.password)"
            :aria-describedby="fieldIssues.password ? 'password-error' : undefined"
            :disabled="submitting"
          />
          <p v-if="fieldIssues.password" id="password-error" class="sr-field__error">
            {{ fieldIssues.password }}
          </p>
        </div>

        <div v-if="errorMessage" class="sr-banner sr-banner--danger" role="alert">
          <div>
            <p style="margin: 0">{{ errorMessage }}</p>
            <p v-if="retryAfter" class="sr-muted" style="margin: 0">
              请 {{ retryAfter }} 秒后再试。
            </p>
          </div>
        </div>

        <Button type="submit" variant="primary" block :loading="submitting" :disabled="!canSubmit">
          {{ submitting ? '登录中…' : '登录' }}
        </Button>
      </form>

      <p class="sr-muted login__foot">
        还没有账号？<RouterLink to="/register" data-testid="login-go-register">立即注册</RouterLink>
      </p>
      <p class="sr-muted login__foot-note">
        也可通过管理员发放的邀请链接加入。
        <RouterLink to="/">返回首页</RouterLink>
      </p>
    </div>
  </div>
</template>

<style scoped>
.login {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sr-space-4);
}

.login__card {
  width: min(420px, 100%);
}

.login__title {
  font-size: 20px;
}

.login__foot {
  margin: var(--sr-space-4) 0 0;
  font-size: 13px;
}

.login__foot-note {
  margin: var(--sr-space-1) 0 0;
  font-size: 12px;
}
</style>
