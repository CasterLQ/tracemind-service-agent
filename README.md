# TraceMind · 图谱增强推理与知识治理平台

## 1. 项目定位与核心痛点

TraceMind 是面向**设备运维与多版本技术手册场景**的企业级 Agentic RAG 与知识治理平台。传统向量 RAG 在该场景下普遍面临四大工程痛点：**跨章节多跳故障排查漏检、多版本手册混检导致的串版幻觉、人工接管时在途 AI 推理竞态覆盖、以及大批量离线入库崩溃引发的脏写与孤儿向量**。

为此，TraceMind 构建了**在线图谱增强推理与 HITL 协同平面 + 离线 SQL Outbox 异步治理平面**的完整白盒架构：在线侧以 LangGraph 有界多跳图结合可插拔 Cross-Encoder 精排与 MySQL 5 表轻量级白盒知识图谱提升多跳召回并严守版本边界；并发与离线侧通过声明式 HITL 状态机、五道在途抢占防线、LangGraph 原生 `interrupt()` 审批恢复、三级递减租约与逻辑命名空间 CAS 切版实现强一致、零脏写与毫秒级回退。

> **技术栈**：Python 3.11+ · LangGraph · FastAPI · MySQL 8.0（SQLAlchemy Async / `asyncmy` / InnoDB）· Milvus（`pymilvus>=2.6,<4`）· Celery 5.6 + Redis · Cross-Encoder（阿里云百炼 `qwen3.7-text-rerank`）· DeepSeek · 智谱 `embedding-3` · Vue 3 + TypeScript

---

## 2. 系统架构与核心工作流

### 图 1：整体系统架构图（在线推理面 / 离线治理面 / 存储与异步链路）

```mermaid
flowchart TB
    Web["Vue 3 + TypeScript 工作台\n(frontend / 同源代理)"] --> Proxy["Caddy 反向代理\n(deploy/production)"]
    Proxy --> QueryAPI["query-api (FastAPI)\n认证 / Redis Lua 限流 / OpenAPI / SSE"]
    Proxy --> KnowAPI["knowledge-api (FastAPI)\n原件管理 / 版本门禁 / 异步任务提交"]

    subgraph Online["在线推理与人机协同平面"]
        QueryAPI --> Conv["ConversationService\n幂等轮次 / 心跳栅栏 / 活跃任务抢占"]
        Conv --> LG["LangGraph 多跳推理图\nroute -> act -> verify -> answer"]
        LG --> Search["SearchService\nDense + BM25 -> RRF -> Cross-Encoder"]
        LG --> Graph["GraphRecall 白盒图谱\n两级链接消歧 -> 权重剪枝 -> 16槽LRU缓存"]
        QueryAPI --> Handoff["HandoffService\n双层状态机 / DB CAS / 严格锁序"]
        QueryAPI --> Support["Support Agent\nLangGraph interrupt() / Command(resume)"]
    end

    subgraph Offline["离线知识治理与异步流水线"]
        KnowAPI --> Ver["VersionService\n逻辑命名空间 / 门禁审阅 / CAS原子切版"]
        KnowAPI --> Outbox["SQL Outbox (tm_processing_jobs)\nFOR UPDATE SKIP LOCKED"]
        Outbox --> Disp["ProcessingDispatcher\n仅投递不透明 job_id"]
        Disp -->|Celery + Redis| Worker["PipelineExecutor / GraphBuildExecutor\n三级递减租约 / generation代际隔离"]
    end

    subgraph Storage["持久化存储与外部模型"]
        MySQL[("MySQL 8.0 (InnoDB)\n业务元数据 / 5表图谱快照 / Outbox / AsyncMySaver")]
        Milvus[("Milvus (pymilvus)\n逻辑命名空间 kb:<version_id> + generation 过滤")]
        Redis[("Redis\n分布式限流 / Celery Broker")]
        Models["模型与精排服务\nDeepSeek / 智谱 embedding-3 / 百炼 qwen3.7-text-rerank"]
    end

    Online --> MySQL
    Online --> Milvus
    Online --> Redis
    Online --> Models
    Offline --> MySQL
    Offline --> Milvus
    Offline --> Models
```

