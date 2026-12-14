# TraceMind · 图谱增强推理与知识治理平台

**面向企业知识治理、多跳故障推理与人机协同（HITL）的 LangGraph Agentic RAG 平台。**

TraceMind 针对设备运维与企业技术手册场景中的四大核心工程难题——**多跳故障漏检、多版本手册串版幻觉、人工接管时的在途 AI 竞态覆盖、以及大批量离线入库崩溃脏写**——构建了从离线异步治理到在线图谱增强推理的完整白盒工程闭环。

---

## 核心工程能力与实测数据

### 1. 多跳推理、Cross-Encoder 精排与 48 题真实线上消融
- 围绕官方多型号多版本 Prusa 设备手册语料（**34 份文档 / 224 Chunks / 7 个型号×版本范围**）构建 48 题多题型评测集 `tracemind-bench-v1`（12 单跳 `S` + 16 跨章节多跳 `M` + 10 版本治理 `G` + 10 缺资料拒答 `N`）。
- 接入可插拔 Cross-Encoder 精排器（支持阿里云百炼 `qwen3.7-text-rerank` 原生协议与标准 `/v1/rerank`），不消耗 Chat 调用预算，异常自动降级。
- 真实线上模型全量消融实测（DeepSeek Chat + 智谱 `embedding-3` + 百炼 `qwen3.7-text-rerank`，详述见 [71-知识图谱白盒架构与消融演进](docs/71-知识图谱白盒架构与消融演进.md) 与 [REPORT.md](data/ablation-runs/tracemind-v1-live/REPORT.md)）：

| 消融组 | 检索/推理方案 | 全量 Recall@5 | 多跳 `M` 引用命中 | 缺资料拒答准确率 | 跨版/串版泄露率 | 多跳预算耗尽率 | 端到端 P50 |
|---|---|---:|---:|---:|---:|---:|---:|
| `G1` | 纯 Dense 单轮基线 | 69.7% | 54.2% | 100.0% | 0.0% | 0.0% | 2,000 ms |
| `G3` | LangGraph 多轮 Hybrid（BM25+Dense+RRF） | 92.1% | 85.4% | 100.0% | 0.0% | 0.0% | 3,157 ms |
| `G4_chat` | Hybrid + Chat LLM 精排（多跳专项 16 题） | 91.7% (M) | 75.0% | — | 0.0% | 25.0% | 6,572 ms |
| `G4` | Hybrid + Cross-Encoder（`qwen3.7-text-rerank`） | 98.7% | 93.8% | 100.0% | 0.0% | 6.3% | 4,441 ms |
| `G5` | LangGraph + 图谱增强 v1（改造前） | 90.8% | 84.4% | 100.0% | 0.0% | 12.5% | 4,474 ms |
| **`G5_v2`** | **图谱白盒增强 v2（实体消歧 + 扇出剪枝 + Cross-Encoder 残差融合）** | **100.0%** | **96.9%** | **100.0%** | **0.0%** | **0.0%** | **3,503 ms** |

> 相比 Chat 重排（`G4_chat`），独立 Cross-Encoder（`G4`）使重排耗时降低 **82.3%**（`2,721 ms -> 481 ms`）、Chat 输入 Token 降低 **51.9%**；图谱白盒升级（`G5_v2`）相比纯向量基线（`G1`）多跳引用命中提升 **+42.7pp**，端到端 P50 较 `G5` 降低 **21.7%**。

