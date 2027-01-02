/**
 * 后端错误码 / 异常类名 → **用户能懂的中文**（与 `statusLabels.ts` 同源思路）。
 *
 * ## 为什么需要它
 *
 * 后端在 `run.error_code` 里回的是**机器标识**（`E0007`、`E0011`、
 * `PortNotConfiguredError`）。把它原样贴到界面上，对运营人员等于没说：
 * 「PortNotConfiguredError」既不像中文，也没告诉他「我该做什么」。
 *
 * 但**完全隐去原始码**也不行——排查时运维要凭它定位。所以这里的原则是：
 *
 * > **正文给人话，原始码留在 `title` / 括注里给排查用。**
 *
 * 这与 `statusLabels.ts` 的选择一致：那里未知状态落到「未识别状态」而不
 * 回显原值，是因为「状态」列本来就是给人扫一眼的；错误码则相反——它一定
 * 要保留，只是不该占正文位置。
 *
 * ## 不要在这里猜
 *
 * 码值是 `common/contracts/errors.py: ErrorCode` 的**冻结白名单**（主码 `E00xx`
 * 与业务码 `E1xxx`~`E7xxx` 都在那里注册）。新增码必须先在那里注册，本表跟着加；
 * 本表里没有的码落到「未知原因」+ 原码，**不编造**。
 */

/** `E00xx` 主错误码（`ReasonCode` 前半，`errors.py:34-44`）。 */
const ERROR_CODE_LABELS: Record<string, string> = {
  E0001: '提交的内容不合法',
  E0002: '登录状态已失效，请重新登录',
  E0003: '当前角色没有这个操作的权限',
  E0004: '要找的内容不存在，或不在你的范围内',
  E0005: '当前状态不允许这个操作',
  E0006: '服务内部出错',
  E0007: '依赖的服务暂时不可用',
  E0008: '操作太频繁，请稍后再试',
  E0009: '内容已被其他人修改，请刷新后重试',
  E0010: '这次提交与之前重复但内容不一致，请重新提交',
  E0011: '该能力还没有配置（定价或策略缺失）',
}

/**
 * 业务码（`errors.py` 后半的 `E1xxx`/`E2xxx`/`E3xxx`，同样在白名单里注册）。
 *
 * 只登记**当前前端真会收到**的几条；`AI-06` 合规检查是 `E2002`（品牌规则命中）/
 * `E3003`（审核不通过）/ `E1002`（needs_review 与解析失败共用）。码值文案对齐
 * 后端 `default_message`，**不自造**新码。
 */
const BUSINESS_CODE_LABELS: Record<string, string> = {
  E1002: '解析/判定未完成，需要人工复核或补充资料后重试',
  E2002: '内容不符合当前品牌规则',
  E3002: '可用点数不足，请调整任务或联系管理员',
  E3003: '内容审核未通过，请修改后重新提交',
}

/** 全部错误码标签（主码 + 业务码），`isKnownErrorCode` 也查这一份。 */
const ALL_CODE_LABELS: Record<string, string> = { ...ERROR_CODE_LABELS, ...BUSINESS_CODE_LABELS }

/**
 * 异常类名 → 人话。
 *
 * 这些是 `run.error_code` 里出现最多的几个，都是「环境/能力没配好」，
 * 不是用户操作错了。所以要明确告诉用户「**不是你的问题**」，否则他会反复重试。
 */
const EXCEPTION_LABELS: Record<string, string> = {
  PortNotConfiguredError: '后台的这项能力还没有接上（缺外部服务配置），不是你操作的问题',
  DependencyUnavailableError: '依赖的服务暂时不可用',
  UnroutableDestination: '后台任务投递失败（内部路由配置问题）',
  NotImplementedError: '这个功能后端还没有实现',
  TimeoutError: '处理超时，可以稍后重试',
  ConnectionError: '连不上后台服务，请稍后再试',
  NotFoundError: '要找的东西不存在',
  ConflictError: '数据已被改动，请刷新后重试',
  ValidationError: '提交的内容不合要求',
  // 素材解析（asset.parse）终态 error_code：BrandVault 前置条件阻断与解析阶段失败
  bv_brand_unbound: '品牌还没同步到 BrandVault，请先完成品牌同步后重试',
  bv_license_blocked: '素材缺少有效的商业授权许可，请先登记或更新许可后重试',
  bv_no_brand_profile: '素材所在业务节点没有品牌档案，请先建立品牌档案后重试',
  bv_object_missing: '素材对象清单缺失或未激活，请重新上传并校验后再解析',
  bv_version_missing: '素材版本不存在（数据异常），请重新上传',
  bv_invalid_receipt: 'BrandVault 受理回执校验失败，请稍后重试或联系管理员',
  bv_failed: 'BrandVault 解析失败，请稍后重试',
  asr_not_configured: '后台的素材转写能力还没有接上（缺外部服务配置），不是你操作的问题',
  transcript_empty: '素材转写结果为空，无法继续解析',
}

/** 兜底：既不认识码也不认识类名。 */
export const UNKNOWN_ERROR_LABEL = '原因未知'

/**
 * 把后端返回的错误标识翻成一句人话。
 *
 * @param raw `run.error_code` / `data.code` / 异常类名，任一
 * @returns 中文解释；无法识别时返回「原因未知」（**不回显原值当正文**）
 *
 * 需要展示原始码时，调用方自己放进 `title` 或括注，别塞进正文——
 * 这正是本函数存在的目的。
 */
export function errorCodeLabel(raw: string | null | undefined): string {
  if (!raw) {
    return UNKNOWN_ERROR_LABEL
  }
  return ALL_CODE_LABELS[raw] ?? EXCEPTION_LABELS[raw] ?? UNKNOWN_ERROR_LABEL
}

/** 是否是可识别的错误标识（用于决定要不要把原值放进括注）。 */
export function isKnownErrorCode(raw: string | null | undefined): boolean {
  if (!raw) {
    return false
  }
  return raw in ALL_CODE_LABELS || raw in EXCEPTION_LABELS
}

/**
 * 组合成「人话（原始码）」——**只用于日志与排查，不要渲染到页面**。
 *
 * 例如 `后台的这项能力还没有接上…（PortNotConfiguredError）`。
 * 认不出的码只回人话 + 原码，不做任何猜测。
 *
 * 页面正文一律用 `errorCodeLabel`（人话），原始码不进 DOM ——
 * 见 `shared/lib/errors.ts` 的硬规则。
 */
export function errorCodeWithRaw(raw: string | null | undefined): string {
  if (!raw) {
    return UNKNOWN_ERROR_LABEL
  }
  const label = errorCodeLabel(raw)
  return label === UNKNOWN_ERROR_LABEL ? `${UNKNOWN_ERROR_LABEL}（${raw}）` : `${label}（${raw}）`
}
