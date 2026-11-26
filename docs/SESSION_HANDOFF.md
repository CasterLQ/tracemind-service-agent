# Codex 会话交接：知迹服务助手

## 外部资料自动同步的接续开发

后续目标是让一个固定 Git 仓库目录中的技术资料定时同步到指定知识库，发现新增或修改后自动构建候选版本并运行现有样本检查，由管理员审阅和发布。首版处理新增、修改和无变化三种情况，上游删除暂留给管理员处理。以现有功能分支为开发基线。

1. 先用 [文档 44](44-统一知识库入库实施与验证.md)、[文档 54](54-R3异步流水线实施计划与记录.md) 和 [文档 55](55-R4版本与历史兼容实施及验收.md) 核对原件、异步任务和版本边界。确认实际 Git 仓库、分支、目录、目标知识库、型号及手册版本，再接实际资料源。
2. 实现一次可手动运行的同步命令，由外部调度器周期调用。先固定当次读取的 Git 提交，用来源标识和相对路径识别文件，用内容哈希判断变化。保留同步状态，使重复触发或中途失败重试能找回已提交的原件、候选版本和任务。
3. 复用 `KnowledgeService.upload`、`VersionService.create` 和 `ProcessingJobs` 的 preview、build、check 链路。候选版本以同步开始时的已发布版本为基线，同路径的新原件替换旧原件，其他原件继续保留。样本仍需绑定候选中的有效原件，管理员发布时核对基线版本是否已经变更。既有会话继续绑定原版本。如目标库要求图谱，新版本使用现有图谱构建流程重新生成快照并完成检查与审阅。
4. 用小型固定语料验证首次同步、无变化、同路径更新、重复触发和中断恢复。核对候选构建及检查结果、当前发布指针、旧会话和管理员发布后的新会话。当前构建会处理候选所选资料，跨版本复用向量另行设计。

## 项目开发收尾（2026-11-19）