### 2. MySQL 轻量级白盒知识图谱（无 Neo4j 运维成本）
- 图谱以 **MySQL 5 张关系快照表**（实体/断言/版本快照/抽取单元/质量报告）与版本清单 `manifest_hash` 强绑定，避免独立图数据库运维负担。
- **两级保守实体链接与确定性消歧**（[entity_linking.py](src/retrieval_graph/search/entity_linking.py)）：仅限同型号同版本 scope 内执行精确匹配 → 中英别名归并 → 词法回退，并按 `FaultCode > Component > Symptom > RepairAction > EquipmentModel` 确定性消歧。
- **有界两跳权重扇出剪枝与拓扑缓存**（[graph_reader.py](src/retrieval_graph/storage/graph_reader.py)）：按关系优先级（`PREDICATE_PRIORITY`）与确定性排序截断每节点最大扇出（默认 `8`），配合 16 槽内容寻址 LRU 只读拓扑缓存防边爆炸与重复校验；图谱未命中或超时自动平滑降级 `hybrid_rerank`。

### 3. HITL 双层控制面状态机、并发抢占与 LangGraph 原生 `interrupt()`
- **声明式状态机 + 乐观锁 + 防死锁全局锁序**（[handoff_service.py](src/retrieval_graph/handoff_service.py)）：分离 `ConversationRow.control_mode` 与 `HandoffRow.status`，通过 `HANDOFF_TRANSITIONS`、`expected_version` CAS、30 分钟处理租约及 `Library -> Conversation -> Handoff -> Turn` 严格加锁序防止并发抢单与 InnoDB 死锁。
- **四道在途 AI 抢占防线**（[conversation_service.py](src/retrieval_graph/conversation_service.py)、[progress.py](src/retrieval_graph/storage/progress.py)）：用户转人工时，SQL 事务旋转 `TurnRow.fence` + 写入 SSE `preempted (human_takeover)` 事件 + 同进程 `preempt_thread()` 毫秒级取消在途协程 + 跨进程心跳栅栏取消 + 提交期 `_guard()` 二次校验，确保 **0 条在途 AI 答案落库、0 次后续 LLM 调用**。
- **双轨 LangGraph HITL**：问答多跳图使用 `AsyncMySQLSaver` Checkpoint 断点续跑；高风险设备维修工单（[support/graph.py](src/retrieval_graph/support/graph.py)）通过 LangGraph 原生 `interrupt()` 挂起并在人工审批时以 `Command(resume=...)` 恢复提交。详见 [72-HITL状态机并发抢占与Checkpoint恢复白盒架构](docs/72-HITL状态机并发抢占与Checkpoint恢复白盒架构.md)。

### 4. SQL Outbox 异步流水线、故障注入与版本零停机切换
- **三级递减租约 + 双层 `fence` + 代际隔离**（[processing.py](src/retrieval_graph/storage/processing.py)、[pipeline.py](src/retrieval_graph/offline/pipeline.py)）：`ProcessingJob -> IngestJob -> Document(generation)` 全链租约校验，独立子进程硬杀（`proc.kill()` 模拟 `kill -9`）后自动租约补投并清除 `retired_generations` 孤儿向量；僵尸 Worker 在批前 `verify_lease`、提交 `complete`、写错 `fail` 三处均被拦截。
- **逻辑命名空间读写隔离 + 历史会话钉住 + 毫秒级回退**（[version_service.py](src/retrieval_graph/version_service.py)）：候选版本在 `kb:<version_id>` 隔离构建、经回归门禁与人工审阅封存 `manifest_hash` 后，通过 `expected_current` 乐观锁原子切换 `published_index`。
- **实测数据**（34 份手册 / 224 Chunks，真实线上 `embedding-3` 2048D，详述见 [73-异步流水线故障注入与版本零停机切换实测](docs/73-异步流水线故障注入与版本零停机切换实测.md)）：端到端上线总耗时 **25.08 s**（`check` 6/6 通过），原子切版 **8.93 ms**，坏版原子回退 **52.04 ms**，历史会话始终钉住旧版零串版。

---

## 系统架构

