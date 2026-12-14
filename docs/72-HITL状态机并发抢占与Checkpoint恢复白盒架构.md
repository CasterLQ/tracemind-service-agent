# TraceMind HITL 状态机、并发抢占与 LangGraph Checkpoint 恢复白盒架构

> 本文记录 TraceMind（`retrieval_graph`）第三批核心工程演进的完整白盒架构、并发防竞态机制、LangGraph 原生中断恢复落地与离线测试验证证据。所有状态流转、锁序、抢占路径与测试结果均与当前仓库代码逐行对齐。

---

## 一、设计背景与要解决的核心工程问题

在企业级运维与客服 Agent 场景下，人工接管（Human-in-the-Loop, HITL）最容易被做成一个"只改前端状态或写一张表"的弱一致性玩具，上线后立刻暴露四个并发与状态痛点：

1. **在途 AI 结果覆盖人工接管（Split-Brain Commit）**：用户点击"转人工"时，上一轮 AI 推理仍在调用大模型或工具；若只改库不抢占，不仅浪费后续 LLM Token 与延迟，还可能在人工回复后把旧的 AI 答案延迟写入会话或推到前端。
2. **多处理人抢单与状态非法跃迁**：多个客服同时认领/回复/结案同一事项、网络重传导致重复执行，或者处理人权限被管理员撤销/租约过期后仍继续操作。
3. **跨表加锁死锁风险**：`HandoffService`、`ConversationService`、`KnowledgeService` 同时操作知识库、会话、交接单、轮次与消息表，若锁序不一致，在 MySQL InnoDB 高并发下极易触发死锁回滚。
4. **高风险业务写操作（工单提交）缺乏原生图级暂停/恢复**：若仅靠业务表状态记录草稿，无法体现 LangGraph Checkpointer + 原生 `interrupt()` / `Command(resume=...)` 的持久化挂起与恢复能力。

TraceMind 通过**双层控制面状态机 + 四道并发拦截防线 + 双轨 LangGraph HITL 范式**，把 HITL 做成了可审计、可证明、防死锁的白盒并发架构。

---

## 二、双层控制面状态机与幂等乐观锁

### 1. 控制权与工单事项分离建模

TraceMind 在 MySQL 持久化层明确区分**会话控制权**与**人工交接事项**两张表（均由同一短事务原子维护）：

| 持久化实体 | 核心字段 | 状态集合与语义 | 源码位置 |
|---|---|---|---|
| `ConversationRow` | `control_mode`, `active_turn_id`, `runtime_id` | `ai`（AI 自动应答）→ `waiting`（待人工认领）→ `human`（人工处理中）→ `closed`（已结案） | `src/retrieval_graph/storage/models.py` |
| `HandoffRow` | `status`, `version`, `assignee_id`, `lease_until`, `summary` | `waiting` → `human` → `closed`；独立 30 分钟处理租约 `lease_until` 与自增乐观版本号 `version` | `src/retrieval_graph/storage/handoffs.py` |
| `HandoffEventRow` | `case_id`, `version`, `request_key`, `request_hash`, `action` | 绑定 `(case_id, request_key)` 的幂等操作日志，校验 `request_hash` 防同键异参重放 | `src/retrieval_graph/storage/handoffs.py` |

### 2. 声明式状态迁移表（`HANDOFF_TRANSITIONS`）

在 `src/retrieval_graph/handoff_service.py` 中，所有控制面跃迁收敛为显式声明表 `HANDOFF_TRANSITIONS` 与统一校验函数 `validate_transition(control_mode, action)`：

```mermaid
stateDiagram-v2
    [*] --> ai: new_thread()
    ai --> waiting: request (转人工 / 主动抢占在途AI)
    waiting --> human: claim (有 can_handle 权限认领 + 30min 租约)
    waiting --> waiting: reply (提问者补充说明)
    human --> human: claim (租约过期或原处理人被撤权后重领)
    human --> human: reply (处理人/提问者回复，续期租约)
    human --> closed: close (持有有效租约的处理人结案)
    closed --> waiting: reopen (仅提问者重开，清空 assignee/lease)
    closed --> ai: resume_ai (仅提问者恢复 AI 控制权)
```

- 非法迁移（如 `ai -> claim`、`waiting -> close`、`waiting/human -> resume_ai`、`closed -> claim`）统一由 `validate_transition()` 拒绝并返回 `409 HANDOFF_FORBIDDEN`；
- 结案后再发 `reply` 返回 `409 HANDOFF_CLOSED`，提示先 `reopen`。

