<script setup lang="ts">
/**
 * P-007 模型（`03` AS-21 / AS-22 / AS-23）。
 *
 * 本页只做**查看 + 入口**：目录能力与凭据在 AI 域，asset 侧只有准入策略；
 * AS-22 原文「不能改 AI 目录能力/凭据」，所以这里不放任何改目录的控件。
 *
 * `GET /model-options` 有三种结局，必须分开说（否则用户会把「没配置」
 * 当成「平台坏了」）：
 * 1. 有可选项 → 列表
 * 2. 200 + 空 `items` → 「当前范围没有可用模型」（目录与策略没有交集，**不是故障**）
 * 3. 503 → `E0011/POLICY_MISSING`（未配置）或 `E0007`（依赖未就绪：DB/端口未装配）
 *
 * 不用假数据填充：`23` §4 禁止用 mock 假装接口已接通。
 */
import { computed, ref } from 'vue'
import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError } from '@/shared/api/errors'
import type {
  CustomFieldView,
  ModelAccessPolicyView,
  ModelOptionsView,
  Page,
} from '@/shared/api/types'
import States from '@/shared/ui/States/States.vue'
import Button from '@/shared/ui/Button/Button.vue'
import {
  DEFAULT_STAGE,
  MODEL_OPTIONS_MESSAGE,
  classifyModelOptionsError,
  nextPageCursor,
} from './modelState'

const MODEL_OPTIONS_PATH = '/api/v1/asset/model-options'
const POLICIES_PATH = '/api/v1/asset/model-access-policies'
const CUSTOM_FIELDS_PATH = '/api/v1/asset/custom-fields'

const session = useSessionStore()
const context = useContextStore()

const libraryId = computed(() => session.libraryId)
const stage = ref<string>(DEFAULT_STAGE)

// ---- 1. 模型选项（AI 目录 ∩ asset 准入）----
// 返回固定对象 `ModelOptions`（`31:403`），可选项在 `.items`；
// `enabled: false` + 显式按钮：模型页要指定阶段，进来就自动查会让
// 用户先看到一个他没选过的阶段的结果。
const modelOptionsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'model-options', stage.value)),
  queryFn: () =>
    api.get<ModelOptionsView>(MODEL_OPTIONS_PATH, { query: { stage: stage.value.trim() } }),
  enabled: false,
})

const modelOptionsFailure = computed(() => classifyModelOptionsError(modelOptionsQuery.error.value))
const failureMessage = computed(() => {
  const failure = modelOptionsFailure.value
  return failure ? MODEL_OPTIONS_MESSAGE[failure] : null
})
const modelOptionsError = computed(() => {
  const value = modelOptionsQuery.error.value
  return value instanceof ApiError ? value : null
})
const modelOptions = computed(() => modelOptionsQuery.data.value?.items ?? [])
const hasQueriedOptions = computed(
  () => modelOptionsQuery.isFetched.value || modelOptionsFailure.value !== null,
)

function queryModelOptions() {
  if (!stage.value.trim()) {
    return
  }
  void modelOptionsQuery.refetch()
}

// ---- 2. 准入策略 ----
const policiesQuery = useInfiniteQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'model-access-policies', libraryId.value)),
  queryFn: ({ pageParam }) =>
    api.get<Page<ModelAccessPolicyView>>(POLICIES_PATH, {
      query: { library_id: libraryId.value, cursor: pageParam, limit: 20 },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => nextPageCursor(lastPage),
  enabled: computed(() => Boolean(libraryId.value)),
})

const policies = computed(() => policiesQuery.data.value?.pages.flatMap((page) => page.items) ?? [])
const policiesError = computed(() => {
  const value = policiesQuery.error.value
  return value instanceof ApiError ? value : null
})

/** 策略里出现过的阶段名，作为输入建议（不做枚举，stage 是自由字符串）。 */
const knownStages = computed(() => {
  const set = new Set<string>([DEFAULT_STAGE])
  for (const policy of policies.value) {
    set.add(policy.stage)
    if (policy.default_stage) {
      set.add(policy.default_stage)
    }
  }
  return [...set]
})