### 图 2：在线多跳推理、图谱白盒召回与平滑降级工作流

```mermaid
flowchart TD
    Q["用户提问 + 固定范围 (knowledge_model, knowledge_version)"] --> BT["begin_turn\n重置瞬态通道 / 绑定预算与策略"]
    BT --> RT["agent_route\n问候直出 / 历史改写 / 多跳子问题拆分 (<=3)"]
    RT -->|直答或仅记忆指令| ANS["agent_answer"]
    RT -->|检索计划| ACT["agent_act\n步数/重复/调用预算栅栏 + SQL 记账"]

    ACT --> HYB["SearchService.search\nDense(generation白名单) || BM25(<=5000块) -> RRF(top-20)"]
    HYB --> CE["CrossEncoderReranker\nqwen3.7-text-rerank (不占 Chat 预算, 异常保原序降级)"]
    CE --> GR{"graph_hybrid 模式?\nGraphRecall (2s 超时)"}

    GR -->|命中完整路径| PRUNE["同范围两级链接消歧 -> 权重扇出剪枝 (<=8)\n2起点 / 2跳 / 24节点 / 32断言 / 4路径 + 16槽LRU缓存"]
    PRUNE --> FUSE["逐跳核验 SQL 原文代次\n完整路径分块 + 精排残差补满 top-5"]
    GR -->|未命中 / 超时 / 可恢复错误| FB["平滑降级为 hybrid_rerank\n记录 fallback_reasons"]
    GR -->|成员撤权 401/403/404| DENY["直接拒绝, 绝不降级"]

    FUSE --> VER["agent_verify\n重验 SQL generation 与图谱路径 + 覆盖度判定"]
    FB --> VER
    VER -->|证据不足且有预算| ACT
    VER -->|证据充分或触达预算| ANS
    ANS --> GATE["QueryService.answer\n严格 JSON 引用门禁 + 生成后全量证据二次 SQL 核验"]
    GATE --> OUT["返回可溯源答案或确定性拒答"]
```

### 图 3：HITL 人工接管并发抢占与在途 AI 取消时序图

```mermaid
sequenceDiagram
    participant U as 用户 / 前端 SSE
    participant H as HandoffService.request
    participant DB as MySQL (InnoDB)
    participant C as ConversationService.execute
    participant G as LangGraph Task (graph_task)

    U->>C: POST /chat (claim_turn 签发 fence=F1)
    C->>G: 注册 active_turn_tasks[thread_id] 并执行推理
    C->>C: 启动 _heartbeat() 周期 renew(claim)
    Note over G: 阻塞在检索或 LLM 调用中...

    U->>H: POST /handoffs (点击转人工)
    H->>DB: 防线1: 事务内按 Library->Conversation->Handoff->Turn 加锁
    H->>DB: control_mode='waiting', turn.status='interrupted', fence=F2 (轮转栅栏)
    DB-->>H: Commit 成功
    H->>DB: 防线2: ProgressStore.record_preempted 写入 SSE preempted 事件
    H->>G: 防线3: preempt_thread(thread_id) -> task.cancel() (同进程毫秒级取消)

    alt 同进程实例
        G-->>C: CancelledError -> check_delivery() 识别 HUMAN_CONTROL
    else 跨进程 / 多副本实例
        C->>DB: 防线4: _heartbeat() 调 renew(claim) 命中 HUMAN_CONTROL / TURN_FENCED
        C->>G: 心跳主动 graph_task.cancel() 并透传非可重试错误
    end

    Note over C,DB: 防线5: complete_turn() 与 CheckpointAdapter._fence() 落库前再次 _guard() 强校验
    C-->>U: 0 条在途 AI 消息落库, 标记 retryable=False, SSE 推送 preempted(human_takeover)
```

---

## 3. 核心工程亮点与源码索引

