<script setup lang="ts">
/**
 * AD-012 平台集成（MG-14 ~ MG-18 配置族）。
 *
 * 只声明「本域包含哪些 CFG 键」，其余全部由 MG-14 目录驱动
 * （owner / object_kind / scope / 审批 / 字段 / wired 都来自后端）。
 * 共用主体见 `features/manage-configuration/ConfigurationDomain.vue`。
 */
import ConfigurationDomain from '@/features/manage-configuration/ConfigurationDomain.vue'

/** `28` §5 的 AD-012 键集合（顺序与契约表一致）。 */
const CONFIG_KEYS = [
  'distribution.integration_defaults',
  'distribution.publish_defaults',
  'insight.sync_policy',
  'insight.report_template',
  'conversation.reply_limits',
  'conversation.retention_policy',
] as const
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>平台集成</h1>
      <p class="sr-muted">分发集成与发布默认值、洞察同步策略与报告模板、会话限额与保留策略。</p>
    </header>

    <ConfigurationDomain :config-keys="CONFIG_KEYS" />
  </div>
</template>