// ---- 3. 自定义字段 ----
const fieldsQuery = useInfiniteQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'custom-fields', libraryId.value)),
  queryFn: ({ pageParam }) =>
    api.get<Page<CustomFieldView>>(CUSTOM_FIELDS_PATH, {
      query: { library_id: libraryId.value, cursor: pageParam, limit: 50 },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => nextPageCursor(lastPage),
  enabled: computed(() => Boolean(libraryId.value)),
})

const fields = computed(() => fieldsQuery.data.value?.pages.flatMap((page) => page.items) ?? [])
const fieldsError = computed(() => {
  const value = fieldsQuery.error.value
  return value instanceof ApiError ? value : null
})
</script>

<template>
  <div class="sr-page sr-stack">
    <header>
      <h1>模型</h1>
      <p class="sr-muted">
        这里只展示「AI 目录能力 ∩ 当前范围的选用权限」与只读配置视图。
        模型目录与凭据由 AI 域维护，asset 侧不提供修改入口。
      </p>
    </header>

    <States
      v-if="!libraryId"
      kind="empty"
      title="还没有选择素材库"
      description="准入策略按素材库（scope_key = library:{id}）生效。请在左侧切换到具体素材库。"
    />

    <!-- 1. 模型选项 -->
    <section class="sr-card" aria-labelledby="model-options-title">
      <h2 id="model-options-title" class="sr-card__title">可用模型</h2>

      <div class="sr-row">
        <label class="sr-field models__stage">
          <span class="sr-field__label">阶段（stage）</span>
          <input v-model="stage" class="sr-input" type="text" list="models-stages" maxlength="32" />
          <datalist id="models-stages">
            <option v-for="item in knownStages" :key="item" :value="item" />
          </datalist>
        </label>
        <Button
          :loading="modelOptionsQuery.isFetching.value"
          :disabled="!stage.trim()"
          disabled-reason="请填写阶段名（如 production）"
          @click="queryModelOptions"
        >
          查询可用模型
        </Button>
      </div>

      <States v-if="!hasQueriedOptions" kind="disabled" title="尚未查询" description="选择阶段后点「查询可用模型」。阶段是自由字符串，如 production。" />

      <States
        v-else-if="modelOptionsFailure === 'policy_missing' || modelOptionsFailure === 'catalog_unavailable'"
        kind="disabled"
        :title="failureMessage?.title"
        :description="`${failureMessage?.description}（error=${modelOptionsError?.code}${modelOptionsError?.reason ? ` / reason=${modelOptionsError.reason}` : ''}）`"
        :trace-id="modelOptionsError?.traceId"
      />

      <States
        v-else-if="modelOptionsFailure === 'fault'"
        kind="error"
        :title="failureMessage?.title"
        :description="`${failureMessage?.description}（error=${modelOptionsError?.code}）`"
        :trace-id="modelOptionsError?.traceId"
        retryable
        @retry="queryModelOptions"
      />

      <template v-else-if="modelOptions.length === 0">
        <States
          kind="empty"
          title="当前阶段没有可用模型"
          description="目录与策略都返回成功但没有交集。可以换一个阶段再查，或让管理员为该阶段启用模型。"
        />
      </template>

      <ul v-else class="models__list">
        <li v-for="option in modelOptions" :key="option.model_version_id" class="models__item">
          <span class="models__name">{{ option.display_name }}</span>
          <span class="models__meta">
            <code>{{ option.model_version_id }}</code> · {{ option.stage }} ·
            {{ option.enabled ? '已启用' : '已停用' }}
          </span>
        </li>
      </ul>
    </section>

    <!-- 2. 准入策略 -->
    <section class="sr-card" aria-labelledby="policies-title">
      <h2 id="policies-title" class="sr-card__title">模型准入策略</h2>
      <p class="sr-muted">
        作用域由服务端按当前素材库计算，客户端不能指定 `scope_key`。
        `default_stage` 是阶段名（不是布尔），同一范围只能有一个默认阶段。
      </p>

      <States v-if="!libraryId" kind="disabled" title="需要先选择素材库" />
      <States v-else-if="policiesQuery.isPending.value" kind="loading" />
      <States
        v-else-if="policiesError"
        kind="error"
        :title="policiesError.message"
        :description="`error=${policiesError.code}${policiesError.reason ? ` / reason=${policiesError.reason}` : ''}`"
        :trace-id="policiesError.traceId"
        retryable
        @retry="policiesQuery.refetch()"
      />
      <States
        v-else-if="policies.length === 0"
        kind="empty"
        title="当前范围还没有准入策略"
        description="没有策略意味着生成时选不到模型。请管理员在模型准入策略里按 (模型版本, 阶段) 启用。"
      />

      <template v-else>
        <table class="models__table">
          <thead>
            <tr>
              <th scope="col">模型版本</th>
              <th scope="col">阶段</th>
              <th scope="col">启用</th>
              <th scope="col">默认</th>
              <th scope="col">预算策略</th>
              <th scope="col">revision</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="policy in policies" :key="policy.policy_id">
              <td><code>{{ policy.model_version_id }}</code></td>
              <td>{{ policy.stage }}</td>
              <td>{{ policy.enabled ? '是' : '否' }}</td>
              <td>
                {{ policy.is_default ? `是（${policy.default_stage ?? '—'}）` : '否' }}
              </td>
              <td class="models__meta">{{ policy.budget_policy_ref || '—' }}</td>
              <td class="models__meta">{{ policy.revision }}</td>
            </tr>
          </tbody>
        </table>

        <div class="sr-row">
          <Button
            :loading="policiesQuery.isFetchingNextPage.value"
            :disabled="!policiesQuery.hasNextPage.value"
            :disabled-reason="policiesQuery.hasNextPage.value ? undefined : '已经到最后一页'"
            @click="policiesQuery.fetchNextPage()"
          >
            加载更多
          </Button>
          <span class="sr-muted">已显示 {{ policies.length }} 条</span>
        </div>
      </template>
    </section>

    <!-- 3. 自定义字段 -->
    <section class="sr-card" aria-labelledby="fields-title">
      <h2 id="fields-title" class="sr-card__title">自定义字段</h2>
      <p class="sr-muted">
        只列每个字段的最新定义版本（status=active）——改定义会插新版本以冻结历史解释，
        列历史版本会让同一字段在表单里重复出现。
      </p>

      <States v-if="!libraryId" kind="disabled" title="需要先选择素材库" />
      <States v-else-if="fieldsQuery.isPending.value" kind="loading" />
      <States
        v-else-if="fieldsError"
        kind="error"
        :title="fieldsError.message"
        :description="`error=${fieldsError.code}${fieldsError.reason ? ` / reason=${fieldsError.reason}` : ''}`"
        :trace-id="fieldsError.traceId"
        retryable
        @retry="fieldsQuery.refetch()"
      />
      <States
        v-else-if="fields.length === 0"
        kind="empty"
        title="还没有自定义字段"
        description="自定义字段用于扩展业务节点的录入项。需要时按字段类型与校验 schema 定义，定义后不可原地修改（改即新版本）。"
      />

      <template v-else>
        <table class="models__table">
          <thead>
            <tr>
              <th scope="col">字段</th>
              <th scope="col">类型</th>
              <th scope="col">必填</th>
              <th scope="col">定义版本</th>
              <th scope="col">状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="field in fields" :key="field.field_id">
              <td>
                {{ field.field_name }}
                <span class="models__meta"><code>{{ field.field_id }}</code></span>
              </td>
              <td>{{ field.field_type }}</td>
              <td>{{ field.required ? '是' : '否' }}</td>
              <td class="models__meta">v{{ field.definition_version }}</td>
              <td class="models__meta">{{ field.status }}</td>
            </tr>
          </tbody>
        </table>

        <div class="sr-row">
          <Button
            :loading="fieldsQuery.isFetchingNextPage.value"
            :disabled="!fieldsQuery.hasNextPage.value"
            :disabled-reason="fieldsQuery.hasNextPage.value ? undefined : '已经到最后一页'"
            @click="fieldsQuery.fetchNextPage()"
          >
            加载更多
          </Button>
          <span class="sr-muted">已显示 {{ fields.length }} 条</span>
        </div>
      </template>
    </section>
  </div>
</template>

<style scoped>
.models__stage {
  width: 200px;
}

.models__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2);
}

.models__item {
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  padding: var(--sr-space-2) var(--sr-space-3);
}

.models__name {
  display: block;
  font-weight: 600;
}

.models__meta {
  display: block;
  color: var(--sr-color-text-muted);
  font-size: 12px;
}

.models__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.models__table th,
.models__table td {
  text-align: left;
  vertical-align: top;
  padding: var(--sr-space-2);
  border-bottom: 1px solid var(--sr-color-border);
}
</style>
