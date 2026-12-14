/**
 * 上传前的**本地**类型/大小校验与内容指纹。
 *
 * ## 为什么前端还要再判一遍
 *
 * 后端 `common/storage/__init__.py` 的 `assert_content_type` / `assert_size`
 * 是唯一真值，一定会在签发前拒掉不合规的请求。但「拒」发生在**用户已经
 * 选完文件、点了上传**之后：网盘里 400MB 的 .mov 传一半失败，用户白等。
 * 所以这里**只做提前量**，规则是「不许比后端更宽松」：
 *
 * - 白名单是后端 16 项的**副本**。它可能落后于后端（后端加新类型时这里
 *   就是旧的），所以它是「提早提示」而不是「授权判定」——通过这里不代表
 *   后端会过，只是少一次白跑。
 * - 上限 `MAX_OBJECT_BYTES` 同理。
 *
 * 反过来说：这里放行的文件如果后端拒了，按后端 `message` 原样提示，
 * 不改成自己的措辞（避免出现「前端说可以，后端说不可以」两套话术）。
 */

/** 后端 `ALLOWED_CONTENT_TYPES` 的副本（`common/storage/__init__.py`）。 */
export const ALLOWED_CONTENT_TYPES: readonly string[] = [
  // 图片
  'image/jpeg',
  'image/png',
  'image/webp',
  'image/gif',
  'image/avif',
  // 视频
  'video/mp4',
  'video/quicktime',
  'video/webm',
  // 音频
  'audio/mpeg',
  'audio/wav',
  'audio/aac',
  // 文档 / 数据
  'text/csv',
  'application/json',
  'application/pdf',
  'application/zip',
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
]

/** 后端 `MAX_OBJECT_BYTES`：512 MiB。签名时就拒，不等传完。 */
export const MAX_OBJECT_BYTES = 512 * 1024 * 1024

/**
 * 浏览器 `File.type` 为空时的扩展名兜底。
 *
 * 为什么需要：Windows 上 `.csv`/`.mkv`/`.wav` 经常给出空 MIME（注册表缺项），
 * `file.type === ''` 并不是「非法文件」，只是系统没登记。直接拒掉会让用户
 * 完全无法上传这些常见格式。这里只补**白名单里已有的类型**，不做猜测式映射。
 */
const MIME_BY_EXTENSION: Record<string, string> = {
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  png: 'image/png',
  webp: 'image/webp',
  gif: 'image/gif',
  avif: 'image/avif',
  mp4: 'video/mp4',
  mov: 'video/quicktime',
  webm: 'video/webm',
  mp3: 'audio/mpeg',
  wav: 'audio/wav',
  aac: 'audio/aac',
  csv: 'text/csv',
  json: 'application/json',
  pdf: 'application/pdf',
  zip: 'application/zip',
  xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}

/** 推导文件 MIME：先信浏览器，空值再按扩展名补；仍未知返回 null。 */
export function resolveMime(file: { name: string; type: string }): string | null {
  const declared = (file.type || '').split(';')[0]?.trim().toLowerCase()
  if (declared) {
    return declared
  }
  const ext = file.name.includes('.') ? file.name.split('.').pop()?.toLowerCase() : ''
  return (ext && MIME_BY_EXTENSION[ext]) || null
}

export type FileRejectionReason = 'mime' | 'size' | 'empty'

export interface FileValidation {
  ok: boolean
  /** 校验通过时的 MIME（已兜底推导）；失败时为 null。 */
  mime: string | null
  reason?: FileRejectionReason
  message?: string
}

/**
 * 校验单个文件。**纯函数**，不发请求——测试里直接断言它不产生副作用。
 */
export function validateUploadFile(file: { name: string; type: string; size: number }): FileValidation {
  const mime = resolveMime(file)
  if (!mime || !ALLOWED_CONTENT_TYPES.includes(mime)) {
    return {
      ok: false,
      mime: null,
      reason: 'mime',
      message: `不支持的文件类型${mime ? `（${mime}）` : ''}；支持图片、音视频、CSV/JSON/PDF/Excel/ZIP`,
    }
  }
  if (file.size <= 0) {
    return { ok: false, mime, reason: 'empty', message: '文件为空，无法上传' }
  }
  if (file.size > MAX_OBJECT_BYTES) {
    return {
      ok: false,
      mime,
      reason: 'size',
      message: `文件超过上限（${formatBytes(MAX_OBJECT_BYTES)}）`,
    }
  }
  return { ok: true, mime }
}

/**
 * 计算 SHA-256（小写 hex）。后端 `AS-08` 要求申请时就带 `^[0-9a-f]{64}$`。
 *
 * 内存说明：WebCrypto 没有流式摘要，必须整块读进内存再算，峰值约为文件大小
 * 的两倍。512MiB 上限下这是可接受的（超出的文件前面已被 reject），但它是
 * 「大文件先算哈希会顿一下」的原因——所以 UI 把这一步显示成独立阶段
 * 「计算校验值」，而不是让进度条假装在传。
 */
export async function sha256Hex(file: Blob): Promise<string> {
  const buffer = await file.arrayBuffer()
  const digest = await globalThis.crypto.subtle.digest('SHA-256', buffer)
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

/** 字节数的人类可读形式（1024 进制）。 */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return '0 B'
  }
  const units = ['B', 'KB', 'MB', 'GB']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  const digits = value >= 100 || unit === 0 ? 0 : 1
  return `${value.toFixed(digits)} ${units[unit]}`
}
