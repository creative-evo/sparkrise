<script setup lang="ts">
/**
 * 自助注册（`POST /api/v1/account/registrations`，后端 `registrations.py`）。
 *
 * 与「管理员发邀请 → /invite 领取」并存：邀请用来加入**已有团队**，
 * 自助注册用来自己开一个租户。两条路径互不影响（`/invite` 未改动）。
 *
 * 三条纪律（与登录页同源）：
 * - 口令只在本次请求体里出现一次，不写 `localStorage`/`sessionStorage`，也不进 URL
 * - 注册**不发会话**：服务端 `requires_login=true`，成功后跳登录页，由用户
 *   用刚填的账号口令登录一次（不绕过登录那一整套防护）
 * - 错误只展示服务端的受审中文 `message`，不展示错误码与追踪编号
 */
import { computed, reactive, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'

import { api } from '@/app/providers/http'
import type { RegistrationRequest, RegistrationResult } from '@/shared/api/types'
import { userErrorText } from '@/shared/lib/errors'
import { MIN_PASSWORD_LENGTH, validateNewPassword } from '@/features/claim-invitation/invitation'
import Button from '@/shared/ui/Button/Button.vue'
import PasswordInput from '@/shared/ui/PasswordInput/PasswordInput.vue'

const REGISTER_ENDPOINT = '/api/v1/account/registrations'

const router = useRouter()

const form = reactive({
  accountName: '',
  password: '',
  confirm: '',
  tenantName: '',
  displayName: '',
})

const submitting = ref(false)
const fieldIssues = ref<Record<string, string>>({})
const errorMessage = ref<string | null>(null)
const result = ref<RegistrationResult | null>(null)

const canSubmit = computed(() => !submitting.value)

/** 账号名规则与后端 `RegistrationRequest._normalize_name` 同口径（比登录更严，只作用于新注册）。 */
function validateAccountName(value: string): string | undefined {
  const name = value.trim()
  if (name === '') {
    return '请输入账号'
  }
  if (name.length < 3) {
    return '账号名至少 3 个字符'
  }
  if (/\s/.test(name)) {
    return '账号名不能包含空白字符'
  }
  if (name.length > 64) {
    return '账号名最多 64 个字符'
  }
  return undefined
}

function collectIssues(): Record<string, string> {
  const issues: Record<string, string> = {}
  const accountIssue = validateAccountName(form.accountName)
  if (accountIssue) {
    issues.accountName = accountIssue
  }
  for (const issue of validateNewPassword(form.password, form.confirm)) {
    // `validateNewPassword` 用 `password` / `confirm` 两个字段名
    issues[issue.field === 'confirm' ? 'confirm' : 'password'] = issue.message
  }
  if (form.tenantName.trim() === '') {
    issues.tenantName = '请填写企业 / 团队名称'
  }
  return issues
}

/** 登录页地址：把账号名带在 query 上预填（口令绝不进 URL）。 */
const loginHref = computed(() => ({
  name: 'login',
  query: { account: result.value?.account_name ?? form.accountName.trim() },
}))

async function onSubmit(): Promise<void> {
  errorMessage.value = null
  const issues = collectIssues()
  fieldIssues.value = issues
  if (Object.keys(issues).length > 0) {
    return
  }

  submitting.value = true
  try {
    const body: RegistrationRequest = {
      account_name: form.accountName.trim(),
      password: form.password,
      tenant_name: form.tenantName.trim(),
      // 空的可选项不进请求体（后端对多传字段是 `extra="forbid"`）
      ...(form.displayName.trim() === '' ? {} : { display_name: form.displayName.trim() }),
    }
    result.value = await api.post<RegistrationResult>(REGISTER_ENDPOINT, body, {
      skipEpochGuard: true,
    })
    // 口令用完即弃：不在内存里留着
    form.password = ''
    form.confirm = ''
  } catch (error) {
    errorMessage.value = userErrorText(error, '注册未完成，请稍后重试')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="register">
    <div class="register__card sr-card">
      <h1 class="register__title">注册 SparkRise</h1>

      <!-- 注册成功：不发会话，按服务端要求去登录页用刚设的口令登录一次 -->
      <template v-if="result">
        <p class="sr-banner sr-banner--success" role="status" data-testid="register-success">
          注册成功：账号 <b>{{ result.account_name }}</b> 已创建，请用刚设置的口令登录。
        </p>
        <ul v-if="result.notes.length > 0" class="sr-muted register__notes">
          <li v-for="note in result.notes" :key="note">{{ note }}</li>
        </ul>
        <div class="sr-row">
          <Button variant="primary" data-testid="register-go-login" @click="router.push(loginHref)">
            去登录
          </Button>
          <RouterLink class="sr-link" to="/">返回首页</RouterLink>
        </div>
      </template>

      <template v-else>
        <p class="sr-muted">
          填写账号与口令即可自助开通，系统会为你创建企业 / 团队与默认工作空间。
          已有团队邀请链接的，请直接走邀请链接加入。
        </p>

        <form class="sr-stack" novalidate @submit.prevent="onSubmit">
          <div class="sr-field">
            <label class="sr-field__label" for="register-account">账号</label>
            <input
              id="register-account"
              v-model="form.accountName"
              class="sr-input"
              name="account_name"
              autocomplete="username"
              :aria-invalid="Boolean(fieldIssues.accountName)"
              :disabled="submitting"
            />
            <p v-if="fieldIssues.accountName" class="sr-field__error">
              {{ fieldIssues.accountName }}
            </p>
          </div>

          <div class="sr-field">
            <label class="sr-field__label" for="register-password">口令</label>
            <PasswordInput
              id="register-password"
              v-model="form.password"
              class="sr-input"
              name="password"
              autocomplete="new-password"
              :aria-invalid="Boolean(fieldIssues.password)"
              :disabled="submitting"
            />
            <p class="sr-muted register__rule">至少 {{ MIN_PASSWORD_LENGTH }} 位，不要用连续或重复的字符。</p>
            <p v-if="fieldIssues.password" class="sr-field__error">
              {{ fieldIssues.password }}
            </p>
          </div>

          <div class="sr-field">
            <label class="sr-field__label" for="register-confirm">再输一次口令</label>
            <PasswordInput
              id="register-confirm"
              v-model="form.confirm"
              class="sr-input"
              name="confirm"
              autocomplete="new-password"
              :aria-invalid="Boolean(fieldIssues.confirm)"
              :disabled="submitting"
            />
            <p v-if="fieldIssues.confirm" class="sr-field__error">
              {{ fieldIssues.confirm }}
            </p>
          </div>

          <div class="sr-field">
            <label class="sr-field__label" for="register-tenant">企业 / 团队名称</label>
            <input
              id="register-tenant"
              v-model="form.tenantName"
              class="sr-input"
              name="tenant_name"
              maxlength="255"
              :aria-invalid="Boolean(fieldIssues.tenantName)"
              :disabled="submitting"
            />
            <p v-if="fieldIssues.tenantName" class="sr-field__error">
              {{ fieldIssues.tenantName }}
            </p>
          </div>

          <div class="sr-field">
            <label class="sr-field__label" for="register-display">显示名（可空）</label>
            <input
              id="register-display"
              v-model="form.displayName"
              class="sr-input"
              name="display_name"
              maxlength="255"
              :disabled="submitting"
            />
          </div>

          <div v-if="errorMessage" class="sr-banner sr-banner--danger" role="alert">
            {{ errorMessage }}
          </div>

          <Button type="submit" variant="primary" block :loading="submitting" :disabled="!canSubmit">
            {{ submitting ? '注册中…' : '注册' }}
          </Button>
        </form>

        <p class="sr-muted register__foot">
          已有账号？<RouterLink to="/login">去登录</RouterLink>
        </p>
        <p class="sr-muted register__foot-note">
          手中已有管理员发放的邀请链接？<RouterLink to="/">返回首页</RouterLink>
        </p>
      </template>
    </div>
  </div>
</template>

<style scoped>
.register {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sr-space-4);
}

.register__card {
  width: min(460px, 100%);
}

.register__title {
  font-size: 20px;
}

.register__rule {
  margin: 4px 0 0;
  font-size: 12px;
}

.register__notes {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
}

.register__foot {
  margin: var(--sr-space-4) 0 0;
  font-size: 13px;
}

.register__foot-note {
  margin: var(--sr-space-1) 0 0;
  font-size: 12px;
}
</style>
