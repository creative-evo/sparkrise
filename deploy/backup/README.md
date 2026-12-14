# 单体数据、密钥与对象一致备份恢复方案

版本V6.1；2026-12-10；WL-102（架构基线WL-097）。本文为目标操作设计，不是现有backup.sh/restore.sh已适配证明；本轮未改/跑脚本或连数据库。真实执行先具体计划批准/只读确认目标与离机备份，不用旧参数直接覆盖生产。

## 1. 备份范围和切点

单sparkrise业务库全部已激活module_表采用一致快照/可验binlog或PITR水位；包括run/step/固定输入、原provider_call、点数现金/预约、Outbox/Inbox/幂等、墓碑/当前授权、Token密文版本与当前pointer，不能只备业务主表。Nacos独立官方库/已签运行快照/非敏感bootstrap单独备，不包含密钥值。Celery broker队列/unacked仅运输恢复副本，不作为资金/任务真值；已sent未终结subject仍须MySQL补派。

私有对象版本/manifest/hash/引用保留水位、当前索引physical_collection/源水位与业务快照对应；Qdrant能重建，不能先开放旧索引泄漏撤权资料。私聊备份仍敏感且有保留/删除水位，恢复前必须回放最新可验墓碑/撤权，不能把备份当删除旁路。

## 2. Key独立保管和动态Token

Secret/签名Key/Token加密KeyRing在仓库/镜像外最小只读挂载，不随普通DB包明文打包/上传。使用受审成熟加密备份工具和独立backup用途FILE凭据，解锁材料/加密KeyRing归档在不同故障域/独立保管，访问/轮换/销毁需审计和不同人复核。不能只保密文DB不保旧key_id解密能力；同机另目录/同账号云盘不是充分独立副本。

DBT094 Token密文封存ref/key_id/AAD/nonce/schema，pointer和原操作/unknown须同业务切点；旧Key至少覆盖当前/在途/保留备份引用，先验证新Key读取/重封装再退役。密文虽非明文仍敏感。恢复工具可受审按原environment AAD作离线解密验证，不把生产Token交普通staging应用或为能解密改AAD；演练环境固定guard暂停/出网封锁，仅验证完整性，不调用真实平台/银行/模型。

## 3. 恢复顺序与验收

隔离空环境→验证备份/manifest/Key归档/时间水位→单库schema/表与必要Nacos配置→验证Key/ref/密文可解密→先墓碑/权限/当前guard/账本和原费用→对象版本/hash/索引水位→原Outbox/Inbox/未知外部/Token状态收敛→重建索引/运输→评审后开放。越界/丢水位/Key不可解/余额不守恒/原外部已受理未知都阻开放，不能设failed/免费再跑。

验收逐表行数/摘要/FK/UK/NULL/索引、现金点数守恒、源/目标事件水位、私聊不复活、当前Token指针/原刷新操作/到期、原call不重复、对象可取/私有CDN撤权、单writer及RPO/RTO。离机恢复须真实演练/责任人签署，不以ZIP CRC或SQL导入成功代业务恢复通过。

## 4. 迁移、回退与事故

旧九库若真实存在按25§23映射owner_db.table→sparkrise.owner_table、原ID/事件/墓碑不换，停旧claim/追平/单writer切换，保旧库只读取证；无旧系统直接新建。新写后不能用旧快照回退抹银行/模型费用/新订单/删除。Redis丢窗从未终结DB原意图补派、先查原call/Job，不新收费key。Key泄露先停相应用途/撤销轮换/核影响，不靠删Git行当处置。

KMS/Secret服务和K8s仅未来触发后的单独计划，当前无云CMK/DEK/代理必选依赖。宿主root可读文件Key、跨故障域同时丢失、供应商无查单/银行证据未知为残余风险；32/33真实门禁和部署§12/13适用。原脚本/cron/历史DEV“已验”不是本版验收，实际恢复全部not_run。

