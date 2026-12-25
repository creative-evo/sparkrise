# SparkRise Grafana使用指南

入口：https://47.117.60.42:8444/ 。使用已交付的独立Grafana账号；本文不保存密码。浏览器若有证书告警，先正确安装并核实专用CA信任，不忽略告警输入口令。部署与证书说明见[部署README第12节](../README.md#12-grafana公网运维入口)。

## 1. 日常看运行状态

登录后打开左侧Dashboards（仪表盘），进入SparkRise文件夹。右上角选择Last 15 minutes（最近15分钟），设置30秒自动刷新；排查更早故障时改成对应时间段。

| 看板 | 用途与注意 |
| --- | --- |
| 系统与中间件 | 先看up，1表示该采集目标抓取成功，0表示抓取失败；CPU/内存/磁盘面板须对应采集源已接入才有值，up=1不证明全部业务正常 |
| API / SSE | 请求量、接口延迟、SSE活动连接/拒绝/中断、ready；部分指标未产生或未接入可能No data |
| 任务 / worker / SQL恢复 | workload心跳新鲜度、probe状态、执行子存活/初始化、执行槽、Outbox积压/死信、租约续期失败 |
| AI成本 / 外发 / 备份 | 有明确“待能力接入/待运维接入”面板；暂无数据不能当0费用、0故障或已备份 |

推荐顺序：先看系统与中间件，再看任务/worker；网站卡顿查API/SSE，任务不出结果查worker/Outbox，随后查同一时间段日志。心跳持续超过30秒、Outbox等待时间持续上升、续租失败增长需排查，不能只因容器Running判健康。

## 2. 查运行日志

1. 左侧打开Explore（探索），选择Loki数据源。
2. 右上角先选最近15分钟；若无结果再按故障发生时间调整。
3. 切换到Code（代码）查询模式，输入下列查询，点击Run query（执行查询）。

查看带workload标签的日志：

```logql
{workload=~".+"}
```

查含错误关键词的日志（关键词匹配，不等于严格的日志等级过滤）：

```logql
{workload=~".+"} |~ "(?i)error|exception|traceback"
```

需要缩小范围时，在Builder（构建器）的标签选择器选择workload及实际存在的值，再查询。点击一条日志查看时间、消息及已采集字段；按故障时间和可用追踪字段交叉排查。日志可能含内部运行信息，不公开分享或把原始正文贴到无关渠道。查询先收窄时间/角色，避免长时间全量扫描。

## 3. 直接查指标

Explore中选择Prometheus，输入`up`并执行。结果1说明抓取成功，0说明抓取失败；没有结果与0含义不同。需要确认业务ready、任务与供应商状态时结合对应看板，不能用up代替业务验收。

## 4. 当前边界

此前真实公网验证已返回4看板/2数据源、Prometheus up 5条series、Loki1条日志，注销后旧session拒绝；这只是当时验证，不保证以后一直健康。浏览器此前只验证到登录页，登录后逐页点击尚未完成；Chrome证书提示与IAB自动化超时未闭合。部分CPU/AI/费用/备份等面板可能尚无生产数据，按面板说明判断。

现有Alertmanager通知接收通道尚未配置并验收“负责人收到→确认”，不能假设出现告警会自动发手机/邮箱。当前无来源IP限制/无MFA，账号仅供受权平台运维；用完退出，不将账号发给客户，不直接开放原始监控端口。

官方参考：[仪表盘时间与刷新](https://grafana.com/docs/grafana/latest/visualizations/dashboards/use-dashboards/)、[Explore日志查询](https://grafana.com/docs/grafana/latest/visualizations/explore/logs-integration/)。