```mermaid
flowchart TB
    Web["Vue 3 + TypeScript 工作台<br/>(独立构建 / 同源代理)"] --> API["FastAPI 线上服务<br/>认证 / 限流 / OpenAPI / SSE"]

    subgraph Online["在线推理与人机协同平面"]
        API --> Conv["ConversationService<br/>幂等轮次 / 主动抢占 / 心跳栅栏"]
        Conv --> LG["LangGraph 多跳推理图<br/>路由 -> 检索/补查 -> 校验 -> 引用生成"]
        LG --> Search["SearchService<br/>Dense + BM25 + RRF + Cross-Encoder"]
        LG --> Graph["GraphRecall 白盒图谱<br/>实体消歧 -> 有界两跳 -> 拓扑缓存"]
        API --> Handoff["HandoffService<br/>状态机 / 乐观锁 / 人工接管队列"]
        API --> Support["Support Agent<br/>LangGraph interrupt() / Command(resume)"]
    end

    subgraph Offline["离线知识治理与异步流水线"]
        API --> Ver["VersionService<br/>隔离命名空间 / 门禁 / 原子发布回退"]
        Ver --> Outbox["SQL Outbox<br/>FOR UPDATE SKIP LOCKED"]
        Outbox -->|Celery + Redis| Worker["PipelineExecutor / GraphBuildExecutor<br/>preview -> build -> check -> graph_build"]
    end

    subgraph Storage["持久化与外部依赖"]
        MySQL[("MySQL 8.0<br/>元数据 / 5表图谱快照 / Checkpoint / Outbox")]
        Milvus[("Milvus 3.0<br/>逻辑命名空间 + generation 向量索引")]
        Redis[("Redis<br/>限流 / Celery Broker")]
        Models["模型与精排服务<br/>DeepSeek Chat / 智谱 embedding-3 / 百炼 qwen3.7-text-rerank"]
    end

    Online --> MySQL
    Online --> Milvus
    Online --> Redis
    Online --> Models
    Offline --> MySQL
    Offline --> Milvus
    Offline --> Models
```

---

## 目录结构

```text
.
├── src/retrieval_graph/          # 后端核心代码（保留 retrieval_graph 包名兼容）
│   ├── api/                      # FastAPI 路由、中间件、SSE 与鉴权入口
│   ├── online/                   # 在线查询服务（QueryService、活跃任务抢占）
│   ├── offline/                  # 离线流水线（PipelineExecutor、Ingestion、图谱抽取与构建）
│   ├── search/                   # 混合检索、BM25/RRF、Cross-Encoder 精排、实体链接与图谱召回
│   ├── storage/                  # MySQL ORM、UoW 事务边界、Checkpoint、图谱读缓存、Outbox 任务表
│   ├── support/                  # 设备报修 Support Agent（LangGraph interrupt/resume 审批流）
│   ├── contracts/                # 模块边界协议（R2 依赖隔离契约）
│   ├── providers/                # 可替换 Chat / Embedding / Rerank 模型客户端
│   ├── conversation_service.py   # 轮次生命周期、心跳栅栏与在途取消协调
│   ├── handoff_service.py        # HITL 控制面状态机、乐观锁与严格锁序
│   └── version_service.py        # 知识版本封存、发布门禁、会话钉住与原子回退
├── frontend/                     # Vue 3 + TypeScript + Vite 工作台及冻结 OpenAPI 契约
├── eval/                         # 评测集、7 组消融实验框架（eval/ablation）与规模演练（pipeline_drill.py）
├── data/                         # 开源设备手册原件、真实消融实测产物与流水线演练报告
├── docs/                         # 架构白盒文档、实测报告与阶段验收归档（见 docs/README.md）
├── tests/                        # 单元测试、故障注入、HITL 并发、契约与架构边界测试
├── deploy/                       # 生产/Worker/Prometheus+Grafana/Jaeger 部署配置
└── scripts/                      # 启动检查、数据库迁移、发布打包与演示脚本
```

---

## 技术栈

