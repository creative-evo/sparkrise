<script setup lang="ts">
/**
 * AD-004 点数 / 订单 / 现金账（MG-08 / MG-19 / MG-20 + 五类申请）。
 *
 * ## 三条硬红线（`23` §12 原文「禁止编辑余额或自动银行转账」）
 *
 * 1. **点数额没有输入框**：三个页签全是只读表格，没有任何「调整余额」字段或按钮。
 * 2. **没有「改余额」入口**：点数变动只能申请 `points.grant` / `points.adjustment`，
 *    由第二人审批 + 服务端 CAS 才能生效。
 * 3. **没有「转账」按钮**：`payment.*` 只是「申请确认收款/授权退款/退款对账」，
 *    实际出款与对账走线下银行流水，系统不发起转账。
 *
 * ## 金额是十进制字符串，原样显示
 *
 * `cash_amount` / `amount` 后端给的是规范化十进制字符串（CNY 精确到分）。
 * 这里**绝不** `parseFloat` / `Number()`：那会把 `0.30` 变成浮点并在显示层
 * 引入 `0.30000000000000004` 这类误差。点数（`points`/`change_points`）
 * 是整数，直接用整数字符串显示。十进制格式化一律交给后端。
 *
 * ## CAS 版本号从哪来（契约已补齐）
 *
 * - `points.*` 的 `expected_revision` 与 `payment.confirm_receipt` /
 *   `payment.authorize_refund` 的 `expected_account_revision`：账户版本来自
 *   MG-21 `GET /points-accounts/{id}` 的 `PointsSummary.revision`，订单版本来自
 *   订单行（MG-19）只读预填。
 * - `payment.reconcile_refund` **不提交** `expected_account_revision`（`31` §194），
 *   只用订单行 `revision`，因此不请求 MG-21，也不被账户摘要失败/慢响应阻塞。
 * - 不从 MG-08 取账户版本：那里一行是流水、账户 0 流水时返回空数组，而「第一次
 *   赠点」恰好就在那个场景（按账单行重复账户版本也只是把同一个值重复 N 次）。
 * - 操作者**不能手填**：手填 CAS 版本号没有意义；取不到时对话框照常打开，
 *   但提交被禁用并显示原因；慢响应按请求序号丢弃，不覆盖后来点开的目标。
 */
import { computed, onBeforeUnmount, ref } from 'vue'
import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { api, ENDPOINTS } from '@/app/providers/http'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import type {
  BillingSummary,
  CashEntryView,
  OperationView,
  Page,
  PointsSummary,
  RechargeOrderView,
  Revision,
} from '@/shared/api/types'
import ApplyOperationDialog from '@/features/apply-operation/ApplyOperationDialog.vue'
import type { ApplyTarget, FieldSpec } from '@/features/apply-operation/types'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const PAGE_SIZE = 20

const session = useAdminSessionStore()

type Tab = 'ledger' | 'orders' | 'cash'
const tab = ref<Tab>('ledger')

const TABS: ReadonlyArray<{ value: Tab; label: string; hint: string }> = [
  { value: 'ledger', label: '点数账', hint: 'MG-08 点数变动流水（只读）' },
  { value: 'orders', label: '充值订单', hint: 'MG-19 订单与退款状态（只读）' },
  { value: 'cash', label: '现金账', hint: 'MG-20 不可变资金账（只读）' },
]

// ---------------------------------------------------------------------------
// 点数账（MG-08：必须给 tenant_id + points_account_id）
// ---------------------------------------------------------------------------

const ledgerTenant = ref('')
const ledgerAccount = ref('')
/** 已「查询」生效的键：避免输入过程中每敲一个字就发请求。 */
const appliedLedger = ref<{ tenantId: string; accountId: string } | null>(null)