### 3. 乐观锁（`expected_version` CAS）+ 租约 + 幂等回放

每次 `HandoffService.action()` 变更均在同一 InnoDB 事务内依次执行：
1. **幂等键校验（`replay`）**：锁定 `(case_id, request_key)`，若已执行且 `request_hash`（含 `user + action + content + expected_version`）一致则直接返回当前快照；若同键不同参返回 `409 IDEMPOTENCY_CONFLICT`。
2. **乐观版本 CAS**：校验 `case.version == body.expected_version`，失配即抛出 `409 HANDOFF_CHANGED`，防止基于陈旧视图覆盖他人操作。
3. **权限与租约栅栏**：认领需独立服务权限 `MemberRow.can_handle=True`（与知识库管理权限解耦）；若原处理人仍有效且 `lease_until > utcnow()`，其他处理人抢单返回 `409 HANDOFF_CLAIMED`；若原处理人租约到期或被撤权，允许平滑重领。

### 4. 防死锁全局加锁序（InnoDB Strict Lock Ordering）

TraceMind 全链路强制固定行锁获取顺序，杜绝环路等待：

```
Account / Member (LibraryRow FOR UPDATE via KnowledgeService.access)
  ──▶ ConversationRow FOR UPDATE (_thread)
        ──▶ HandoffRow FOR UPDATE (populate_existing=True)
              ──▶ TurnRow FOR UPDATE
                    ──▶ MessageRow / Evidence
```

`HandoffService.locked_case()` 先以无锁定位查询读取 `(thread_id, requester_id)`，随后严格按照 **`Library -> Conversation -> Handoff (FOR UPDATE, populate_existing=True)`** 顺序加锁并刷新最新行快照，保证与 `HandoffService.request()` 及 `ConversationStore._guard()` 锁序 100% 一致。

---

## 三、四道并发防线：阻止接管后在途 AI 结果提交并立即取消流

当 AI 正在运行（例如阻塞在检索或 LLM 推理阶段），用户点击转人工 `HandoffService.request()` 时，TraceMind 通过**四层纵深机制**确保"零在途答案提交、零后续 LLM 调用、前端毫秒级感知"：

```mermaid
sequenceDiagram
    participant User as 用户/前端 SSE
    participant Handoff as HandoffService.request()
    participant DB as MySQL (InnoDB)
    participant Conv as ConversationService.execute()
    participant Graph as LangGraph Task (graph_task)

    User->>Conv: POST /chat (claim_turn 签发 fence=F1)
    Conv->>Graph: asyncio.create_task(_invoke_graph) 注册 active_turn_tasks[thread_id]
    Conv->>Conv: 启动 _heartbeat() 周期 renew(claim)
    Note over Graph: 阻塞在 LLM complete() 阶段...

    User->>Handoff: POST /handoffs (转人工)
    Handoff->>DB: 事务内锁 Library->Conversation->Handoff->Turn
    Handoff->>DB: control_mode='waiting', turn.status='interrupted', turn.fence=F2 (轮转栅栏)
    DB-->>Handoff: Commit 成功
    Handoff->>DB: ProgressStore.record_preempted() 写入 SSE preempted 事件
    Handoff->>Graph: runtime.preempt_thread(thread_id) -> graph_task.cancel() (同进程毫秒级抢占)

    alt 同进程实例
        Graph-->>Conv: CancelledError -> check_delivery() 命中 HUMAN_CONTROL
    else 跨进程/多副本实例
        Conv->>DB: _heartbeat() 调用 renew(claim) 发现 control_mode!='ai' 或 fence!=F1
        Conv->>Graph: _heartbeat 主动 graph_task.cancel() 并透传 HUMAN_CONTROL/TURN_FENCED
    end

    Conv-->>User: 不走 complete_turn (0 条 AI 消息落库)，标记非可重试，SSE 推送 preempted(human_takeover)
```