| 层次 | 选型与工程说明 |
|---|---|
| 语言与包管理 | Python >= 3.11、`uv` + 锁文件（正式分发名 `tracemind-rag`，导入包 `retrieval_graph`） |
| 智能体编排 | LangGraph、LangChain、`langgraph-checkpoint-mysql[asyncmy]` |
| Web 与前端 | FastAPI、Uvicorn、httpx；Vue 3 + TypeScript + Vite（前后端分离，同源代理） |
| 异步与限流 | Celery 5.6 + Redis（SQL Outbox 权威状态 + Redis 仅作投递/限流） |
| 元数据与图谱 | MySQL 8.0、SQLAlchemy Async、`asyncmy`、Alembic（含 5 表图谱快照与 30+ 治理表） |
| 向量检索 | Milvus 3.0 (`pymilvus`) + 项目内 BM25 + RRF 融合 |
| 模型与精排 | DeepSeek Chat（对话推理）、智谱 `embedding-3`（2048D 向量）、阿里云百炼 `qwen3.7-text-rerank`（Cross-Encoder 精排，支持 `/v1/rerank` 切换） |
| 可观测与验证 | OpenTelemetry / Jaeger、Prometheus / Grafana、pytest、mypy (`--strict`)、Ruff |

---

## 快速启动

### 1. 环境初始化

```powershell
uv sync --locked --python 3.11
uv run --locked python -m retrieval_graph.init_env
```

> `init_env` 仅在 `.env` 不存在时生成配置模板与本地开发令牌，不会覆盖已有 `.env`。

在本地 `.env` 中配置核心密钥与地址（参考 [.env.example](.env.example)，密钥禁止提交 Git）：
- `DB_USER` / `DB_PASSWORD`（或 `MYSQL_DSN`，库名须以 `tracemind_` 开头）
- `CHAT_API_KEY`（如 DeepSeek）
- `EMBEDDING_API_KEY`（如智谱 `embedding-3`）
- `RERANK_PROVIDER=cross_encoder`、`RERANK_API_FORMAT=dashscope`、`RERANK_MODEL=qwen3.7-text-rerank`、`RERANK_API_KEY`（如阿里云百炼，可选，关闭可设为 `none` 或 `chat`）

### 2. 数据库迁移与服务启动

```powershell
uv run --locked python -m retrieval_graph.bootstrap
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_demo.ps1
```

另起终端启动前端工作台：

```powershell
npm --prefix frontend ci
npm --prefix frontend run dev
```

- 工作台入口：`http://127.0.0.1:5173/`
- OpenAPI 文档：`http://127.0.0.1:8000/docs`
- Linux 启动命令：`uv run --locked uvicorn retrieval_graph.api.app:app --host 127.0.0.1 --port 8000 --workers 1`

---

## 评测、故障演练与验证命令

> 若 Windows 工作目录含空格导致 `uv` trampoline 异常，可直接使用 `.\.venv\Scripts\python.exe -m ...` 执行以下全部命令。

### 核心专项测试（离线隔离环境，不消耗真实模型额度）

```powershell
# HITL 状态机、在途 AI 抢占、LangGraph interrupt/resume
.\.venv\Scripts\python.exe -m pytest tests/unit_tests/test_hitl_concurrency.py -vv

# 真实子进程硬杀 (kill -9 等价)、僵尸 Worker 三连拦截、零停机切版与回退
.\.venv\Scripts\python.exe -m pytest tests/unit_tests/test_pipeline_fault_injection.py -vv

# 知识图谱白盒消歧、扇出剪枝、拓扑缓存与 Cross-Encoder 精排
.\.venv\Scripts\python.exe -m pytest tests/unit_tests/test_kg_whitebox.py tests/unit_tests/test_rerank.py tests/unit_tests/test_ablation.py -vv

# OpenAPI 契约冻结与 R2 模块依赖边界守护
.\.venv\Scripts\python.exe -m pytest tests/unit_tests/test_r1_contract.py tests/unit_tests/test_r2_boundaries.py -vv
```

### 复现 48 题消融实验与 34 文档异步流水线规模演练