WL-097 Celery恢复：不备Celery结果库（未启用），Kombu内部key不手工改写/裁剪；SQL Outbox dead及原call/已提交step是恢复证据，Redis丢sent也需对账补派。恢复测试须用隔离环境真MySQL/Redis/prefork/控制器及Key归档，先墓碑/权限/账本后原意图，新旧执行器禁止并跑。T-CEL07/15与37§16报告、33 EV06共同验收；真实备份脚本未改/未跑。

## 5. WL-099：42号备份建议纠错与旧脚本隔离

**WL-114 更新**：`backup.sh` / `restore.sh` **已适配单库 `sparkrise`**（`DATABASES=(sparkrise)`，含九前缀分布检测），并已完成端到端恢复验证（建表 3 行含中文 → 备份 → DROP → 恢复 → 数据完整）。Redis 备份改为目标 `sr-target-redis-work` 的 AOF。**原「仍列九旧业务库、未适配」的表述已作废。**

目标主备份为整个业务库所有激活前缀表一个事务一致快照及可验证binlog/PITR水位，Nacos官方库单独维护。单纯按account_/asset_等前缀分别dump会跨时间点，不能称等价主灾备；前缀筛选只受审模块迁移/排障工具，在明确停写/一致切点和引用校验后使用，不替代主恢复包。字段/Key/对象/墓碑/原费用水位仍§1～3。

**WL-114 更新**：旧 10 库与旧 4 Redis 已于 WL-111 **退役删除**（用户明确批准「可以删除」），删除前做了 836K 整实例备份并验证可解析，账号清单存档。以上「保旧库只读取证」的表述为退役前状态，现已执行完毕。

仍有效的规则：不删 Nacos 官方库或系统库；恢复不能原地覆盖生产/清 AOF；不能用旧脚本的历史成功记录当当前验收（本次恢复演练是新跑的，见 `deploy/README.md`）。

S0-I计划修改既有脚本/初始化/必要Compose，需实际diff、目标host/DB、测试和回退另批；本轮只文档，文件SHA保持。T-G42-08及EV06验证全库切点、原call/墓碑/账本/Key/对象和故障回退，未运行前保not_run。

## 6. WL-102：单库快照、binlog/PITR和Redis退役证据

### 6.1 两种备份包与最小权限

业务恢复包必须一次一致快照覆盖sparkrise所有激活表（不是按九前缀分别dump），并记录真实已激活表/迁移head、对象版本/墓碑/账本/Token Key引用/原call和源binlog坐标；Nacos官方库单独标明实际名称及恢复配置水位。mysqldump生产路径为已锁8.4客户端、single-transaction/quick/routines/events/triggers及source-data=2记录坐标，具体GTID选项与权限在S0-I真环境锁定，不能盲照命令字符串宣称适用于所有实例。若有非事务业务表或期间DDL/账号变更不能保证快照，先受审停写/冻结DDL或使用已验全实例备份，不把single-transaction当任意引擎/DDL一致性保证。

PITR完整恢复包在专属于本项目且范围经批准的MySQL实例制作：冻结DDL/账号变更，取得可验证全实例基础快照及用户/角色/授权元数据、所有需恢复的业务/基础设施库清单和连续完整binlog。只备sparkrise后盲回放包含其他库的全实例binlog不合法；也不默认用mysqlbinlog的database过滤当跨库事务隔离。若实例共享其他项目或不能制作同切点全实例包，PITR上线门禁保持blocked，先隔离专用实例或另审完整范围；不能把业务dump+缺库日志称已具PITR。

