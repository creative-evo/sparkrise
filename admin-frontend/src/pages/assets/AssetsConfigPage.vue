<script setup lang="ts">
/**
 * AD-011 素材策略（MG-14 ~ MG-18 配置族）。
 *
 * 只声明「本域包含哪些 CFG 键」，其余全部由 MG-14 目录驱动
 * （owner / object_kind / scope / 审批 / 字段 / wired 都来自后端）。
 * 共用主体见 `features/manage-configuration/ConfigurationDomain.vue`。
 */
import ConfigurationDomain from '@/features/manage-configuration/ConfigurationDomain.vue'

/** `28` §5 的 AD-011 键集合（顺序与契约表一致）。 */
const CONFIG_KEYS = [
  'asset.model_access',
  'asset.upload_policy',
  'asset.ingestion_policy',
  'asset.retrieval_policy',
  'asset.retention_policy',
  'asset.hierarchy_defaults',
] as const
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>素材策略</h1>
      <p class="sr-muted">上传/解析/检索/保留策略与新库层级模板、模型可见范围。</p>
    </header>

    <ConfigurationDomain :config-keys="CONFIG_KEYS" />
  </div>
</template>