| 核心模块 | 关键工程机制与设计要点 | 核心源码索引 |
|---|---|---|
| **LangGraph 多跳推理与预算治理** | 有界状态图（`begin_turn -> route -> act -> verify -> answer`）；`@budgeted` 统一控制总超时、步数上限、重复参数 `sha256` 限制与 `CallBudget`；生成前后两次 SQL `generation` 核验，杜绝编造引用与过期证据；支持可选 `adaptive-v1` 有向无环子目标规划。 | [graph.py](src/retrieval_graph/graph.py)<br>[agent_nodes.py](src/retrieval_graph/agent_nodes.py)<br>[adaptive_agent.py](src/retrieval_graph/adaptive_agent.py)<br>[online/query.py](src/retrieval_graph/online/query.py) |
| **混合检索与可插拔 Cross-Encoder 精排** | `Dense`（`generation` 白名单过滤）与有界 `BM25`（`han-bigram-v1` 中文二元分词）并发召回 + `RRF(k=60)` 融合；抽象 `Reranker` 协议接入阿里云百炼 `qwen3.7-text-rerank`（兼容原生 DashScope 与标准 `/rerank`），独立于 Chat 调用预算，超时/5xx/畸形响应平滑保留原序降级。 | [contracts/search.py](src/retrieval_graph/contracts/search.py)<br>[search/hybrid.py](src/retrieval_graph/search/hybrid.py)<br>[search/bm25.py](src/retrieval_graph/search/bm25.py)<br>[search/cross_encoder.py](src/retrieval_graph/search/cross_encoder.py)<br>[search/rerank.py](src/retrieval_graph/search/rerank.py) |
| **MySQL 5 表白盒知识图谱** | 用 5 张关系快照表（抽取单元/快照/实体/断言/质量报告）绑定 v3 `manifest_hash` 替代 Neo4j；同范围两级链接（ASCII 边界精确匹配 → 中英同义别名 → 词法回退）+ `ENTITY_TYPE_PRIORITY` 确定性消歧；按 `PREDICATE_PRIORITY` 权重与单节点扇出上限（`<=8`）有界两跳剪枝；16 槽内容寻址 LRU 拓扑缓存；纯读链路无排他锁竞争；2s 超时降级 `hybrid_rerank`。 | [storage/graph_models.py](src/retrieval_graph/storage/graph_models.py)<br>[storage/graph_snapshots.py](src/retrieval_graph/storage/graph_snapshots.py)<br>[storage/graph_reader.py](src/retrieval_graph/storage/graph_reader.py)<br>[search/entity_linking.py](src/retrieval_graph/search/entity_linking.py)<br>[search/graph_recall.py](src/retrieval_graph/search/graph_recall.py) |
| **HITL 双层状态机、五道抢占与原生 `interrupt()`** | 分离 `ConversationRow.control_mode` 与 `HandoffRow.status`，声明式 `HANDOFF_TRANSITIONS` + 30 分钟处理租约 + DB 级条件 CAS；全局 `Library -> Conversation -> Handoff -> Turn` 严格锁序防死锁；五道在途抢占防线（SQL 旋转 `fence` + SQL 日志驱动 SSE `preempted` + 同进程协程取消 + 跨进程心跳取消 + 提交期/Checkpoint 二次校验）；维修工单 Agent 落地 LangGraph 原生 `interrupt()` 与 `Command(resume=...)` 审批闭环。 | [handoff_service.py](src/retrieval_graph/handoff_service.py)<br>[conversation_service.py](src/retrieval_graph/conversation_service.py)<br>[storage/conversations.py](src/retrieval_graph/storage/conversations.py)<br>[storage/progress.py](src/retrieval_graph/storage/progress.py)<br>[api/progress.py](src/retrieval_graph/api/progress.py)<br>[storage/checkpoints.py](src/retrieval_graph/storage/checkpoints.py)<br>[support/graph.py](src/retrieval_graph/support/graph.py) |
| **SQL Outbox 流水线与零停机版本治理** | 以 SQL `tm_processing_jobs` 为唯一权威状态，`FOR UPDATE SKIP LOCKED` 扫表仅向 Celery 发不透明 `job_id`；`ProcessingJob -> IngestJob -> Document(generation)` 三级递减租约与 `retired_generations` 孤儿向量清理；僵尸 Worker 在批前 `verify_lease`、提交 `guard()`、写错条件 `UPDATE` 三道栅栏全拦截；逻辑命名空间 `kb:<version_id>` + MySQL `published_index` CAS 实现原子切版、毫秒级回退与历史会话零串版。 | [storage/processing.py](src/retrieval_graph/storage/processing.py)<br>[processing_dispatcher.py](src/retrieval_graph/processing_dispatcher.py)<br>[offline/pipeline.py](src/retrieval_graph/offline/pipeline.py)<br>[offline/ingestion.py](src/retrieval_graph/offline/ingestion.py)<br>[storage/sql.py](src/retrieval_graph/storage/sql.py)<br>[storage/milvus.py](src/retrieval_graph/storage/milvus.py)<br>[version_service.py](src/retrieval_graph/version_service.py) |
| **事务边界、权限与限流** | Task 级 `UnitOfWork` 通过 `assert_external_allowed()` 硬性禁止在活跃 DB 事务内调用外部模型或向量服务；统一 `access()` 权限守卫；基于 Redis Lua 脚本的原子窗口限流（故障闭环 `fail-closed`）。 | [storage/uow.py](src/retrieval_graph/storage/uow.py)<br>[knowledge_access.py](src/retrieval_graph/knowledge_access.py)<br>[rate_limit.py](src/retrieval_graph/rate_limit.py) |

