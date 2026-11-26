# 独立 Web 工作台

2026-11-15 UI第一批交付采用侧栏导航、独立页面路由和共享知识库上下文。入口为 `/chat`、`/knowledge/sources`、`/knowledge/versions`、`/service/handoffs`、`/support`、`/settings/members` 和 `/history`。知识库选择使用经服务端可访问列表核对的 `kb` 查询参数。登录会话保存在内存，刷新后重新登录可恢复URL中的目标库。实施及精简验证记录见[文档64](../docs/64-前端UI重构第一批规划.md#第一批实际交付记录)。

R3 使用两个独立HTTP入口。查询API运行于8000，知识管理API运行于8001，Web运行于5173。

```powershell
uv run --locked uvicorn retrieval_graph.apps.query_api:app --host 127.0.0.1 --port 8000 --workers 1
uv run --locked uvicorn retrieval_graph.apps.knowledge_api:app --host 127.0.0.1 --port 8001 --workers 1
uv run --locked python -m retrieval_graph.processing_dispatcher
```

以上命令分别在独立终端执行。Linux Worker入口为`python -m retrieval_graph.processing_worker`。首次运行前显式迁移到0013，并完成旧队列停写/排空核对。R3实施与验收边界见[文档54](../docs/54-R3异步流水线实施计划与记录.md)。

R1 起此目录可独立构建、启动，Python API 不再默认返回页面。Node >=22.12（容器使用24），依赖锁在 package-lock.json。

在项目根目录执行：

```powershell
npm --prefix frontend ci
npm --prefix frontend run dev
```

开发模式访问 http://127.0.0.1:5173。Vite与正式Node服务复用网关方法及完整路由匹配，将查询接口转发到8000、管理接口转发到8001。使用WEB_QUERY_UPSTREAM和WEB_API_UPSTREAM分别设置上游。

独立构建与运行：

```powershell
npm --prefix frontend run build
npm --prefix frontend run serve
```

build 只写 dist；serve 使用 Node 标准库，不需要 Python 或运行时 npm 依赖。可将 dist/ 和 server.mjs 一起部署到新目录。配置通过运行进程的环境变量传入，不自动加载后端 .env：

| 配置 | 默认值 | 用途 |
|---|---|---|
| WEB_HOST | 127.0.0.1 | Web 监听地址；容器内为0.0.0.0 |
| WEB_PORT | 5173 | Web 端口 |
| WEB_API_UPSTREAM | http://127.0.0.1:8001 | 知识管理API origin，禁止凭据、路径和查询参数 |
| WEB_QUERY_UPSTREAM | http://127.0.0.1:8000 | 查询API origin；显式只配置WEB_API_UPSTREAM时兼容组合入口 |
| WEB_DIST | 相邻 dist/ | 静态目录；启动时读入，更新产物后需重启 |
| WEB_PROXY_TIMEOUT_MS | 200000 | 上游空闲超时，覆盖 API 默认180秒请求时限 |
| WEB_MAX_BODY_BYTES | 11534336 | 网关上传上限；API 默认仍限制10MiB文件及64KiB封装 |

生产配置调整API超时/文件大小时须同步Web、外层网关与客户端。Caddy与Node网关由`scripts/export_api_routes.py`生成查询路由，重叠路径按方法及完整模板分流；`/openapi.json`由Web合并两个API的schema。Caddy运行/TLS验收仍待完成。

生成契约：contracts/openapi.json 是 R0 的受控快照；`npm run contracts:generate` 生成 src/api/generated.ts，`npm run contracts:check` 检查是否漂移。后端 test_r1_contract.py 比对当前 OpenAPI。更新接口时先导出并审阅快照，再重新生成；没有声明 schema 的旧 dict 响应仍使用局部类型，不宣称完全类型安全。LoginInput、ChatRequest 已由实际调用消费。

统一传输位于 src/api/client.mjs，支持 JSON/FormData/blob/204、Bearer、错误码/trace、AbortSignal、幂等头及现有 SSE。状态模块已迁入 src/state/。不会自动重试写操作；只读观察不生成答案，显式原请求重试保留键和请求体。组件仍负责权限变化后的清屏及业务状态。

仓库根目录运行 `npm --prefix frontend test` 执行 tests/web 下的客户端/状态/实际 HTTP 代理测试。独立镜像构建上下文仅为此目录：`docker build -t tracemind-web:r1 frontend`。Docker/TLS 的实际部署验收另见文档52中的边界。

旧 sync-assets 脚本已退出；不要将 dist 再复制回 Python web/。冻结旧页面仅供原源码兼容，当前页面不再提供旧入口链接。
