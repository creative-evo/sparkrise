# 预留表与迁移元数据

返回[数据库入口](../README.md)。本文件避免把规划位置、业务激活表、Alembic工具表混计。

## 1. migration_entity_ownership_map：仅导入预留

批准批次中旧实体到目标服务/租户/ID的双向映射证据。

**定义**：DBT-065；本次五份生产基线DDL未创建本表，不应作为首期缺表补建。只有发生受审旧数据导入时才提交具体DDL/迁移计划。

| 字段 | 设计MySQL类型 | 可空 | 设计赋值 | 字段含义 | 规则 |
| --- | --- | --- | --- | --- | --- |
| map_id | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 应用生成；非自增 | 迁移归属映射主键；由应用生成稳定不透明ID，禁止复用显示名称 | PK；本表规则及关联约束 |
| source_schema | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 无；由应用显式写入 | 迁移来源schema；迁移归属映射的业务字段 | 本表规则及关联约束 |
| source_table | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 无；由应用显式写入 | 迁移来源表；迁移归属映射的业务字段 | 本表规则及关联约束 |
| source_id | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 无；由应用显式写入 | 来源业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 本表规则及关联约束 |
| target_service | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 无；由应用显式写入 | 迁移目标服务；迁移归属映射的业务字段 | 本表规则及关联约束 |
| target_id | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 无；由应用显式写入 | 带target_type的目标业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 本表规则及关联约束 |
| tenant_id | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 无；由应用显式写入 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 本表规则及关联约束 |
| workspace_id | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 工作空间标识；来源/约束见本表关系项，从明确的授权上下文取得 | 本表规则及关联约束 |
| migration_batch_id | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 无；由应用显式写入 | 迁移批次标识；来源/约束见本表关系项，从明确的授权上下文取得 | 本表规则及关联约束 |
| source_hash | BINARY(32) | 否 | 无；由应用显式写入 | 来源原始内容指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 本表规则及关联约束 |
| status | VARCHAR(24) | 否 | 无；由应用显式写入 | 本表受控业务状态；具体允许值见本行枚举规则 | 允许值：pending, validated, migrated, verified, failed, rolled_back |
| created_at | DATETIME(6) | 否 | 无DB默认；应用写UTC时间 | 记录创建时间，UTC，由受控服务写入 | 本表规则及关联约束 |
| updated_at | DATETIME(6) | 否 | 无DB默认；应用写UTC时间 | 最近修改时间，UTC；不可变记录保持创建时值 | 本表规则及关联约束 |
| revision | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 非负；业务序号/版本从1开始 |

### 预留关系

| ID | 子表列 | 目标 | 类型 |
| --- | --- | --- | --- |
| REL-107 | `tenant_id` | [account_tenant](account.md#account_tenant).`tenant_id` | LR（未激活） |
| REL-108 | `tenant_id, workspace_id` | [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | LR（未激活） |

### 设计规则

- 仅受批准迁移账号写，普通在线服务无读写权限；映射不作为跨租户绕鉴权的快捷入口。

## 2. alembic_version：迁移工具元数据

[Alembic环境](../migrations/env.py)对业务表清单比对时显式排除alembic_version；它由Alembic维护迁移版本，不在185张业务基线表、3738列或94个业务定义内。当前revision为0001_baseline。

已只读核对uv.lock锁定Alembic1.13.3与本地同版本包的runtime/migration.py：当前env.py没有覆盖version_table/version_table_pk，工具默认模型如下。它不是五份业务DDL创建的表；实际数据库结构尚未查询，仍应部署时核SHOW CREATE。

| 字段 | 工具模型类型 | 可空 | 默认 | 含义 | 键/关系 |
| --- | --- | --- | --- | --- | --- |
| version_num | VARCHAR(32) | 否 | 无应用通用默认 | 当前迁移head的revision标识；本项目基线为0001_baseline | 工具默认PK，约束命名alembic_version_pkc；无业务FK |

Alembic可用多行表示分支head，不应凭一行版本号推断全系统开发完成。MySQL实际PK名称/COMMENT仍看SHOW CREATE，不把SQLAlchemy模型约束名冒充现场结果；不得人工写版本号掩盖基线不一致。

## 3. 基础设施库

Nacos官方持久化库如启用，使用其同版本官方初始化/升级流程、独立账号和备份；不属于db/ddl-DB-*业务基线。不把业务sparkrise批次脚本当Nacos官方schema，也不把同一个MySQL实例误当只有一个数据库。