---

## 4. 量化评测与并发压测结果

> 以下数据均直接采自仓库可复现评测/演练/压测脚本的实测产物，每一节均明确标注底层存储、模型配置与口径边界。

### 4.1 48 题 7 组真实线上消融实验（`tracemind-bench-v1`）

- **复现入口**：[eval/ablation/runner.py](eval/ablation/runner.py) · 评测集 [eval/ablation/tracemind_bench_v1.json](eval/ablation/tracemind_bench_v1.json) · 详述见 [docs/71](docs/71-知识图谱白盒架构与消融演进.md)
- **测试环境与口径**：
  - 语料与题集：34 份 Prusa 官方 GPLv3 多型号/多版本设备手册（4 型号 × 2 版本共 7 范围；消融语料记录 **197 Chunks**；v3 图谱快照 1,309 实体 / 915 断言），48 题含单跳 `S`(12) + 跨文档多跳 `M`(16) + 治理边界 `G`(10) + 缺资料拒答 `N`(10)。
  - 运行模式：`live-models/sqlite`（**真实线上模型 API**：Chat `deepseek-flash` + 智谱 `embedding-3` + 阿里云百炼 `qwen3.7-text-rerank`；底层使用隔离 SQLite + 本地精确余弦向量索引，统一预算 `top_k=5`、`search_candidate_k=20`、`max_context=8192`、`agent_max_chat_calls=6`、`agent_policy=legacy`）。
  - 指标边界：下表为自动化统计的检索、来源引用、治理与延迟/Token 指标；人工原子要点完整率与断言级忠实度在导入人工复核清单前严格保持 `null`。

