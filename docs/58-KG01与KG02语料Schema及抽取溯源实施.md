# KG-01与KG-02语料、schema及抽取溯源实施

日期为2026-11-14。用户已确认采用MySQL，并授权先完成语料/schema确认与抽取溯源。设计依据为[57知识图谱设计](57-设备手册知识图谱设计与验收规划.md)。本批通用工程能力与目录已交付。随后已按用户授权获取官方公开MMU故障资料并执行真实抽取，进展见[59评估记录](59-公开设备故障语料与图谱抽取评估.md)，人工金标及语义验收继续待复核。以下保留本批初次工程实施任务及当时验收记录。

## 范围与接续

技术手册原件接收目录为`data/knowledge-graph/manuals`。该目录供用户放入有使用权限的PDF、MD、TXT手册，记录型号、手册版本、来源及授权说明。仓库现有`/data/`忽略规则覆盖原件，正式语料清单和质量记录保留原件哈希。当前实际手册待放入，语料数量及人工金标状态按实际文件记录。

本批首先提供五类实体和七种关系的固定schema、严格结构与证据校验、保守的型号/版本内归一化，以及通过既有原件和分块读取的离线抽取入口。抽取结果作为MySQL候选单元保存，包含源manifest、完整分块指纹、逐字quote及字符偏移。

图谱快照发布、前端管理、图关系查询与问答融合在KG-03及后续阶段实施。本批MySQL迁移只新增候选抽取单元表，复用现有知识版本和授权，当前知识manifest仍由既有版本机制管理。

## 已作出的实施选择

- 沿用现有功能分支和工作区，先保存源码哈希快照。R0至R5及规划仍有未提交成果，从HEAD建立工作树无法包含所需基线。
- 先对已存在的知识版本和SQL分块进行抽取，复用source、document、generation与manifest绑定。实际手册放入接收目录后，沿用现有知识库上传、预览和构建入口建立相应版本。
- MySQL只保存KG-02候选结果，复核状态保持待审。JSON校验通过表示结构和原文跨度通过，人工语义标签保留空值。
- 抽取单元拥有稳定输入指纹、租约与fence，发送HTTP前持久预留请求次数。中断、失败和旧执行者分别留存，重复调用已完成单元复用相同候选。
- CLI采用本机受保护配置的现有账号，在资料读取、模型调用预留和结果提交时校验账号及知识库权限。证据导出同步复核当前来源状态。
- 依赖注册使用独立`storage/graph_models.py`，避免模型登记导入授权服务而产生循环依赖。
- 首次真实模型输出的数字偏移错误被拒绝，提示版本更新为manual-extract-v2，由模型输出全文唯一的逐字短句，程序确定实际字符偏移。公共契约仍支持显式偏移，歧义和错误偏移均拒绝。

## 实施任务

### 任务1 语料目录、schema与证据契约

文件涉及`contracts/knowledge_graph.py`、`tests/unit_tests/test_knowledge_graph.py`及本目录说明。

- [x] 新建原件目录与用途说明，核对忽略规则。
- [x] 实现实体类型、关系端点白名单、极性/可能性/条件、局部实体标识、原文跨度及抽取配置契约。
- [x] 针对伪造quote、错误偏移、无效端点、错误关系方向、型号隔离与空范围，运行失败回归后实现校验。
- [x] 程序补入可信知识库、知识版本、原件和完整分块哈希，构造可导出候选及内容指纹。

### 任务2 MySQL候选单元与恢复

文件涉及`storage/graph_extractions.py`及增量迁移0016。

- [x] 新增抽取单元表，保存输入配置、状态、租约、请求预留、候选和安全错误。
- [x] 复用现有库/版本锁顺序，逐次核验账号、来源代次、manifest及分块指纹。
- [x] 覆盖并发领取、旧fence、撤权、来源变化、已完成复用及失败重试。
- [x] 在独立真实MySQL测试库升级并验证新增表及上述行为，保留既有业务数据。

### 任务3 离线抽取服务与正常入口

文件涉及`offline/graph_extraction.py`及`scripts/extract_knowledge_graph.py`。

- [x] 复用ChatClient、上下文估算和供应商HTTP预留接口，模型调用在SQL事务外执行。
- [x] 将模型输出、结构校验结果、原文引用、已知usage和失败保存为候选单元。
- [x] 提供显式真实运行CLI，接受知识库、知识版本、既有操作账号、分块范围及运行上限，导出带来源的待审材料。
- [x] 在合成资料上验证完整入口，并将合成/真实标识写入报告。实际手册可用后再进行真实设备语义验收。

### 任务4 核对与交付

- [x] 运行相关unit、完整unit、迁移和独立MySQL验证，检查干净wheel及安装后的入口。
- [x] 独立审阅本批代码，修复实质问题并复验。
- [x] 同步57、50、README和SESSION_HANDOFF，列明当前语料与人工审阅状态。

验收以可复现的结构、来源和状态一致性为本批工程标准。用户随后于2026-11-14确认57中的实体/关系precision至少95%、recall至少85%、跨型号/跨版本错误合并0及指定条件/顺序案例完整，固定后按该标准开展正式质量评估。实际人审金标及语义分数见59的后续记录。

## 当前交付状态