```powershell
# 离线零成本烟雾验证 48 题消融流水线
.\.venv\Scripts\python.exe -m eval.ablation.runner --offline --groups G1,G2,G3,G4,G5_v2 --out-dir data/ablation-runs/smoke-offline

# 34 份 Prusa 手册（224 Chunks）异步流水线规模与零停机切换演练（--mode live 使用 .env 真实 embedding-3）
.\.venv\Scripts\python.exe -m eval.pipeline_drill --mode offline --out-dir data/pipeline-drills/prusa-34docs-offline
```

---

## 核心 API 概览

| 分类 | 方法与路径 | 说明 |
|---|---|---|
| 健康检查 | `GET /health` | 探测 MySQL 迁移与 Milvus 版本，不调用收费模型 |
| 知识库原件 | `POST /api/knowledge-bases/{kb}/sources` | 登记原件与 `(knowledge_model, knowledge_version)` 范围 |
| 异步治理 | `POST /api/knowledge-bases/{kb}/tasks/{preview\|build\|check}` | SQL Outbox 幂等提交离线解析、构建与回归检查任务 |
| 版本发布 | `POST /api/knowledge-bases/{kb}/versions/{ver}/publish` | 门禁与 `expected_current` CAS 校验后原子切换或回退 |
| 图谱查询 | `POST /api/knowledge-bases/{kb}/graph/query` | 同范围有界两跳故障关系查询与原文片段溯源 |
| 多跳问答 | `POST /api/chat` · `POST /api/chat/stream` | 支持 `dense` / `hybrid` / `hybrid_rerank` / `graph_hybrid`、幂等键与 SSE 断线恢复 |
| 人工接管 | `POST /api/knowledge-bases/{kb}/threads/{id}/handoff` · `.../handoffs/{case}/actions` | 主动抢占在途 AI、推送 `preempted` 事件、版本化认领/回复/结案/恢复 AI |
| 业务工单 | `POST /api/support/runs` · `POST /api/support/actions/{id}/{confirm\|cancel}` | Support Agent 结合 LangGraph `interrupt()` / `Command(resume=...)` 的审批闭环 |

---

## 核心白盒文档入口

- **知识图谱与消融实验**：[71-知识图谱白盒架构与消融演进](docs/71-知识图谱白盒架构与消融演进.md)
- **HITL 状态机与并发抢占**：[72-HITL状态机并发抢占与Checkpoint恢复白盒架构](docs/72-HITL状态机并发抢占与Checkpoint恢复白盒架构.md)
- **异步流水线与故障注入**：[73-异步流水线故障注入与版本零停机切换实测](docs/73-异步流水线故障注入与版本零停机切换实测.md)
- **高并发安全与缓存压测**：[74-后端高并发安全与拓扑缓存压测报告](docs/74-后端高并发安全与拓扑缓存压测报告.md)（真实 **MySQL 8.0.46 InnoDB** 压测：20/50/100 并发拓扑缓存提速 **1.37x–1.43x** / P99 降 **25.5%–36.7%**，50 并发抢单与 30 并发切版 DB 级 CAS 严格 1 胜出 / 0 死锁 / 0 脏写，20 并发在途 AI 抢占 **408.6 ms** 全撤）
- **完整文档分类索引**：[docs/README.md](docs/README.md)（包含历史 R0–R5、KG01–KG06、部署告警、备份恢复与面试题库）

---

## 上游出处与兼容性说明

本项目早期基于 [langchain-ai/retrieval-agent-template](https://github.com/langchain-ai/retrieval-agent-template) 二次开发，保留原作者元数据与 [MIT 许可证](LICENSE)；评测与演练所使用的官方设备故障手册节选自 [prusa3d/Prusa-Error-Codes](https://github.com/prusa3d/Prusa-Error-Codes)（按 GPL-3.0 保留原件许可证与来源校验）。

分发名 `tracemind-rag` 与 Python 导入包 `retrieval_graph` 保持向后兼容。所有离线单元测试与隔离 SQLite 实测均已明确标注边界，不替代真实多节点生产集群压测。