| 消融组 | 检索 / 推理策略 | 全量 Recall@5 | 全集引用命中 | 多跳 `M` 引用命中 | 多跳 `M` 预算耗尽率 | 缺资料 `N` 拒答 | 跨范围污染 | 全集 P50 / P95 延迟 | 多跳 `M` 输入 Token |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `G1` | Single-Pass Dense（纯向量基线） | 78.5% | 67.5% | 54.2% | 0.0% | 100.0% | 0.0% | 1,276 / 2,000 ms | 1,778.8 |
| `G2` | Single-Pass Hybrid（Dense+BM25+RRF） | 83.3% | 82.0% | 76.0% | 0.0% | 100.0% | 0.0% | 1,933 / 3,783 ms | 1,794.5 |
| `G3` | LangGraph 多轮 Hybrid | 87.3% | 79.0% | 68.8% | 31.3% | 100.0% | 0.0% | 4,287 / 8,319 ms | 5,016.1 |
| `G4_chat` | LangGraph + 旧 `ChatReranker` *(仅 `M` 16 题)* | 91.7% *(M)* | 75.0% *(M)* | 75.0% | 25.0% | — | 0.0% | 6,572 / 9,732 ms *(M)* | 9,458.5 |
| `G4` | LangGraph + Cross-Encoder（`qwen3.7-text-rerank`） | **100.0%** | **97.4%** | 93.8% | 6.3% | 100.0% | 0.0% | 3,733 / 5,870 ms | 4,548.9 |
| `G5` | LangGraph Graph-Hybrid（图谱改造前） | 90.8% | 88.2% | 84.4% | 12.5% | 100.0% | 0.0% | 4,474 / 7,217 ms | 5,082.8 |
| **`G5_v2`** | **Graph-Hybrid v2（实体消歧 + 权重剪枝 + 缓存 + Cross-Encoder）** | **100.0%** | **96.0%** | **96.9%** | **0.0%** | **100.0%** | **0.0%** | **3,503 / 5,862 ms** | **4,208.3** |

- **核心收益**：
  - **Cross-Encoder 替换 `ChatReranker`**（`G4` vs `G4_chat`，16 道多跳题）：重排耗时降 **82.3%**（`2,720.6 -> 480.7 ms`），多跳输入 Token 降 **51.9%**（`9,458.5 -> 4,548.9`），多跳引用命中升 **+18.8pp**（`75.0% -> 93.8%`）。
  - **图谱白盒升级**（`G5_v2` vs `G5` / `G1`）：全量 Recall@5 达 **100.0%**，多跳引用命中达 **96.9%**（较纯向量 `G1` **+42.7pp**，较改造前 `G5` **+12.5pp**），多跳预算耗尽率降至 **0.0%**，全集 P50 延迟较 `G5` 降低 **21.7%**（`4,474.1 -> 3,503.0 ms`）。

### 4.2 离线异步流水线规模实测与零停机切版（34 份手册 / 224 Chunks）

- **复现入口**：[eval/pipeline_drill.py](eval/pipeline_drill.py) · 故障注入单测 [test_pipeline_fault_injection.py](tests/unit_tests/test_pipeline_fault_injection.py) · 详述见 [docs/73](docs/73-异步流水线故障注入与版本零停机切换实测.md)
- **测试环境与口径**：隔离文件型 SQLite + 本地精确余弦向量索引（保留与 Milvus 一致的 `user_id="kb:<version_id>"` 与 `generation` 过滤协议）；`live` 模式调用**真实线上智谱 `embedding-3`（2048D, batch=32）**，`offline` 模式使用 16D 本地合成向量。

| 流水线阶段 | 真实线上 `embedding-3` (2048D) | 离线本地基线 (16D 合成) | 校验与说明 |
|---|---:|---:|---|
| 原件去重登记 (`upload` × 34) | 463.68 ms | 521.68 ms | 34 份手册（160,018 B）按 SHA256 不可变登记 |
| 异步解析预览 (`preview`) | 1,283.48 ms | 1,255.34 ms | 产出 **224 Chunks**，`embed_calls == 0` |
| 异步向量构建 (`build`) | 21,486.03 ms | 10,341.08 ms | 34 次 batch Embedding（API 累计 `11,486.99 ms`），吞吐 **10.43 chunks/s** |
| 回归抽检 (`check`，跨 4 型号 6 题) | 1,655.08 ms（**6/6 通过**） | 395.17 ms（4/6 合成基线） | 门禁全通过后放行人工审阅 |
| 审阅 + 原子发布 v1 (`review + publish`) | 53.02 ms + 52.13 ms | 50.62 ms + 53.31 ms | 封存 `manifest_hash`，34/34 文档就绪验签通过 |
| **v1 端到端上线总耗时** | **25.08 s** (`25,076.51 ms`) | **12.70 s** (`12,704.60 ms`) | 上传 -> 预览 -> 构建 -> 抽检 -> 审阅 -> 原子发布 |
| 候选 v2 原子切版 (`v1 -> v2`) | **8.93 ms** | 10.05 ms | 候选 1 份 hotfix 文档；陈旧 `expected_current` 触发 `409 RELEASE_CHANGED` |
| 发现坏版原子回退 (`v2 -> v1`) | **52.04 ms** | 51.16 ms | 回指全量 v1（含 34 文档/224 分块验签）；历史会话 A 始终钉死 v1 零串版 |

