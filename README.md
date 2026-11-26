# 知迹服务助手 · TraceMind Service Agent

**2026-11-15当前数据效果评估完成**。图谱受控专项减少3次Embedding及3次预算耗尽，Chat输入Token约增加105%，接口中位延迟约增加7.1%；整体人工正确率增益待配对证据。报告与可复现依据见[70效果评估](docs/70-KG06效果评估与演进结论.md)。

**2026-11-15 KG-05正常问答工程闭环完成**。知识库可选择图谱增强检索，支持完整路径与引用、条件保留、预算及失败回退。501项Python、46项前端及构建通过，真实服务同预算比较每模式3次，人工质量增益待评价。见[68实施及验收](docs/68-KG05图谱增强问答实施及验收.md)。

**2026-11-15 KG-04基础关系查询**已实现同型号/手册版本的限定两跳查询和原文查看API，保留关系方向、条件、极性及来源，并提供截断和未解决冲突标记。接口、范围和容量测量见[67实施及验收](docs/67-KG04基础关系查询实施及验收.md)。

**2026-11-15 KG-03后端工程与隔离联调完成**。新增MySQL图谱快照、协议3异步构建、v3清单、质量报告及管理API，并接入版本检查、显式图谱审阅和发布回滚。真实Linux Worker完成官方样本9实体/9断言，匹配已有人工参考。接口、部署与验证见[66实施及验收](docs/66-KG03版本与管理闭环实施及验收.md)。

