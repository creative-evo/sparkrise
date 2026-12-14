"""ai 模块**不提供客户 HTTP 路由**——这里刻意留空。

## 依据（不是偷懒，是合同要求）

### 1. `03` §4「内部命令与可靠事件」

```
| 拥有者 | 内部命令 | 必须原子/幂等的本域状态 |
| ai | invoke_model / query_invocation / cancel_invocation /
       reconcile_cost / refresh_invocation_capability | ... |
```

ai 的对外能力被定义为**内部命令**，不是资源接口。

### 2. `03` §14「模块化单体运行与入口」

「模块 port 携受信 context/当前 scope/批准/预算，源 UoW 结束后目标独立 UoW，
**禁止跨模块 SQL/ORM/Session**」——端口是**本地 typed port**，
同段还写明「无独立 gateway/九 API/服务命名发现或**内部 HTTP**」。

### 3. `03` §2 的客户 owner 白名单

> 客户接口前缀 ``/api/v1/{owner}``，owner **仅**
> account/asset/plan/production/distribution/insight/viral/conversation

没有 ``ai``。（``app/routers.py`` 的 ``MODULE_PREFIXES`` 里保留 ``ai`` 只为
「未知模块 404」判定，不代表它有客户接口。）

## 为什么不能在路由层开一个「报价 / 发起调用」

``AiCallOrchestrator.begin_call`` 必填这些**内部执行上下文**：

```
caller_service / parent_run_id / parent_step_key / parent_lease_epoch /
parent_input_hash / parent_token_limit / parent_cost_limit /
budget_period_start / budget_period_end / budget_limit
```

客户 realm 的 HTTP 请求既拿不到也不该提供它们。真开放一个
``POST /api/v1/ai/calls`` 就等于让客户端自报 ``caller_service`` 与租约 epoch，
**直接绕过预算账户与「一父步骤一个在途调用」的槽位防重**——
双倍计费、并发超支都能从这一个入口打进来。

## 那 ai 的能力从哪进来

源业务域（asset 的摄入、production 的生成、conversation 的私聊）在自己的
UoW 里调用 ``AiCallOrchestrator`` 的 ``quote`` / ``begin_call`` /
``finish_call`` / ``abort_call``，然后由 worker 真正外呼。**AI 的编排只在
orchestrator 一处**，路由层不得重新编排（``test_ai_routes.py`` 会断言这一点）。

## 客户想看 AI 任务进度怎么办

走**该任务所属业务域**的 run/task 接口：`03` §3 的
``GET /api/v1/{owner}/runs/{run_id}``，以及 §17 的
``GET /ai/tasks/{task_id}``——后者的 owner 是 **asset**，由 asset 模块 facade
提供，不是本模块。本模块的 ``ai_provider_call.call_id`` 是内部标识，
不对外暴露。
"""