常规业务backup与整实例取证/PITR任务分身份/范围，binlog流只读用途亦独立；运行账号不授全局SUPER/FILE/GRANT OPTION。backup最小权限按实际选项核定SELECT/SHOW VIEW/TRIGGER/EVENT及必要坐标读取/短锁权限，必要RELOAD/FLUSH_TABLES或REPLICATION CLIENT明确短期用途、避免全局ALL；no-tablespaces等选项在兼容验证后减少不必要PROCESS权限。binlog远端读取仅必要REPLICATION SLAVE（官方权限名）/REPLICATION CLIENT，不授写库/任意文件。还原身份仅隔离恢复环境使用，账号/授权快照可能含认证hash，须同Secret等级加密独立管控，不能贴报告/日志。密码通过只读客户端option/Secret文件，不入命令行/-p值、环境dump或镜像。

### 6.2 备份manifest与可靠成功判据

拟交付backup.sh生成BackupManifestV1并签署hash，字段为schema_version、backup_id、environment、source_server_uuid、mysql_version/image_digest、scope（business/full_instance）、精确database/table清单及schema_heads、UTC snapshot_start/end、source binlog file/position与GTID集合、对象/墓碑/账本/Token-Key-ref水位、安全加密key_ref、制品别名/字节数/SHA256、归档连续区间、验证状态/时间/执行责任人和restore证据引用。只refs/hash/水位，不含Token/Key/问答/明文账号认证。manifest是受限运维制品，不新增业务表/公开DTO或可执行URL/SQL。

管道必须pipefail/各段exit检查、错误日志安全保留/告警，不能2>/dev/null吞dump失败而只看gzip成功。写入唯一临时文件、检查非空/完整退出/加密hash/manifest后原子封存，再验证离机对象hash；不使用通配符取“任意最新包”或覆盖之前成功包。gzip -t只证明压缩容器完整，dry-run只证明计划，均不能代真恢复。最小验收是在隔离同版本实例真正导入并核表/约束/账本/墓碑/Key/对象/原回执，再记录restore_verified；未验证包不能给删除或生产切流背书。

### 6.3 连续binlog归档与PITR验证

基线初值：每日一份经验证基础快照，binlog从该快照记录的file/position或已批准GTID连续归档到独立故障域；生产建议归档延迟告警60秒为待签目标，并非当前RPO。日志格式ROW/校验、server UUID/ID、binlog启用/保留、GTID模式及工具补丁在S0-I preflight核锁；缺文件/位置/事件校验或重连间隙则链标invalid并告警，不标成功。归档器是运维作业/连接，资源另算，不偷偷计进18应用DB池。

交付deploy/backup/archive-binlog.sh使用锁定mysqlbinlog原始日志读取能力与单写归档锁：按受信原server UUID接续已验游标；新片段写唯一临时对象、校验完整事件/位置范围和hash后原子提交manifest，再推进last_archived。重连/轮转/截断/同名异hash不得覆盖已封包；重复区间校验后去重，空洞保持blocked，断点续传和工具raw模式的实际语义必须故障实测。源日志保留至少覆盖基础快照间隔＋最长归档中断＋已签恢复窗，未证离机连续性不得自动purge；业务/隐私保留EXT12/16约束另核。

恢复必须选唯一backup_id＋manifest_hash＋已审目标GTID/事件边界；以UTC解释时间但最终以完整提交事务的文件/position或GTID边界定点，不截半事务/只按本地时钟猜位置。仅隔离恢复实例载入全实例基础包并顺序重放连续日志，严禁连生产执行恢复；启用与源兼容的恢复模式/GTID状态后比对目标水位/表/授权/账本/墓碑/原调用。成功后再提取目标业务状态/评审切换，不能恢复系统账号覆盖线上当前权限或将旧Nacos签名水位倒退放行。

故障例必须含“基础快照后写入A→B→C、恢复到B只含A/B”、缺一段binlog、校验破坏、轮转/archiver重启、源server UUID改变、重复日志、UTC边界、并发DDL/账号变更、恢复晚于原删除/外部调用等。真实外部副作用不会随PITR撤销，恢复后先最新可验墓碑/权限与原call/银行对账，再开放；不能把数据回到B当现实平台也回到B。

