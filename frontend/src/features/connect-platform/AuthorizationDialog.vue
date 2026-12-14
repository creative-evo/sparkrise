<script setup lang="ts">
/**
 * 平台授权对话框（**全站唯一一份**）。
 *
 * `23` §3 原文：`/auth` 与 `/publish?auth=1` **共用同一个 `AuthorizationDialog`**。
 * 所以这里不接收「我是不是在 /auth 页」这类参数——它只认 `open`，
 * 由宿主页面决定何时打开。两份授权 UI 必然会分叉（一边要二次确认、一边不要），
 * 而授权是外部副作用，分叉就会有一边漏掉确认。
 *
 * ## 为什么表单里没有「平台密码 / access_token」
 *
 * DS-01 的 `secret_ref` / `key_id` 是**指向密钥系统条目的引用**，不是凭据本身。
 * 前端如果接收明文 token，它就会出现在 DOM、内存快照和错误上报里；
 * 正确做法是凭据由密钥系统托管，前端只登记「用哪一条」。
 *
 * ## 202 不等于已授权
 *
 * `POST /platform-accounts` 返回 202：只代表「授权意图已登记」，
 * 平台侧是否可用由后台校验（token 可用性、scope 回读）。因此绑定成功后
 * 只提示「已提交，等待后台校验」，并让宿主页重新拉列表——不在这里
 * 把账号标成「已授权」。
 */
import { computed, reactive, ref, watch } from 'vue'

import { newIdempotencyKey } from '@/shared/api/idempotency'
import { ApiError } from '@/shared/api/errors'
import type { PlatformAccountView } from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'

import { bindPlatformAccount, revokePlatformAccount } from './api'
import { PLATFORM_LABELS, accountSelectability, authStatusLabel, platformLabel } from './rules'

const props = withDefaults(
  defineProps<{
    open: boolean
    accounts: PlatformAccountView[]
    loading?: boolean
    error?: ApiError | null
    /** `account_manage`：绑定/撤销的最小能力（后端 `scope.require`） */
    canManage?: boolean
    /** 从「未授权 → 去授权」进来时预选平台 */
    preselectPlatform?: string
  }>(),
  { loading: false, error: null, canManage: false, preselectPlatform: '' },
)

const emit = defineEmits<{
  'update:open': [boolean]
  /** 绑定或撤权之后：请宿主页重取账号列表 */
  refresh: []
}>()

const platformOptions = Object.entries(PLATFORM_LABELS)

const mode = ref<'list' | 'bind'>('list')
const notice = ref<string | null>(null)
const actionError = ref<string | null>(null)
const busy = ref(false)

const form = reactive({
  platform: '',
  external_account_id: '',
  secret_ref: '',
  key_id: '',
  auth_expire: '',
  scopes: 'publish',
  sync_frequency: 'daily',
  sync_time_of_day: '08:00',
  timezone: 'Asia/Shanghai',
})

/** 一次绑定意图一个幂等键：重试复用，避免建出两条同平台账号（会串号）。 */
let bindCommandId = newIdempotencyKey()
/** 撤权同样一次意图一个键。 */
let revokeCommandId = newIdempotencyKey()

const bindable = computed(
  () =>
    form.platform.trim() !== '' &&
    form.external_account_id.trim() !== '' &&
    form.secret_ref.trim() !== '' &&
    form.key_id.trim() !== '',
)

const bindBlocker = computed(() => {
  if (!props.canManage) {
    return '绑定平台账号需要 account_manage 能力'
  }
  if (!bindable.value) {
    return '请填写平台、平台账号、凭据引用与 key_id'
  }
  return undefined
})

function resetForm(platform: string): void {
  form.platform = platform
  form.external_account_id = ''
  form.secret_ref = ''
  form.key_id = ''
  form.auth_expire = ''
  form.scopes = 'publish'
  form.sync_frequency = 'daily'
  form.sync_time_of_day = '08:00'
  form.timezone = 'Asia/Shanghai'
  bindCommandId = newIdempotencyKey()
}