### 4.3 真实 MySQL 8.0.46 InnoDB 高并发安全与拓扑缓存压测

- **复现入口**：[eval/stress_drill.py](eval/stress_drill.py) · 详述见 [docs/74](docs/74-后端高并发安全与拓扑缓存压测报告.md)
- **测试环境与口径**：直连隔离库 `tracemind_stress`（**真实 MySQL 8.0.46 InnoDB**，SQLAlchemy `asyncmy` 连接池默认 `pool_size=5, max_overflow=10`），零收费大模型调用以剥离厂商配额限流，聚焦后端并发锁、抢占与缓存吞吐。图谱读压测基于真实 Prusa MMU 手册 19 分块（确定性抽取 82 实体 / 82 断言），每档并发 200 次 `GraphRecall.recall()`。

#### A. `GraphRecall` 并发吞吐与 16 槽 LRU 拓扑缓存对比（含移除纯读链路 `FOR UPDATE` 优化实测）

| 并发度 | 缓存模式 | 历史基线 QPS *(含读路径 `FOR UPDATE`, docs/74)* | **当前源码 QPS *(无读锁优化后)*** | **QPS 提升** | 历史基线 P50 / P99 (ms) | **当前源码 P50 / P99 (ms)** | **P50 降幅** | 错误数 |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| **20** | 无缓存 Cold | 24.53 | **35.82** | **+46.0%** | 771.28 / 1,042.83 | **474.87 / 864.54** | **-38.4%** | 0 |
| **20** | 热缓存 Warm | 34.34 *(1.40x)* | **48.15** *(1.34x)* | **+40.2%** | 556.53 / 716.88 | **346.51 / 598.43** | **-37.7%** | 0 |
| **50** | 无缓存 Cold | 24.73 | **34.73** | **+40.4%** | 1,975.85 / 2,371.36 | **1,333.07 / 3,284.22** | **-32.5%** | 0 |
| **50** | 热缓存 Warm | 35.45 *(1.43x)* | **49.26** *(1.42x)* | **+39.0%** | 1,350.44 / 1,501.41 | **914.29 / 1,750.02** | **-32.3%** | 0 |
| **100** | 无缓存 Cold | 25.76 | **34.61** | **+34.4%** | 3,731.07 / 3,939.47 | **2,635.23 / 5,519.02** | **-29.4%** | 0 |
| **100** | 热缓存 Warm | 35.30 *(1.37x)* | **48.27** *(1.39x)* | **+36.7%** | 2,702.68 / 2,937.03 | **1,914.07 / 2,174.80** | **-29.2%** | 0 |

#### B. 高并发写竞态、在途 AI 批量抢占与突发限流实测（真实 MySQL 8.0.46 InnoDB）

