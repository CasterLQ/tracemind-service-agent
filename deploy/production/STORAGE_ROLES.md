# R4 存储账户与运行时回退

本文件是部署准备，不表示生产凭据已替换。真实验收只作用于独立测试库。

MySQL 迁移/bootstrap 使用独立运维账户。运行时按 `scripts/storage_roles.py` 为指定数据库生成逐表授权；账户创建和密码投递由运维在受保护终端完成，密码不进入命令记录、仓库或本文件。query.env、knowledge.env、worker.env 分别使用各自 MYSQL_DSN，dispatcher 使用 Worker 同类账户。不得把迁移账户写入运行时 env。

| 角色 | 可写范围 | 明确无权 |
|---|---|---|
| query-api | 会话、轮次、消息、记忆、交接、反馈、审计、checkpoint | 原件、分块、索引文档、版本、发布指针/记录、账号 |
| knowledge-api | 账号/会话认证、知识库/成员/原件/版本/发布、反馈、处理任务、旧任务和文档删除标记 | 分块、处理产物、checkpoint；运行时DDL |
| dispatcher / Worker | 处理任务/产物、旧任务、文档/分块；原件仅job_id；版本仅sources/check/manifest及审阅清空列 | 发布记录、知识库指针、原件内容、账号；运行时DDL |

所有角色有本库所需表的 SELECT。当前 MySQL 的只读表 `SELECT ... FOR UPDATE` 另需数据库范围 `LOCK TABLES`，已通过实际拒绝/允许探针验证；该权限允许影响本库可用性，不能声称具备数据库行级隔离。运行时不授予全局权限、CREATE/DROP/ALTER、GRANT OPTION。query 仍可读共享原文表，业务用户隔离依赖应用鉴权/owner/generation校验；此方案限制服务写权限，并不提供每用户数据库账户。

Milvus 共用 collection 的 owner/generation 条件和 Redis 专属队列/prefix 仍是应用约束。现有验收服务未独立启用 Milvus RBAC 或收紧 Redis ACL，不能描述为基础设施强隔离；生产应使用专用实例或在运维启用认证后配置并单独验收。禁止为了本阶段改变现有共享服务的全局认证配置。

升级顺序：停旧写入/记录积压 → 运维执行 Alembic upgrade head 到0015 → `uv run --locked python -m scripts.backfill_manifests`盘点 → 使用同一受保护配置执行 `--apply` → 核对pending/旧数据哈希/健康 → 替换各角色DSN并执行越权拒绝探针 → 开启新任务。

backfill只映射ready SQL事实，不改ID，不重建索引，不补写历史质量或人工审阅。未完成构建保留pending。配置身份无法从文档/旧profile确认时保持未知并返回VERSION_CONFIGURATION_UNAVAILABLE；当前实现只支持与已安装服务完全相同的一套Embedding/索引配置，未实现多配置客户端注册表。应恢复匹配服务配置，或从原件创建新显式版本，不得用当前默认模型替代历史模型。

旧资料/任务GET和历史个人问答继续兼容；个人上传入口保持410。LEGACY_SYNC_ENABLED=false时DELETE先202隐藏，再由SQL待办/dispatcher/Worker定向清理。当前、候选和历史显式版本整体保留，暂无安全退役/垃圾回收API；初始快照所含文档也受保护。未知/不匹配向量目标保留deleting及安全错误，不能误报deleted。初始namespace冻结后，仅可构建新显式版本。

回退优先使用新程序和expected_current发布保留的、manifest/检查/审阅均绑定的版本。新发布影响新会话，旧会话和业务运行继续固定原namespace。旧版本的历史审阅没有hash绑定时只兼容读取，不能自动升级为新的发布批准；需要从同一原件创建新候选并重新检查/审阅。0015禁止破坏性downgrade，旧程序不理解manifest且会绕过保护，不能原地写新格式数据。运行时回退需要停写并使用兼容读取程序；生产切流、镜像、TLS仍另行验收。
