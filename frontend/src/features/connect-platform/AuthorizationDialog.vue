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
import { userErrorText } from '@/shared/lib/errors'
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
    /** 精确到某个账号（同平台多账号时，直接进该平台的账号明细） */
    preselectPaId?: string
  }>(),
  { loading: false, error: null, canManage: false, preselectPlatform: '', preselectPaId: '' },
)

const emit = defineEmits<{
  'update:open': [boolean]
  /** 绑定或撤权之后：请宿主页重取账号列表 */
  refresh: []
}>()

const platformOptions = Object.entries(PLATFORM_LABELS)

/**
 * 视图：`overview` = 原型「授权管理」的 5 张平台卡（默认入口）；
 * `accounts` = 某一平台已登记账号的明细（状态/凭据/同步频率 + 撤销）；
 * `bind` = 登记授权表单。
 *
 * 为什么默认是 overview 而不是旧版「账号列表」：原型 `SparkRise(2).html:2193`
 * 的授权管理是 5 张固定平台卡（平台名 / 授权状态 / 有效期 / 重新授权 / 配置），
 * 用户点「重新授权 / 配置」时应看到按平台聚合的状态，而不是空列表。
 */
const mode = ref<'overview' | 'accounts' | 'bind'>('overview')
const notice = ref<string | null>(null)
const actionError = ref<string | null>(null)
const busy = ref(false)
/** 当前查看的账号明细所属平台（overview → accounts 用） */
const activePlatform = ref('')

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
  () => [props.open, props.preselectPlatform, props.preselectPaId] as const,
  ([open, preselect, preselectPaId]) => {
    if (!open) {
      return
    }
    notice.value = null
    actionError.value = null
    // 精确到某个账号（同平台第二个账号）：直接进该平台的账号明细，不替用户选首个
    if (preselect && preselectPaId) {
      mode.value = 'accounts'
      activePlatform.value = preselect
      return
    }
    // 预选平台说明用户点的是「去授权」，直接进绑定表单
    activePlatform.value = ''
    if (preselect) {
      mode.value = 'bind'
      resetForm(preselect)
    } else {
      mode.value = 'overview'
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

/**
 * 一个平台的「授权管理」卡片数据（原型 `reauth` 入口前的那张卡）。
 *
 * 同平台可能有多个账号：卡片汇总取「首个可用账号，否则首个账号」，
 * 明细里列出**全部**账号（不再只取首个）。账号操作一律按 `pa_id`。
 */
function platformCard(platform: string) {
  const list = props.accounts.filter((item) => item.platform === platform)
  const account = list.find((item) => accountSelectability(item).selectable) ?? list[0] ?? null
  const state = account ? accountSelectability(account) : null
  return {
    platform,
    label: platformLabel(platform),
    account,
    accountCount: list.length,
    statusText: account ? authStatusLabel(account.auth_status) : '未授权',
    expireText: account?.auth_expire
      ? `有效期 ${formatExpire(account.auth_expire)}`
      : '有效期 —',
    selectable: state?.selectable ?? false,
    reason: state?.reason ?? '还没有登记该平台的授权账号',
    accounts: list,
  }
}

/** 同步频率的中文说法（后端 `sync_frequency` 是受控枚举）。 */
function syncFrequencyLabel(value: string): string {
  switch (value) {
    case 'hourly':
      return '每小时'
    case 'daily':
      return '每天'
    case 'weekly':
      return '每周'
    case 'manual':
      return '手动'
    default:
      return value || '—'
  }
}

/** 有效期只展示日期（与原型「2027-03-12」同精度），避免原始 ISO 串截断。 */
function formatExpire(raw: string): string {
  const date = raw.slice(0, 10)
  return /^\d{4}-\d{2}-\d{2}$/.test(date) ? date : raw
}

/** overview 中某个平台「查看已登记账号」/「重新授权 / 配置」两个入口。 */
function openAccounts(platform: string): void {
  notice.value = null
  actionError.value = null
  activePlatform.value = platform
  mode.value = 'accounts'
}

function accountsOf(platform: string): PlatformAccountView[] {
  return props.accounts.filter((item) => item.platform === platform)
}

function backToOverview(): void {
  activePlatform.value = ''
  mode.value = 'overview'
}

const overviewCards = computed(() =>
  Object.keys(PLATFORM_LABELS).map((platform) => platformCard(platform)),
)

const activeAccounts = computed(() => accountsOf(activePlatform.value))
const activeLabel = computed(() => platformLabel(activePlatform.value))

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
    // 回到该平台的账号明细，让用户看到刚登记的这条（而不是凭空回列表）
    activePlatform.value = form.platform.trim()
    mode.value = 'accounts'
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
  return userErrorText(error)
}
</script>

<template>
  <Dialog :open="props.open" title="授权管理" @update:open="emit('update:open', $event)">
    <p v-if="notice" class="sr-banner sr-banner--success">{{ notice }}</p>
    <p v-if="actionError" class="sr-banner sr-banner--danger">{{ actionError }}</p>

    <!-- overview：原型「授权管理」的 2 列平台卡（平台名 / 授权状态 · 有效期 / 重新授权 / 配置） -->
    <template v-if="mode === 'overview'">
      <p v-if="props.loading" class="sr-muted">正在加载平台账号…</p>
      <p v-else-if="props.error" class="sr-field__error">{{ props.error.message }}</p>
      <div class="auth__cards" data-testid="auth-overview-cards">
        <div v-for="card in overviewCards" :key="card.platform" class="panel auth__card">
          <b>{{ card.label }}</b>
          <div class="small muted">
            授权状态：{{ card.statusText }} · {{ card.expireText }}
          </div>
          <div v-if="card.accountCount > 1" class="small muted">
            已登记 {{ card.accountCount }} 个账号（按账号分别管理）
          </div>
          <div class="auth__card-actions">
            <button
              type="button"
              class="link auth__detail-link"
              :data-platform="card.platform"
              @click="openAccounts(card.platform)"
            >
              查看已登记账号（{{ card.accounts.length }}）
            </button>
            <Button
              variant="ghost"
              class="auth__card-btn"
              :data-platform="card.platform"
              @click="openAccounts(card.platform)"
            >
              重新授权 / 配置
            </Button>
          </div>
        </div>
      </div>
      <p class="auth__notice">Token 加密存储、权限隔离；授权过期将停止拉取并提醒。</p>
    </template>

    <!-- accounts：某一平台已登记账号的明细（凭证引用、同步策略、撤销入口） -->
    <template v-else-if="mode === 'accounts'">
      <p class="sr-muted">
        {{ activeLabel }} 已登记账号（{{ activeAccounts.length }}）：授权只登记「用哪条凭据」，
        平台凭据由密钥系统托管，前端不接收平台密码或 token。
      </p>
      <p v-if="activeAccounts.length === 0" class="sr-muted">
        还没有绑定该平台的授权账号。点下方「绑定账号」登记一条授权，校验通过后才可用于外发。
      </p>
      <ul v-else class="auth__list">
        <li
          v-for="account in activeAccounts"
          :key="account.pa_id"
          class="auth__item"
          :class="{ 'auth__item--focus': props.preselectPaId === account.pa_id }"
          :data-pa-id="account.pa_id"
        >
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
            <p class="sr-muted auth__meta">
              同步频率：{{ syncFrequencyLabel(account.sync_frequency) }} ·
              {{ account.sync_time_of_day }}（{{ account.timezone }}）
            </p>
          </div>
          <div class="sr-row">
            <template v-if="revokingId === account.pa_id">
              <Button variant="danger" :loading="busy" @click="confirmRevoke(account)">确认撤销</Button>
              <Button @click="revokingId = null">取消</Button>
            </template>
            <Button
              v-else
              variant="ghost"
              :disabled="!props.canManage || account.auth_status === 'revoked'"
              :disabled-reason="!props.canManage ? '需要 account_manage' : '该账号已撤销授权'"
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

    <!-- bind：登记授权（凭据引用，不是平台密码/token） -->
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

    <!-- 页脚：overview 的关闭在右；原型为「关闭」主按钮，这里保留为可点关闭 -->
    <template #footer>
      <template v-if="mode === 'overview'">
        <Button variant="primary" @click="close">关闭</Button>
      </template>
      <template v-else-if="mode === 'accounts'">
        <Button @click="backToOverview">返回</Button>
        <Button
          variant="primary"
          :disabled="!props.canManage"
          :disabled-reason="props.canManage ? undefined : '需要 account_manage 能力'"
          @click="startBind(activePlatform)"
        >
          绑定账号
        </Button>
      </template>
      <template v-else>
        <Button @click="activePlatform ? openAccounts(activePlatform) : backToOverview()">返回</Button>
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
.auth__cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sr-space-2);
}

.auth__card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: var(--sr-space-3);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface);
  min-width: 0;
}

.auth__notice {
  margin: var(--sr-space-3) 0 0;
  padding: 8px 10px;
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  background: var(--sr-color-surface-muted);
  color: var(--sr-color-text-muted);
  font-size: 12px;
  line-height: 1.6;
}

.auth__card-actions {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  margin-top: 8px;
}

.auth__detail-link {
  border: 0;
  background: none;
  padding: 0;
  color: var(--sr-color-primary);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  text-decoration: underline;
}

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

.auth__item--focus {
  border-color: var(--sr-color-primary);
  background: var(--sr-color-primary-weak);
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