| 压测场景 | 并发规模 | 成功 / 拦截分布 | 脏写 / 5xx / 死锁 | 实测耗时（当前源码 / docs/74 基线） |
|---|---:|---|---|---|
| **HITL 客服抢单**（`HandoffService.action("claim")`） | 50 并发 | **1 胜出** / 49 个 `409 HANDOFF_CHANGED` | **0**（SQL 严格 1 条 claim 事件，`version=2`） | 总耗时 `429.08 ms`（基线 `378.52 ms`） |
| **版本切版 CAS 竞争**（30 个不同已审阅候选版） | 30 并发 | **1 胜出** / 29 个 `409 RELEASE_CHANGED` | **0**（`ReleaseRow` 严格 2 条） | 总耗时 `223.35 ms`（基线 `238.71 ms`） |
| **在途 AI 批量转人工抢占**（全部阻塞在 5s 模拟 LLM） | 20 并发 | **20/20** `HUMAN_CONTROL` + 20 条 SSE `preempted` | **0 条 AI 消息落库**（20/20 轮次置 `interrupted`） | 整波全撤 **`393.01 ms`**（基线 `408.60 ms`） |
| **入口突发限流**（`RateLimiter`, `quota=20`） | 50 并发 | **20 放行** / 30 个 `429 API_RATE_LIMIT` | **0 超额放行** | 内存原子替身校验 Lua 限流逻辑（未连外部 Redis） |

> **工程复盘**：在早期 WAL SQLite 并发基线压测中，我们暴露出 ORM 写回未携带 SQL 条件 `WHERE version=?` 的 Lost-Update 隐患，随后在 [handoff_service.py](src/retrieval_graph/handoff_service.py) 与 [version_service.py](src/retrieval_graph/version_service.py) 中落地“悲观行锁 + 数据库级原子条件 CAS”双保险，在真实 MySQL 8.0.46 InnoDB 与 WAL SQLite 双环境下稳定保持 1 胜出 / 0 死锁 / 0 脏写。

### 4.4 核心自动化测试与压测复现命令

```powershell
# 1. HITL 双层状态机、五道抢占防线、LangGraph interrupt/resume 专项测试
.\.venv\Scripts\python.exe -m pytest tests/unit_tests/test_hitl_concurrency.py -vv

# 2. 独立子进程硬杀 (proc.kill 模拟 kill -9)、僵尸 Worker 三连拦截与毫秒级回退测试
.\.venv\Scripts\python.exe -m pytest tests/unit_tests/test_pipeline_fault_injection.py -vv

# 3. 知识图谱白盒消歧、扇出剪枝、LRU 缓存、Cross-Encoder 与并发安全回归
.\.venv\Scripts\python.exe -m pytest tests/unit_tests/test_kg_whitebox.py tests/unit_tests/test_kg03.py tests/unit_tests/test_kg04.py tests/unit_tests/test_kg05.py tests/unit_tests/test_rerank.py tests/unit_tests/test_stress_drill.py -vv

# 4. 离线零成本复现 48 题消融 / 34 文档流水线 / 本地 WAL SQLite 并发压测
.\.venv\Scripts\python.exe -m eval.ablation.runner --offline --groups G1,G2,G3,G4,G5_v2 --output data/ablation-runs/smoke-offline
.\.venv\Scripts\python.exe -m eval.pipeline_drill --mode offline --out-dir data/pipeline-drills/prusa-34docs-offline
.\.venv\Scripts\python.exe -m eval.stress_drill --out-dir data/stress-drills/local-concurrency-v1 --requests-per-level 200
# 传入 --use-env-mysql-db tracemind_stress 可直连隔离 MySQL 8.0 InnoDB 库复跑压测
```

---

## 5. 快速启动指南

### 5.1 环境变量配置（参考 [.env.example](.env.example)）

```powershell
uv sync --locked --python 3.11
uv run --locked python -m retrieval_graph.init_env
```

在本地 `.env`（**禁止提交 Git**）中填入最小必需配置：

| 变量组 | 关键配置项 | 说明 |
|---|---|---|
| **MySQL 8.0** | `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`（或 `MYSQL_DSN`） | 驱动必须为 `mysql+asyncmy`，库名须以 `tracemind_` 开头 |
| **Milvus** | `MILVUS_URI`, `MILVUS_TOKEN`, `MILVUS_COLLECTION` | Collection 名须以 `tracemind_` 开头（如 `tracemind_chunks_v1`） |
| **Chat & Embedding** | `CHAT_BASE_URL`, `CHAT_MODEL`, `CHAT_API_KEY`, `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSION=2048`, `EMBEDDING_API_KEY` | 兼容 OpenAI 协议，如 DeepSeek（`deepseek-flash`）+ 智谱 `embedding-3` |
| **Cross-Encoder 精排** | `RERANK_PROVIDER=cross_encoder`, `RERANK_API_FORMAT=dashscope`, `RERANK_BASE_URL`, `RERANK_MODEL=qwen3.7-text-rerank`, `RERANK_API_KEY` | 支持阿里云百炼原生协议与标准 `/rerank`；关闭可设 `none` |
| **Redis（可选）** | `RATE_LIMIT_ENABLED`, `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD` | 生产模式强制开启 Redis 限流与 `AUTH_MODE=session` |

