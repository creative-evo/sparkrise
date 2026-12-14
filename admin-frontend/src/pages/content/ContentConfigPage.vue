<script setup lang="ts">
/**
 * AD-010 内容默认值（MG-14 ~ MG-18 配置族）。
 *
 * 只声明「本域包含哪些 CFG 键」，其余全部由 MG-14 目录驱动
 * （owner / object_kind / scope / 审批 / 字段 / wired 都来自后端）。
 * 共用主体见 `features/manage-configuration/ConfigurationDomain.vue`。
 */
import ConfigurationDomain from '@/features/manage-configuration/ConfigurationDomain.vue'

/** `28` §5 的 AD-010 键集合（顺序与契约表一致）。 */
const CONFIG_KEYS = [
  'plan.form_defaults',
  'production.generation_defaults',
  'production.timeline_templates',
  'production.export_policy',
  'production.safety_policy',
  'production.task_limits',
  'viral.rewrite_defaults',
] as const
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>内容默认值</h1>
      <p class="sr-muted">规划表单、生成/Timeline、导出与安全策略、任务限额与爆款改写默认值。</p>
    </header>

    <ConfigurationDomain :config-keys="CONFIG_KEYS" />
  </div>
</template>