| 防线层级 | 机制与实现位置 | 解决的竞态场景 | 生效延迟 |
|---|---|---|---|
| **第一道：SQL 栅栏轮转** | `HandoffService.request()` 在事务内将 `ConversationRow.control_mode` 切为 `waiting`、`active_turn_id=None`，并将运行中 `TurnRow` 置为 `interrupted` + **旋转 `TurnRow.fence = uuid4().hex`** | 所有副本共享权威状态；任何携带旧 `fence` 的后续检查立即失效 | 事务提交瞬间 |
| **第二道：同进程主动抢占 + SSE 广播** | 事务提交后，`ProgressStore.record_preempted()` 写入 `type="preempted", payload={"status": "human_takeover"}` 事件；`QueryService.preempt_thread(thread_id)` 立即对 `active_turn_tasks[thread_id]` 执行 `task.cancel()` | **同进程内无需等待当前 LLM 调用完成或下一轮心跳**，立即中断 `await` 挂起点并通知前端 SSE | 毫秒级（实测拦截 10s 阻塞调用 < 50ms） |
| **第三道：跨进程心跳栅栏取消** | `ConversationService._heartbeat()` 每 `turn_lease_seconds / 3` 执行 `conversations.renew(claim)`；若其他 API 副本已切走控制权或轮转 `fence`，心跳捕获 `HUMAN_CONTROL` / `TURN_FENCED` 并立刻 `target.cancel()` | 多副本水平扩展部署下，请求与接管命中不同 Worker 进程时也能主动中止在途推理 | `<= lease / 3` |
| **第四道：提交期二次校验（兜底零泄漏）** | `ConversationStore.complete_turn()` 与 `CheckpointAdapter._fence()` 在落库/写 Checkpoint 前再次调用 `_guard()` 强校验 `control_mode == "ai"` 且 `turn.fence == claim.fence` | 即便极端时序下 `graph_task` 刚返回结果还未收到取消信号，SQL 事务层仍 100% 拒绝写入 `MessageRow` | 强一致兜底 |

> **关键细节**：`ConversationService.execute()` 在捕获由抢占触发的 `CancelledError` 时，会将异常还原为 `AppError("HUMAN_CONTROL")` 或 `AppError("TURN_FENCED")`，并确保 `retryable=False`（不会把已人工接管的轮次错标为可自动重试，也不会触发多余的重试与 Token 消耗）。

---

## 四、双轨 LangGraph HITL 范式：Checkpoint 恢复与原生 `interrupt()` 审批

TraceMind 并非把 LangGraph 仅当作线性流程包装，而是针对两类不同业务需求分别落地了两种 LangGraph 原生能力：

### 轨 1：问答多跳图的 Checkpoint 断点续跑（`src/retrieval_graph/graph.py` + `storage/checkpoints.py`）

- 底层通过 `CheckpointAdapter` 封装 `AsyncMySQLSaver`（单测可注入 `InMemorySaver`），将 LangGraph 节点状态持久化到 MySQL checkpoint 表，并使用服务端派生的不可伪造 `checkpoint_key`。
- 每次写入/读取 Checkpoint 前执行 `_fence()` 校验 SQL `TurnRow.fence` 与 `control_mode == "ai"`。
- 当遇到模型超时、网络抖动或进程重启（`TURN_INTERRUPTED`）时，客户端携带原 `Idempotency-Key` 重试即可从最后一个安全 Checkpoint 断点恢复，无需重跑已完成的检索与推理步；轮次完成后自动 `delete_owned()` 清理临时快照。

### 轨 2：高风险业务工单的原生 `interrupt()` + `Command(resume=...)`（`src/retrieval_graph/support/graph.py` & `support/api.py`）

在设备报修服务助手（Support Agent）中，当模型检索完设备档案与故障手册、决定调用 `prepare_service_ticket` 生成待确认维修工单草稿时，采用 **LangGraph 原生中断-恢复闭环**：

1. **图拓扑与 Checkpointer 复用**：
   - 节点链路：`START -> decide -> act -> approval_gate -> END`（非草稿结束则 `act -> END`）。
   - `drive()` 编译 `StateGraph(SupportState)` 时直接复用 `_support_saver(runtime)`（即权威 `runtime.checkpoints.saver`），并派生服务端隔离线程键 `support_checkpoint_key(user, run_id) = "tracemind_" + sha256("support:{user}:{run_id}")`。
2. **原生 `interrupt()` 持久化挂起**：
   - `act` 节点完成草稿落库（`ActionRow.status="pending"`、`RunRow.status="awaiting_confirmation"`）后，条件边路由至 `approval_gate` 节点。
   - `approval_gate` 调用 `langgraph.types.interrupt({"kind": "service_ticket_approval", "run_id": ..., "action_id": ..., "summary": ...})` 主动挂起图执行，此时 Checkpointer 落盘完整状态（`state.next == ("approval_gate",)`），接口安全返回待确认草稿，**零建单副作用**。
