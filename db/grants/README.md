# 运行身份授权制品门禁

权威为25§25 DbPermissionManifestV1。这里的既有SQL与旧gen_grants.py按模块批量授全列CRUD，不能证明当前最小权限，**不得作为生产执行清单**。58-A未批准重写或执行旧授权生成器；保留用于对比。

初始化SQL仅建sparkrise。运行 `backend/tools/bootstrap/runtime_principals.py <manifest.json>` 仅校验计划，不连接数据库、不输出Secret/CREATE USER。支持八固定workload、精确私网IP；TLS作为强制执行门禁，Secret仅secret_ref/version。网段/主机名/ops身份尚不支持，不能放宽成通配。

table_inventory_hash编码约定：185激活表 `{table: sorted(columns)}` 按表名排序、JSON紧凑编码的SHA256。校验器不声称实际数据库已核验或审批引用已签署。正式apply另批，须核INFORMATION_SCHEMA/角色闭包/动态权限/host/TLS/文件权限、撤旧宽权限/排空回退及正反DML/DDL。旧口令若已使用仍须撤销轮换；删SQL值不等于完成安全处置。