### 5.2 本地开发启动

```powershell
# 1. 初始化数据库迁移与 Checkpoint 表
uv run --locked python -m retrieval_graph.bootstrap

# 2. 启动后端 API（Windows 一键演示脚本 / 或 Linux 直接 uvicorn）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_demo.ps1
# Linux: uv run --locked uvicorn retrieval_graph.api.app:app --host 127.0.0.1 --port 8000 --workers 1

# 3. 另起终端启动 Vue 3 前端工作台
npm --prefix frontend ci
npm --prefix frontend run dev
```

- 工作台：`http://127.0.0.1:5173/` · OpenAPI 文档：`http://127.0.0.1:8000/docs` · 健康探测：`GET /health`

### 5.3 Docker Compose 生产角色化部署

仓库在 [deploy/production/compose.yaml](deploy/production/compose.yaml) 与 [deploy/worker/compose.yaml](deploy/worker/compose.yaml) 中提供角色隔离的生产编排（`query-api` / `knowledge-api` / `dispatcher` / `web` / `proxy` / `worker`，均开启 `read_only`、`cap_drop: ALL` 与健康检查）：

```bash
# 1. 基于 deploy/production/production.env.example 与 compose.env.example 准备角色环境文件
#    query.env / knowledge.env / dispatcher.env（置于 deploy/production/）及 worker.env（置于 deploy/worker/）

# 2. 启动在线服务、SQL Outbox 调度器、前端与 Caddy 反向代理
docker compose -f deploy/production/compose.yaml up -d --build

# 3. 启动 Celery 离线构建 Worker
docker compose -f deploy/worker/compose.yaml up -d --build
```

> 可观测性扩展配置见 [deploy/metrics/compose.yaml](deploy/metrics/compose.yaml)（Prometheus + Grafana）与 [deploy/observability/compose.yaml](deploy/observability/compose.yaml)（OpenTelemetry + Jaeger）。

---

## 6. 深度白盒文档导航与开源声明

- **知识图谱架构与 7 组消融演进**：[docs/71-知识图谱白盒架构与消融演进.md](docs/71-知识图谱白盒架构与消融演进.md)
- **HITL 状态机、并发抢占与 Checkpoint 恢复**：[docs/72-HITL状态机并发抢占与Checkpoint恢复白盒架构.md](docs/72-HITL状态机并发抢占与Checkpoint恢复白盒架构.md)
- **异步流水线故障注入与版本零停机切换实测**：[docs/73-异步流水线故障注入与版本零停机切换实测.md](docs/73-异步流水线故障注入与版本零停机切换实测.md)
- **后端高并发安全与拓扑缓存压测报告**：[docs/74-后端高并发安全与拓扑缓存压测报告.md](docs/74-后端高并发安全与拓扑缓存压测报告.md)
- **完整演进文档索引（R0–R5 / KG01–KG06 / 运维告警）**：[docs/README.md](docs/README.md)

本项目早期基于 [langchain-ai/retrieval-agent-template](https://github.com/langchain-ai/retrieval-agent-template) 二次开发并保留 [MIT 许可证](LICENSE)；评测与演练所使用的开源设备手册节选自 [prusa3d/Prusa-Error-Codes](https://github.com/prusa3d/Prusa-Error-Codes)（遵循 GPL-3.0 保留原件许可证与来源校验）。分发包名 `tracemind-rag` 与 Python 导入包 `retrieval_graph` 保持向后兼容。