watch(
  () => [props.open, props.preselectPlatform] as const,
  ([open, preselect]) => {
    if (!open) {
      return
    }
    notice.value = null
    actionError.value = null
    // 预选平台说明用户点的是「去授权」，直接进绑定表单
    if (preselect) {
      mode.value = 'bind'
      resetForm(preselect)
    } else {
      mode.value = 'list'
    }
  },
  { immediate: true },
)

function close(): void {
  emit('update:open', false)
}

function startBind(platform = ''): void {
  mode.value = 'bind'
  resetForm(platform)
  notice.value = null
  actionError.value = null
}

async function submitBind(): Promise<void> {
  if (bindBlocker.value) {
    return
  }
  busy.value = true
  actionError.value = null
  try {
    const result = await bindPlatformAccount(
      {
        platform: form.platform.trim(),
        external_account_id: form.external_account_id.trim(),
        secret_ref: form.secret_ref.trim(),
        key_id: form.key_id.trim(),
        auth_expire: form.auth_expire ? new Date(form.auth_expire).toISOString() : null,
        scopes: form.scopes
          .split(',')
          .map((item) => item.trim())
          .filter(Boolean),
        sync_frequency: form.sync_frequency,
        sync_time_of_day: form.sync_time_of_day,
        timezone: form.timezone.trim() || 'Asia/Shanghai',
      },
      bindCommandId,
    )
    notice.value = `已登记授权（${result.status}），账号 ${result.pa_id} 等待后台校验：${result.note}`
    mode.value = 'list'
    emit('refresh')
  } catch (error) {
    actionError.value = asMessage(error)
  } finally {
    busy.value = false
  }
}

// ---- 撤权（二次确认，外部副作用） ----
const revokingId = ref<string | null>(null)

async function confirmRevoke(account: PlatformAccountView): Promise<void> {
  busy.value = true
  actionError.value = null
  try {
    const result = await revokePlatformAccount(
      account.pa_id,
      { confirm: true, reason_code: 'operator_request' },
      { revision: account.revision, idempotencyKey: revokeCommandId },
    )
    revokeCommandId = newIdempotencyKey()
    notice.value = result.note
    revokingId.value = null
    emit('refresh')
  } catch (error) {
    actionError.value = asMessage(error)
  } finally {
    busy.value = false
  }
}

function asMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.traceId ? `${error.message}（追踪编号 ${error.traceId}）` : error.message
  }
  return '请求未完成，请稍后重试'
}
</script>

