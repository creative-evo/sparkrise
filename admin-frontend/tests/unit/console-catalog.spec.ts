/**
 * 前端枚举镜像 ↔ 后端注册值的**漂移检测**。
 *
 * 为什么要读后端源码：这三个枚举（四岗位 / 21 个动作键 / 三个模型状态）
 * 没有任何只读清单接口——MG-14 的 `ConfigurationCatalog` 只描述 31 项 CFG，
 * MG-13 只有计数与 guard 投影。前端因此镜像了一份（`console-catalog.ts`）。
 * 镜像一旦漂移，用户端表现是「提交后 422」或「少一个可选项」，而这两种
 * 都很难在生产里被立刻发现。
 *
 * 所以这里直接解析 `admin_catalog.py` / `admin_operations.py` 的常量定义，
 * 与前端清单逐项比对：后端加/改/删一个动作键，本测试就红。
 *
 * 说明：这是**弱于**「后端出只读枚举端点」的方案。若将来有了
 * 如 `/admin-catalog/actions` 的端点，应改用它，并删掉这份源码解析。
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { describe, expect, it } from 'vitest'

import {
  CONSOLE_ACTIONS,
  MODEL_VISIBILITY_STATUSES,
  PLATFORM_ROLE_CODES,
} from '@/shared/contracts/console-catalog'

function backendSource(relative: string): string {
  // vitest 的 cwd 是 admin-frontend；仓库根在上一级
  return readFileSync(join(process.cwd(), '../backend/src/sparkrise', relative), 'utf8')
}

const CATALOG = backendSource('modules/account/api/admin_catalog.py')
const OPERATIONS = backendSource('modules/account/api/admin_operations.py')

/** 后端四个岗位常量（`ROLE_ADMIN = "platform_admin"` 这种形式）。 */
function backendRoleCodes(): string[] {
  const block = CATALOG.slice(
    CATALOG.indexOf('PLATFORM_ROLES: frozenset[str]'),
    CATALOG.indexOf(')', CATALOG.indexOf('PLATFORM_ROLES: frozenset[str]')) + 1,
  )
  const names = [...block.matchAll(/ROLE_[A-Z]+/g)].map((m) => m[0])
  return names.map((name) => {
    const match = new RegExp(`^${name} = "([a-z_]+)"`, 'm').exec(CATALOG)
    if (!match?.[1]) {
      throw new Error(`admin_catalog.py 里找不到 ${name} 的值`)
    }
    return match[1]
  })
}

/** `ACTIONS: dict[str, ActionSpec] = {...}` 块里的动作键（按定义顺序）。 */
function backendActionKeys(): string[] {
  const start = CATALOG.indexOf('ACTIONS: dict[str, ActionSpec] = {')
  const block = CATALOG.slice(start, CATALOG.indexOf('\n}\n', start))
  return [...block.matchAll(/ActionSpec\(\s*\n\s*"([a-z_.]+)"/g)].map((m) => m[1] as string)
}

/** `_MODEL_STATUSES = frozenset({"active", "disabled", "retired"})`。 */
function backendModelStatuses(): string[] {
  const match = /_MODEL_STATUSES = frozenset\(\{([^}]*)\}\)/.exec(OPERATIONS)
  if (!match?.[1]) {
    throw new Error('admin_operations.py 里找不到 _MODEL_STATUSES')
  }
  return [...match[1].matchAll(/"([a-z_]+)"/g)].map((m) => m[1] as string)
}

describe('console 枚举镜像与后端注册值一致', () => {
  it('四岗位码与 PLATFORM_ROLES 完全一致（顺序无关）', () => {
    const backend = backendRoleCodes()
    expect(backend).toHaveLength(4)
    expect([...PLATFORM_ROLE_CODES].sort()).toEqual([...backend].sort())
  })

  it('21 个动作键与 ACTIONS 完全一致（顺序也一致，便于对照阅读）', () => {
    const backend = backendActionKeys()
    expect(backend).toHaveLength(21)
    expect([...CONSOLE_ACTIONS]).toEqual(backend)
  })

  it('模型可见性三值与 _MODEL_STATUSES 完全一致', () => {
    expect([...MODEL_VISIBILITY_STATUSES].sort()).toEqual(backendModelStatuses().sort())
  })
})
