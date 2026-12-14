<script setup lang="ts">
/**
 * AD-013 站点信息（MG-14 ~ MG-18 配置族）。
 *
 * 只声明「本域包含哪些 CFG 键」，其余全部由 MG-14 目录驱动
 * （owner / object_kind / scope / 审批 / 字段 / wired 都来自后端）。
 * 共用主体见 `features/manage-configuration/ConfigurationDomain.vue`。
 */
import ConfigurationDomain from '@/features/manage-configuration/ConfigurationDomain.vue'

/** `28` §5 的 AD-013 键集合（顺序与契约表一致）。 */
const CONFIG_KEYS = [
  'account.notification_templates',
  'account.site_profile',
  'account.runtime_guard',
] as const
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>站点信息</h1>
      <p class="sr-muted">站点公开信息、站内通知模板与运行阻断版本（CFG-031）。这三项是本仓已接线 adapter 的配置，可直接建草稿。</p>
      <!--
        解封路径的**唯一说明处**（台账 UE-perm-04）：能力早就存在（CFG-031 可编辑），
        但没有任何地方告诉运维「怎么解除封锁」，只能自己推断。
        不写这句，最常见的误判是去 `safety.pause_new_actions` 里传空数组——
        那个按钮会被 422 拒绝，而且它本来就该拒绝（空暂停 = 在审计上假装平台被保护了）。
      -->
      <p class="sr-muted">
        解除运行封锁：在本页编辑 <code>account.runtime_guard</code>（CFG-031），
        把 <code>blocked_actions</code> 置为 <code>[]</code> 后发布新版本生效。
        <strong>不要</strong>用 <code>safety.pause_new_actions</code> 表达解封——
        那个动作只负责「加阻断」，空集合会被拒绝（空暂停等于假保护）。
      </p>
    </header>

    <ConfigurationDomain :config-keys="CONFIG_KEYS" />
  </div>
</template>
