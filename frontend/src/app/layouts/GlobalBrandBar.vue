<script setup lang="ts">
/**
 * 顶栏品牌条（原型 `SparkRise(2).html:366-371,1122-1132` 的 `renderGlobalbar`）。
 *
 * 结构逐项对齐原型：
 *   `当前品牌` 小标签 + `[首字方块]品牌名`（.gb-brand） + `›` +
 *   `项目名 · N 素材`（.gb-proj）
 * 右侧的 `品牌项目管理` 与显示名/退出在 `AppShell` 里（它们属于壳的动作区，
 * 不是「当前上下文」的展示）。
 *
 * 只读：品牌 / 项目**不进会话范围**（`AC-05` 不认这两个维度），本组件不调用
 * `switchScope`、不写 session。切换品牌/项目仍由 `/assets` 的品牌下拉与项目 chip
 * 完成，两者共用 `useBrandProjectStore` 的同一份选择，所以顶栏会立刻跟着变。
 *
 * 降级（每一支都有明确文案，不留空白、不写假的 0）：
 *   无素材库 → 「未选择素材库」+ 去素材库页的入口；
 *   加载中 / 无品牌能力 / 读取失败 → 「—」；
 *   库内确实没有品牌 → 「暂无品牌」；
 *   节点还没读到 → 省略 `· N 素材`。
 */
import { RouterLink } from 'vue-router'

import { useBrandProjectData } from '@/features/brand-context/useBrandProjectData'

const { state, brandName, brandInitial, projectName, assetCount } = useBrandProjectData()
</script>

<template>
  <div class="sr-gb" data-testid="global-brand-bar">
    <span class="sr-gb__label">当前品牌</span>

    <template v-if="state === 'no-library'">
      <span class="sr-gb__empty" data-testid="global-brand">{{ brandName }}</span>
      <RouterLink class="sr-gb__link" to="/libraries">去素材库页新建</RouterLink>
    </template>

    <template v-else>
      <span class="sr-gb__brand" data-testid="global-brand">
        <span v-if="brandInitial" class="sr-gb__sw" aria-hidden="true">{{ brandInitial }}</span>
        {{ brandName }}
      </span>

      <template v-if="state === 'ready'">
        <span class="sr-gb__sep" aria-hidden="true">›</span>
        <span class="sr-gb__proj" data-testid="global-project">
          {{ projectName }}<template v-if="assetCount !== null"> · {{ assetCount }} 素材</template>
        </span>
      </template>
    </template>
  </div>
</template>