<template>
  <Dialog :open="props.open" title="平台授权" @update:open="emit('update:open', $event)">
    <p v-if="notice" class="sr-banner sr-banner--success">{{ notice }}</p>
    <p v-if="actionError" class="sr-banner sr-banner--danger">{{ actionError }}</p>

    <!-- 列表态：每个平台账号的授权状态 + 入口 -->
    <template v-if="mode === 'list'">
      <p class="sr-muted">
        授权只登记「用哪条凭据」：平台凭据由密钥系统托管，前端不接收平台密码或 token。
        提交后由后台校验，校验通过才可用于外发。
      </p>

      <p v-if="props.loading" class="sr-muted">正在加载平台账号…</p>

      <p v-else-if="props.error" class="sr-field__error">
        {{ props.error.message }}
        <template v-if="props.error.traceId">（追踪编号 {{ props.error.traceId }}）</template>
      </p>

      <p v-else-if="props.accounts.length === 0" class="sr-muted">
        还没有绑定任何平台账号。先登记一条授权，才能选择外发平台。
      </p>

      <ul v-else class="auth__list">
        <li v-for="account in props.accounts" :key="account.pa_id" class="auth__item">
          <div>
            <strong>{{ platformLabel(account.platform) }}</strong>
            <span class="sr-muted"> · {{ account.external_account_id }}</span>
            <p class="sr-muted auth__meta">
              {{ authStatusLabel(account.auth_status) }}
              <template v-if="account.auth_expire"> · 到期 {{ account.auth_expire }}</template>
              <template v-if="!accountSelectability(account).selectable">
                · {{ accountSelectability(account).reason }}
              </template>
            </p>
          </div>
          <div class="sr-row">
            <template v-if="revokingId === account.pa_id">
              <Button
                variant="danger"
                :loading="busy"
                @click="confirmRevoke(account)"
              >
                确认撤销
              </Button>
              <Button @click="revokingId = null">取消</Button>
            </template>
            <Button
              v-else
              variant="ghost"
              :disabled="!props.canManage || account.auth_status === 'revoked'"
              :disabled-reason="
                !props.canManage ? '需要 account_manage' : '该账号已撤销授权'
              "
              @click="revokingId = account.pa_id"
            >
              撤销授权
            </Button>
          </div>
        </li>
      </ul>

      <p class="sr-muted auth__hint">
        撤销只停止新的外发，不会追回已经发出的内容——在途请求请按平台回执核对。
      </p>
    </template>

    <!-- 绑定态 -->
    <template v-else>
      <div class="auth__grid">
        <label class="sr-field">
          <span class="sr-field__label">平台</span>
          <select v-model="form.platform" class="sr-input">
            <option value="">请选择平台</option>
            <option v-for="[value, label] in platformOptions" :key="value" :value="value">
              {{ label }}
            </option>
          </select>
        </label>
        <label class="sr-field">
          <span class="sr-field__label">平台账号标识</span>
          <input
            v-model="form.external_account_id"
            class="sr-input"
            type="text"
            placeholder="平台侧账号 ID"
          />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">凭据引用（secret_ref）</span>
          <input v-model="form.secret_ref" class="sr-input" type="text" placeholder="secret://..." />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">密钥 ID（key_id）</span>
          <input v-model="form.key_id" class="sr-input" type="text" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">过期时间（可空）</span>
          <input v-model="form.auth_expire" class="sr-input" type="datetime-local" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">授权范围（逗号分隔）</span>
          <input v-model="form.scopes" class="sr-input" type="text" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">同步频率</span>
          <select v-model="form.sync_frequency" class="sr-input">
            <option value="hourly">每小时</option>
            <option value="daily">每天</option>
            <option value="weekly">每周</option>
            <option value="manual">手动</option>
          </select>
        </label>
        <label class="sr-field">
          <span class="sr-field__label">同步时刻</span>
          <input v-model="form.sync_time_of_day" class="sr-input" type="time" />
        </label>
      </div>

      <p class="sr-muted">
        这里填写的是「凭据引用」，不是平台密码/token——真正的密文由密钥系统保存。
      </p>
    </template>

    <!-- 页脚只能有一份：两套命名插槽会互相覆盖 -->
    <template #footer>
      <template v-if="mode === 'list'">
        <Button @click="close">关闭</Button>
        <Button
          variant="primary"
          :disabled="!props.canManage"
          :disabled-reason="props.canManage ? undefined : '需要 account_manage 能力'"
          @click="startBind()"
        >
          绑定平台账号
        </Button>
      </template>
      <template v-else>
        <Button @click="mode = 'list'">返回列表</Button>
        <Button
          variant="primary"
          :loading="busy"
          :disabled="Boolean(bindBlocker)"
          :disabled-reason="bindBlocker"
          @click="submitBind"
        >
          提交授权
        </Button>
      </template>
    </template>
  </Dialog>
</template>

<style scoped>
.auth__list {
  list-style: none;
  margin: var(--sr-space-3) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
}

.auth__item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-3);
  padding: var(--sr-space-2);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
}

.auth__meta,
.auth__hint {
  margin: 2px 0 0;
  font-size: 13px;
}

.auth__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: var(--sr-space-3);
}
</style>