### 6.4 Redis卷与回退

旧四Redis卷是受限取证/运输副本，不是业务真值。新cache/work用新卷，旧卷不导入新session/图状态，旧broker/PEL只帮助映射原SQL意图；停止、保留/销毁与容量/维护窗/观察/回退唯一部署§16。对旧卷应保存停止时点/卷ID/配置/快照hash和加密离机证据，保留至少已签窗口且未闭合原call不得删；备份成功也不等于具备删除授权。

新target已产生费用/墓碑/Token或外部动作时，禁止恢复旧库/旧Redis覆盖或用git checkout HEAD抹本机未提交内容；回退先停新准入、保所有新事实、用已验证兼容制品及精确变更前制品快照。回退时间/损失只能按演练报告，不声称零损失/完全可逆/5分钟。43四工作包仅待审，当前backup/restore/archive脚本均未按本轮实现或运行。

依据：[mysqldump](https://dev.mysql.com/doc/refman/8.4/en/mysqldump.html)、[PITR](https://dev.mysql.com/doc/refman/8.4/en/point-in-time-recovery-binlog.html)。具体备份/权限/GTID及真实恢复成功仍S0-I/EV06验证，本文无实际数据库操作。

WL-102备份细节补充：work选AOF/everysec、关闭RDB自动save；Redis8多文件AOF须按实际appendonly目录manifest/base/incr完整集合和停止/重写一致点归档，不只复制一个appendonly.aof或在重写中拷任意文件。旧四停用后卷取证仍敏感，30天只是候选保留，实际保留/必要清理按EXT12/16签署，不能冒充法定最低值。BackupManifest的hash必须记入独立受控审批/审计记录并同加密包/离机hash验证；“签署”是运维批准及真实性校验，不复用应用task/config私钥或凭自存SHA证明可信。若增加密码学签名工具/purpose，先在受审Secret/Key清单与manifest schema明确注册/锁版本后实现，不用隐含自研密码协议。

## 7. 58-A当前脚本状态（2026-12-14，覆盖历史“已适配/已恢复”对现制品的推断）

旧脚本含无认证BGSAVE、复制重写中的AOF/运行中Derby、吞错、停止容器后exec和误标成功；已移除这些危险执行路径，**当前只提供计划/本地制品校验，不生产备份、不执行恢复**。这是A2安全收敛，不是D2完整实现；上述历史记录按当时版本解释。

- `bash backup.sh` / `bash restore.sh` 默认plan，无.env载入、Docker调用、凭据读取、自动轮转或删除。
- `bash backup.sh --validate <包目录> <backup_id> <独立批准manifest SHA256>` 验证manifest.json字节hash/精确ID及artifacts逐件alias/bytes/sha256，拒绝重复键/路径穿越/symlink/多余文件/缺件/错hash。alias是包内相对路径，不执行SQL/URL。此为BackupManifest制品完整性子集，**不证明schema/水位/签署可信/加密可解/业务恢复**，不生成另一份完整manifest合同。
- `bash restore.sh --validate <包目录> <backup_id> <独立批准manifest SHA256> <isolated-目标ID> <批准目标逐行白名单文件>` 先核目标再做上述校验，不连接目标。白名单文件须由受控运维保存，本地文本不能证明实际目标隔离；真实连接还需D2核server UUID/环境/网络。
- 仅`--plan/--validate`受支持。旧all/mysql/minio/redis/--dry-run/交互YES等参数均退出非零；不默认为all，不用“latest”，不再对已停容器exec。校验成功明确restore_verified=false/production_ready=false。

D2仍必须交付§6完整快照/连续binlog/加密离机/对象Key墓碑账务、受审只读client option file与Redis认证一致点、停止卷受限helper、Nacos一致导出及真隔离恢复。**当前不能给生产部署或删除数据背书**。A不执行实际备份/还原/容器/DB；bash语法与合成包反例验证单独记录。
