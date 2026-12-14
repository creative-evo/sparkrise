<script setup lang="ts">
/**
 * AD-001 平台登录（console preauth）。
 *
 * ## 为什么没有口令/验证码表单
 *
 * `23` §12 原文：AD-001「受信 OIDC/MFA 跳转和失败/退出，**不自研口令/MFA 输入表单**」；
 * 后端 `admin_routes.py` 注释更直接：「不能加共享口令、后台本地密码或弱 MFA 开关」。
 * 所以本页只有一条路径——跳到受信 IdP。
 *
 * ## MG-01/02 当前是 503，页面必须如实说明
 *
 * 本仓没有配置真实 IdP（issuer/JWKS/client 凭据），`GET /admin-api/v1/auth/oidc/start`
 * 返回 `503 E0007 / NOT_IMPLEMENTED`。这里**不伪造登录成功**、不放一个假的
 * 「演示账号」按钮——那会让「后台谁能进」变成假的。页面显示未配置原因
 * 与需要补齐的外部依赖，并给出重试。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { api, ENDPOINTS } from '@/app/providers/http'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import Button from '@/shared/ui/Button/Button.vue'

/** MG-01 成功时的 302 目标（后端口径：OIDCRedirect）。 */
interface OidcRedirect {
  location: string
  state: string
  nonce: string
  code_challenge: string
  code_challenge_method: string
}

type Phase = 'idle' | 'probing' | 'not_configured' | 'redirecting' | 'error'

const route = useRoute()
const session = useAdminSessionStore()

const phase = ref<Phase>('idle')
const message = ref<string | null>(null)
const traceId = ref<string | null>(null)

const returnTo = computed(() =>
  typeof route.query.returnTo === 'string' ? route.query.returnTo : '/tenants',
)

/** 只接受站内相对路径（挡开放重定向）。 */
const safeReturnTo = computed(() =>
  returnTo.value.startsWith('/') && !returnTo.value.startsWith('//') ? returnTo.value : '/tenants',
)

async function beginOidc() {
  phase.value = 'probing'
  message.value = null
  traceId.value = null
  try {
    const redirect = await api.get<OidcRedirect>(ENDPOINTS.oidcStart, {
      query: { purpose: 'login' },
    })
    if (!redirect.location || !redirect.location.startsWith('https://')) {
      // 后端不该给非 https 目标；给了也不跳（避免被降级到明文/内网地址）
      phase.value = 'error'
      message.value = '登录地址不安全（非 https），已阻止跳转；请联系平台管理员核对 IdP 配置'
      return
    }
    phase.value = 'redirecting'
    window.location.assign(redirect.location)
  } catch (error) {
    if (error instanceof ApiError) {
      traceId.value = error.traceId || null
      if (error.isNotImplemented) {
        phase.value = 'not_configured'
        message.value = error.message
        return
      }
      phase.value = 'error'
      message.value = describeAdminError(error)
      return
    }
    phase.value = 'error'
    message.value = '登录未完成，请稍后重试'
  }
}

onMounted(() => {
  // 立即探测一次：用户一进来就知道「能不能登录」，而不是点了按钮才知道
  if (!session.isAuthenticated) {
    void beginOidc()
  }
})
</script>

<template>
  <div class="login">
    <section class="login__card sr-card" aria-labelledby="login-title">
      <p class="login__kicker">SparkRise 运营后台</p>
      <h1 id="login-title" class="login__title">平台工作人员登录</h1>
      <p class="sr-muted">
        本入口只接受受信身份提供方（OIDC）签发的平台身份，并要求 MFA；
        客户账号与客户会话在这里无效。
      </p>

      <!-- 客户会话被送到管理端：必须明说，否则用户只会反复重登客户账号 -->
      <p v-if="session.realmMismatch" class="sr-banner sr-banner--warning" role="alert">
        检测到客户会话 Cookie：管理端不接受客户身份（AUTH_REALM_MISMATCH）。
        请使用平台工作人员账号从本页登录。
      </p>

      <p v-if="phase === 'probing' || phase === 'redirecting'" class="sr-banner" role="status">
        {{ phase === 'probing' ? '正在检查单点登录配置…' : '正在跳转到身份提供方…' }}
      </p>

      <div v-else-if="phase === 'not_configured'" class="sr-banner sr-banner--warning" role="alert">
        <div>
          <p class="login__banner-title">OIDC 登录未配置</p>
          <p>{{ message }}</p>
          <p class="sr-muted">
            需要先在后端配置受信 IdP（issuer / JWKS / client 凭据）与 MFA 通道，
            再开放 MG-01/MG-02。在此之前系统不提供任何本地口令或演示登录。
          </p>
          <p v-if="traceId" class="sr-muted">追踪编号：<code>{{ traceId }}</code></p>
        </div>
      </div>

      <div v-else-if="phase === 'error'" class="sr-banner sr-banner--danger" role="alert">
        <div>
          <p>{{ message }}</p>
          <p v-if="traceId" class="sr-muted">追踪编号：<code>{{ traceId }}</code></p>
        </div>
      </div>

      <div class="sr-row">
        <Button
          variant="primary"
          :loading="phase === 'probing' || phase === 'redirecting'"
          :disabled="phase === 'probing' || phase === 'redirecting'"
          @click="beginOidc"
        >
          {{ phase === 'not_configured' ? '重新检查配置' : '通过平台单点登录进入' }}
        </Button>
      </div>

      <p class="sr-muted login__foot">
        登录成功后回到 <code>{{ safeReturnTo }}</code>。退出：右上角「退出」（注销后台会话）。
      </p>
    </section>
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
  width: min(560px, 100%);
}

.login__kicker {
  margin: 0 0 var(--sr-space-1);
  font-family: var(--sr-font-mono);
  font-size: 12px;
  letter-spacing: 0.12em;
  color: var(--sr-color-text-muted);
  text-transform: uppercase;
}

.login__title {
  font-size: 20px;
}

.login__banner-title {
  margin: 0 0 var(--sr-space-1);
  font-weight: 600;
}

.login__foot {
  margin: var(--sr-space-4) 0 0;
  font-size: 12px;
}
</style>