const ledgerQuery = useInfiniteQuery({
  queryKey: computed(() =>
    adminQueryKey(
      session.state.operatorId,
      'points-ledger',
      appliedLedger.value?.tenantId ?? '-',
      appliedLedger.value?.accountId ?? '-',
    ),
  ),
  queryFn: ({ pageParam }) =>
    api.get<Page<BillingSummary>>(ENDPOINTS.pointsLedger, {
      query: {
        tenant_id: appliedLedger.value?.tenantId,
        points_account_id: appliedLedger.value?.accountId,
        limit: PAGE_SIZE,
        cursor: pageParam,
      },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(
    () => session.isAuthenticated && tab.value === 'ledger' && appliedLedger.value !== null,
  ),
})

const bills = computed(() =>
  (ledgerQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)
const ledgerError = computed(() => {
  const value = ledgerQuery.error.value
  return value instanceof ApiError ? value : null
})

function queryLedger() {
  const tenant = ledgerTenant.value.trim()
  const account = ledgerAccount.value.trim()
  if (!tenant || !account) {
    appliedLedger.value = null
    return
  }
  appliedLedger.value = { tenantId: tenant, accountId: account }
}

/**
 * MG-21 账户摘要：CAS 版本号的来源。
 *
 * 为什么不从 MG-08 首行读：新账户 0 流水时列表是空数组，第一条流水
 * 根本不存在，而「第一次赠点」恰好发生在那时。
 */
const accountQuery = useQuery({
  queryKey: computed(() =>
    adminQueryKey(
      session.state.operatorId,
      'points-account',
      appliedLedger.value?.tenantId ?? '-',
      appliedLedger.value?.accountId ?? '-',
    ),
  ),
  queryFn: () =>
    api.get<PointsSummary>(ENDPOINTS.pointsAccount(appliedLedger.value?.accountId ?? ''), {
      query: { tenant_id: appliedLedger.value?.tenantId },
    }),
  enabled: computed(
    () => session.isAuthenticated && tab.value === 'ledger' && appliedLedger.value !== null,
  ),
})

const account = computed<PointsSummary | null>(() => accountQuery.data.value ?? null)
const accountError = computed(() => {
  const value = accountQuery.error.value
  return value instanceof ApiError ? value : null
})
const accountRevision = computed(() => account.value?.revision ?? null)

/** 页级错误（例如取不到账户版本时阻止发起申请）。 */
const pageError = ref<string | null>(null)

/**
 * 订单申请每次打开/切换的请求序号与在途控制器。
 * 慢响应回包时若序号已变（关闭/切订单/切动作），直接丢弃：不写 pageError、不覆盖新目标。
 */
let applyRequestSeq = 0
let applyAbort: AbortController | null = null

function cancelPendingApply(): void {
  applyRequestSeq += 1
  applyAbort?.abort()
  applyAbort = null
}

type AccountRevisionResult =
  | { ok: true; revision: Revision }
  | { ok: false; message: string }

/**
 * 读取某个账户的当前 revision（MG-21）；失败只返回原因，不猜数值。
 * 刻意不直接写页面状态：由调用方按请求序号/当前目标决定是否采用。
 */
async function fetchAccountRevision(
  tenantId: string,
  accountId: string,
  signal: AbortSignal,
): Promise<AccountRevisionResult> {
  try {
    const summary = await api.get<PointsSummary>(ENDPOINTS.pointsAccount(accountId), {
      query: { tenant_id: tenantId },
      signal,
    })
    return { ok: true, revision: summary.revision }
  } catch (error) {
    return {
      ok: false,
      message: error instanceof ApiError ? describeAdminError(error) : '读取点数账户版本失败',
    }
  }
}

// ---------------------------------------------------------------------------
// 充值订单（MG-19）
// ---------------------------------------------------------------------------

const orderTenant = ref('')
const orderStatus = ref('')

const ordersQuery = useInfiniteQuery({
  queryKey: computed(() =>
    adminQueryKey(session.state.operatorId, 'recharge-orders', orderTenant.value, orderStatus.value),
  ),
  queryFn: ({ pageParam }) =>
    api.get<Page<RechargeOrderView>>(ENDPOINTS.rechargeOrders, {
      query: {
        tenant_id: orderTenant.value,
        status: orderStatus.value,
        limit: PAGE_SIZE,
        cursor: pageParam,
      },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(() => session.isAuthenticated && tab.value === 'orders'),
})

const orders = computed(() =>
  (ordersQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)
const ordersError = computed(() => {
  const value = ordersQuery.error.value
  return value instanceof ApiError ? value : null
})

// ---------------------------------------------------------------------------
// 现金账（MG-20）
// ---------------------------------------------------------------------------

const cashTenant = ref('')
const cashOrder = ref('')
const cashKind = ref('')

const cashQuery = useInfiniteQuery({
  queryKey: computed(() =>
    adminQueryKey(
      session.state.operatorId,
      'cash-ledger',
      cashTenant.value,
      cashOrder.value,
      cashKind.value,
    ),
  ),
  queryFn: ({ pageParam }) =>
    api.get<Page<CashEntryView>>(ENDPOINTS.cashLedger, {
      query: {
        tenant_id: cashTenant.value,
        order_id: cashOrder.value,
        kind: cashKind.value,
        limit: PAGE_SIZE,
        cursor: pageParam,
      },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(() => session.isAuthenticated && tab.value === 'cash'),
})

const entries = computed(() =>
  (cashQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)
const cashError = computed(() => {
  const value = cashQuery.error.value
  return value instanceof ApiError ? value : null
})

// ---------------------------------------------------------------------------
// 申请对话框（五类动作）
// ---------------------------------------------------------------------------

type ApplyKind = 'grant' | 'adjustment' | 'confirm_receipt' | 'authorize_refund' | 'reconcile_refund'

const applyKind = ref<ApplyKind | null>(null)
const applyTarget = ref<ApplyTarget | null>(null)
const applyInitial = ref<Record<string, string>>({})
/** 取不到 CAS 版本时置位：对话框仍打开（让人看到要做什么），但提交被禁用。 */
const applyBlockedReason = ref<string | null>(null)
/** 每次打开/切换动作递增，作为对话框 key 重建表单，避免上一个订单的只读预填残留。 */
const applySession = ref(0)

const ACCOUNT_REVISION_HINT = '来自服务端账户摘要（MG-21），不可手改。'

/**
 * `reason_code`：后端只校验**格式**（`31` §687：≤64 可打印 ASCII），
 * 不校验值域（全仓没有注册码清单）。前端把格式拦在本地，
 * 让「中文原因码」当场暴露，而不是提交后才 422。
 */
const REASON_CODE_FIELD = {
  name: 'reason_code',
  label: '原因码（注册安全码）',
  required: true,
  ascii: true,
  maxLength: 64,
  hint: '仅可打印 ASCII，≤64 字符，如 OPS_REQUEST / BANK_MATCH。',
} as const

const APPLY_FIELDS: Record<ApplyKind, readonly FieldSpec[]> = {
  grant: [
    { name: 'expected_revision', label: '点数账户 revision（服务端返回）', required: true, readonly: true, hint: ACCOUNT_REVISION_HINT },
    { name: 'points', label: '赠送点数（整数）', required: true, kind: 'integer' },
    REASON_CODE_FIELD,
    { name: 'evidence_ref', label: '凭证引用', required: true, hint: '线下凭证编号/链接（受权字段）' },
  ],
  adjustment: [
    { name: 'expected_revision', label: '点数账户 revision（服务端返回）', required: true, readonly: true, hint: ACCOUNT_REVISION_HINT },
    { name: 'delta_points', label: '点数变化量（可为负）', required: true, kind: 'integer' },
    REASON_CODE_FIELD,
    { name: 'evidence_ref', label: '凭证引用', required: true },
  ],
  confirm_receipt: [
    { name: 'expected_revision', label: '订单 revision（服务端返回）', required: true, readonly: true },
    { name: 'expected_account_revision', label: '点数账户 revision（服务端返回）', required: true, readonly: true, hint: ACCOUNT_REVISION_HINT },
    { name: 'merchant_ref', label: '商户单号', required: true },
    { name: 'external_transaction_id', label: '银行/支付流水号', required: true },
    { name: 'amount', label: '金额（十进制，如 12.30）', required: true, kind: 'decimal' },
    { name: 'currency', label: '币种', required: true, hint: '如 CNY' },
    { name: 'occurred_at', label: '到账时间（ISO8601）', required: true, kind: 'datetime' },
    { name: 'evidence_ref', label: '凭证引用', required: true },
    { name: 'evidence_hash', label: '凭证哈希', required: true },
    // 契约注册值只有 matched / unmatched（31 §749）：错额/无法归属必须记 unmatched，
    // 不能自造 'ok'/'unknown' 之类的分类。
    {
      name: 'classification',
      label: '分类',
      required: true,
      kind: 'select',
      options: ['matched', 'unmatched'],
      hint: 'matched 才入点；unmatched 记差异款、订单转人工复核。',
    },
    REASON_CODE_FIELD,
    {
      name: 'late_payment_accepted',
      label: '超期到账是否接受（可选）',
      required: false,
      kind: 'boolean',
      options: ['true', 'false'],
      hint: '真实到账晚于订单期限时必须显式选择，与原因码一起进入审批 hash。',
    },
  ],
  authorize_refund: [
    { name: 'expected_revision', label: '订单 revision（服务端返回）', required: true, readonly: true },
    { name: 'expected_account_revision', label: '点数账户 revision（服务端返回）', required: true, readonly: true, hint: ACCOUNT_REVISION_HINT },
    { name: 'source_entry_id', label: '原资金分录 ID', required: true, hint: '来自现金账页签的 entry_id' },
    REASON_CODE_FIELD,
  ],
  /**
   * 退款对账。`outcome` 的注册值是 `confirmed | unknown | not_sent`
   * （`31` §20.2），**不是** succeeded/failed——把 unknown 写成 failed 会释放
   * 冻结的钱，所以这里连选项都不给错的值。必填证据随 outcome 联动：
   * confirmed 要 7 项银行证据，not_sent 要 2 项，unknown 只要原因码。
   */
  reconcile_refund: [
    { name: 'expected_revision', label: '订单 revision（服务端返回）', required: true, readonly: true },
    { name: 'source_entry_id', label: '原资金分录 ID', required: true, hint: '来自现金账页签的 entry_id' },
    {
      name: 'outcome',
      label: '对账结论',
      required: true,
      kind: 'select',
      options: ['confirmed', 'unknown', 'not_sent'],
      hint: 'confirmed=已证退款；not_sent=已证未转账；unknown=不知道（保冻结、不重付）',
    },
    REASON_CODE_FIELD,
    { name: 'merchant_ref', label: '商户单号', required: true, when: { field: 'outcome', equals: ['confirmed'] } },
    { name: 'external_transaction_id', label: '流水号', required: true, when: { field: 'outcome', equals: ['confirmed'] } },
    { name: 'amount', label: '退款金额（十进制）', required: true, kind: 'decimal', when: { field: 'outcome', equals: ['confirmed'] } },
    { name: 'currency', label: '币种', required: true, when: { field: 'outcome', equals: ['confirmed'] } },
    { name: 'occurred_at', label: '出款时间（ISO8601）', required: true, kind: 'datetime', when: { field: 'outcome', equals: ['confirmed'] } },
    {
      name: 'evidence_ref',
      label: '凭证引用',
      required: true,
      when: { field: 'outcome', equals: ['confirmed', 'not_sent'] },
    },
    {
      name: 'evidence_hash',
      label: '凭证哈希',
      required: true,
      when: { field: 'outcome', equals: ['confirmed', 'not_sent'] },
    },
  ],
}

const APPLY_TITLE: Record<ApplyKind, string> = {
  grant: '申请赠送点数',
  adjustment: '申请点数额度调整',
  confirm_receipt: '申请确认收款',
  authorize_refund: '申请退款授权',
  reconcile_refund: '申请退款对账',
}

const APPLY_ACTION: Record<ApplyKind, string> = {
  grant: 'points.grant',
  adjustment: 'points.adjustment',
  confirm_receipt: 'payment.confirm_receipt',
  authorize_refund: 'payment.authorize_refund',
  reconcile_refund: 'payment.reconcile_refund',
}

const applyActionKey = computed(() => (applyKind.value ? APPLY_ACTION[applyKind.value] : ''))
const applyFields = computed(() => (applyKind.value ? APPLY_FIELDS[applyKind.value] : []))
const applyTitle = computed(() => (applyKind.value ? APPLY_TITLE[applyKind.value] : ''))

function openAccountApply(kind: 'grant' | 'adjustment') {
  const applied = appliedLedger.value
  if (!applied) {
    return
  }
  cancelPendingApply()
  applySession.value += 1
  applyKind.value = kind
  applyTarget.value = {
    resource_type: 'points_account',
    resource_id: applied.accountId,
    tenant_id: applied.tenantId,
  }
  /**
   * revision 只能来自 MG-21 账户摘要。
   *
   * **不从 MG-08 取**：一行是流水、账户 0 流水时列表为空，正好是
   * 「新客户第一次赠点」拿不到值；每行携带账户修订号也按账单重复，语义错。
   */
  const revision = accountRevision.value
  applyBlockedReason.value =
    revision === null
      ? '未能读取点数账户 revision（MG-21）：请确认 tenant_id / points_account_id 正确且有 ledger.read，然后刷新后重试。'
      : null
  applyInitial.value = { expected_revision: revision ?? '', reason_code: '', evidence_ref: '' }
}

const ACCOUNT_REVISION_LOADING = '正在读取点数账户 revision（MG-21）…'
const ACCOUNT_REVISION_BLOCKED =
  '未能读取该订单所属点数账户的 revision（MG-21）：可能是 tenant_id/账户不匹配或无 ledger.read。已禁用提交，请核对后重试。'
const ORDER_REVISION_BLOCKED = '订单缺少 revision（MG-19），已禁用提交；请刷新订单后重试。'

async function openOrderApply(
  kind: 'confirm_receipt' | 'authorize_refund' | 'reconcile_refund',
  order: RechargeOrderView,
) {
  cancelPendingApply()
  const seq = applyRequestSeq
  applySession.value += 1
  pageError.value = null
  applyKind.value = kind
  applyTarget.value = {
    resource_type: 'recharge_order',
    resource_id: order.order_id,
    tenant_id: order.tenant_id,
  }
  // 订单 revision 来自服务端行数据，只读预填（不手改）
  const orderRevision = order.revision ?? ''
  /**
   * `reconcile_refund` 没有 `expected_account_revision` 参数（`31` §194）：
   * 不请求 MG-21、不等账户版本，initial 也不写该键，只由订单数据决定能否提交。
   */
  applyInitial.value = {
    expected_revision: orderRevision,
    ...(kind === 'reconcile_refund' ? {} : { expected_account_revision: '' }),
    currency: order.currency,
    amount: order.cash_amount,
    reason_code: '',
  }
  applyBlockedReason.value = orderRevision ? null : ORDER_REVISION_BLOCKED
  if (kind === 'reconcile_refund' || !orderRevision) {
    return
  }
  // confirm_receipt / authorize_refund：先开出对话框并清旧态，再异步取 MG-21 账户版本
  const controller = new AbortController()
  applyAbort = controller
  applyBlockedReason.value = ACCOUNT_REVISION_LOADING
  const result = await fetchAccountRevision(
    order.tenant_id,
    order.points_account_id,
    controller.signal,
  )
  // 回包时用户已关闭对话框 / 切了订单或动作：序号或控制器不匹配 → 直接丢弃，不写任何状态
  if (seq !== applyRequestSeq || applyAbort !== controller) {
    return
  }
  applyAbort = null
  if (!result.ok) {
    applyBlockedReason.value = ACCOUNT_REVISION_BLOCKED
    pageError.value = result.message
    return
  }
  applyInitial.value = { ...applyInitial.value, expected_account_revision: result.revision }
  applyBlockedReason.value = null
}

function closeApply(): void {
  cancelPendingApply()
  applyKind.value = null
  applyTarget.value = null
  applyInitial.value = {}
  applyBlockedReason.value = null
}

onBeforeUnmount(() => {
  cancelPendingApply()
})

function onApplied(_operation: OperationView) {
  void refreshCurrentTab()
}

function onConflict() {
  void refreshCurrentTab()
}

async function refreshCurrentTab() {
  if (tab.value === 'ledger') {
    await ledgerQuery.refetch()
  } else if (tab.value === 'orders') {
    await ordersQuery.refetch()
  } else {
    await cashQuery.refetch()
  }
}

// ---------------------------------------------------------------------------
// 展示
// ---------------------------------------------------------------------------

function formatTime(value: string | null): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

/** 点数整数带符号显示（整数运算，不经过浮点）。 */
function signedPoints(value: number): string {
  return value > 0 ? `+${value}` : String(value)
}
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>点数与资金</h1>
      <p class="sr-muted">
        MG-08/19/20 全部只读。点数变动只能<strong>申请</strong> grant / adjustment；
        收款与退款只能提交申请，实际出款走线下银行，系统不发起转账，也不提供任何「直接改余额」入口。
      </p>
    </header>

    <p v-if="pageError" class="sr-banner sr-banner--danger" role="alert">{{ pageError }}</p>

    <div class="sr-toolbar" role="tablist" aria-label="点数与资金页签">
      <Button
        v-for="item in TABS"
        :key="item.value"
        role="tab"
        :aria-selected="tab === item.value"
        :variant="tab === item.value ? 'primary' : 'default'"
        :title="item.hint"
        @click="tab = item.value"
      >
        {{ item.label }}
      </Button>
    </div>

    <!-- ================= 点数账 ================= -->
    <template v-if="tab === 'ledger'">
      <div class="sr-toolbar">
        <div class="sr-field">
          <label class="sr-field__label" for="ledger-tenant">租户 ID</label>
          <input id="ledger-tenant" v-model="ledgerTenant" class="sr-input" />
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="ledger-account">点数账户 ID</label>
          <input id="ledger-account" v-model="ledgerAccount" class="sr-input" />
        </div>
        <Button variant="primary" @click="queryLedger">查询</Button>
        <Button
          :disabled="!appliedLedger"
          :disabled-reason="appliedLedger ? undefined : '先查询一个点数账户'"
          @click="openAccountApply('grant')"
        >
          申请赠送点数
        </Button>
        <Button
          :disabled="!appliedLedger"
          :disabled-reason="appliedLedger ? undefined : '先查询一个点数账户'"
          @click="openAccountApply('adjustment')"
        >
          申请额度调整
        </Button>
      </div>

      <!-- MG-21 账户摘要：CAS 版本号的来源，也让人先看到可用余额 -->
      <section v-if="appliedLedger && account" class="sr-card" aria-labelledby="acct-title">
        <h2 id="acct-title" class="sr-card__title">点数账户摘要（MG-21）</h2>
        <dl class="sr-dl">
          <dt>账户</dt>
          <dd class="sr-mono">{{ account.points_account_id }}</dd>
          <dt>累计点数</dt>
          <dd class="sr-mono">{{ account.total_points }}</dd>
          <dt>预留点数</dt>
          <dd class="sr-mono">{{ account.reserved_points }}</dd>
          <dt>可用点数</dt>
          <dd class="sr-mono">{{ account.available_points }}</dd>
          <dt>账户 revision</dt>
          <dd class="sr-mono">{{ account.revision }}</dd>
        </dl>
        <p class="sr-field__hint">
          申请 grant / adjustment 时，<code>expected_revision</code> 取这个值（只读，不可手改）。
        </p>
      </section>

      <States
        v-else-if="appliedLedger && accountError"
        kind="error"
        :title="describeAdminError(accountError)"
        :description="`账户摘要读取失败（error=${accountError.code}）。404 表示 tenant_id/账户不匹配，不是「0 点账户」，本页不会渲染任何余额。`"
        :trace-id="accountError.traceId"
        retryable
        @retry="accountQuery.refetch()"
      />

      <States
        v-if="!appliedLedger"
        kind="empty"
        title="请输入租户与点数账户 ID 后查询"
        description="MG-08 必须同时指定 tenant_id 与 points_account_id，不能按平台范围拉全量。"
      />
      <States v-else-if="ledgerQuery.isPending.value" kind="loading" title="正在加载点数账单…" />
      <States
        v-else-if="ledgerError"
        kind="error"
        :title="describeAdminError(ledgerError)"
        :description="`error=${ledgerError.code}${ledgerError.reason ? ` / reason=${ledgerError.reason}` : ''}`"
        :trace-id="ledgerError.traceId"
        retryable
        @retry="ledgerQuery.refetch()"
      />
      <States
        v-else-if="bills.length === 0"
        kind="empty"
        title="该账户没有点数流水"
        description="点数变动都走 grant/adjustment 审批；没有流水说明还没发生过变动。"
      />
      <div v-else class="sr-stack">
        <div class="sr-table-wrap">
          <table class="sr-table">
            <caption class="sr-visually-hidden">点数账单流水（只读）</caption>
            <thead>
              <tr>
                <th scope="col">账单</th>
                <th scope="col">操作</th>
                <th scope="col">变化点数</th>
                <th scope="col">余额</th>
                <th scope="col">归属服务</th>
                <th scope="col">退款类型</th>
                <th scope="col">时间</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="bill in bills" :key="bill.bill_id">
                <td class="sr-mono">{{ bill.bill_id }}</td>
                <td class="sr-mono">{{ bill.operation }}</td>
                <td class="sr-mono">{{ signedPoints(bill.change_points) }}</td>
                <td class="sr-mono">{{ bill.balance_after }}</td>
                <td>{{ bill.owner_service }}</td>
                <td>{{ bill.refund_kind ?? '—' }}</td>
                <td>{{ formatTime(bill.created_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="ledgerQuery.hasNextPage.value" class="sr-row">
          <Button :loading="ledgerQuery.isFetchingNextPage.value" @click="ledgerQuery.fetchNextPage()">
            加载更多
          </Button>
        </div>
        <p v-else class="sr-muted">已到末页（游标分页，不提供总数）。</p>
      </div>
    </template>

    <!-- ================= 充值订单 ================= -->
    <template v-else-if="tab === 'orders'">
      <div class="sr-toolbar">
        <div class="sr-field">
          <label class="sr-field__label" for="order-tenant">租户 ID（可选）</label>
          <input id="order-tenant" v-model="orderTenant" class="sr-input" />
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="order-status">状态（可选）</label>
          <input id="order-status" v-model="orderStatus" class="sr-input" placeholder="paid / refunding …" />
        </div>
        <Button @click="ordersQuery.refetch()" :loading="ordersQuery.isFetching.value">刷新</Button>
      </div>

      <States v-if="ordersQuery.isPending.value" kind="loading" title="正在加载充值订单…" />
      <States
        v-else-if="ordersError"
        kind="error"
        :title="describeAdminError(ordersError)"
        :description="`error=${ordersError.code}${ordersError.reason ? ` / reason=${ordersError.reason}` : ''}`"
        :trace-id="ordersError.traceId"
        retryable
        @retry="ordersQuery.refetch()"
      />
      <States v-else-if="orders.length === 0" kind="empty" title="没有匹配的充值订单" />
      <div v-else class="sr-stack">
        <div class="sr-table-wrap">
          <table class="sr-table">
            <caption class="sr-visually-hidden">充值订单列表</caption>
            <thead>
              <tr>
                <th scope="col">订单</th>
                <th scope="col">点数</th>
                <th scope="col">金额</th>
                <th scope="col">状态</th>
                <th scope="col">退款</th>
                <th scope="col">到期</th>
                <th scope="col">revision</th>
                <th scope="col">申请</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="order in orders" :key="order.order_id">
                <td>
                  <div class="sr-mono">{{ order.order_id }}</div>
                  <div class="sr-muted">{{ order.tenant_id }}</div>
                </td>
                <td class="sr-mono">{{ order.points }}</td>
                <!-- 十进制字符串原样显示：不 parseFloat（避免精度误差） -->
                <td class="sr-mono">{{ order.cash_amount }} {{ order.currency }}</td>
                <td><span class="sr-tag">{{ order.status }}</span></td>
                <td><span class="sr-tag">{{ order.refund_status }}</span></td>
                <td>{{ formatTime(order.expires_at) }}</td>
                <td class="sr-mono">{{ order.revision }}</td>
                <td>
                  <div class="sr-table__actions">
                    <Button @click="openOrderApply('confirm_receipt', order)">申请确认收款</Button>
                    <Button @click="openOrderApply('authorize_refund', order)">申请退款授权</Button>
                    <Button @click="openOrderApply('reconcile_refund', order)">申请退款对账</Button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="ordersQuery.hasNextPage.value" class="sr-row">
          <Button :loading="ordersQuery.isFetchingNextPage.value" @click="ordersQuery.fetchNextPage()">
            加载更多
          </Button>
        </div>
        <p v-else class="sr-muted">已到末页（游标分页，不提供总数）。</p>
      </div>
    </template>

    <!-- ================= 现金账 ================= -->
    <template v-else>
      <div class="sr-toolbar">
        <div class="sr-field">
          <label class="sr-field__label" for="cash-tenant">租户 ID（可选）</label>
          <input id="cash-tenant" v-model="cashTenant" class="sr-input" />
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="cash-order">订单 ID（可选）</label>
          <input id="cash-order" v-model="cashOrder" class="sr-input" />
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="cash-kind">类型（可选）</label>
          <input id="cash-kind" v-model="cashKind" class="sr-input" placeholder="receipt / refund …" />
        </div>
        <Button @click="cashQuery.refetch()" :loading="cashQuery.isFetching.value">刷新</Button>
      </div>

      <p class="sr-banner" role="status">
        资金账<strong>不可变</strong>：没有编辑、冲正或删除入口。退款只能通过 payment 申请并走线下出款。
      </p>

      <States v-if="cashQuery.isPending.value" kind="loading" title="正在加载现金账…" />
      <States
        v-else-if="cashError"
        kind="error"
        :title="describeAdminError(cashError)"
        :description="`error=${cashError.code}${cashError.reason ? ` / reason=${cashError.reason}` : ''}`"
        :trace-id="cashError.traceId"
        retryable
        @retry="cashQuery.refetch()"
      />
      <States v-else-if="entries.length === 0" kind="empty" title="没有匹配的资金分录" />
      <div v-else class="sr-stack">
        <div class="sr-table-wrap">
          <table class="sr-table">
            <caption class="sr-visually-hidden">不可变资金账</caption>
            <thead>
              <tr>
                <th scope="col">分录</th>
                <th scope="col">订单</th>
                <th scope="col">类型</th>
                <th scope="col">金额</th>
                <th scope="col">发生</th>
                <th scope="col">确认</th>
                <th scope="col">凭证</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="entry in entries" :key="entry.entry_id">
                <td class="sr-mono">{{ entry.entry_id }}</td>
                <td class="sr-mono">{{ entry.order_id }}</td>
                <td class="sr-mono">{{ entry.kind }}</td>
                <!-- 十进制字符串原样显示 -->
                <td class="sr-mono">{{ entry.amount }} {{ entry.currency }}</td>
                <td>{{ formatTime(entry.occurred_at) }}</td>
                <td>{{ formatTime(entry.confirmed_at) }}</td>
                <td class="sr-tag">{{ entry.evidence_status }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="cashQuery.hasNextPage.value" class="sr-row">
          <Button :loading="cashQuery.isFetchingNextPage.value" @click="cashQuery.fetchNextPage()">
            加载更多
          </Button>
        </div>
        <p v-else class="sr-muted">已到末页（游标分页，不提供总数）。</p>
      </div>
    </template>

    <ApplyOperationDialog
      :key="applySession"
      :open="applyKind !== null"
      :title="applyTitle"
      :action-key="applyActionKey"
      :target="applyTarget ?? { resource_type: 'points_account' }"
      :fields="applyFields"
      :initial="applyInitial"
      :blocked-reason="applyBlockedReason ?? undefined"
      intro="金额与点数原样提交（十进制字符串），不接受前端换算；实际生效需第二人审批。"
      @update:open="(open) => { if (!open) closeApply() }"
      @applied="onApplied"
      @conflict="onConflict"
    />
  </div>
</template>
