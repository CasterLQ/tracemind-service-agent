# 知迹服务助手运行与演示

**最新运行方式见[34统一指南](34-资料范围与后台切分运行指南.md)：服务助手按设备型号/资料版本硬过滤；Linux Worker已支持结构切分配置快照。**

日期：2026-11-02。项目展示名为 **知迹服务助手 · TraceMind Service Agent**。分发名 `tracemind-rag`、导入包 `retrieval_graph` 和工作目录保留兼容；此前A–I及冻结包名称属于历史记录。

## 启动

主库已应用迁移0007，新增设备、业务运行、动作草稿、工单和审计事件五张表。正常启动：

```powershell
.\scripts\start_demo.ps1 -EnableSupport -AdaptiveAgent -AsyncIngest -EnableMetrics
```

访问 `http://127.0.0.1:8000/`，使用现有开发令牌连接，切换 **服务助手 · 工单办理**。业务开关默认关闭，`-EnableSupport`只影响当前进程，不改写 `.env`；不传该参数时原知识问答继续可用。Jaeger已单独启动时可再加 `-EnableObservability`。

新环境先运行 `uv sync --locked --extra observability` 和 `uv run --locked --extra observability python -m retrieval_graph.bootstrap`；MySQL、Milvus、Redis及模型凭据仍在本地配置，不能发到聊天或提交。

## 演示资料

已为当前配置中按用户ID排序的首个开发身份准备 **A102 / TracePump-Demo** 合成设备和合成故障手册。原业务数据不覆盖、不自动创建工单；其他身份需显式初始化：

```powershell
# 将占位文字替换为DEV_AUTH_TOKENS映射的用户ID，不是令牌键：
uv run --locked python -m scripts.seed_support_demo --user "你的开发用户ID" --with-manual
```

不传 `--with-manual` 仅建立合成设备，不调用模型。带该参数会导入UTF-8合成手册，必要时产生一次Embedding调用；相同用户和文件内容复用既有资料。

合成手册定义：TracePump-Demo报E07表示进水滤网堵塞，由有资质的维修人员按手册检查，必要时更换滤网。这个定义只用于本项目演示，不适用于真实型号设备。

## 五分钟演示

1. **说明场景**：输入设备A102，提问“ A102设备一直报E07，帮我查原因并安排处理。”
2. **展示决策**：模型查询设备、历史工单和知识库。建议必须有当前用户可用的业务事实或知识证据；不能凭模型参数伪造归属。检索来源只从本轮实际入模且仍有效的证据中选取。
3. **展示草稿**：页面显示设备、问题和建议、知识来源及15分钟期限；此时尚未创建工单。可以取消，也可以补充所需信息。
4. **确认办理**：点击“确认创建工单”，服务端锁定动作、检查设备及来源版本，在同一事务内创建工单并登记回执。
5. **验证可靠性**：刷新结果、重新连接后从最近业务记录恢复；读取已有工单不会重新生成。新工单状态为open，页面明确提示尚未自动派单。

没有明确设备时先补问；消息中出现多个可能编号且未显式选择设备时先澄清。最多补充两次信息，预算累计不重置。请求中断后可刷新读取已保存结果；运行超过租约且未保存最终结果时显示interrupted，应另发请求，首版不自动重放中断的模型动作。

## 接口与边界

业务路径为 `/api/support`：runs的创建/最近列表/详情/补充信息，actions的confirm/cancel，tickets详情。创建run要求32位十六进制Idempotency-Key；同键同内容复用，同键不同内容409。身份只由现有Bearer认证获取。

模型只读业务或提出草稿，不能调用confirm。工单依靠MySQL动作行锁、唯一约束和事务实现重复/并发确认只落一张；既有确认回执在后续设备或资料变化后仍可读取，不再次执行。未执行草稿遇到过期、设备revision变化、来源删除/换代时拒绝确认，需重新准备。

每个run累计最多6次工具动作、8次Chat HTTP尝试、3次Embedding HTTP尝试，每次主动执行最多120秒。失败尝试预先计入数据库预算，等待确认/补充不占执行时间；补充或服务重启不能重置预算。

## 架构

```mermaid
flowchart LR
    U[Vue服务助手] --> API[FastAPI 认证与业务接口]
    API --> G[LangGraph 决策与工具循环]
    G --> B[设备与工单只读工具]
    G --> R[检索与原文工具]
    B --> SQL[(MySQL 业务事实与运行预算)]
    R --> V[(Milvus 文档向量)]
    R --> SQL
    G --> D[持久化待确认草稿]
    D --> U
    U --> C[确认接口：权限与版本复核]
    C --> T[MySQL事务：工单与执行回执]
    G --> O[Jaeger与Prometheus]
```

此图描述已实现的本地模块边界，不代表部署为多个微服务。原知识问答、异步资料导入与只读MCP保持原入口。

## 可观测性

增加 `support.run`、`support.decide`、`support.tool`、`support.confirm` Trace跨度；已有模型/检索跨度继续可用。新增 `tracemind_support_runs_total{component,outcome}` 和 `tracemind_support_run_seconds`，延迟含本次主动执行，不含用户等待。指标标签无用户、设备、工单编号和正文。

原19面板保持使用；新业务指标可在Prometheus查询，未额外修改VM Grafana面板。详情及实测边界见[交付与验证](30-业务型Agent交付与验证.md)。