用户将图谱构建失败恢复定为最后一项优化。已修复跨记录重复引文的定位和异型号示例的纠错，候选校验失败时保留其他完成单元，重试复用结果。原 19 分块回放中，3 个失败单元通过真实模型定向修正，隔离环境构建、封存、检查、发布和范围查询均通过。相关 111 项测试通过。详见[70收尾记录](70-KG06效果评估与演进结论.md#图谱构建恢复与收尾2026-11-19)。

当前交付记录见[迁移与验收清单](50-RAG重构迁移与验收清单.md)。开发收尾以当前工作区为准，生产镜像、Caddy/TLS 和正式切流是独立的部署验收项。

## 前端第二批视觉深化交付（2026-11-15）

用户授权开始第二批。五类页面已统一蓝灰后台样式，问答为消息气泡与引用侧栏，版本为目录加单版详情，人工服务为事项列表与授权摘要/事件时间线，工单为表单/历史与结果/确认回执，成员为角色、处理权限和审计表格。新增business.css，沿用Vue/CSS与现有API。图谱增强检索选项和执行观测保留。详情见64末节。

独立审阅两项P2已修复，授权摘要恢复完整事项ID，版本刷新固定实际选中ID并在身份变化时清理审阅说明。版本选择新增失败回归后通过，最终只读复核无本轮新增P1/P2。前端47项、契约/类型/构建通过。

浏览器复用第一批独立MySQL/Milvus合成库，完成历史恢复、1次真实问答引用核验与反馈、跨页草稿/图谱模式保留、版本创建/切换/刷新、人工交接认领回复结案恢复AI、工单草稿取消与既有回执恢复、成员处理授权撤销及审计读取。五页面390px整体无横向溢出，桌面1440px与人工队列1280px检查通过。

待确认工单由SupportService显式种入合成状态，真实模型新调用Chat3/Embedding1。新增未构建版本草稿1个，离线任务0、发布变更0、实际工单0，人工事项已结案恢复AI，临时处理授权已撤销。原第一批验收库现在包含这些第二批记录，历史回执保持各自时点。证据private-evidence/ui-batch2-20261115，先读verification.json、layout-checks.json及最终截图，临时服务停止见shutdown.json。当前共享功能分支继续保留全部未提交成果。

## 当前证据效果评估完成（2026-11-15）

用户授权进行效果评估。已核对冻结配置、人工审核及回答指纹，复用原36次受控比较及6次公开回归，新增模型调用0。受控两模式各18次，trace关联实际HTTP为Chat各36，Embedding24对21；输入Token19803对40581，增加104.9%；接口中位2171.1对2325.4毫秒，增加7.1%。预算耗尽6次对3次，收益集中在A05缺资料题减少补查并给出带原文的缺资料说明。A01–A04必需来源覆盖两组均12/12，合成资料只有4块，可完全放入top_k=5。

公开题两模式均实际人审3/3，原受控图谱15/18实际人审通过，Hybrid受控18份缺少对应实际审核，整体人工正确率增益和逐断言支持率null。A06后续固定提示修正未混入原配对收益计算。保留显式graph_hybrid能力，现有默认dense继续沿用，较大真实手册上的配对增益仍待对应证据。

报告[70](70-KG06效果评估与演进结论.md)，可复现计算private-evidence/kg06-effects-20261115/evaluate.py，机器报告effect-result.json。当前证据分析已交付，KG-06更大范围人工配对质量验证不作通过宣称。无需为本轮指标重复调用模型或调整业务代码。

## KG05实际复核导入及定向修正收尾（2026-11-15）

用户回复复核完成。实际材料7组结论为G00/A01–A05有效、A06存在问题，全部24份回答指纹已核验，文档SHA256 c3ab84c224276a2659a29d7545cd430f7b917374489b614c272812c818e14629。已导入human-review-imported.json，并保存reviewed-final-human-review.md。6组21份实际回答通过，原A06三份失败保留。

A06根因是预算耗尽分支统一通用提示。按用户意见，固定拒答现在说明服务器当前型号/手册范围、实际调用上限、其他型号未包含本次范围、不能跨型号套用和切换目标范围/补充手册。outcome=budget_exhausted。新增失败回归后修复，图谱/Agent/知识库相关38项通过，冻结A06题目在真实服务3次逐字模板复验通过。a06-repair-result.json单列确定性修正，新人工标签null，原失败未改写。

本批当前范围按已通过实际复核及审核指令的确定性修正收尾，关闭回执见private-evidence/kg05-acceptance-20261115/closure-result.json及[69](69-KG05集中验收与最终复核.md#实际复核与修正关闭)。当前无需重审已通过材料或重复全套验收。业务增益、逐断言支持率及更大范围结论保持原证据边界，源码仍在共享功能分支。

## KG05集中自动验收完成，唯一待实际人工复核（2026-11-15）

用户要求开始验收并快速推进。固定6题覆盖跨文档关联、断电条件、先后顺序、冲突、缺资料及跨型号，两模式每题各3次共36次，使用真实隔离MySQL/Milvus/Redis/Chat/Embedding正常问答入口。新增手册及图谱候选是明确合成的工程夹具，类型/原文跨度校验后经正常构建、检查和自动化工程核验note发布。候选抽取HTTP0。36次HTTP200，实际引用权限/范围和原文核验通过，专用10项通过，SQL36个completed、活动任务/轮次0。

图谱18次中15次有引用，跨型号3次因chat_call_limit保守拒答；Hybrid缺资料和跨型号共6次此类拒答，保留实际不足。代理已做预审，人工语义标签及业务增益仍为null。唯一人审材料private-evidence/kg05-acceptance-20261115/final-human-review.md共7组，G00为之前官方04211六份回答，A01–A06每组为原文/预期及三次图谱回答。请读取用户实际填写的各组末尾结论后，按回答指纹导入；内容变化不得沿用标签。Hybrid基线及全部实际输出在answers.json。

接续先读[69集中验收](69-KG05集中验收与最终复核.md)、acceptance-result.json、automatic-summary.json与sql-audit.json。当前无需再扩大题集、增加功能或重跑已有全套测试，完成这一次实际复核后即可按结果关闭本批质量验收。

## KG-05正常问答工程闭环完成（2026-11-15）

用户授权推进KG-05并要求完成最后一项，随后要求控制剩余额度。graph_hybrid已接入正常知识库问答，服务器绑定真实成员、会话固定版本及明确型号/手册范围，使用最多2起点/2跳/4路径，完整路径优先占用原证据上限。缺图谱或无法补查时记录实际基础检索模式和原因，授权失效直接拒绝。上下文缺少路径任一原文即移除整条路径。生成前后、答案节点及SQL提交边界复核路径。SSE、历史摘要及前端模式选择/结果观测已接入。

完整unit501项、本批10项、前端46项、契约/类型/构建通过。独立审阅P2自适应澄清/冲突绕过生成后复核，已两分支失败回归后修复。真实MySQL/Milvus/Redis/模型服务正常API同预算比较Hybrid及graph_hybrid各3次，每轮2 Chat/1 Embedding，引用原文读取与范围检查通过。图谱模式每轮4路径进入上下文。新图谱采用已有实际审核原文及候选的类型化重放，测试发布note明确自动化工程核验，新增人工标签保持null。

证据private-evidence/kg05-20261115，先读verification.json、comparison-summary.json、sql-audit.json及[68](68-KG05图谱增强问答实施及验收.md)。实际回答与待复核材料在comparison-responses.json/human-review.md。单一问题3次比较的人工语义支持率及业务增益仍待实际评价，文档57的KG-06按其独立范围管理。本轮收尾沿用已有通过的检查，项目当前共享工作区保存全部成果。

## KG-04基础关系查询后端交付（2026-11-15）

用户授权推进KG-04。新增query角色POST /api/knowledge-bases/{kb}/versions/{version}/graph/query及/graph/evidence，要求固定snapshot_id、knowledge_model及knowledge_version。最多2跳、100节点、200断言、200路径，支持实体ID/精确名称及类型、方向和关系白名单。路径保留断言原方向、条件、极性和可能性，预算截断及正反极性未解决冲突明确标记。原文由实体或断言固定身份定位并核验实际分块、跨度与范围，返回前复核当前权限。OpenAPI、生成类型、Node/Caddy查询清单已同步，query操作总数35。

首版复用整图哈希校验后进行内存有界遍历。当前结构上限8192实体/12288断言，实测容量样本为独立合成SQL夹具1107实体/2162断言、3个范围/46分块，5次中位约182.8毫秒。官方KG-03快照9实体/9断言的7次读取中位约9.4毫秒，原文及真实SQL的query角色ASGI入口通过，新增Chat/Embedding均0。容量夹具只写SQL，vector_build=false，容量结果对应上述样本。

最终Python unit491项、本批专用11项、前端45项、契约及类型检查通过。干净wheel239源码条目和16模块隔离导入核对通过。独立只读审阅未发现本批重要问题。证据private-evidence/kg04-20261115，先读verification.json、live-result.json、http-result.json、sql-audit.json及[67实施及验收](67-KG04基础关系查询实施及验收.md)。前端关系页按新契约接入，KG-05按后续阶段推进。当前共享功能分支保留其他工作流成果。

## 接续执行：前端第一批真实服务联调通过（2026-11-15）

用户授权开始验证。独立MySQL/Milvus/Redis命名空间、四个合成账号和两份合成设备手册接通真实Chat/Embedding及Ubuntu Linux Worker。UI完成上传、预览与构建、问答引用核验与反馈、第一版候选构建检查核验发布、第二版核验发布及回退、人工交接认领回复结案恢复AI、工单草稿确认与历史恢复。第二版候选由定向API准备，新旧会话在发布与回退后均经真实回答和SQL核对固定索引。版本核验说明明确由自动化代理进行合成样本工程核验。

角色API矩阵及UI边界、编辑者写任务与管理拒绝、他人私人会话404、阅读者撤权清理、处理权限撤销清理通过。工单确认前0票，确认及重复确认后1票。联调发现工单助手401未断开工作区，已新增失败回归后修复，重启最新前端构建并用真实会话到期401复验清理成功。另修正网关角色测试随机端口触发fetch禁用端口的偶发失败。独立只读复核无本轮新增P1/P2。

最终前端45项测试、契约/类型/构建通过。9个Worker任务全部completed、每项1次尝试/1个产物，待处理0；SQL9块与Milvus9向量身份一致。真实Chat15/Embedding11，5个问答轮次、3次发布变更、1条回答反馈、5项人工事件、1个工单。两API和dispatcher/worker健康通过。验收期间另一后端工作流新增0017迁移，已升级本次独立验收库完成健康终检，原Worker运行快照单独保留。

详见64末节，证据 `private-evidence/ui-live-20261115/verification.json`、`compare-result.json`、`rollback-result.json`、`sql-before-confirm.json`、`frontend-tests.log` 与截图。临时服务停止记录见同目录shutdown.json。第一批业务联调已闭合，后续为其他模块视觉深化。当前功能分支继续承载既有未提交成果，其他工作流按下文记录接续。

## KG-03后端与管理契约交付（2026-11-15）

用户授权开始推进KG-03。本批新增MySQL四张正式图谱表及迁移0017，graph_build协议3通过独立`.graph-v1`队列运行，复用现有候选抽取、HTTP预算、租约/fence、撤权及任务产物。v3清单绑定稳定v2来源哈希，旧v2兼容。管理API提供图谱构建、概览、实体/断言分页过滤和质量报告。构建成功使旧检查失效，管理员审阅需显式graph_content_hash及note，发布沿用CAS及Release。OpenAPI和生成类型同步，前端图谱管理页面接续，详见[66实施及验收](66-KG03版本与管理闭环实施及验收.md)。

真实隔离MySQL/Milvus/Redis及Ubuntu Worker已完成官方04211原文构建、实际模型抽取9实体/9断言、v3封存、检索检查和幂等重放。与该原文已有实际人审参考语义签名一致，新人工标签保持null，测试版本待审。12个本批回归覆盖撤权/fence/预算、来源变更、图谱损坏检查拒绝及v3/v2发布回滚，回滚证据来自SQLite合成回归。独立审阅两项P2及真实MySQL时间戳并列问题已通过失败回归修复。

证据为private-evidence/kg03-20261115，先读verification.json、live-result.json、semantic-regression.json及对应终检日志。升级到0017并更新指定库Worker授权，再更新Dispatcher/Worker，随后开启提交。KG-01/KG-02验收结论见65，KG-04及KG-05按后续阶段推进。其他前端工作流内容保留在原交接条目。

## 接续执行：KG-01/KG-02当前范围阶段验收通过（2026-11-15）

用户已完成最终六单元复核，实际审核指纹acdbe8c5726aba3dd7ade1a20de9b0fea0ab0529285eb5e1f845680d2a5cb801，材料正文与原待审包一致。A01–A03全部有效且无遗漏，公开实体27/27、关系29/29，precision/recall/F1均100%。S01/S02有效，S03明确删除R05/R06/R09三条缺少故障关联的推荐关系；原受控关系评分21/24、87.5%保留。

通用v13新增来源绑定，原始候选先经严格端点和跨度校验，推荐关系需证据同句明确关联故障/动作或单一故障下的明确指代；v14将已有明确conditions的stated断言规范为conditional，possible保留。最终三受控真实正常入口3/3完成，21实体/21关系符合参考，关系为20严格匹配及1条S03人工明确接受的条件表示等价。三个条件/步骤/否定/可能性案例完整，跨型号/资料版本错误合并0。原已审v12响应按最终规则重放，恰好删除3关系，与三份人审修订参考完全相同，HTTP0。

公开配置为manual-extract-v12 / reviewed-mmu-v2，通用配置manual-extract-v14 / exact-whitespace-v1，默认入口仍v3。当前范围为固定英文MMU公开样本及三份合成范围/步骤案例，3个独立公开记录来自同文档相近模板。当前KG-01/KG-02通过阶段验收，KG-03为后续范围，尚无自动授权启动下一阶段。

最新证据private-evidence/kg-final-signoff-20261115，先读acceptance-result.json、review-result-v12.json、human-adjudicated-reference.json及verification.json。v14-comparison保留20/21严格匹配及差异，acceptance-result记录1条实际已有签注的等价判定。原模型输出、独立首轮失败、所有中间结果保留。原final-human-labels已导入，导入前备份保存在新批次。本次新增Chat6/Embedding0，SQL136个历史单元/累计图谱Chat154，运行抽取/任务0、Release0，完整测试和包核对以新批次终检为准。说明见[65关闭结论](65-KG语义抽取修复与集中复验.md#最终人工复核与关闭结论)。

## 接续执行：KG语义修复完成复测、集中人审待完成（2026-11-15）

用户授权开始修复。最终manual-extract-v12，MMU结构化路径normalization=reviewed-mmu-v2，通用路径exact-whitespace-v1。版本化规则处理检查宾语if/whether、组件泛称/复合名、完整症状、否定/可能性、Tip异常状态及过去事件。通用候选先校验全部端点/引用，再依据同一句动作间before/after明文确定依赖方向，随后完整校验。

原H01–H08公开回归8/8完成，79实体/87关系与实际人审参考匹配，句末句号按已有等价结论处理。受控3/3完成，条件、步骤、否定、可能性自动检查通过，三个范围Fan/E01身份无错误合并。新公开04211/04323/04324首轮3/3完成27实体/29关系。集中材料final-human-review.md含A01–A03、S01–S03共48实体/53关系，人工标签为空。原正式首轮成绩与全部中间失败保留。

证据private-evidence/kg-semantic-repair-20261115，先读comparison-v12.json、final-review-summary.json、sql-audit.json及verification.json。最终回执public-05、controlled-05、acceptance-v12-01，完整入口重放均HTTP0。中间v9/v10/v11响应和失败保留，独立审阅3项P2均经失败回归修复，新增事件及方向回归。完整unit462通过，最终工程核对见verification.json。

首次两批因测试VM关机STORAGE_UNAVAILABLE，0模型请求，代理启动已有Ubuntu虚拟机后恢复依赖。本轮Chat55/Embedding0，最终v12 Chat14，SQL130个历史单元/累计图谱Chat148，运行抽取/处理任务0、Release0。前端及文档其他工作流的修改原样保留。说明见[65](65-KG语义抽取修复与集中复验.md)。用户下一步只需集中材料实际复核，随后按原门槛导入计分，KG-03继续后续。

## 接续执行：资料管理页面深化改造（2026-11-15）

用户提供其他业务后台截图并授权继续改造。资料与构建页已采用左侧知识库目录、右侧资料表格和搜索/状态/类型组合筛选，计数与分页来自实际返回数据。上传改为支持文件队列与拖入的抽屉，详情抽屉承接原件信息、已有预览读取、构建确认、处理记录、任务重试、下载与删除，新建知识库采用弹窗。业务动作沿用现有权限及任务协议。详见64末节。

本轮44项前端测试、契约/类型/构建通过。独立只读审阅发现排队预览打开后未跟踪任务完成的P2，已新增失败回归并修复。隔离SQLite/FakeProvider/FakeVectors浏览器完成目录切换、搜索/组合筛选、空结果、详情与上传抽屉、预览提交、建库和窄屏验证。截图为合成资料，2个预览任务仍queued；真实Worker及全角色联调按64记录接续。证据为private-evidence/ui-sources-20261115，沿用当前功能分支及既有未提交成果。

## 接续执行：前端UI第一批交付（2026-11-15）

用户授权按文档64开始实施，并要求适当减少测试、快速推进。已完成蓝灰工作台布局、可折叠侧栏与窄屏抽屉、Vue Router独立模块入口和共享知识库控制器。问答、资料与构建、版本质量、人工服务、成员、工单及历史个人问答分别接续。新增依赖锁定vue-router5.5.1。切库在路由提交后执行，当前库与角色能力可显式刷新，认证身份改变时清理草稿和私有数据。

本批前端43项测试、契约/类型/构建通过。独立审阅两项P2已修复，其中切库导航竞态经失败回归验证。隔离SQLite/FakeProvider/FakeVectors浏览器验证登录恢复、模块导航、同库草稿保留、双库隔离、上传和预览任务提交/列表恢复、1440/1024/390px布局、退出及未知页面。预览任务保留queued，工单服务在该隔离fixture中关闭；真实Worker、模型及发布/人工/工单完整流程的本批浏览器联调按64末节接续。证据为private-evidence/ui-batch1-20261115。沿用当前功能分支及既有未提交成果，后端图谱进度按下文最新记录读取。

## 接续执行：独立验收实际人审计分失败（2026-11-15）

用户已确认H01–H08复核完成，实际审核文件SHA256为0464dad3ebbe49f2ccdbe5e3e380df90b5942b9f42da4fb7019b67b0c3a3d5e0，除审核结论及遗漏/草稿修正行外的正文与原待审材料一致。实际标签已导入原human-labels.json，原空标签及summary有独立备份，原模型输出和冻结草稿保留。

实体73/82正确，人工参考79条，precision89.02%/recall92.41%/F190.68%；关系78/89正确，参考87条，precision87.64%/recall89.66%/F188.64%。两项precision均低于95%，受控3个真实模型的端点/步骤方向失败保留，KG-01/KG-02验收失败。

已按人审形成79实体/87关系参考，并与首次调用前草稿及其唯一H05组件拆分修订逐单元核对一致。错误包含H02 check if宾语误作条件及遗漏TARGETS，H03/H06症状丢主体，H03/H04可能性错误，H05复合组件冗余，H06/H07非独立器件误抽，H07否定错误，H08遗漏Tip症状及条件关系。H01提及建议不影响实体记录分数，H08所给跨度含句号按实际原文保留。

最新证据为private-evidence/kg-acceptance-human-20261115，先读metrics.json、human-adjudicated-reference.json和verification.json。详见[63人审计分](63-KG正式验收首轮记录.md#实际人审导入与正式计分)。本次新增模型请求0，业务与测试源码沿用原验收版本。会话接续时已发现另一个工作流新增docs/64前端规划及docs/README导航，该变更已原样保留在本次源码基线。

下一步针对上述公开错误和通用路径端点/步骤方向修复。本轮正式独立首轮分数保留，此后使用这些人审标签调试的复测按回归记录，再按变更影响安排独立样本。KG-03继续后续阶段。

## 接续执行：KG正式验收首轮专项失败、公开样本待人审（2026-11-15）

用户授权开始验收。已从原隔离MySQL中核对64个历史抽取单元及82次Chat，排除所有历史分块及其中故障码，首次模型调用前冻结8个新公开分块、14条记录、原文及AI金标草稿。配置manual-extract-v8 / reviewed-mmu-v1输出2048，首轮8/8完成，Chat8次，重放HTTP0。实际82条实体/89条关系，草稿78/86，正式语义分数待H01–H08实际人审。样本来自同一官方MMU文档，模板相似性已披露。

受控3份synthetic文本以AX-100 v1/v2、AX-200 v1测试条件/步骤与身份，首次相同原件哈希冲突在模型前被API拒绝，0Chat/0Embedding。输入补记增加实际修订号文本后，正常HTTP上传、preview/build/check及真实模型完成3次请求，但全部GRAPH_OUTPUT_INVALID。TARGETS指向EquipmentModel违反端点类型，REQUIRES_ACTION方向反转，整体验收失败。原始结果保留，缺少推荐关系仅为额外输出观察。程序身份控制通过，实际模型跨范围图验收仍未完成。

最新见[63](63-KG正式验收首轮记录.md)，证据为private-evidence/kg-acceptance-20261115。human-review.md包含H01–H08实际原文、首次调用前草稿、候选及待填括号。受控失败见controlled-failures.md。完整unit434通过，独立只读材料审阅完成。新增Chat11/Embedding6，SQL75个历史单元/累计图谱Chat93，原公开32块/32向量、受控3块/3向量集合一致，运行任务/抽取0，Release0。冻结targets便捷摘要为空是留档P3，实际selected完整且执行一致。完整材料与源码终检见verification.json。

下一步导入公开样本实际审核并处理已确认的通用路径端点与步骤方向缺陷。固定案例修复后作为回归，按变更影响重新安排独立样本。KG-03继续后续阶段。

## 接续执行：v8三项差异实际审核已导入（2026-11-15）

用户确认delta-review-v8.md审核完成，U01/U02/U03均写明有效。除三行结论外的材料正文哈希与原始待审材料一致，实际审核文件SHA256为c76c4f6b8611097e5b967465cfbf6e2eaed4c101f3360409cb69c09188be368d。U01名称与while条件拆分、U02省略句末标点、U03条件与名称重复均已获明确接受。

当前manual-extract-v8 / reviewed-mmu-v1的8分块开发回归，实体73条严格参考匹配加4条实际等价确认，共77/77，关系85条严格匹配加6条实际等价确认，共91/91，precision/recall/F1均100%。计分依据是原实际审核修订参考与新增三项签注，严格比较文件及原分数保留。此批已参与修复，覆盖充分的固定验收金标、指定条件/顺序及跨范围案例、重新冻结的独立验收集仍待完成，KG-03为后续阶段。

证据为private-evidence/kg-v8-delta-review-20261115，先读review-result-v8.json、reviewed-delta-v8.md及verification.json。原delta-labels-v8.json和summary已更新，导入前空标签与summary有备份。模型请求新增0，业务源码沿用上一轮448文件快照，本文及README/50/62/文档导航已同步。前轮工程回归434项及相关59项记录按原时点保留，本次验证以新批次记录为准。

## 接续执行：v7实际人审导入、v8规则修复（2026-11-15）

用户已确认human-review-v7.md审核完成。审核指纹da82d1757efa30c2a53d5912aa6950445e2194e39c110ba900f02b81ed76f54e，已验证材料正文与原候选一致。v7实体74/84、关系78/102正确，precision88.10%/76.47%，质量门槛未通过。按明确修订形成77条实体、90条核心关系及1条建议关系的范围参考。实际标签已导入原human-labels-v7.json，原空标签和summary备份在新批次。

新增reviewed_record_policy.py及manual-extract-v8，处理MMU实体角色、局部别名、possible限定及动作条件边界，normalization=reviewed-mmu-v1提供子句条件及协调检查归一化。该配置限v8且在领取前核对MMU结构化范围，默认仍manual-extract-v3。独立审阅发现的条件组件误作TARGETS、版本词序丢失、并列动作条件串用三项P2均已失败回归修复。

两个显式v8配置均真实首轮8/8完成，各Chat8次、Embedding0、输出2048，完整入口重放各HTTP0。最新reviewed-mmu-v1严格比较实体73/77、关系85/91，precision94.81%/93.41%，差异在U01/U03的while条件表示及U02句末标点。U04–U08严格签名匹配。原v7响应按审核规则回放恢复77实体/91关系，属于同题程序修订核对。新候选语义标签为空，完整金标、指定范围/顺序案例及独立验收集仍待完成。

最新说明见[62](62-图谱v7人审导入与v8规则修复.md)。证据为private-evidence/kg-v7-human-20261114，实际v8回执在kg-v8-human-20261114。delta-review-v8.md仅需复核U01/U02/U03变化内容。SQL终检64个历史测试单元、累计Chat82次，本轮16个完成、running0、Release0，当前解码与保留SQL结果一致。完整工程终检以新批次verification.json为准。KG-03继续后续阶段。

最终完整Python unit434项、相关59项通过，F/E9通过，干净wheel231条目逐字节匹配、隔离安装8模块和schema通过。源码基线445文件，最终快照及本轮改动清单见verification.json与source-after。

## 接续执行：结构化记录v7修复完成、等待新一轮人审（2026-11-14）

用户授权继续修复。实现offline/structured_graph_extraction.py，程序从code/title/text/action读取结构化记录的故障码及按钮，模型返回按record_id绑定的正文事实，程序构造合法端点并进行原文校验。v7支持text_short额外版本信息。遇到未覆盖正文/动作前缀或不支持的格式回到通用抽取。旧配置入口可执行，修复版通过CLI --prompt-version manual-extract-v7显式选择。

原始模型响应64KB上限与可信Extraction候选分开处理，类型、数量及每条原文跨度继续完整校验。独立审阅发现的前缀事实丢失、条件覆盖和步骤依赖条件丢失三项P2均经失败回归修复，另增加空白条件拒绝。最终完整unit414项通过，相关39项。

v6与v7各在原8个分块上首轮8/8完成，各Chat8次，均用2048输出额度，无新增Embedding；完整入口重放各HTTP0。v7为84条分块实体记录、66个唯一实体、102条关系。原人审9对明确遗漏按名称/类型及关系精确对照9/9，2个错误动作标题未进入症状。新实体和关系的人工语义标签仍为空，完整质量门槛待实际复核。

资料见[61](61-结构化故障记录抽取修复.md)。本轮证据为private-evidence/kg-record-repair-20261114，待审文件human-review-v7.md，U01–U08末尾括号填写新结论及遗漏。新模型输出已改变，原v3人工标签保留在原证据目录。最终SQL、打包和源码核对结果见本轮verification.json。KG-03继续后续范围。

## 接续执行：图谱首轮人审完成、召回未通过（2026-11-14）

用户已确认human-review.md审核完成，8个单元均填写结论及遗漏。已验证正文与原始候选一致，审核文件SHA256为03dbb3633c6f5a730792162cec85feaff01997b9b99a0eafa8a12986c4146ae4。原始v3实体候选46/48正确、提及51/53正确、关系41/43正确，precision分别95.83%、96.23%、95.35%。只计9对明确遗漏及2个错误替换，提及recall上界82.26%、关系recall上界78.85%，本轮未通过85%门槛，精确recall/F1仍待完整金标。

U03-E07/R05及U08-E06/R05两类标题误作症状已按审核正文形成来源绑定修订，进一步补入9对明确遗漏后，共57条分块实体记录、44个唯一实体、52条关系。文件review-import/human-directed-partial-revision-v1.json保留原候选哈希和审核指纹，原模型评分继续按原输出记录。其他带限定建议、完整金标及最终修订质量待复核。

v4/v5修复试验分别仅完成6/8、3/8，且独立审阅发现v5可信展开复用原始响应大小上限的P2。试验已归档，生产源码及测试4文件逐字节回退到试验前v3。默认manual-extract-v3，原提示和接口按该基线执行。试验源码、回执及处置见experimental-disposition.json，原始人审及评分导入已获独立核对。详细记录见[60](60-图谱首轮人审结论与修复试验.md)，最终证据为private-evidence/kg-public-mmu-20261114/review-import/verification.json。KG-01/KG-02质量验收继续未完成，KG-03为后续范围。

## 接续执行：公开MMU资料与v3抽取回归（2026-11-14）

用户授权执行真实资料验收，随后授权从网上获取语料。已选择Prusa官方英文MMU错误目录，固定提交731cf8f46ab4c07a0c0d2578236628b9697db9f1，原件14061字节、45条记录，GPLv3许可与README随原件保存在data/knowledge-graph/manuals/sources/prusa-731cf8f46ab4。顶层TXT为原YAML的逐字节副本，侧车元数据按官方MMU/产品码04确认资料范围，版本为docs-731cf8f46ab4，具体硬件及固件版本继续待核验。来源登记由代理核对官方资料，人工语义标签为空。

独立真实MySQL/Milvus环境经正常API及v2流水线形成32个分块，预先固定8个抽取单元。v2首轮4/8完成，原配置两轮恢复后5/8。v3补充名称须有原文提及及重复YAML引用唯一上下文，保持v2原提示与执行兼容，严格跨度校验沿用。v3首轮7/8，恢复后8/8完成，共40个唯一实体、48条实体记录及43条关系，实际五类实体、四种关系。完整入口重放HTTP0。验收候选已经参与同题回归，后续独立验收集需重新冻结。

本轮资料及人工标注草案见[59评估记录](59-公开设备故障语料与图谱抽取评估.md)。待审文件为private-evidence/kg-public-mmu-20261114/human-review.md，逐单元末尾括号填写结论并补充遗漏。human-labels及45条原记录金标字段均为空。用户已于2026-11-14明确确认实体与关系precision至少95%、recall至少85%、跨型号/跨版本错误合并0、指定条件与步骤顺序案例全部完整。标准固定于quality-gate-v1.json，后续正式质量评估沿用，实际分数待完整人工标注。HAS_COMPONENT、TARGETS、REQUIRES_ACTION真实覆盖待补充，独立验收集待重新冻结。KG-03继续后续范围。测试及源码证据见该目录verification.json。

## 接续执行：MySQL图谱KG-01/KG-02工程交付（2026-11-14）

用户已确认MySQL及首批语料/schema确认与抽取溯源，并要求新建技术手册接收目录。目录data/knowledge-graph/manuals已创建，README说明用途，现有/data/忽略规则覆盖原件。侧车元数据记录型号、手册版本、来源、权限说明及实际确认。目录当前实际手册0份，语义金标仍待提供。通用工程实施记录见[58](58-KG01与KG02语料Schema及抽取溯源实施.md)，后续设计见[57](57-设备手册知识图谱设计与验收规划.md)。

新增contracts/knowledge_graph、offline/graph_extraction、storage/graph_models及graph_extractions，迁移0016只新增tm_graph_extraction_units。入口python -m scripts.knowledge_graph_corpus用于接收目录画像，python -m scripts.extract_knowledge_graph用于已封存版本的私有候选抽取，显式live/scope确认且账号需有写权限。输出结构与原文校验通过后仍保留human_review=null。KG-03正式图快照、管理发布、查询及问答融合继续后续范围。

live-01实际模型数字偏移错误被拒绝，原始结果保留。提示升级manual-extract-v2，模型输出唯一quote、程序计算偏移，live-02在独立MySQL/Milvus/真实模型上完成合成手册6实体/8关系，SQL全部quote与span核对，完整CLI重放HTTP0。两个真实批次各Chat1/Embedding2，测试库和collection保留。SQL另验证领取冲突、失败尝试与旧fence拒绝。19项定向回归和独立复核通过，审阅两项P2已修复。完整回归及包核对结果以private-evidence/kg01-02-20261114/verification.json为准。

本批沿用当前功能分支和原未提交成果，源码变更前已归档431文件快照。未提交/推送。原R5证据按原时点保留，真实设备抽取precision/recall/F1待实际手册和人审完成。

最终完整Python unit394项通过，图谱定向19项通过。干净wheel构建成功，229个打包源码与数据条目和当前文件一致，隔离安装后6个新增模块及schema生成通过。主要证据为unit-delivery.log、package-check.json与live-sql-audit.json。

## 历史记录：设备手册知识图谱规划（2026-11-14，后续授权见上节）

用户要求开始知识图谱规划，并明确仅规划。已确认首批从技术手册提取设备型号、核心组件、故障代码、错误现象和维修动作等实体与三元组。用户询问数据库建议，当前推荐MySQL首版，理由为复用现有权限/版本/事务并优先验证抽取、归一化、条件与溯源，Neo4j列为后续复杂路径与实测容量下的演进方案。路线尚待用户确认。

草案见[57设备手册知识图谱设计与验收规划](57-设备手册知识图谱设计与验收规划.md)。分为KG-01至KG-06，建议先推进语料/schema及抽取溯源，之后建设管理发布与两跳查询，再评估图谱增强问答。现有设备示例为synthetic_only，真实手册路径、权限、型号与版本尚待选择。首版建议已就绪图谱采用经核验的单型号/手册版本范围，混合范围、冲突或未知进入scope_pending候选。该范围默认与验收指标均属规划建议。

独立设计审阅已复核三层版本、资料标签映射和现有完整分块指纹，未发现剩余实质设计矛盾。设计确认后再形成逐任务实施计划，功能开发按用户后续授权。本文档批次交付规划与导航，R5验收记录仍按原时点保留。

## 接续执行：R5最终验收状态（2026-11-14）

2026-11-14 R5已按冻结门槛完成当前Redis范围的阶段验收。最终Dense配置在25道开发题上正常返回25题、可答题来源命中23/23；16题修复后同题回归全部正常返回，可答题来源命中11/12。人工确认H01–H12中11/12题正确且条件完整，引用断言39/39受支持，支持率100%，H13/H14/H16边界及H15澄清通过，越权返回和跨版本引用为0。 H11保留verification_failed，诊断为一条逐字引用611字符超过512字符限制。完整Python unit375项通过，前端42项通过，契约及类型检查通过。

本轮修复动作协议示例、最新证据顺序、验证输出预算、来源版本白名单。Dense最终采用原275块、top10、上下文16384、Chat上限8，较大分块试验结果保留。首次16题失败原样留存，最新16题属于修复后同题回归。首轮用户标14有效、H11/H12错误，最新39条断言和13题变化内容逐项审核回执见final-human-review-result.json，原人工标记文件均保留。

容量1+1负载各5题通过；更新不改旧manifest；构建取消后正常重试2attempts/1artifact；撤权拦截在途新AI与原文/任务/产物/引用。原275个SQL/Milvus chunk/generation集合匹配，活跃轮次/离线任务0，发布前review/publish字段为空，用户实际审核完成后由专属评估管理员代录并发布测试版本，Release1条。正常HTTP管理员/读者3题问答、引用读取和无权404通过，发布后381会话，375completed/6interrupted，原审阅及发布前后SQL记录保留。累计1242Chat/487Embedding，费用缺价保持null。源码运行与较早配置/耗时的补录来源分别记录。

新手工入口tests/manual/r5_final.py、r5_operations.py和r5_release.py有真实调用显式开关、累计请求/时间上限，先查看已用额度。预算与TaskGroup两项P2均已修复并复核，375unit/42web通过，旧3个测试夹具失败已修正。最新证据private-evidence/r5-final-20261114，先读final-profile-selection、final-human-review-result、usage-reconciliation、storage-audit-post-release与verification。保留当前功能分支全部未提交成果，未提交/推送。知识图谱及生产部署按后续安排。
<!-- R5_FINAL_CURRENT_END -->



## 接续执行：R5门槛冻结与九批模式比较完成（2026-11-14）

用户确认的11/12、95%、未知/缺资料三题及版本澄清全过、越权和跨版本引用为0已冻结为r5-quality-v1。同一275块候选上的Dense/Hybrid/Hybrid Rerank各三次比较完成225次问答、221题正常响应；各模式每次来源引用命中21/23。四次N01输出截断保留partial。Chat/Embedding实际752/245次，含首轮累计826/284次；最终检验额度保持。H01–H16执行0次，人审标签仍pending/null。

运行采用进程内候选服务与真实MySQL/Milvus/checkpoint/模型。原运行源码已在execution-source.zip归档，原receipt设置不足由运行中48字段事后重建画像补录，环境哈希/mtime终检一致。九批结束后修复评估器取消落盘与启动时配置记录两项P2，10项unit及独立复核通过。完整unit363通过/3项既有失败。SQL复核250会话固定同一候选，245完成/5中断，未过期运行0，275块及manifest一致，reviewer/published均null、Release0，专用资源保留。

文档50/56已同步。最新证据private-evidence/r5-comparison-20261114，先读summary.json、comparison-report.md、protocol-frozen.json及answers-review.md。R5-02/04至09继续推进，包括人审、条件保留、N01/M01/M02错误归因、索引方案、成本核对、容量及更新/撤权/恢复。比较结束未选定最终质量方案，候选题仍待人审，生产部署/TLS继续后置。

## 接续执行：R5质量门槛已确认并冻结（2026-11-14）

用户确认文档56的11/12、引用断言支持率95%、未知/缺资料与版本澄清全过、越权/跨版本引用为0门槛。冻结记录及候选题哈希在private-evidence/r5-comparison-20261114/protocol-frozen.json。人审字段仍待填。继续复用live-02未发布候选，执行25道历史开发题三模式各三次比较，16道H题保留最终检验。按原预算提案实施硬上限，保留最终检验额度。文档50同步，R5-02尚有逐题人审待完成。

## 接续执行：R5完整原件首轮Dense开发基线已执行（2026-11-14）

用户已确认完整原件方案，旧25题作为开发集，16道H题保持验收候选与待审。新增eval/r5_baseline.py和5项unit，复用HTTP原件/v2任务、本地PipelineExecutor及管理员候选ConversationService。独立MySQL、Milvus和MySQL checkpoint均真实，供应商返回deepseek-flash及embedding-3（2048维）。候选待审，reviewer null、published_index null、Release 0。

live-02尝试全部25题，24题正常返回，N01在adaptive_verify阶段finish_reason=length、512 tokens而失败。23道可答题最终来源引用命中21，M01/M02 verification_failed无最终引用，具体校验原因待诊断。实际74次Chat/39次Embedding，Chat输入87352/输出6459 tokens，Embedding输入67124 tokens，usage缺失0，金额null。串行应用级p50 3.308秒/p95 4.202秒。答案语义和拒答人审待填，不能据此关闭R5质量验收。

第一轮live-01在Windows asyncmy0.2.17读取大预览时BufferError，模型请求0；新CLI局部Selector Runner复验通过。独立复核发现返回预算原因被当成功的P2，已先RED后修复，新增5项unit全通过，复核无剩余阻断。live-02未触及预算且无eval_*返回，发生于预算补丁前，已匹配原源码指纹留存还原的执行器。完整unit358通过/3项既有失败，后续交付证据以private-evidence/r5-baseline-20261114为准。

文档50同步R5-01/03关闭，其余R5-02/04至09继续推进。当前2份原件/275个ready分块，3个候选任务完成，25会话固定候选，24轮completed/1轮interrupted，活跃未过期轮次0。保留专用资源供审阅，详情与范围见[56执行记录](56-R5真实资料评估启动与方案.md#首轮真实开发基线)。人工材料为private-evidence/r5-baseline-20261114/live-02/answers-review.md，后续先完善开发条件标注与人审标准，再做三模式重复比较、容量和恢复验证。

## 接续执行：R5已启动（2026-11-14）

用户已授权开始R5，并确认首个业务域使用仓库已有Redis官方公开资料。当前完成两份固定提交redis.conf与COPYING的哈希核验、两份MD摘录和两份完整TXT原件画像、25道历史开发题溯源。23道可答题预期值及已有行号均与原件一致，完整原件的非空白字符序列解析后保留，模型调用0。

已准备完整原件方案的16道验收候选题及原文审阅材料，人工字段保持null。完整原件评估与原摘录复测两种范围已提交用户选择，回复尚待接收。语料范围、候选题和人工标准冻结后推进知识库版本化基线与三种检索模式比较。现有公开评估脚本仍走个人资料路径和固定共享测试库，需要适配R4路径及独立资源。详见[56启动与方案](56-R5真实资料评估启动与方案.md)。

文档50已同步R5进行中，R5任务均保持未关闭。本轮证据在`private-evidence/r5-20261114`，包括420文件基线、source-audit、两组profile、parse-fidelity、development-question-audit、acceptance-candidates与review-packet。当前交付为来源核验和方案材料，上一轮353项工程通过/3项既有失败按原时点保留。已只读确认模型名、维度与密钥配置存在，调用尚为0。工作区仍保留R0–R4未提交成果。

## 接续执行：R4补查修复完成

用户继续要求推进R4，420文件与上轮快照一致后，新增回归复现并修复两处遗漏。`finish_delete`的SQL原子提交现在校验租约仍有效，过期调用保留deleting和分块并允许新fence接替。初始兼容快照缺失snapshot_hash时返回MANIFEST_INVALID，完整旧快照仍可读。

本轮完整unit为353通过和3项既有失败，R4共18项通过。真实MySQL/Milvus复验了过期提交拒绝、新Worker清理后0分块/0向量、快照缺哈希拒绝及测试事务回滚后原快照可读，Embedding为明确合成替身。独立只读复核无本轮P1/P2，并另跑8项相关测试通过。证据与本轮最新包位于`private-evidence/r4-followup-20261113`，原R4证据目录保留。前轮Linux/多进程/发布回退结果仍按原时点记录。详细过程见[55补查记录](55-R4版本与历史兼容实施及验收.md#r4-补查与修复记录)。

## 接续执行：R4工程实施与阶段验收完成（2026-11-13）

用户授权“开始推进R4”，R4-01至R4-12已在工程实施及隔离真实服务范围关闭，详见[55验收与边界](55-R4版本与历史兼容实施及验收.md)。0015只增列，manifest/revision/hash绑定构建、检查、审阅、发布；旧兼容写入不能解除封存。旧显式版本与初始namespace保留实际SQL快照，不改原文/代次/引用/会话ID，不补造历史质量或人工审阅。

真实MySQL并发发布200/409、发布/切换/回退3条Release，新旧会话固定各自namespace。两个query进程共用真实MySQL checkpoint，通过同键重叠/重放和SIGKILL恢复；另验证SQL旧fence拒绝。compose仅query workers由1改2，尚未生产部署。独立0014→0015克隆演练27表旧列条数/哈希完全不变、6份兼容快照、旧个人私有读取与旧引用通过。DELETE202先隐藏，旧重放/引用失效，真实Linux Worker清到0向量且Embedding调用0；失败重试/目标不匹配/26条待办公平性由回归覆盖。

三个实际专用MySQL账户运行各角色，越权写入/DDL探针被拒绝。配置与回退顺序见[存储账户说明](../deploy/production/STORAGE_ROLES.md)。当前只支持完全匹配的已安装Embedding/索引配置，缺失受控拒绝；未实现多配置注册表。所有显式版本整体保留，无退役GC。旧审阅未绑定hash只能兼容读取，不能自动重发布。共享行、Milvus collection与Redis prefix仍依赖应用过滤；生产账号替换、Milvus RBAC/Redis ACL另行部署验收。

最终unit351通过/3项R3既有失败，R4新增16项全部通过；前端42通过、契约/类型/构建/网关检查通过。155模块/21数据文件干净wheel及隔离安装导入通过。增量wheel因旧web缓存被拒绝，保留失败产物，不作为交付。独立复核最后无P1/P2。模型均明确合成，接口测试审阅不等于真实人工语义审阅。

本轮407文件基线与最终源码/差异、日志、快照、verification保存在`private-evidence/r4-20261113`。4个专用测试库会话0、活跃v2任务0；验收服务和本轮Worker停止，旧Worker未操作。凭据只在忽略目录/远端0600，SSH口令不落盘。当前功能分支仍有R0–R4大量未提交成果，不要reset/clean/覆盖；接手先比对最终哈希及Git状态。未提交/推送。生产镜像/TLS/正式切流继续后置；R5与知识图谱未开始，勿自动扩展。

## 接续执行：R3工程实施与阶段验收完成（2026-11-13）

用户授权继续R3，本轮已关闭R3-01至R3-14（工程实施和隔离联调范围），最终证据及范围见[54末节](54-R3异步流水线实施计划与记录.md#r3补验收完成2026-11-13)。真实库升级0014，增加可信W3C父上下文；v2 Worker使用独占心跳，exporter聚合五种角色并区分v2任务/队列，knowledge健康检查能拒绝缺表/缺列。独立审查两项P2均修复并复验，无剩余P1/P2。

真实MySQL/Redis/Milvus/Linux Worker已验证维护停写与旧队列记录/新队列开放、Embedding等待中撤权后0产物/0 ready/0残留向量、1GiB/1CPU/128pids Worker被SIGKILL后租约恢复且仅1产物，以及6组HTTP→SQL→Worker真实OTLP父子关系。浏览器创建新版本并完成三类异步任务，刷新重新登录后恢复预览/检查结果，人工审阅仍待审，未代签或发布。独立SQL确认3任务3产物、0活跃v2任务、0测试认证会话。

最终全量unit为335通过/3项既有失败（bootstrap旧表集合、两个缺失CI文件的delivery用例）；前端42通过，契约/类型/构建及网关检查通过。干净源码构建wheel及隔离安装角色导入已验收。首个增量wheel因旧build缓存残留web资源被拒绝，失败与被拒产物保留，最终使用clean-build生成的新wheel。

本轮基线401文件及最终快照、差异、审查、日志和verification.json位于`private-evidence/r3-completion-20261113`，上一轮证据`private-evidence/r3-20261113`保留。fixture-config包含服务凭据，只留在忽略目录及远端0600文件；SSH口令不得复制到文件。两个验收Worker均停止，本地测试端口关闭；旧Worker保持运行，专属库/集合及测试旧任务保留。模型均为明确合成服务，未提交/推送。

生产角色镜像重建、Caddy/TLS、旧生产队列和正式流量切换按用户要求后置，不作为本轮未完成项。R4/R5及知识图谱未开始；下一步须由用户明确选择阶段，勿自动扩展。当前分支和HEAD无法独自复现所有未提交改动，接手先核对最终源码哈希和Git状态，保留既有工作。

## 接续执行：R1当前后端补充验收完成（2026-11-13）

用户授权继续验收R1。当前372文件与R2最终快照匹配后，使用现有隔离浏览器脚本，在独立Web15173/API18081下完成登录、建库、上传、预览、构建、知识库问答及原文核验、SSE主动断开/只读观察/原请求重试、处理中退出及刷新复验。前端38通过，契约/类型检查/构建通过；完整Python unit为294通过、3项既有失败，详见[52第8节](52-R1前后端分离实施与验收.md#8-当前-r2-后端下的补充验收)。

停止本轮服务后独立读取SQLite，同轮SSE重试只保存一组human/ai消息；处理中退出的轮次仍为running，0条AI消息；认证会话0条。证据独立保存于private-evidence/r1-reacceptance-20261113。文本AX记录初次保存为差异提示，完整验收依据为实际浏览器观察、截图、HTTP记录及SQL复核。

使用合成资料、SQLite、FakeProvider/FakeVectors、InMemorySaver和本地直接执行器。容器、TLS、真实模型/向量/队列/Worker及生产验收继续后置。业务源码无本轮变更，记录更新于52、50及本文件；未提交或推送。下方R2验收结论继续适用，后续实施仍按用户授权范围推进。

## 接续执行：R2阶段验收完成（2026-11-13）

用户继续授权R2验收，启动现有虚拟机/MySQL后连接恢复。独立真实MySQL首次构建4请求只生成2份原件对应的一套任务；同动作4个并发确认全部返回同一工单，SQL仅1工单/1创建审计；模型等待期间撤权404、退出与轮换401。完整结果见[53第7节](53-R2后端职责与事务拆分实施与验收.md#7-r2补验收完成2026-11-13)，R2-01至R2-11已关闭。

本次发现并修复：此前撤权后HTTP虽404，但生成答复仍持久化。ConversationService新增authorize_commit注入，知识库API在同一短UoW中先锁库复核成员，再完成会话提交；保留交付前复核。最终应用关闭后独立SQL核对，3个读者轮次均未completed、0条AI消息、0认证会话。首次HTTP结果不能替代持久化验证，失败事实保留。

补验收证据独立保存于private-evidence/r2-acceptance-20261113：372文件前快照、最终源码/差异、mysql-final/result.json、全量unit294通过/3项既有失败、契约、137模块/21数据文件新wheel与包内撤权不落库冒烟。优先使用该目录artifacts/新wheel；上一轮wheel未包含提交前成员复核修复。未修改前端/迁移/部署，未提交推送；真实模型/向量/队列/Worker、容器和生产仍后置。

后续按授权进入R3，当前仍是组合HTTP入口和旧任务协议。以下R2待补及R1历史记录按对应时点理解。

## 接续执行：R2代码与本地验证交付，真实并发验收待补（2026-11-13）

用户已授权R2，明确容器和生产验收后置。已拆QueryService/IngestionService、Search依赖与质量检查、JobSubmission/Dispatcher/Executor；新增按角色装配、公共授权与固定索引策略、task-local UnitOfWork。RagRuntime及旧任务协议继续兼容，当前HTTP仍是组合入口，R3进程切换与知识图谱未实施。完整记录见[53](53-R2后端职责与事务拆分实施与验收.md)。

真实独立MySQL库修改前构建503/约3秒自锁；修复后构建、直接任务执行、检查、合成审阅接口、发布、退出通过。模型/向量/checkpoint均为显式替身；测试库由ORM声明建表，无原业务库写入/迁移。后续并发脚本连接错误2003，R2-08未关闭。SQLite下并发撤权404、退出/轮换401及重复构建通过，仅为本地证据。MySQL恢复后重跑tests/manual/r2_mysql_check.py，并补同动作并发确认场景，不要把SQLite通过写成MySQL验收。

全量unit最终294通过、3项既有失败（旧bootstrap表集合、两个缺CI文件用例）；OpenAPI/SQL与R0字节一致。独立wheel137模块/21数据文件审计、三角色全新进程导入与lifespan、离线入库/检索检查通过。前端、legacy web、迁移及部署配置保持R2前哈希。本轮不重跑浏览器、容器或真实Worker。

354文件基线、最终源码、变化清单与日志位于private-evidence/r2-20261113。最终可用wheel在artifacts/；dist/中的直接构建因旧build缓存混入web资源已被拒绝，不能发布。当前仍为feat/unified-knowledge-ingestion/8014166及未提交工作区，未提交推送；不要覆盖R0/R1证据，不要回滚到已证实自锁的账号版本路径。以下R1及更早记录是历史时点。

## 接续执行：R1前后端分离完成（2026-11-13）

用户授权R1，知识图谱后置。已完成独立Web/API构建运行、统一客户端、受控OpenAPI/TS契约、打包与部署配置、浏览器核心链路，见[52实施与验收](52-R1前后端分离实施与验收.md)。R2–R5未实施，未提交/推送。

当前Web入口5173，API8000；API默认不托管页面。frontend build不再改Python web/；state/stream已迁入frontend。LEGACY_WEB_ENABLED默认false，仅源checkout可显式启用冻结旧页面，无web wheel开启会给明确错误。旧源码资源保持原哈希，不用新dist覆盖。

完整Python unit运行282通过/3项既有失败，新增契约回归随后定向通过；前端38通过。OpenAPI与SQL声明与R0一致；仅3个默认静态路由退出。浏览器使用实际Node+FastAPI、SQLite、FakeProvider/FakeVectors及直接任务执行器，完成登录、上传/预览/构建、问答/原文引用、SSE中断观察及原请求重试、退出。无真实模型/共享库写入；Docker/TLS/生产和真实Worker未验收。

保护前一轮339文件快照和本轮独立wheel/Web产物于private-evidence/r1-20261113。3项失败为旧bootstrap表集合及两个缺CI文件用例；未隐藏失败。真实MySQL账号嵌套事务风险未解决，下一阶段R2先复现，需另行授权。以下R0及更早记录按历史时点理解。


## 接续执行：R0基线准备完成（2026-11-13）

用户已授权开始R0，本轮完成清单R0-03至R0-11，见[51-R0基线与契约交付记录](51-R0基线与契约交付记录.md)。新增离线契约导出脚本、session账号兼容回归和`docs/baselines/r0-20261113/`快照。R1未开始，业务源码/前端/迁移/部署配置未修改，未提交或推送。

保护了开始R0时328个文件的源码快照，存于本地Git忽略的`private-evidence/r0-20261113/`，逐文件恢复哈希通过；wheel中130个代码/资源文件匹配，前端JS/CSS/HTML重建字节一致，包隔离冒烟通过。新clone不包含这些大产物，复现材料和限制见51。

本次Python最终独立范围合计100通过、4项既有失败（旧页面标题、旧迁移表集合、两项缺少CI文件），前端状态28通过，类型检查/构建通过。真实MySQL只读确认0012、30表和checkpoint迁移21；未写真实业务库、未调用真实模型。新兼容流程为SQLite/模型向量替身及直接入库执行，不代表真实Worker、浏览器或MySQL事务验收。

当前74个应用路由的目标归属、OpenAPI不足的行为补充、数据字段/事务映射已固定。后续进入R1前读取51和50，保持旧接口、204空响应、SSE、工单内部引用代次及幂等行为。R2真实账号嵌套锁风险和生产验收仍未解决；本轮授权仅R0，不自动进入R1。

## 接续规划：RAG重构设计交付（2026-11-13）

用户指出前后端交付、离线/在线职责耦合，要求先交付正式设计与迁移清单。本轮已新增[49-RAG重构架构设计](49-RAG重构架构设计.md)、[50-RAG重构迁移与验收清单](50-RAG重构迁移与验收清单.md)，同步README和文档导航；仅文档变更，未修改业务代码、运行测试/迁移、启动服务、调用模型或提交推送。

目标保持单仓库，按web、query-api、knowledge-api、ingestion-worker、dispatcher划分运行职责；先前端独立交付，再拆RagRuntime和事务边界，再异步化预览/构建/检查及分离进程，随后完成版本兼容和真实资料质量验收。当前Vue源码已有独立目录、Celery已有独立Worker，但前端构建仍回写Python资源，API仍解析预览并运行任务投递循环，不能描述为完全没有基础分离。

工程重构尚未开始，R0只有源码核查和设计交付完成，接口快照、基线回归、可回退产物仍待执行。下一批建议完成R0剩余准备和R1；本次文档请求不是对全部阶段的执行授权。真实MySQL账号版本事务风险仍待复现，云部署继续后置，历史测试和来源命中不代表语义质量或生产验收。

本次读取的分支为`feat/unified-knowledge-ingestion`，HEAD为`8014166`，已有统一入库等未提交修改和新增文档。继续工作须重新核对Git，保留这些修改；不能使用下方旧“main/干净工作区”作为当前事实。以下历史交接正文保留，接续优先阅读本节及49/50。

## 接续开发更新：统一知识库入库（2026-11-03）

用户已确认执行兼容收口。新资料统一知识库原件→预览→构建/版本发布；`POST /api/documents`、`POST /api/document-jobs`及个人任务retry返回410，保留旧资料/任务GET、资料DELETE、历史会话。Vue及legacy引导知识库上传；不迁移或删除旧个人资料，不中断已排队的旧任务。

知识库原件支持成对可选型号/资料版本，任务与版本清单冻结范围；相同文件换范围显式409。版本检查按样本原件范围检索；知识库问答可选范围，留空只查通用资料。服务助手`RunRequest`新增必填`knowledge_base_id`，绑定服务端当前索引到现有JSON；读工具/交付/确认/取消复核成员，发布后不改变在途绑定，设备适用范围约束保留。历史个人草稿仍按原引用规则确认，旧未完成运行不能继续检索个人资料，应重新选库发起。

分支`feat/unified-knowledge-ingestion`，无迁移。实施、验证结果及边界见[44](44-统一知识库入库实施与验证.md)。旧live_batch_a/b、live_c12/c3、live_batch_c等依赖个人上传的脚本属于历史验收工具，需要适配后才能重用；不要按下方旧命令直接执行。

以下为接续前交接原文，关于“本轮只新增交接文档”“当前工作区干净”的描述仅对应此前交接时点。正式账号嵌套事务风险与云部署后置仍适用。

---

更新时间：2026-11-03（Asia/Shanghai）。本文件根据本轮只读代码检查、Git 状态、现有文档及本对话交付记录整理。**本轮只新增交接文档，没有修改业务代码，也没有重新运行测试、模型调用、迁移或部署。**

## 0. 新对话先了解这几件事

1. 项目是 **知迹服务助手 · TraceMind Service Agent**，已从 RAG 模板扩展为知识库建设、Agent 问答、人工接管、版本发布与受控业务建单系统。分发名仍为 `tracemind-rag`，Python 包仍为 `retrieval_graph`。
2. 第一至第三批首版、第四批核心代码及部署准备已交付；**生产验收没有完成**。用户另有云服务器，明确表示“部署不急”，不要自行把上线或重装 VM 当作下一步。
3. 最新迁移文件为 `0012_account_auth.py`。第四批实测记录中的主库为0012；本轮未连接数据库重新确认。
4. **现在已有 Git**：`main`，HEAD `8014166`（`Initial import of TraceMind Service Agent`）。本轮写入前工作区干净；旧文档里的“没有 Git”是历史事实，不能沿用。未检查远端、推送状态或分支保护。
5. 开发默认仍为令牌模式；正式账号模式已有代码与基础验证，但尚需完整“账号登录→版本构建→检查→发布”真实 MySQL 场景验证，见第5节的优先风险。
6. 新对话先读本文件，再按任务读 `41`、`40`、`39`；不要从旧阶段记录重新开发已完成能力。`01-项目交接与当前状态.md` 叠有多轮历史状态，顶部与对应最新代码优先。

## 1. 项目目标、技术栈与架构

### 目标

面向设备/技术支持场景：管理员接入手册、构建并发布知识；有权成员获得带引用的 Agent 回答；证据不足时澄清或主动转人工；处理人认领、回复、结案；经审核的解决方案作为新原件进入下一版知识库。另有设备/历史工单查询及用户明确确认后建单的业务 Agent。

当前目标是能演示、能验证、可向受限业务试运行推进的工程项目，也用于 AI 应用/Agent 开发求职展示。不能将工程通过、公开资料小基准或模型自评描述为真实客户质量验收。

### 当前技术栈（源码/依赖清单已核对）

| 层 | 使用内容 |
|---|---|
| 后端与编排 | Python 3.11+、FastAPI、Uvicorn、LangGraph/LangChain、Pydantic |
| 权威存储 | MySQL 8.0、SQLAlchemy Async、asyncmy、Alembic、MySQL checkpoint saver |
| 检索 | Milvus、Dense、BM25、RRF、可选模型重排；SQL 原文/代次复核 |
| 异步与限流 | Redis、Celery、Linux Docker Worker；Redis Lua 限流 |
| 模型接入 | OpenAI-compatible provider；对话采用 DeepSeek，Embedding 采用智谱 `embedding-3`，既往实测2048维；当前精确模型名/地址由本地配置决定，本轮未读取凭据配置 |
| 工具 | 只读 MCP 白名单适配；服务助手使用自有业务工具及独立确认写接口 |
| 前端 | Vue 3、TypeScript、Vite；构建结果同步到 Python 包内 `web/` |
| 可观测性 | 结构化日志、trace_id、持久进度/SSE、可选 OpenTelemetry/Jaeger、Prometheus/Grafana |
| 运行准备 | uv/uv.lock、Docker Compose、Caddy HTTPS、SQL 备份恢复、隔离向量重建 |

旧模板仍保留多个未作为当前主路径使用的 provider/retriever 依赖；不能把依赖存在等同于已实际接入。

### 整体数据流

```text
Vue 工作台 → FastAPI 身份认证 → 知识库成员授权
  ├─ 原文件保留 → 清洗/切分预览 → SQL任务 → Celery/Redis → Linux Worker
  │                                       └→ Embedding → Milvus + SQL原文/代次
  ├─ 私人会话 → LangGraph 路由/检索/补查/证据核验 → 回答/澄清/建议人工
  ├─ 用户同意交接 → 人工队列/认领租约 → 回复/结案 → 重开或恢复AI
  ├─ 版本清单 → 独立索引 → 检索样本检查 + 人工审阅 → 发布指针/回退
  └─ 自愿反馈/已审核人工结论 → 回归题/新原件 → 下一版本

独立业务路径：Support Agent → 查设备/历史工单 → 草稿 → 用户确认 → 幂等建单
```

MySQL 是原文、资料状态、会话、权限、任务、版本与审计的权威来源；Milvus 是向量服务，不能只凭向量命中交付答案。Redis 队列不替代 SQL 任务状态。SQL 恢复不等于向量与业务服务已恢复。

## 2. 已实现能力与代码入口

以下“已实现”指当前存在代码；验证范围另见第4节。

| 能力 | 主要代码位置（相对项目根目录） |
|---|---|
| API/生命周期/身份入口 | `src/retrieval_graph/api/app.py`、`settings.py` |
| RAG 与 Agent 路由、补查、验证 | `src/retrieval_graph/graph.py`、`agent_nodes.py`、`adaptive_agent.py`、`agent_policy.py`、`services.py` |
| 混合召回/重排/上下文预算 | `src/retrieval_graph/search/`、`context/`、`providers/compatible.py` |
| 原件解析、画像、字符/结构切分、处理快照 | `src/retrieval_graph/ingestion/`、`scripts/profile_corpus.py` |
| 异步导入与租约 | `src/retrieval_graph/ingest_jobs.py`、`celery_app.py`、`worker.py`、`storage/jobs.py`、`deploy/worker/` |
| SQL权威证据/向量 | `src/retrieval_graph/storage/sql.py`、`models.py`、`milvus.py`、`evidence.py` |
| 私人持久会话、幂等、fence、checkpoint | `src/retrieval_graph/conversation_service.py`、`storage/conversations.py`、`storage/checkpoints.py` |
| 知识库/成员/原件/构建 | `src/retrieval_graph/knowledge_service.py`、`knowledge_identity.py`、`api/knowledge.py`、`storage/knowledge.py` |
| 人工接管/认领/回复/结案 | `src/retrieval_graph/handoff_service.py`、`storage/handoffs.py` |
| 独立版本索引、检查/审阅、发布回退、反馈/审核入库 | `src/retrieval_graph/version_service.py`、`storage/versions.py` |
| 账号、scrypt、会话撤销与审计 | `src/retrieval_graph/auth_service.py`、`storage/accounts.py`；`storage/sql.py` 的事务入口调用 `require_active` |
| 设备/工单业务 Agent 与确认建单 | `src/retrieval_graph/support/`，API 前缀 `/api/support` |
| 可选记忆、MCP、限流 | `src/retrieval_graph/memory_*.py`、`storage/memories.py`、`tools/`、`rate_limit.py` |
| 日志、进度、指标、链路 | `src/retrieval_graph/telemetry.py`、`observability.py`、`metrics.py`、`metrics_exporter.py`、`api/progress.py`、`storage/progress.py`、`deploy/metrics/`、`deploy/observability/` |
| Vue工作台 | `frontend/src/App.vue`；`components/KnowledgePanel.vue`、`VersionPanel.vue`、`HandoffPanel.vue`、`SupportPanel.vue`、`ChatPanel.vue`；原个人空间状态在 `useWorkbench.ts` 等文件 |
| 备份、恢复、向量重建 | `src/retrieval_graph/recovery.py`、`restore_vectors.py` |
| HTTPS部署/告警/只读探针 | `deploy/production/`、`scripts/production_probe.py` |
| 评估与测试 | `eval/`、`tests/unit_tests/`、`tests/web/`、`tests/integration_tests/` |

迁移：0007业务工单表；0008范围与导入配置；0009知识库/成员/原件；0010人工接管；0011版本/发布/反馈；0012账号/认证会话/安全审计。更早迁移包含文档、会话、记忆和任务基础表。

## 3. 当前开发进度与待确认事项

| 批次 | 当前状态 |
|---|---|
| 第一批：知识库最小闭环与基础权限 | 首版交付；文档38 |
| 第二批：Agent决策与人工接管 | 首版交付；文档39 |
| 第三批：知识更新与质量 | 首版交付；文档40；发布门禁是来源命中+人工说明，业务语义验收尚未完成 |
| 第四批：部署与运行保障 | 核心代码、运维包及SQL恢复演练交付；文档41–43；云部署与生产验收后置 |

本轮没有继续开发中的业务改动；交接前 Git 工作区干净。未收到新的云主机规格、域名、证书或存储迁移方案。不要编造云部署进度。

环境历史：本地 Windows/PowerShell 开发；VM `192.168.88.128` 提供 MySQL/Milvus/Redis/Linux Worker，另有监控。用户已验证 SSH 主机身份，但上轮自动免密连接报 `Permission denied (publickey,password)`。**本轮未重新探测网络、容器、SSH或端口，也未启动服务；过去临时验收端口不是常驻业务地址。**

## 4. 已验证事实与证据适用范围

本轮实际重新核对：Git 状态/分支/HEAD、代码与文件存在、配置默认/校验、命令定义及交付记录。以下测试与实测结果来自本对话前序执行及本地 receipt，**不是本轮重跑结果**：

| 记录 | 范围与限制 |
|---|---|
| 第四批40项定向Python测试通过 | 账号锁定/撤销、恢复、版本、人工接管、知识库、会话、Agent、迁移；不等于全项目回归 |
| 4项探针离线测试、29项既有前端状态测试通过 | 后者覆盖原工作台状态，不能说都是新增Vue组件测试 |
| 9个关联Python文件strict mypy、Ruff、Vue类型检查/Vite构建通过 | 检查范围与命令见41；不证明生产运行正常 |
| 真实MySQL账号联调 | 登录、成员授权、人工授权审计、密码轮换撤销；使用临时账号/合成库，已定向清理；没有验证正式账号模式下全部版本操作 |
| 真实MySQL隔离恢复 | 两个专用空库；30表、27行备份，跳过1条认证会话，目标26行；原件二进制一致，临时库清理；没有写生产库数据 |
| 浏览器账号登录/退出 | 隔离SQLite和模型/向量替身；不是HTTPS或云部署验收 |
| 第三批真实Worker/模型闭环 | 独立构建queued→running→completed、来源命中、审阅后发布、新会话引用核验、旧会话保持原索引；仅小规模合成资料 |
| 本地20次GET探测 | 健康200、匿名接口401，并发2；health p95约62ms，只是本地替身GET，不是RAG容量指标 |

证据目录：`private-evidence/p1-20261103/` 至 `p4-20261103/`，尤其第四批 `delivery-receipt.json`、`auth-mysql-receipt.json`、`recovery-mysql-receipt.json`、`local-probe.json`。`.gitignore` 排除了该目录，**新clone不保证包含这些证据**。本轮确认第四批 receipt 可读。不要把其中的测试数据库/临时账号当作日常账号使用。

旧 C4 50题题目已有人审确认，但生成答案逐断言语义审阅未完整闭环，未审指标保持 null。公开技术资料25题报告保留 M01 失败与未完成人工语义验收边界，见35；不能用历史测试数量推导生产准确率。

## 5. 问题、Bug与风险

### 已确认的未完成项

- 云服务器部署、镜像真实构建、Compose/Caddy配置实际运行、证书信任、PromQL规则执行与通知送达、真实Milvus恢复、业务RPO/RTO、业务容量与负责人签收尚未完成。
- 第三批“版本与质量”前端已有构建证据，尚缺逐项真实浏览器验收；第四批登录浏览器验证不覆盖这个页面。
- 同一原件切分配置编辑、版本/向量垃圾回收、回退到非显式版本的初始索引暂不提供。每库保留版本上限50，被版本引用的原件不能直接删除。
- 扫描PDF OCR、复杂表格、外部数据源同步、组织级租户/处理组和值班SLA不是当前完整交付能力。
- 恢复SQL后必须重建隔离向量并验收；备份中运行中任务/checkpoint恢复不等于可以安全自动重放外部副作用。

### 本轮代码检查发现、待复现的优先风险

**正式会话模式下的嵌套事务锁风险，建议P0先验证。** `storage/sql.py::MetadataStore.session` 每次开启事务都会调用 `auth_service.py::require_active`，后者对同一账号及会话行使用 `FOR UPDATE`。`version_service.py::build` 持有外层事务时调用任务仓储的另一个事务；`publish` 持有外层事务又调用 `ready` 的另一个事务。在MySQL真实账号会话上下文中，两个独立连接可能等待同一账号锁，最终出现超时/`STORAGE_UNAVAILABLE`。当前版本测试主要使用开发令牌和SQLite，真实账号联调未覆盖上述流程。**尚未运行复现，因此不能写成已证实故障；修复前先添加“账号模式+真实MySQL+版本构建/发布”最小复现，避免削弱撤销一致性。**

### 已修复的历史问题（不要重复当作待办）

- 发布切换遇到无thread并发幂等重放时使用错误索引：事务锁定实际会话后由 `restore_index` 重新绑定。
- 版本构建缺少预览确认、失败任务不能重试：已补preview_hash及显式重试。
- 退出后仍可提交资源的事务窗口：已统一增加SQL事务入口身份复核；上面的嵌套锁风险需兼顾此约束。
- 关闭登录窗后晚响应仍继续连接：前端已有AbortController/请求代次防护；完整浏览器竞态回归仍可补充。

本轮不是完整安全审计，未给出“无Bug”或“生产安全合格”结论。

## 6. 重要决策与开发约束

- **用户节奏**：中文、快速、短批次、少而关键的测试，文档同步；真实联调与替身验证分开。继续开发只推进明确阶段，不自行扩大范围。需要人工介入时说明具体阻塞。
- **云部署后置**：不要自行租资源、开放端口、迁移全部服务或覆盖现有VM；先确认云规格、域名/TLS、存储同迁或可信私网连接。云端不能直接假定能访问VM私有地址。
- **身份隔离**：知识资料用内部 `kb:{库或版本ID}`；成员会话用 `kbs:{库ID}:{用户摘要}`。客户端不得自行选择内部主体；`knowledge_identity.py` 与ContextVar解析控制索引。成员共享资料，不共享私人聊天。
- **人工互斥**：会话control_mode为ai/waiting/human/closed；接管持久化并更换在途fence，已发出的模型请求可能仍计费。管理员角色不自动获得人工处理能力，需单独can_handle；只交接用户同意的摘要。
- **版本安全**：清单/原件哈希/配置冻结，索引独立。发布比较expected_current；旧会话保留index_namespace。检索样本来源命中不是语义正确率，人工审阅必须明确记录。
- **受控写入**：工单写操作需要用户确认；人工结论由管理员兼人工处理人审核成Markdown原件，再按版本流程发布；不得直接写在线向量库。
- **正式认证**：scrypt加盐密码、不透明Bearer摘要、数据库撤销；前端令牌仅留内存。production要求session模式、空DEV_AUTH_TOKENS、Redis限流和HTTPS。默认dev不代表已切换正式认证。
- **保密**：凭据仅本地配置；不打印、复制或提交`.env`、密码、Token、DSN。不把本对话早期出现过的密码重新写入文档。账号密码仅通过交互CLI输入，不能放命令行参数。
- **恢复安全**：MySQL目标为空、`tracemind_restore_*`且`utf8mb4_bin`，本地可信迁移建表，SHA256/结构检查；不恢复认证会话。向量目标也必须独立恢复集合；显式`--execute`才调用收费Embedding。
- **工程操作**：使用`uv run --locked`。前端修改后构建会更新已跟踪的包内静态资源。保护已有用户改动，不做破坏性Git清理、共享Redis FLUSH或无范围数据清理。
- **Git与文档**：当前已有仓库，本轮不提交、不推送；未来按实际Git状态工作。`SESSION_HANDOFF.md`为用户明确要求的例外文件名，其他新增docs正文沿用序号中文命名。旧“无Git/仅第一批”等段落仅为历史，不要直接照搬。

## 7. 下一步任务及优先级

| 优先级 | 任务 | 退出条件 |
|---|---|---|
| P0 | 复现并解决正式账号模式下版本流程的嵌套事务锁风险 | 真实MySQL独立测试库中完成登录→构建/检查→发布，且退出/轮换后仍拒绝提交；不依赖SQLite掩盖锁问题 |
| P1 | 验收第三批前端与核心业务完整流程 | 浏览器完成原件预览→版本构建→检查→审阅/发布→旧会话/新会话→反馈/回归题→人工审核入库，保留截图与实际结果 |
| P1 | 补真实业务语料、生成答案语义审阅 | 明确样本来源/人工审阅范围、失败题和质量指标，不自动填补旧C4未审标签 |
| P1（用户安排后） | 确认云部署拓扑与凭据管理 | 获得云主机/网络/域名方案，存储迁移或私网连接明确，不需要用户在聊天提供密钥 |
| P2（上线前） | 真正构建部署、验证TLS与告警、恢复向量及试运行 | 按42/43逐项演练、通知送达、实际RPO/RTO与容量、负责人签收；完成前不宣布生产验收 |
| P2 | 版本保留/清理和配置更新产品能力 | 用户明确需求后再做；避免破坏旧会话引用和恢复能力 |

优先级是本交接根据当前风险给出的建议，不代表用户已授权所有后续任务立即执行。

## 8. 运行、测试与验证命令

以下以项目根目录PowerShell为基准。**命令清单不是本轮执行记录**；网络与服务状态需在接手时重新检查。

```powershell
Set-Location C:\Users\31212\Desktop\Agent2\retrieval-agent-template
git status --short
git log -1 --oneline
uv sync --locked
```

### 开发运行

本地`.env`需自行正确配置MySQL、Milvus、Redis和两家模型服务；不要输出其内容。

```powershell
# 会连接数据库并改变结构；新环境先确认专属库与备份
uv run --locked alembic upgrade head
# 全新环境需要数据库/checkpoint初始化时，阅读bootstrap后按需执行
uv run --locked python -m retrieval_graph.bootstrap

# 开发模式演示：脚本有现成环境预检查
.\scripts\start_demo.ps1 -AsyncIngest -AdaptiveAgent -EnableSupport -Port 8000
# 可选添加：-EnableMetrics、-EnableObservability、-EnableRateLimit、-EnableMcp、-EnableMemory
# 并非所有开关默认启用；MCP/可观测性等需要对应服务配置
```

默认本地入口 `http://127.0.0.1:8000/`；旧界面`/legacy`、API文档`/docs`、健康检查`/health`。Windows不作为Celery实际Worker运行环境；已有Linux Worker另行管理，新环境参照`deploy/worker/`及23/34文档。

正式账号模式可直接使用Uvicorn入口（HTTPS生产环境使用43的代理配置，不裸开公网HTTP）：

```powershell
# 本地交互设置/重置已规划好的用户ID，不把密码写入参数
uv run --locked python -m retrieval_graph.auth_service USER_ID
uv run --locked python -m retrieval_graph.auth_service USER_ID --disable
# AUTH_MODE等在本地配置设置；默认端口8000
uv run --locked uvicorn retrieval_graph.api.app:app --host 127.0.0.1 --port 8000 --workers 1
```

`start_demo.ps1`会调用`retrieval_graph.delivery`，该预检仍有开发令牌检查（`delivery.py`），正式账号模式的脚本兼容性需核对；不要为绕过预检而在production保留开发令牌。API `/api/auth/config`告知模式，`POST /api/auth/login`、`POST /api/auth/logout`用于账号会话。

### 测试与静态检查

```powershell
# 最近40项定向Python范围；接手后按改动必要性运行
uv run --locked pytest tests/unit_tests/test_account_auth.py tests/unit_tests/test_recovery.py tests/unit_tests/test_knowledge_versions.py tests/unit_tests/test_handoffs.py tests/unit_tests/test_knowledge_bases.py tests/unit_tests/test_conversations.py tests/unit_tests/test_adaptive_agent.py tests/unit_tests/test_baseline_and_migrations.py -q --tb=short --show-capture=no
uv run --locked python -m unittest discover -s deploy/production -p test_probe.py -q
npm --prefix frontend test
npm --prefix frontend run typecheck

# 有需要时扩大单元回归；不把集成测试当作必然离线
uv run --locked pytest tests/unit_tests -q

# 最近9个文件的strict类型检查范围
uv run --locked mypy src/retrieval_graph/auth_service.py src/retrieval_graph/storage/accounts.py src/retrieval_graph/api/app.py src/retrieval_graph/api/knowledge.py src/retrieval_graph/knowledge_service.py src/retrieval_graph/handoff_service.py src/retrieval_graph/version_service.py src/retrieval_graph/recovery.py src/retrieval_graph/restore_vectors.py --follow-imports=silent --strict
# 对实际修改文件运行，不使用--fix即可只读检查
uv run --locked ruff check src/retrieval_graph/auth_service.py src/retrieval_graph/recovery.py src/retrieval_graph/restore_vectors.py
```

前端安装使用`npm --prefix frontend ci`，构建使用`npm --prefix frontend run build`；后者同步到`src/retrieval_graph/web/workbench.js/css`，会改静态产物。Vite本地开发：`npm --prefix frontend run dev`。测试fixture在`tests/unit_tests/conftest.py`使用SQLite、FakeProvider/FakeVectors并拦截真实HTTP；MySQL锁/网络/真实模型表现需另行验证。

### 备份恢复与只读探针

先阅读42的停写/空库/敏感备份保护要求，不能直接向现有业务库恢复。

```powershell
# 归档包含业务资料与密码散列，须放受保护目录；没有真实密码参数
uv run --locked python -m retrieval_graph.recovery backup PATH_TO_PROTECTED_ARCHIVE.jsonl.gz
uv run --locked python -m retrieval_graph.recovery restore PATH_TO_PROTECTED_ARCHIVE.jsonl.gz --target-database tracemind_restore_drill

# 默认只统计；加入--execute才调用实际Embedding并写隔离向量集合
uv run --locked python -m retrieval_graph.restore_vectors --database tracemind_restore_drill --collection tracemind_restore_drill

# 只读HTTPS探针，不调用LLM；地址/CA路径按实际部署填写
uv run --locked python scripts/production_probe.py https://YOUR_HOST --requests 10 --concurrency 2 --ca-file PATH_TO_TRUSTED_CA.pem
```

正式容器配置和命令在43及`deploy/production/compose.yaml`；本轮不执行Compose启动。探针默认匿名受保护接口应401，可选从专用环境变量读取已有会话，不打印会话。不要将探针GET吞吐解读成Agent吞吐。

## 9. 接手阅读顺序与建议起始提示

1. 本文件：当前边界、Git状态、风险与优先级。
2. [第四批运行与交付](41-第四批部署与运行保障.md)、[备份恢复](42-备份恢复与故障演练.md)、[部署试运行](43-部署告警与试运行手册.md)。
3. [知识版本与质量](40-第三批知识版本与质量闭环.md)、[人工接管](39-第二批人工接管与工作台优化.md)、[知识库建设](38-第一批知识库建设运行与验证.md)、[四批方案](37-知识库与应用闭环四批实施方案.md)。
4. 做评估再读35/C4相关文档；做业务工具再读29/30；不必一开始通读所有历史文档。

可发给新Codex：

> 请先阅读 `docs/SESSION_HANDOFF.md`，核对当前Git状态。核心四批代码已经交付，云部署由我明确后置。先确认我本次任务；若继续工程收口，优先复现正式账号模式+真实MySQL下版本构建/发布的嵌套事务锁风险。不要重做已有批次，不要输出凭据，不要把历史工程测试说成生产验收。