| 项目 | 状态 |
|---|---|
| 手册接收目录与清单入口 | 已交付，后续已接收1份官方MMU故障目录，见59；初次工程交付清单为awaiting_manuals |
| 五类实体、七种关系与极性/可能性/条件 | schema已实现并导出，版本manual-kg-v1 |
| 原文证据与归一化 | 严格逐字跨度、完整分块指纹、型号版本内稳定身份及重复事实证据合并已实现 |
| MySQL候选抽取单元 | 0016增量表、状态、请求计数、租约、fence、失败和恢复已实现 |
| 正常离线CLI | 已交付，显式live与scope确认，按当前库成员权限读取和导出 |
| 合成手册真实依赖复验 | MySQL、Milvus及供应商模型完成，结构校验通过6实体/8关系，重复完整CLI模型请求0 |
| 真实设备手册质量 | 原件和人工金标待填，质量标签保持null |
| 图谱快照管理与查询 | KG-03及后续规划范围 |

候选状态completed表示模型输出通过本批结构与来源校验。人工语义评价字段仍为空。每个原文块形成独立候选单元，跨块的关系整理随后续图谱快照与管理批次规划。

## 手册目录和登记方式

实际目录为`data/knowledge-graph/manuals`，README.md保留目录说明。手册以原始PDF、MD或TXT文件放置，许可和范围登记使用同名侧车文件，例如`设备手册.pdf.metadata.json`。原件和登记文件均由现有/data/规则忽略。

侧车文件结构如下，具体值由实际资料及操作人员填写。

```json
{
  "knowledge_model": "实际设备型号",
  "knowledge_version": "实际手册修订版本",
  "source": "实际资料来源",
  "permission_note": "允许本项目使用的依据或说明",
  "permission_confirmed": false,
  "scope_confirmed": false
}
```

完成权限与资料范围核验后，填写相应布尔值。清单工具记录这些操作人员声明及其哈希，语义金标仍由后续实际审阅产生。缺少元数据、权限或范围未确认、解析失败分别报告对应状态。

```powershell
uv run --locked python -m scripts.knowledge_graph_corpus --output private-evidence/kg-corpus-intake.json
uv run --locked python -m scripts.extract_knowledge_graph --schema
```

原件继续经已有知识库原件上传、预览、构建和检查入口生成封存知识版本。获取知识库ID、知识版本ID和已有成员user_id后，从项目根目录运行抽取命令，output每次使用新的私有目录。

```powershell
uv run --locked python -m scripts.extract_knowledge_graph --live --confirm-scope --actor USER_ID --knowledge-base KB_ID --version VERSION_ID --corpus-kind technical_manual --max-units 8 --max-http 24 --seconds 900 --output private-evidence/kg-extraction-new
```

`--confirm-scope`记录操作人员对现有原件型号/手册版本标签的核验。执行账号须存在于当前身份配置或启用账号中，并具有该知识库写权限。CLI使用本机受保护配置，数据库账号需要读取既有知识事实并写入候选抽取单元表。迁移在实际运行环境按已有流程执行，生产库本批未执行DDL。

抽取结果位于MySQL和output内的receipt.json，包含来源绑定、实体、关系、条件、quote与字符起止位置、输入配置、错误和usage。缺少schema表或来源损坏时返回受控错误。达到范围或请求上限时保留partial及尚未完成的单元。

## 实际验证与边界

新迁移0016只新增tm_graph_extraction_units，迁移模型一致性测试已扩展相应表名。已有v2manifest和版本发布表沿用既有读取。原文的完整分块指纹继续包含text、metadata、page和index。

live-01在新的专属MySQL和Milvus命名空间完成原件构建与检查，图谱模型输出因数字偏移错误被拒绝，保留raw_output和失败单元。供应商真实Chat1次、Embedding2次。修正提示并保留v1旧记录后，live-02在另一专属命名空间复验，提示manual-extract-v2，Chat1次、Embedding2次，得到覆盖五类实体和七种关系的6实体/8关系。全部quote及字符跨度由SQL原文逐项核对。

同一候选再次经完整抽取入口执行，HTTP请求0。真实MySQL另确认并发领取受控、失败尝试保留、旧fence预留被拒绝。最终live-02共2个候选单元，一个恢复探针保留失败，一个真实模型单元completed，运行中单元0，Release0。专属测试库和collection保留供核对。

定向回归覆盖伪造quote、错误及越界偏移、歧义quote、重复关系证据、错误端点和方向、跨型号身份、来源变化、已完成复用、HTTP重试上限、过期fence及模型等待期间撤权。独立审查发现并复现越界终点被Python切片截断及重复断言覆盖证据两项P2，均先观察失败回归再修复，复核19项定向测试通过，无剩余明确P1/P2。

本批证据位于private-evidence/kg01-02-20261114，主要文件为manual-inventory.json、extraction-schema.json、live-01、live-02、live-sql-audit.json、源码快照、测试日志及verification.json。实际手册0份，人工金标及实体/关系precision、recall、F1继续待真实资料进入后评估。

最终完整Python unit为394项通过，新增图谱定向回归19项通过。新增文件F/E9检查与前端API契约核对通过。干净源码构建wheel成功，包内229个源码与数据条目逐字节匹配当前文件，隔离安装后6个新增模块导入及schema生成通过。打包结果记录于package-check.json。此前R5的375项单测数量保留为原时点记录。