3. **`Command(resume=...)` 恢复与幂等兼容**：
   - 用户点击确认或取消后，`/api/support/actions/{action_id}/confirm` 或 `/cancel` 调用 `resume_approval(runtime, user, action_id, decision)`。
   - 后端读取 `support_checkpoint_key(user, run_id)` 检查 `state.next` 是否停留在 `approval_gate`，若命中则调用 `compiled.ainvoke(Command(resume={"decision": decision, "actor": user, "action_id": action_id}), config=config)` 唤醒图继续执行 `service.confirm()` / `service.cancel()`（在 SQL 事务内完成设备版本乐观校验与工单创建/取消），完成后自动清理该次工单 Checkpoint。
   - 对于历史遗留数据、幂等重复点击或直接注入 SQL fixture 的场景，若已无活跃 Checkpoint，自动无缝回退到 `SupportService.confirm()` / `cancel()` 幂等 SQL 路径，保持 OpenAPI 契约 100% 兼容。

---

## 五、离线自动化测试与类型校验验证证据

本次改造所有代码变更已通过严格静态类型检查与全量关联单元测试：

| 验证项 | 执行命令 / 范围 | 结果 |
|---|---|---|
| **HITL 状态机与并发专项单测** | `tests/unit_tests/test_hitl_concurrency.py`（5 项）：<br>1. `test_handoff_state_machine_table_and_illegal_transitions`（完整合法/非法状态跃迁断言）<br>2. `test_handoff_preempts_inflight_ai_immediately_and_emits_sse_event`（10s 阻塞 LLM 在转人工时毫秒级取消、`calls == 1`、0 条 AI 消息入库、SSE 含 `preempted/human_takeover`）<br>3. `test_cross_process_fence_rotation_cancels_inflight_ai_via_heartbeat`（模拟跨进程直接修改 SQL `control_mode` 与 `fence`，心跳 50ms 级主动取消在途 AI、0 条 AI 消息入库）<br>4. `test_support_ticket_uses_langgraph_interrupt_and_command_resume[confirm]`（验证 `state.next == ("approval_gate",)`、`__interrupt__` 载荷、`Command(resume=...)` 恢复建单与 Checkpoint 清理）<br>5. `test_support_ticket_uses_langgraph_interrupt_and_command_resume[cancel]`（验证原生挂起后取消、0 条工单落库与 Checkpoint 清理） | **5 passed (2.18s)** |
| **全量关联回归与契约边界测试** | `test_hitl_concurrency.py`, `test_handoffs.py`, `test_support.py`, `test_conversations.py`, `test_r1_contract.py`（OpenAPI 契约精确比对）, `test_r2_boundaries.py`（模块依赖边界）, `test_kg_whitebox.py`, `test_rerank.py`, `test_ablation.py` | **66 passed, 0 failed (27.41s)** |
| **静态类型检查（`mypy --strict`）** | `handoff_service.py`, `storage/progress.py`, `conversation_service.py`, `support/graph.py`, `support/api.py` | **0 errors** |

> **说明**：以上验证均基于隔离 SQLite + `InMemorySaver` + 离线合成模型完成，用于严格验证并发竞态、状态机、OpenAPI 契约与图挂起/恢复机制；不替代真实 MySQL InnoDB 生产压测。

---

## 六、关键源码索引

- 声明式状态机、严格锁序与主动抢占触发：[handoff_service.py](../src/retrieval_graph/handoff_service.py)
- 进程内活跃任务注册与立即抢占：[query.py](../src/retrieval_graph/online/query.py)
- 轮次执行、心跳栅栏取消与非可重试处理：[conversation_service.py](../src/retrieval_graph/conversation_service.py)
- `preempted` SSE 进度事件持久化：[progress.py](../src/retrieval_graph/storage/progress.py)
- Support Agent 原生 `interrupt()` / `Command(resume=...)`：[graph.py](../src/retrieval_graph/support/graph.py) 与 [api.py](../src/retrieval_graph/support/api.py)
- 专项并发与原生中断恢复测试：[test_hitl_concurrency.py](../tests/unit_tests/test_hitl_concurrency.py)
