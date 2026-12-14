<script setup lang="ts">
/**
 * P-024 公开落地页。**不请求任何客户数据**，不展示匿名"真实生成"能力
 * （`23` §3：公开页无客户数据或匿名真实生成）。
 */
import { RouterLink } from 'vue-router'
</script>

<template>
  <div class="landing">
    <header class="landing__nav">
      <span class="sr-shell__brand">SparkRise</span>
      <RouterLink :to="{ name: 'login' }" class="landing__cta">登录</RouterLink>
    </header>

    <main class="landing__hero">
      <h1>从品牌素材到成片，一条流水线</h1>
      <p class="sr-muted landing__lead">
        素材库、知识来源、数字人与模型统一治理；规划、脚本、生成、编辑、分发与数据复盘
        在同一个工作台里完成。所有权限由租户管理员在服务端配置，按能力逐请求核验。
      </p>
      <div class="sr-row">
        <RouterLink :to="{ name: 'login' }" class="landing__cta landing__cta--primary">
          登录工作台
        </RouterLink>
      </div>
    </main>

    <footer class="landing__foot sr-muted">
      本页为公开介绍，不加载任何客户数据。
    </footer>
  </div>
</template>

<style scoped>
.landing {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  padding: var(--sr-space-4) var(--sr-space-5);
}

.landing__nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.landing__hero {
  flex: 1;
  display: flex;
  flex-direction: column;
  justify-content: center;
  max-width: 720px;
  margin: 0 auto;
  width: 100%;
}

.landing__hero h1 {
  font-size: 34px;
  line-height: 1.2;
}

.landing__lead {
  font-size: 16px;
  max-width: 60ch;
}

.landing__cta {
  display: inline-block;
  padding: var(--sr-space-2) var(--sr-space-4);
  border-radius: var(--sr-radius-sm);
  border: 1px solid var(--sr-color-border);
  color: var(--sr-color-text);
}

.landing__cta--primary {
  background: var(--sr-color-primary);
  border-color: var(--sr-color-primary);
  color: #fff;
  font-weight: 600;
}

.landing__cta:hover {
  text-decoration: none;
}

.landing__foot {
  font-size: 12px;
  text-align: center;
}
</style>