**2026-11-15 知识图谱首批KG-01/KG-02当前范围阶段验收通过**。独立公开样本实体27/27、关系29/29正确，最终受控候选实体21/21、关系21/21符合人审参考及明确等价结论，指定条件/步骤案例完整、跨范围错误合并0。S03原3条越界推荐已按人审删除并落实来源约束。范围、显式配置和原失败记录见[65验收关闭](docs/65-KG语义抽取修复与集中复验.md#最终人工复核与关闭结论)。

**2026-11-14 知识图谱首批工程交付**采用已确认的MySQL，提供五类实体/七种关系schema、来源与字符跨度校验、候选抽取单元和离线入口。手册原件放入`data/knowledge-graph/manuals`。独立真实服务上的合成手册完成6实体/8关系结构与来源核验，重复运行模型请求0。见[58实施与使用](docs/58-KG01与KG02语料Schema及抽取溯源实施.md)。

**2026-11-14 R5已按冻结门槛完成当前Redis范围的阶段验收。** 最终开发集来源命中23/23，修复后16题同题回归来源命中11/12，H11保留失败。人工正确且条件完整11/12、39/39事实断言受引用支持，未知/澄清及权限版本检查通过。375项Python/42项前端测试通过。见[56最终复验](docs/56-R5真实资料评估启动与方案.md#r5最终工程复验与人工审阅2026-11-14)。

**2026-11-13 R4版本与历史兼容阶段验收完成。** manifest/检查/审阅/发布哈希绑定、0015增量迁移、历史兼容快照与异步清理已交付；真实MySQL发布竞争、双query进程与持久checkpoint恢复、受限SQL角色及Linux清理通过。Python353通过/3项既有失败，R4补查修复了过期清理提交和快照缺失哈希的校验，前端42通过。模型为明确合成替身，生产切流/TLS仍后置。见[55验收与边界](docs/55-R4版本与历史兼容实施及验收.md)。

**2026-11-13 R3工程实施与阶段验收完成。** v2预览/构建/检查、0013/0014增量迁移、独立HTTP/投递/Worker及前端刷新恢复已交付。真实MySQL/Redis/Milvus/Linux Worker停写切换演练、撤权清理、进程恢复、角色指标/健康和OTLP父子链路通过；Python335通过、3项既有失败，前端42通过。角色镜像重建、生产Caddy/TLS和正式流量切换按用户要求后置，模型使用明确合成服务。见[54最终记录](docs/54-R3异步流水线实施计划与记录.md#r3补验收完成2026-11-13)。下方R0–R2记录按对应时点理解。

**2026-11-13 R2后端职责与事务拆分及阶段验收完成：**见[53实施与验收](docs/53-R2后端职责与事务拆分实施与验收.md)。查询/入库、任务提交/投递/执行已拆分，RagRuntime保留兼容；独立MySQL库复现并修复版本构建自锁，构建到发布串行流程通过。全量Python 294通过、3项既有失败；OpenAPI/SQL保持，wheel角色导入与生命周期通过。R2-08真实MySQL首次并发构建、并发确认、撤权/退出/轮换及应用关闭后SQL核对通过；修复撤权后答复仍持久化的遗漏。容器和生产验收后置。

**2026-11-13 R1前后端分离已交付：**见[52实施与验收](docs/52-R1前后端分离实施与验收.md)。Web独立构建/运行，API默认不再托管页面，统一客户端与契约校验、两套产物及回退方法就绪；浏览器登录、上传预览、问答引用、SSE观察/重试和退出通过。38项前端测试通过；完整Python unit范围282通过、3项既有失败，新契约检查随后定向通过。模型/向量为显式替身，Docker/TLS及真实依赖部署未验收。

**R0基线及重构设计**见[51基线与契约](docs/51-R0基线与契约交付记录.md)、[49架构设计](docs/49-RAG重构架构设计.md)和[50迁移清单](docs/50-RAG重构迁移与验收清单.md)。R4结果见55，R5验收见56，设备手册知识图谱设计见57，KG-01/KG-02当前范围验收见65，KG-03后端及管理契约交付见66。接手入口为[SESSION_HANDOFF](docs/SESSION_HANDOFF.md)。

**2026-11-03 入库入口已统一：**新资料只经知识库原件上传、预览和后台构建/版本发布。个人同步上传、异步上传及任务重试返回410；已有个人资料和会话保留读取、删除。服务助手发起时必须选择有权访问的知识库，运行固定索引，建单确认复核成员与引用。详见[44实施与验证](docs/44-统一知识库入库实施与验证.md)。下方批次记录和旧个人入库命令按历史记录理解。

**2026-11-03第四批核心交付：**账号会话/撤销、权限发布审计、HTTPS部署包、SQL备份/隔离恢复与向量重建命令、告警/只读容量探针。主库0012，40项定向测试、4项探针测试、29项既有前端状态测试通过；真实MySQL账号联调与30表恢复通过。用户另有云服务器，明确部署后置；镜像/TLS/通知/真实向量重建与业务试运行仍待执行，不能称生产验收完成。见[41运行与交付](docs/41-第四批部署与运行保障.md)、42恢复、43部署。以下阶段状态保留为历史。

**2026-11-03第三批首版已交付：**独立版本索引、切分预览确认、检索检查/人工审阅后发布与回退、持久会话版本绑定、用户反馈/回归题、人工结论审核原件。主库0011，32项定向测试与真实Linux Worker/模型小闭环通过。前端新增“版本与质量”，已构建，尚未逐项浏览器验收。见[40运行与边界](docs/40-第三批知识版本与质量闭环.md)。生产认证、备份恢复与业务质量验收留待第四批。以下早期状态作为历史保留。

**2026-11-03第二批已交付：**[人工接管与工作台优化](docs/39-第二批人工接管与工作台优化.md)。独立人工处理授权、最小交接摘要、认领/回复/结案、会话AI控制权；工作台分为问答、资料构建、人工队列和成员管理。主库0010，真实MySQL并发及隔离浏览器闭环通过，本轮无付费模型调用。

**2026-11-03：**[第一批知识库建设已交付](docs/38-第一批知识库建设运行与验证.md)：私有知识库、成员角色、原件保留、清洗/切分预览、异步构建、指定库问答。主库0009，真实Worker与模型闭环通过；开发认证边界仍保留。[后续四批方案](docs/37-知识库与应用闭环四批实施方案.md)已记录。

最新landing交付：[型号/版本过滤与结构化后台导入](docs/34-资料范围与后台切分运行指南.md) · [公开资料25题实测](docs/35-公开资料25题评估报告.md)。Worker已统一执行任务快照，结构切分现可与异步导入并用；评估保留M01失败和未审语义指标。

知识库、人工接管、知识版本与运行保障四批首版已交付，详见[四批实施方案](docs/37-知识库与应用闭环四批实施方案.md)及各批验证记录；云部署、真实向量恢复和业务试运行仍待执行。

基于LangGraph的技术支持Agent，结合设备/工单业务查询、带来源知识检索和用户确认后的可靠建单。原知识问答和可关闭记忆继续保留。

新增[数据画像与结构切分](docs/32-数据画像与结构切分实施记录.md)：本地零模型调用画像、两策略预览、章节路径引用与切分版本校验。默认保持chars；结构切分与异步导入的后续集成见[运行指南](docs/34-资料范围与后台切分运行指南.md)。

**2026-11-02业务扩展已交付：** [运行与5分钟演示](docs/29-业务型Agent运行与演示.md) · [实测与交付边界](docs/30-业务型Agent交付与验证.md)。启动加 `-EnableSupport`；旧A–I冻结包保留，分发名 `tracemind-rag`、导入包 `retrieval_graph` 保留兼容。

**当前：A–I工程能力已交付，冻结标识 `20261102-final-01`。** Vue工作台、持久SSE、Linux Celery导入、Jaeger调用链和Grafana指标面板均已有真实联调证据。I阶段完整回归235项通过、6项显式跳过，已满足用户100项工程验收规则；本轮只补最小真实闭环与交付审计。

- [10分钟演示与最小验收](docs/26-最终演示脚本与验收清单.md)
- [版本冻结、交付包与能力边界](docs/27-版本冻结与交付记录.md)
- [指标面板运行说明](docs/25-I指标面板运行与验收.md) · [后台导入运行说明](docs/23-H后台导入运行与验收.md)

C4生成答案逐断言语义审阅仍未完整结项，缺失指标保持null；真实小基准和工程测试不代表生产质量。默认可选功能按运行参数开启，凭据只保存在本地。

## 文档

- [新对话项目交接](docs/01-项目交接与当前状态.md)：先了解当前实现、运行入口、验收状态与待办。
- [文档导航](docs/README.md) · [三批计划](docs/02-项目总体实施计划.md)
- [批次 A](docs/04-A基础资料问答计划.md) · [批次 B 任务与状态](docs/05-B智能体与检索增强计划.md) · [最新验证结果](docs/19-项目基线与验证记录.md#18-d2d3-证据记忆页面与交付验收)
- [阶段 C 任务计划](docs/06-C会话记忆与交付计划.md) · [启动和演示](docs/16-本地启动与演示指南.md) · [目标架构](docs/03-目标架构与设计决策.md)
- [后续扩展清单](docs/20-后续技术与功能扩展清单.md) · [上游 README 存档](docs/21-上游模板说明原文存档.md)
- [评估协议、实测与答案审阅](docs/15-评估方案与实测结果.md) · [50题人审材料](eval/GOLD_REVIEW.md)
- [阶段D：轻量工作台计划与状态](docs/07-D轻量工作台计划.md)

## 已实现

- 文本型 PDF、UTF-8 Markdown/TXT 同步导入、字符分块和页码/块号定位。
- MySQL 元数据、用户+文件 SHA 去重、稳定块 ID；索引/删除状态、租约和 generation 防止旧任务恢复为可检索。
- Milvus Dense 检索，候选阶段按用户和 ready generation 过滤，再通过 MySQL 复核。
- 复用原有两个 LangGraph 图，支持进程存活期间追问改写和有校验的结构化引用。
- 空证据、无效/过期引用受控回退；引用校验不保证所有语义断言都正确。
- FastAPI 开发认证、文档/线程所有权检查、实际请求体大小限制和脱敏 JSON Trace。
- 模型接口可替换，Chat/Embedding 配置独立；调用超时、有限重试、维度和异常响应校验。

- Dense、独立 BM25 + RRF、Hybrid + Chat 重排；降级返回实际模式和原因。
- 受限路由、多问题分解、search_knowledge / read_chunk 白名单、步数/重复/调用/时间上限。
- 所有应用 Chat 调用统一上下文预算、历史摘录摘要、阶段耗时与 usage；规则和当前请求超限明确拒绝。
- MySQL 持久会话、请求幂等和中断恢复；默认关闭的结构化记忆、来源追溯、开关和删除 API。
- 人审数据集哈希校验、显式离线/真实评估、三模式同条件对照、独立 Agent 回归、失败/降级/缺失 usage 报告。
- 同源轻量工作台：令牌连接、资料上传/删除、三模式问答、历史正文分页、按需历史证据与完整原文块、记忆查看/开关/撤回；令牌只在页面内存中保存。

上下文采用 utf8-upper-v1 保守字节单位估算，并非厂商精确 Tokenizer；实际 usage 单独报告。长期记忆最多占用 512 个估算单位，只帮助偏好和指代，不充当知识库证据。扫描 PDF 的 OCR 暂不支持。

## 技术栈

| 层 | 当前选择 |
|---|---|
| Python / 依赖 | Python >=3.11、uv 与锁文件 |
| 工作流 | LangGraph、LangChain，沿用 retrieval_graph 包 |
| HTTP | FastAPI、Uvicorn、httpx |
| 工作台 | Vue 3 + TypeScript + Vite，独立dist与Node Web服务；通过同源代理访问API |
| 后台导入 | Celery 5.6.3 + 现有Redis，MySQL任务状态与短期文件暂存，Linux Worker |
| 可选基础扩展 | redis-py 8.1.0 Lua入口限流；MCP Python SDK 1.30.0 Streamable HTTP只读原文服务 |
| 元数据 | MySQL 8.0、SQLAlchemy async、asyncmy、Alembic |
| 会话 / checkpoint | 原始消息与幂等轮次表；langgraph-checkpoint-mysql[asyncmy] 3.0.0 |
| 向量 | Milvus 3.0.2 / pymilvus 3.0.2 |
| 检索 / 重排 | Dense + 项目内 BM25、RRF；复用 DeepSeek 的 JSON 排序 |
| 文件 | pypdf、python-multipart |
| Chat | DeepSeek Flash，配置模型名 deepseek-flash |
| Embedding | 智谱 embedding-3，显式请求 2048 维并校验实际返回 |
| 验证 | pytest、离线 SQLite/服务替身、Ruff、mypy |

模型默认配置按 [DeepSeek 官方接口说明](https://api-docs.deepseek.com/quick_start/agent_integrations/)和[智谱文本嵌入接口](https://docs.bigmodel.cn/api-reference/模型-api/文本嵌入)设置，可在 .env 更换。两家接口和实际问答均已验证，结果见 BASELINE 第 11 节。

## 快速启动

从项目根目录执行 PowerShell：

```powershell
uv sync --locked --python 3.11
uv run --locked python -m retrieval_graph.init_env
```

初始化命令只在 .env 不存在时创建文件，并生成两个私有开发令牌；不覆盖已有文件，也不打印令牌。

在本地 .env 填写：

- DB_USER / DB_PASSWORD：MySQL 账号密码，默认连接 192.168.88.128:3306/tracemind_rag；密码特殊字符会自动编码。也可填写 MYSQL_DSN，其优先级更高；库名必须以 tracemind_ 开头。
- CHAT_API_KEY：DeepSeek 的 API Key。
- EMBEDDING_API_KEY：智谱的 API Key。
- 如果 Milvus 开启认证，填写 MILVUS_TOKEN。

已填写 VM 地址 192.168.88.128，Chat/Embedding 端点及模型名；密钥不进入 Git。若使用 MYSQL_DSN，密码特殊字符须 URL 编码；独立字段由程序编码。账号需有项目建库/建表权限，示例见 [演示文档](docs/16-本地启动与演示指南.md)。

```powershell
uv run --locked python -m retrieval_graph.bootstrap
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_demo.ps1
```

脚本先检查端口、必需配置和MySQL/checkpoint/Milvus，不调用模型、不覆盖.env、不自动建表；失败只报告字段名/安全错误码。可用 `-Port 8001` 更换端口、`-CheckOnly` 只检查；新环境可显式 `-Bootstrap` 迁移后启动。另一个终端执行 `npm --prefix frontend ci`、`npm --prefix frontend run dev`，打开 [知识工作台](http://127.0.0.1:5173/)，使用配置的正式账号或开发令牌连接；[API文档](http://127.0.0.1:8000/docs)仍可使用。Ctrl+C停止本次前台服务，不终止其他已有进程。Linux可从项目目录使用 `uv run --locked uvicorn retrieval_graph.api.app:app --host 127.0.0.1 --port 8000 --workers 1`。

独立产物运行使用 `npm --prefix frontend run build` 后 `npm --prefix frontend run serve`；配置与部署见[前端说明](frontend/README.md)。

## API

| 方法与路径 | 作用 |
|---|---|
| GET /health | 数据库/迁移可用性及 Milvus 版本探测，不调用收费模型 |
| POST /api/documents | 已停用，410 KNOWLEDGE_BASE_REQUIRED |
| POST /api/document-jobs | 个人异步上传已停用，410 |
| POST /api/document-jobs/{id}/retry | 个人任务重试已停用，410 |
| POST /api/knowledge-bases/{kb}/sources | 知识库原件上传；可成对填写 knowledge_model / knowledge_version；上传不调用Embedding |
| POST /api/knowledge-bases/{kb}/sources/{source}/preview | 原件预览 |
| POST /api/knowledge-bases/{kb}/sources/{source}/build | 确认预览后提交后台构建；已有版本时从版本界面构建发布 |
| GET /api/documents | 当前用户文档和状态 |
| DELETE /api/documents/{id} | 删除立即不可见，失败可重试 |
| POST /api/chat | message、thread_id?、三种 retrieval_mode；可选 Idempotency-Key 请求头 |
| GET /api/conversations | 当前用户会话，游标分页 |
| GET /api/conversations/{id}/messages | 原始消息与轮次状态，游标分页 |
| DELETE /api/conversations/{id} | 隐藏并定向清理会话，运行中可返回 202 后重试 |
| GET /api/conversations/{id}/turns/{turn_id} | 按需读取历史公共摘要、当前来源与记忆有效状态，无模型调用 |
| GET /api/conversations/{id}/turns/{turn_id}/citations/{chunk_id} | 仅读取该轮实际使用且仍有效的完整提取块；来源换代返回409 |
| POST /api/chat/stream | 复用Chat轮次，推送不含正文的SSE阶段事件；断线由同键显式恢复 |
| GET /api/conversations/{id}/turns/{turn_id}/events | 按序号只读重连，不重新生成；来源与记忆状态继续校验 |

身份由服务端令牌映射，API 不接受客户端 user_id。引用含文档/块 ID、文件名、页码或块号、原文片段。tokens_in/out 是本轮所有 Chat 调用（含改写、分解、重排、校验和回答）的真实 usage 累计或 null；Embedding usage 单独记录，不混称完整计费总量。

会话原始消息和已完成结果存 MySQL，重启后可继续原 thread_id；中断轮次使用原 Idempotency-Key 在原总时限内恢复 checkpoint。已完成请求同键回放不再调用模型；来源删除/换代则返回 RESULT_STALE。使用单 worker，当前开发令牌认证不等于生产认证。详见 [C1/C2 操作说明](docs/16-本地启动与演示指南.md#c1c2持久会话与中断恢复)。

长期记忆需同时开启 `MEMORY_ENABLED=true` 和当前用户开关；然后使用“请记住：回答简洁”这样的明确指令。普通消息不会自动形成跨线程记忆；本轮可用 `memory_enabled:false` 禁用。查看、关闭、删除及具体限制见 [C3 操作说明](docs/16-本地启动与演示指南.md#c3跨线程记忆)。项目现有 .env 保持默认关闭。

## 验证

```powershell
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked mypy --strict src/ eval/
uv lock --check --offline
uv build --wheel
uv run --locked python -m scripts.verify_release
```

工作台状态契约测试使用开发环境 Node（本地已验证24.22.1）：`node --test tests/web/workbench.test.mjs`。应用启动不需要Node。D1使用说明及历史证据限制见 [工作台操作](docs/16-本地启动与演示指南.md#d1轻量工作台)。

默认测试不会调用真实模型或写入真实存储；集成测试必须显式启用，见 [DEMO](docs/16-本地启动与演示指南.md)。离线 SQLite 不证明 MySQL 事务/锁定行为；真实存储和模型验证分别记录在 BASELINE。

可单独验证 Milvus，使用合成数据创建随机项目测试 Collection，结束时清理：

```powershell
uv run --locked python -m retrieval_graph.diagnostics --milvus-smoke
```

**历史个人入库验收脚本（本次收口后不再适用，勿直接执行）：**原完整真实 API 验收使用真实 MySQL/Milvus/两家模型及临时合成用户，会产生少量模型调用，结束后清理本次数据：

```powershell
uv run --locked python scripts/live_batch_a.py
```

**历史个人入库验收脚本（需先适配知识库入口）：**C5整体验收复用C1/C2和C3流程，在独立进程中验证重启、中断恢复、记忆撤回、隔离与上下文预算；仅在显式选择时调用真实模型：

```powershell
uv run --locked python -m scripts.live_batch_c --live
```

供分享的源码包可在build wheel后执行 `uv run --locked python -m scripts.verify_release --source-zip` 生成，不含.env、业务数据、原始评估结果和私有证据。从解压后的项目根目录配置与启动。当前CI默认测试不连接真实服务；手动存储CI需要能访问VM的专用runner，未在云端执行。

## 上游与兼容

基于 [langchain-ai/retrieval-agent-template](https://github.com/langchain-ai/retrieval-agent-template) 二次开发，保留原作者元数据和 [MIT 许可证](LICENSE)。

正式分发名 tracemind-rag；工作目录仍为 retrieval-agent-template。Python 导入名 retrieval_graph、图入口 ID indexer / retrieval_graph 及原模板命名空间别名保留。原 Elasticsearch/Pinecone/MongoDB 路径仍兼容，不作为本项目 API 的默认存储。

直接调用原图入口不会自动获得 HTTP 开发认证，不应将它当作已认证业务 API。当前已有 Git 仓库；本次统一入库改动位于 feat/unified-knowledge-ingestion 分支，未提交或推送。早期源码快照哈希见 BASELINE。
