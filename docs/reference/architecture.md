# CartScope 数据分析助手｜Agent 策略与后端软件设计说明书

> 旧测试、实验路径及指标仅作历史记录。当前测试见 [三表全链路入口](../../tests/test_e2e.py)。

**SDD v1.0 · 2026-12-18 · 架构评审与技术交接稿**

> 目录调整后，源码链接已更新。文中哈希与行号对应原始评审快照，当前模块位置见[目录导航](../structure.md)。

## 1. 范围与阅读方式

面向接手研发、架构评审、产品和运维。重点追踪一条用户请求如何获得数据权限、选择执行路径、产生证据并最终形成报告。前端只讨论交互契约。本版依据当前工作区，未取得 Git 提交号。SDD 版本独立于 FastAPI 声明的 0.3 和产品材料版本。

|要回答的问题|阅读路径|
|---|---|
|模型究竟能决定什么|第 4–6 章，附录 B–D|
|陌生表格如何进入模型竞争|第 7 章，流程 F09–F11|
|页面转圈、断线、重复提交如何定位|第 8–12 章，附录 E–G|
|上线前还有哪些缺口|第 13–15 章、末尾待确认清单|

**证据约定**　正文默认描述源码可见行为。文件名未写目录时相对 `src/backend/`，函数名可直接检索。配置默认值不代表实际部署。文中的请求为构造示例，时序图省略非关键参数。离线测试、材料记载和运行环境分别标识。未发现表示本次材料范围内未定位到实现。改进建议集中在第 15 章。

## 2. 项目背景与业务边界

[README](../../README.md) 使用 CartScope 名称。后端包为 `src.backend`。持久化以[双模式存储说明](storage.md)为准。`docs` 中 v0.3 产品与设计材料提供经营问数背景，v0.4 记录改进目标，v0.5 单列机器学习分析。验收目标与实验脚本需要通过 API 注册和执行路径核对后才能认定为可调用能力。

|入口与用户目标|必要输入|执行主体|产物与边界|
|---|---|---|---|
|经营问数，如解释某市场净销售变化|已发布版本、会话、问题，可选父轮|ask worker 内的本地图或模型循环|指标、核验后的结论、支持结果和后续分支|
|陌生数据探索，如判断是否适合预测流失|文件、字段角色、可选目标及切分策略|表格路由与自适应图|本次请求的统计或建模报告，不能据此假定已经发布交易版本|
|复购实验与评分|标准交易版本、实验标识、模型与截止日|批处理和专用训练、决策通道|回测、分数、决策证据，模型比较工具只能读取已有实验|
|工作台复核与交付|结果标识、报告或导出选项|API、报告模块和导出 worker|证据查询、保存报告或生成文件|

业务口径贯穿所有经营问数。销售额、取消额和净额分开计算，净销售额为销售额减取消额。客单价按正向订单计算。关联客户、时间范围和市场共同定义统计总体。通用表格没有天然的交易口径，目标标签和预测时点依赖用户提供的字段语义。

## 3. 总体架构与服务边界

```mermaid
flowchart TB
 UI[浏览器工作台] --> API[FastAPI 保护中间件与路由]
 API -->|创建任务或状态变更| DB[(SQLAlchemy 业务库)]
 API -->|表格请求| T[表格规划 / 拼接 / 自适应图]
 DB -->|领取与续租| W[Worker 各通道]
 W --> A[经营问数编排]
 W --> B[导入 / 训练 / 评分 / 导出 / 决策]
 A --> L[托管聊天模型]
 T -.可选规划.-> L
 A --> Q[指标引擎 / 只读 SQL / 研究工具]
 Q --> DB
 W -->|状态、事件、结果| DB
 DB -->|读取事件| API
 API -->|SSE 或 JSON| UI
 W --> FS[(上传、检查点、导出目录)]
 B --> FS
```

- **控制流**　`api.create_app` 接受命令，`worker.create` 保存意图，`claim` 取得执行权，`process` 按任务分派。浏览器读取事件和最终状态。API 与 worker 可以同进程，也可以分别启动。
- **数据流**　交易导入形成版本，session 固定版本，run 记录父轮与请求。工具返回结构化结果，`facts.bind` 绑定事实，worker 落库。模型仅通过应用提供的工具和上下文接触分析数据。
- **隔离粒度**　SQLAlchemy 承载业务存储和任务协调。SQL 实验使用另建的受限 SQLite 视图。LangGraph 检查点又有独立文件。三者的事务和清理时机不同。
- **交互差异**　`src/frontend/src/app.js` 的 `followRun` 追踪后台任务。`src/frontend/src/adaptive.js` 调用表格接口直接等待报告。表格图的 trace 属于返回数据，不能直接套用 run 事件重连协议。

## 4. Agent 执行架构

### 4.1 入口分派

`api.ask → worker.create → worker.process → agent.analyze → _run`。以下按请求准入和实际执行顺序排列。

|请求条件|处理|
|---|---|
|显式 analysis 与 hosted 模式或本轮授权同时出现|拒绝，指定工具仅开放本地规则路径|
|hosted 模式且未授权|拒绝本轮，不能靠全局配置替用户同意|
|需要模型但密钥不可用|接口返回 503|
|本地且指定 Research 或 CompareModels|构造调查对象，直接执行指定工具并收尾|
|hosted 已授权，或 demo 主动设置 allow_hosted=true 并通过检查|`autonomous.investigate`，模型逐步选工具|
|其余普通 demo 问题|`agent._run` 本地状态图|

```mermaid
flowchart LR
 A[analyze] --> K[memory.resolve]
 K --> R{_run}
 R -->|指定分析| X[Research / CompareModels]
 R -->|模型| M[decide]
 M --> N[act]
 N -->|继续| M
 R -->|本地| D[resolve → plan]
 D --> VA[validate]
 VA --> EX[execute]
 EX --> E[observe]
 E -->|下钻| G[drill]
 G --> E
 E --> V[verify]
 V --> F[绑定事实与范围变化]
 X --> F
 N -->|Finish| F
 N -->|AskUser| H[needs_input]
 D -->|口径不明| H
```

### 4.2 自主性与生命周期

经营问数中可见一个模型决策者、多种工具和确定性校验程序。模型可改变下一步调查方向，后端负责授权、工具参数、执行范围、计算和证据校验。未发现独立角色之间的消息总线、投票仲裁或多 Agent 共享黑板。多个 worker 通道代表任务分工，Review 由同一循环调用。

本地图按已知口径解析和下钻。托管图以 `round/done/bundle` 驱动决策与动作交替。表格分析另有 `adaptive.run` 的阶段图。只有读取主调用链才能判断某个辅助函数是否参与当前模式，例如 `planning.model_delta` 的存在不能证明 hosted 主循环由它完成规划。

## 5. Agent 核心策略

### 5.1 意图理解与范围绑定

`agent.analyze` 先按版本调用 `memory.resolve`，对问题副本做别名替换并准备审核案例。`planning.py` 提供日期解析、本地增量和计划构造。父轮用于获取已验证范围。本轮的明确变更通过 `context.changes` 表达保留、设置、取消。与上一轮相比，新增国家、移除国家、全量重算必须可区分。

例如先问英国 11 月销售，再问“排除前十客户呢”。前十的选取要先确定基期、市场和排序，再冻结成员并排除。`agent.py` 的冻结逻辑按销售额降序及稳定键处理并列。`saved_id` 与 `cohort_id` 分别追踪保存的集合及使用的集合。切换市场时会检查原集合能否复用，必要时发起澄清。

### 5.2 规划、分解与观察

`autonomous.investigate` 采用逐步决策。每轮把当前问题、已执行动作、工具观察和剩余预算交给模型，后端每次接受一个有效工具调用。下表为可能的调查记录，实际顺序由模型决定。

|阶段|模型动作|后端输入约束与反馈|
|---|---|---|
|确认变化|Measure 查询两期净销售|检查指标和日期，返回本轮证据编号|
|拆解来源|Breakdown 引用上一步|要求适合分解的两期汇总，判断销售与取消方向|
|定位贡献|Contributors 按商品拆解|核对头部变化及其余项能否回到总变化|
|反证|Review 记录支持或反驳|检查引用属于当前调查，保存结构化判断|
|交付|Finish 指定主证据与补充编号|检查引用、草稿与数据，生成结果或空结果|

每次 Measure 或 RunSQL 独立继承父轮范围，上一工具的筛选不会自动传给下一工具。空字符串可清除国家或商品。history_ref=1 指上一轮，Finish 的 ref 只能选本轮结果。

`LIMIT=8`。达到预算时收窄到 Finish、Unsupported，待修复 SQL 另受专用约束。调用格式无效也会消耗机会。事件 plan/replan 表示决策阶段，不能据此推断模型已预先生成固定的完整计划。

### 5.3 Prompt 与模型协议

`autonomous.PROMPT` 定义身份、单动作协议、日期闭区间、上一自然月、GBP 及经营指标口径。系统消息承载固定规则，用户消息以 JSON 提供问题、案例、历史、澄清答案、数据覆盖和可用实验等。工具响应使用对应调用 ID 的 ToolMessage。模型被要求提交可核查动作和事实，日志无需保留隐式推理过程。

`autonomous.llm` 以 ChatOpenAI 适配兼容服务，模型与端点来自 Settings，温度 0，关闭 thinking，`use_responses_api=False`，客户端自动重试为 0。请求受工具超时和剩余时间约束。工具纠错与网络重试是两个不同计数域，未发现自动切换备用供应商。

### 5.4 上下文工程

`context.ancestors` 沿 parent 链回溯，检查会话、版本与环。历史卡片压缩范围、指标和结果预览。`context.fit` 以序列化消息 UTF-8 字节和工具定义等估算开销，优先移除较旧动作与配对观察，保留最近动作，缩减历史行，再丢弃旧卡片。仍无法满足限制时拒绝继续。该预算单位与供应商返回的 token 用量不同。

```mermaid
flowchart LR
 H[父链结果] --> P[历史卡片]
 K[审核案例] --> C[上下文组装]
 P --> C
 O[动作与观察] --> C
 C --> B{是否超预算}
 B -->|否| L[绑定工具并请求]
 B -->|是| D[去旧动作对 / 减少预览 / 删除旧卡片]
 D -->|仍超限| F[停止]
 D -->|满足| L
```

### 5.5 记忆与断点

|层次|写入与读取|可见范围与生命周期|
|---|---|---|
|轮内工作记忆|调查对象记录结果、证据、复核、工具缓存和用量|当前调查，引用编号从 1 开始|
|会话记忆|持久结果经 ancestors 和 Recall 读取|当前分支，受历史窗口限制，兄弟分支不自动合并|
|业务记忆|`memory.py` 保存确认的定义、案例、纠错、模板|按数据版本过滤，同类同词条更新后旧条目失活|
|运行断点|`checkpoint.py` 保存动作消息、缓存、证据、pending 和轮次|按 run 隔离，恢复时比对签名，不能当作通用长期知识库|

### 5.6 工具选择、校验与缓存

`TOOLS` 由 13 个 Pydantic 类按类名注册。`decide` 使用 bind_tools 暴露本轮许可集合。`act` 核对名称与挂起状态，执行 model_validate，然后由应用分派。工具参数见附录 B。未知工具、缺少合法调用 ID、多个调用和参数校验失败走不同分支。

- 普通调用以工具名和原始参数摘要查缓存。Review 与挂起修复不复用普通缓存。重复调用会计数，缓存命中仍占用决策机会。
- 工具事件筛除客户、SKU、SQL、完整范围和草稿等参数，SQL 范围另外裁剪。事件脱敏范围不能外推到全部持久对象。
- 校验反馈限制在前五个字段位置与类型，普通业务错误截取短提示。修复期间、终局或核验失败有更严格的停止条件。
- 工具共享本次运行时间预算。模型声明的参数不赋予数据库写权限，也不能直接提交任意 Python 代码。

### 5.7 业务检索、历史读取与引用

`memory.resolve` 对定义按词长优先匹配，连同标准指标一起保护已识别术语。案例和纠错按原问题计算相关性。`rank` 支持 BM25、TF-IDF 余弦与混合模式。混合分数为 BM25 除以本批峰值，加余弦和中文词条字符覆盖率。覆盖项要求至少两个共同字符。正分且满足余弦 ≥ 0.2、词条直接命中或混合覆盖率 ≥ 0.5 之一，最多返回三项。

这条检索用于辅助规划。Recall 读取本分支历史，SchemaLink 找视图和关联键，Finish 引用当轮计算证据。未发现独立向量库、神经重排服务或文档嵌入增量索引。案例可以影响调查路径，最终数字仍需来自结果。

### 5.8 路由和并发

经营请求由模式和显式参数分派。`table_agent.plan` 对字段目录和问题提供本地或托管规划，`adaptive.route` 决定任务类型。worker 按任务类别选择通道。模型选择由配置控制，未发现按问题难度动态选择多模型供应商。机器学习候选竞争见第 7 章。

### 5.9 反思、纠错与降级

Review 的状态为待查、支持、反驳、证据不足。支持和反驳需要有效证据。SQL 有单独的修复协议。Finish 对补充引用去重，最多五项。`facts.audit/bind` 所在模块检查事实标签、数值、单位及可用首行数据，失败时尝试按规范事实重建，再失败停止。范围、证据、支持结果和结论分别以摘要绑定。数字一致性核验无法证明因果关系。

### 5.10 人工介入

AskUser 给出 2–5 个选项，问题最长 120 字符。执行层检查选项非空、唯一、长度不超过 70。允许暂停时保存当前进度，返回 needs_input。前端提交当前 revision 与 choice。worker 校验版本及候选白名单，把答案写入对应字段并重新排队。重复提交旧 revision 触发冲突。达到决策上限后不能继续靠提问扩展预算。

### 5.11 执行约束与恢复边界

`checkpoint.freeze` 保留初始两条消息之后的历史、用量、结果、修复状态与缓存。检查点路径为 `home/checkpoints/<run 摘要>.sqlite`，线程键为运行标识。带租约的执行路径使用 SqliteSaver 同步持久化。恢复比对会话、版本、父轮、问题和模型签名，支持当前运行或 retry_of 来源，重映射集合引用并发出 restored。应用层状态、LangGraph 检查点与数据库终态各有职责，恢复并不保证外部请求恰好执行一次。


## 6. Text-to-SQL 与结果可信性

### 6.1 从业务词到受限数据

`autonomous.SchemaLink` 接受 1–300 字符的 terms，提供可用表、字段、粒度和关联键。`RunSQL` 传入最长 6000 字符的 SQL 与独立 Scope。后者包括 start、end、country、sku、cohort，可沿用、排除或清除已有集合。范围由应用解析后才构造查询快照。模型无需业务库连接串。

```mermaid
flowchart TD
 S[SchemaLink] --> R[RunSQL 与 Scope]
 R --> A[sqlglot 解析和来源检查]
 A --> G[粒度与关联检查]
 G --> V[受限 SQLite 快照]
 V --> X[授权器与执行预算]
 X --> U{可用标准口径复算}
 U -->|是| Q[与指标引擎比对]
 U -->|否| O[记录查询结果和范围]
 Q -->|一致| O
 A -.可修复错误.-> P[锁定范围后反馈一次]
 P --> R
```

`sql_lab.py` 与 `grain.py` 提供静态和执行期边界。sales 用于交易汇总，items 提供商品明细，products 可补充商品属性，buyers 提供客户维度。订单与明细连接后直接重复相加订单金额可能放大销售额。审阅查询时要同时看聚合对象、连接键和分组粒度。

|防线|执行行为|不能据此推断的能力|
|---|---|---|
|解析与来源|限制为单条只读查询，检查递归、写操作、来源和绑定|合法语法不保证业务口径正确|
|运行环境|SQLite 授权器、长度 250000、列数 48、表达式深度 60 等限制|这些限制不代表整个后端的数据库参数|
|执行预算|查询受 10 秒及剩余时间约束，结果上限 5000 行|返回行少不等于扫描量小|
|业务核对|`autonomous.py` 的 sql 路径对特定单行净额、销售额、取消额别名调用标准 Query 比对，金额精度 0.01|任意复杂 SQL 没有普遍等价性证明|

### 6.2 修复状态与离线样例

协议测试 的 SCOPE 为 2011 年 11 月英国。BAD 把 amount 拼为 ammount。以下是 NET 对应的正确查询，时间与市场由独立范围限定。

```sql
SELECT round(sum(case when kind='sale' then amount else -amount end),2) AS net
FROM sales
```

1. 首次执行返回可修复错误。调查对象登记 pending，保存原范围、原语句及可用结构反馈。
2. 下一次决策只暴露 RunSQL。不能用 Finish 跳过错误，也不能改市场、改时间或原样重复失败语句。
3. 新 SQL 重过相同校验。成功后恢复正常选工具，修复消耗总轮次。再次失败则结束当前路径。单次修复针对一条逻辑查询。
4. 最终结果以实际查询和标准口径为依据。修复成功与结论核验成功分别记录。测试通过模拟服务传输验证协议，不能据此计算真实模型自然语言转 SQL 的准确率。

### 6.3 事实链

`facts.recalculate → cell_facts` 提供单元格事实来源。`audit → repair → bind` 处理草稿与要求事实。`validate` 复核绑定数据。排查数字争议时，从 claim 行定位标签和单位，随后对照主结果、支持结果、查询范围与版本。空数据不能当作零值，阶段性判断也不能替代最终事实。

## 7. 数据分析与自适应机器学习

### 7.1 陌生数据进入系统

`tables.explore` 在临时目录接收 CSV 或 XLSX，单文件上限 100 MiB，CSV 要求 UTF-8。profile 生成字段概况，discover 运行探索，adaptive 解析 AutoOptions 并直接调用 run。`table_agent.py` 的 Question、Plan 和 query 约束自然语言表格计划。用户指定目标、正类、时间和实体等语义后才能把具体业务问题可靠地落在可计算任务上。

`blend.prepare/blend` 提供单独多表入口，Recipe、Join、Measure 表达连接和聚合。对客户级预测，若主表一行一客户、订单表一行一订单，业务上应先按客户聚合订单再合并。检查连接前后行数、键覆盖及统计截止日。该示例说明如何选择分析单元，不代表系统可以从任意表名自动推断所有主外键。

### 7.2 路由决策表

`adaptive.route` 先检查最多 10 万行、角色数量、索引、目标合法性与策略兼容性，再按下表选择。

|条件|任务或结果|
|---|---|
|显式 stats|统计探索|
|显式 cluster 且目标为空|聚类，若仍指定目标则拒绝|
|显式监督任务但未选目标|拒绝|
|auto 无目标，至少 120 行且至少两列数值或金额|尝试聚类|
|auto 无目标且上述条件不足|统计探索|
|auto 有目标，类别列或恰有两个不同值|分类|
|auto 有目标，值种类不超过 10 且列名匹配 target、label、class、标签或类别|分类|
|auto 其他合法目标|回归|
|建模期间抛出 Insufficient|记录原因并回到统计探索，缺少正类的类别目标可被清除|

```mermaid
flowchart LR
 P[plan] -->|统计| S[stats]
 P -->|建模| B[build]
 B -->|监督| F[fit]
 B -->|无监督| G[group]
 B -.样本不足.-> S
 F -.Insufficient.-> S
 G -.Insufficient.-> S
 F --> R[report]
 S --> R
 G --> R
```

参数冲突触发 ValueError，不能假定所有异常都会降级。`threadpool_limits(limits=1)` 限制图运行期间相关底层计算线程，不构成全局 HTTP 并发配额。

### 7.3 切分、防泄漏与特征工程

`adaptive.partition` 排除无效标签。时间留出与实体隔离互斥。时间方案按 UTC 日划分，在约 60% 与 80% 分位处取得日期边界，同日样本归在同一侧。实体方案按实体哈希模 10 分到 0–5、6–7、8–9 三段。无显式切分列时对非目标、非忽略且未命中事后字段规则的记录做哈希。比例是设计值，重复实体和日期集中会改变实际占比。

|工程步骤|训练侧规则|输出解释|
|---|---|---|
|筛选|`engineer.add` 限 48 个特征，重名、训练期恒定、有效比例低于 20% 则跳过|omitted 中保留原因|
|类别|训练期基数超过 40 或文本长于 80 时跳过，缺失填专用标记|降低稀疏类别负担|
|疑似标签复制|低基数字段逐组唯一决定标签，或回归数值与目标绝对相关超过 0.999999 时排除|启发式筛查，也可能排除真实强信号|
|时间与缺失|监督任务派生星期、月份、小时，缺失率 2%–80% 时尝试缺失指示|衍生列也经过同一筛选|
|数值变换|不同值超过 10 时尝试训练四分位切分，非负且偏度大于 1 时尝试 log1p|分箱边界由训练样本决定|
|业务候选|`business.proposals` 产生候选组，过滤非有限和异常量级，检查重名|历史窗口要求实体标识、预测时点与目标|
|聚类|去除与已保留列训练期绝对 Spearman 相关 ≥ 0.95 的重复信息，至少 30 个共同样本|减轻同类指标重复计权|

`preprocessor` 负责预处理，训练中位数用于数值缺失。`importance` 提供特征解释入口。重要性应结合损失函数、样本分区和相关特征一起看。聚类路径 `cluster` 比较群数、测试分离度和第二随机种子稳定性，不产生购买概率。

### 7.4 模型竞争与扩展候选

`adaptive.supervise`、`competition.py`、`rank_stack.py` 与 工作台说明 共同界定深度实验。以下范围限于二分类深度实验。扩展要求 deep 为真，目标为 recall、profit、pareto 之一。

|strategy|增加的候选|训练约束|
|---|---|---|
|off，默认|不增加排序或二层模型|基础候选包括 XGBoost、LightGBM、CatBoost、极端随机树和逻辑回归|
|rank|LightGBM LambdaRank、XGBoost Pairwise|使用批次内正负对，无可比较样本时跳过|
|stack|标准化加逻辑回归二层模型|输入来自基础模型折外预测|
|both|两种排序、基础堆叠及可用排序分数参与的堆叠|实际可用模型与跳过原因以 report.advanced 为准|

排序分组列必须为无缺失类别或标识，不能是目标或疑似事后列。未指定批次时以固定种子打乱训练行，每组最多 128 条。模拟组只用于探索。预算仍按整体样本分配。排序分数经单调映射进入 0–1 后仍需区分排序和概率。

Stacking 通过三折重建特征生成折外分数。时间切分最早部分可能没有可用的折外样本。做净值阈值或校准时，外折训练集内部再产生折外分数供二层学习，避免把二层拟合样本直接用于外折评估。扩展候选采用预实验参数。验证集选模型，测试集复核锁定策略。

### 7.5 目标、阈值、校准与预算分配

`decision.py` 以 N 表示样本量，P 为实际正类数，K 为触达数，TP 为命中数。除 accuracy 外，触达容量为 ⌊N × budget / 100⌋。按得分降序稳定取候选，再应用阈值。净值为模拟值。

```text
召回率 = TP / max(P, 1)
准确率 = (N - P - K + 2 × TP) / N
模拟净值 = TP × reward - K × cost - (P - TP) × miss
单位样本净值 = 模拟净值 / N
```

`AutoOptions` 默认预算 20%，命中奖励 10，触达成本 3，漏失成本 0，召回容忍度 1 个百分点。recall 以预算内命中为主，profit 优化单位样本净值，accuracy 使用全容量。回归可选 rmse。默认参数仅为程序设置，不代表实际利润率。

1. `frontier.calibrators` 保留原始分数。分数不同值少于 2 或任一类少于 10 个样本时不增加校准器。Platt 仅保留正斜率拟合。样本至少 200 且分数至少 10 种才增加保序回归。
2. `diagnostics` 以 10 个概率区间汇总平均预测、实际频率和数量，计算 Brier 与按样本加权的 ECE。区分排序有效性和预测可信度。
3. `pareto` 在验证集枚举容量内的触达前缀。同一触达数取最高命中，只保留零点和命中增加点。按校准分、原始分、行序打破平局。
4. 召回下限为 max(0, 前沿最高召回 − tolerance/100)。在可行点选净值最高者，同值取触达更少者。`allocate` 锁定验证触达比例，按测试规模向下取整且不超过预算。
5. 示例为验证集最高召回 72%、容忍度 1，则可行下限 71%。该约束作用于验证集，测试或线上召回可能低于 71%。没有干预对照数据时，模拟净值不能解释为营销增量收益。

```mermaid
flowchart LR
 A[训练折外得分] --> B[校准映射]
 B --> C[验证集候选前缀]
 C --> D[最大命中前沿]
 D --> E[召回下限过滤]
 E --> F[净值优先再比触达规模]
 F --> G[锁定比例后测试]
```

### 7.6 专用复购链与报告呈现

`repurchase.evaluate/forecast` 处理标准交易实验和评分。`api.Score` 允许 L0、L1、X0、X1、G0、G1。经营工具 CompareModels 对已有实验的模型和预算另有约束。`ml.training.train` 和 `ml.decisions.execute` 分别由专用通道调用。通用表格策略开关与这些任务的训练配置分开管理。

交付时区分候选表、特征重要性、校准分箱、前沿点和最终触达方案。浏览器图表以服务返回数据为依据。复核时保存任务类型、切分方法、正类、成本参数、所选比例、跳过原因及测试指标。离线预测结果不能证明实际营销收益。


## 8. 后端模块与服务生命周期

### 8.1 进程启动和退出

`run.py` 支持 all、api、interactive、batch 和 init。`api.create_app` 初始化 Store，创建 uploads 目录，生成本实例令牌和 CSRF 值，注册路由及中间件。FastAPI lifespan 在 embedded 模式启动 worker，退出时发停止信号、逐线程最多等待 2 秒并释放连接池。独立 api 模式需要其他进程消费队列。退出等待结束不代表所有计算已提交。

### 8.2 模块契约

|模块|负责|向下游交付|
|---|---|---|
|api、workspace、reporting|工作台、会话、导入、问数、结果、报告和下载|请求对象、版本、运行标识或查询响应|
|worker|幂等建单、领取、心跳、状态转换、异常归类|带租约的运行上下文与 emit 回调|
|agent、autonomous、planning|范围解析、本地工作流、模型循环|status、reply、data 三元组|
|context、memory、checkpoint|父链、审核知识、轮内恢复|压缩上下文、匹配案例、恢复载荷|
|analytics、insights、sql_lab、facts|经营计算、研究、受限查询、核验|结构化结果及可追溯事实|
|tables、table_agent、blend、adaptive|表格解析、单维计划、多表加工和建模|当前 HTTP 请求的报告|
|repurchase、ml.training、ml.decisions|回测、集成、决策|公开结果及独立决策私有数据|
|store、export|持久化和文件生成|可按 ID 读取的记录与下载文件|

### 8.3 模型网关的两种契约

经营路径通过 `autonomous.llm` 创建客户端，按每轮工具白名单请求原生函数调用。表格路径 `table_agent.hosted_plan` 复用客户端，要求 JSON 对象并按 Plan 验证。表格规划仅发送问题和排除忽略、空列、标识后的字段目录，拒绝特定敏感模式。规划结果仅支持 sum、mean、count 和单维分组，进一步检查时间粒度与角色，count 强制 metric 为 -1。复杂筛选、去重、多维组合不能由该契约直接表达。

经营路径的 `config.api_key` 可在 Windows 回读用户环境注册表。表格托管规划直接读取进程环境变量且要求全局 hosted。遇到一侧可用、另一侧不可用时，先核对两条读取路径。

## 9. 任务队列、并发与故障恢复

### 9.1 调度与隔离

|lane|task|执行函数|单个 worker 启动实例中的线程数|
|---|---|---|---|
|interactive|ask|agent.analyze|SQLite 为 1，其他使用 cfg.parallel|
|batch|import、train、score、export|ingest、evaluate、forecast、generate|1|
|ensemble|ensemble|ml.training.train|1|
|decision|decision|ml.decisions.execute|1|

`worker.start` 收到 batch 时补齐 decision 和 ensemble。空闲轮询等待 0.4 秒。`claim` 按通道及创建时间、ID 取任务，使用行锁与 skip_locked 语义，实际支持取决于数据库方言。状态和 revision 条件更新避免两个领取者同时成功。未发现依赖 Celery 或外部消息代理的这条队列。

### 9.2 运行状态机

```mermaid
stateDiagram-v2
 [*] --> queued
 queued --> running : claim
 queued --> cancelled : cancel
 running --> needs_input : clarify
 needs_input --> queued : resume
 needs_input --> cancelled : cancel
 running --> succeeded : commit
 running --> empty : no rows
 running --> failed : exception
 running --> interrupted : expired lease
 running --> cancelled : cancel
```

`TERMINAL` 包含 succeeded、empty、failed、interrupted、cancelled。needs_input 会结束当前 SSE 连接，仍允许恢复。retry 创建新 ID，旧记录保留终态，因此图中没有从失败态回到原 queued 的箭头。

### 9.3 幂等、租约与提交

1. `create` 在事务内写 run 和 queued 事件。传入幂等键时，唯一键取任务类别与键的摘要，另对会话、版本、父轮和载荷计算指纹。同键同指纹返回旧 ID，同键不同指纹报 409。
2. `claim` 将 queued 改为 running，写入随机 lease，revision 加一，过期时间设为当前时间加 60 秒。心跳约每 15 秒续租，发事件时也延长租约。
3. `process` 在长计算之外使用短事务。最终写入要求 ID、lease 和 running 同时匹配。写入回复、结果及相关私有数据和完成事件后提交。ask 成功或空结果后再清理检查点。
4. 取消会撤销写权限。旧 worker 可能仍在外部调用或执行计算，失去租约后不能按原条件提交。`Stopped` 退出该路径。
5. 后续领取扫描发现过期 running 时，将其改为 interrupted。恢复依赖再次领取扫描和用户重试。decision 禁止普通 retry，必须重新规划确认预算。

### 9.4 事件交付

`api.stream` 按 run 和 seq 查询大于 Last-Event-ID 的记录，约每 0.35 秒检查一次。每条包含 id、event、data。约 15 秒发送保活注释。终态、等待输入或记录消失时发送 settled 并关闭。成功事件叫 completed，持久状态叫 succeeded。客户端随后读取 GET run 获取完整回复。事件流包含执行进度，未发现逐 token 文本透传。

## 10. API 与前后端交互契约

### 10.1 建立访问上下文

同源 GET / 设置 HttpOnly、SameSite=Strict 的 da_session。GET /api/v1/bootstrap 获取 csrf、模式、模型、指标和历史限制等。后续 /api/ 请求携带 Cookie，非 GET、HEAD 另传 X-CSRF-Token。下面省略 `/api/v1` 前缀。例中尖括号为替换位。

|动作|请求|消费的字段与下一步|
|---|---|---|
|导入预览与提交|POST /imports/preview、POST /imports|提交返回 202，轮询运行得到 import_id|
|发布|GET /imports/{v}，POST /imports/{v}/publish|提交 source_hash，201 返回 version_id|
|开启会话|POST /sessions|提交 version_id，201 返回 session_id|
|新建问数|POST /runs|202 返回 run_id、turn_id，当前相同|
|追踪|GET /runs/{rid}/events、GET /runs/{rid}|读取 status、revision、error、task、trace_id 及 reply 展开字段|
|澄清与重试|POST /runs/{rid}/resume 或 /retry|前者沿用 ID，后者使用新 ID|
|证据核查|GET /results/{rid}/rows、/claims/{rid}?row=0|行游标从 0 起，默认 50 行，每页上限 500|
|导出|POST /exports，GET /files/{rid}|后者使用导出任务的 ID|

### 10.2 请求与响应示例

`POST /api/v1/runs` 可带 `Idempotency-Key`。question 要求 1–1500 字符且去空白后非空。父轮需要通过当前会话结果校验。

```json
{
  "session_id": "<已创建的会话>",
  "question": "2011年11月英国净销售额是多少？",
  "parent_turn_id": null,
  "allow_hosted": false
}
```

本地模式受理后的响应结构如下。HTTP 202 只表明任务已登记。

```json
{"run_id":"<rid>","turn_id":"<rid>"}
```

若状态为 needs_input，从最新回复的 options 中选一项，向 `/runs/{rid}/resume` 回传对应 revision。下例的版本号为示意值。

```json
{"revision":2,"choice":"<服务端返回的某一选项>"}
```

表格分析另用 `multipart/form-data`。`file` 为文件，`op=adaptive`，`options` 是 JSON 字符串。列序号从 0 开始，负一表示未选。显式配置前核对 profile 返回的列顺序。完整字段见附录 E。

### 10.3 双栏工作台与证据定位

```mermaid
flowchart LR
 L[左栏会话与事件] --> T[当前 turn]
 T --> C[右栏图表与明细]
 T --> E[行事实与 SQL]
 T --> D[当前结果和 baseline 的差异]
 C --> R[ReportView]
 E --> R
 D --> R
 R --> S[保存视图]
```

reporting.thread 从结果中投影结论，减轻历史列表读取负担。ReportView 用 turn 绑定当前结果，用 baseline 引用对照轮次。chart 可选瀑布图、柱状图、折线图、留存矩阵或空值。panel 区分图表、明细、结果对比、核验与 SQL、执行过程。offset 按 500 行对齐，comparison_offset 按 50 行对齐，row 和 baseline_evidence 确定核验位置与来源。保存视图记录展示状态。导出则另建任务生成文件。

### 10.4 错误契约与下载

|HTTP|来源|调用方处理|
|---|---|---|
|401 / 403|protect 返回 message|重新打开工作台或核对 Host、Origin、Cookie 与 CSRF|
|404|未列入静态资源白名单等|核对路径|
|409|STALE_REVISION，retryable=true|刷新最新状态，若幂等键冲突则核对原始载荷|
|410|RESULT_GONE|记录不存在或已失效，检查标识和文件|
|422|INVALID_SCOPE 或框架请求校验 detail|分别解析 message 与 detail，修正字段|
|503|托管问数缺少密钥|检查服务环境，不将密钥写进请求|

已受理的 worker 失败通常在 GET run 的 status、error 与事件 category 中体现。`Export` 仅接受成功的 ask、train、score。train 与 score 仅允许 xlsx，所有 xlsx 要 confirmed。ask 还支持 csv、html。`/ml/decisions/{rid}/export` 为独立入口。

## 11. 数据模型、事务与清理

```mermaid
erDiagram
 da_dataset ||--o{ da_line : contains
 da_dataset ||--o{ da_session : anchors
 da_dataset ||--o{ knowledge_v04 : scopes
 da_session o|--o{ da_run : groups
 da_run ||--o{ da_event : emits
 da_run ||--o| da_result : produces
 da_run ||--o| da_ml_private : protects
 da_session ||--o{ da_report : groups
```

图为逻辑关联，物理列和主键见附录 F，不能据图推定数据库具有级联外键。

- `store.meta` 在启动时创建缺失表。SQLite 使用 WAL 和忙等待设置。分析只读控制按方言实现，包含 SQLite 进度限制、PostgreSQL 只读及语句时间限制等。自定义 SQL 快照另走第 6 章。
- 明细以版本、工作表、行位置标识。`da_day_country`、`da_product`、`da_buyer`、`da_order` 覆盖市场日期、商品日期、客户日期和订单查找。事件按 rid、seq 定位。成员按 cid、customer 定位。
- 运行记录可包含父轮、幂等指纹和租约。结果采用结构化载荷及校验信息。`da_ml_plan` 用于规划确认，`da_ml_private` 分离私有决策结果。存储分表本身无法提供用户授权。
- `DELETE /sessions/{sid}` 对活跃或待澄清任务有冲突保护。关联成员、事件、结果、运行、计划、私有记录、报告和会话在数据库侧清理，检查点与导出文件另行处理。删除会话不能推导出源数据版本、所有上传原件和外部备份已被擦除。
- 未发现上述主路径使用独立 Redis、对象存储或向量数据库。跨进程依赖一致的数据库地址和共享文件目录。

## 12. 核心交互时序

以下使用逻辑参与者。同进程内的函数调用也画成消息，以明确谁负责判断和谁持有状态。


### F01 启动与会话保护

对应实现见 run.py、api.create_app、protect。

```mermaid
sequenceDiagram
    启动器->>API: create_app 加载配置
    API->>业务库: Store 初始化表
    API->>Worker: embedded 时启动消费线程
    浏览器->>API: GET /
    API-->>浏览器: Set-Cookie 与工作台
    浏览器->>API: GET bootstrap 携带 Cookie
    API-->>浏览器: csrf、模式、可用指标
```

### F02 交易文件导入与发布

对应实现见 api.py、ingest.py。

```mermaid
sequenceDiagram
    用户->>API: 预览文件并确认字段映射
    用户->>API: POST imports
    API->>文件区: 以生成的名称保存
    API->>队列: 登记 import
    Worker->>队列: 领取并读取文件引用
    Worker->>文件区: 读取交易文件
    Worker->>业务库: 导入版本并记录 import_id
    用户->>API: 读取版本检查结果
    用户->>API: publish 提交 source_hash
    API->>业务库: 校验并发布
    API-->>用户: version_id
```

### F03 自然语言经营问数

对应实现见 api.ask、worker.process、agent.analyze。

```mermaid
sequenceDiagram
    浏览器->>API: POST runs
    API->>业务库: 校验会话和父轮，写 queued
    API-->>浏览器: 202 与运行标识
    Worker->>业务库: claim 获取租约
    Worker->>Agent: analyze
    Agent->>业务库: 读取版本、知识和历史
    Agent->>Agent: 按模式执行，绑定事实
    Agent-->>Worker: status、reply、data
    Worker->>业务库: 有效租约下提交结果和事件
    浏览器->>API: 获取结果与引用
```

### F04 自主动作循环

对应实现见 autonomous.investigate。

```mermaid
sequenceDiagram
    Worker->>调查器: 初始化上下文和可用工具
    loop 尚未完成且有可用动作
    调查器->>模型: fit 后提交消息和工具定义
    模型-->>调查器: 一个工具调用
    调查器->>调查器: 校验名称、参数、引用和缓存
    alt 普通分析
    调查器->>工具: 执行受限计算
    工具-->>调查器: 结构化观察
    调查器->>调查器: 配对 ToolMessage 并保存进度
    else Finish
    调查器->>调查器: 核对主结果和支持证据
    end
    end
    调查器-->>Worker: 返回调查状态
```

### F05 多轮分支与集合继承

对应实现见 context.ancestors、validate_cohort。

```mermaid
sequenceDiagram
    用户->>API: 提交父轮 ID 与新问题
    API->>业务库: 校验当前会话归属
    Agent->>业务库: 沿父链读取历史
    Agent->>Agent: 合并新范围，检查集合摘要
    alt 口径冲突
    Agent-->>Worker: needs_input
    else 可继承
    Agent->>工具: 按原集合重算或排除
    工具-->>Agent: 新结果
    Agent-->>Worker: 新范围和 state_delta
    end
```

### F06 SQL 自纠错

对应实现见 sql_lab.py、autonomous.py。

```mermaid
sequenceDiagram
    模型->>调查器: RunSQL 提交语句与范围
    调查器->>沙箱: 解析并尝试查询
    沙箱-->>调查器: 可修复的列名错误
    调查器->>模型: 反馈结构，仅允许 RunSQL
    模型->>调查器: 新语句及原范围
    alt 改范围或重复失败语句
    调查器-->>Worker: 停止
    else 合法修复
    调查器->>沙箱: 重新校验并执行
    沙箱-->>调查器: 结果或最终错误
    调查器->>调查器: 按适用口径核对或终止
    end
```

### F07 版本知识检索

对应实现见 memory.resolve、rank。

```mermaid
sequenceDiagram
    Agent->>知识模块: 版本及原始问题
    知识模块->>业务库: 读取有效条目
    知识模块->>知识模块: 最长定义匹配与案例评分
    知识模块-->>Agent: 归一化问题与最多三条匹配
    Agent->>规划器: 传入审核示例与问题
    规划器->>分析工具: 请求本轮计算证据
```

### F08 人工澄清与恢复

对应实现见 worker.transition、checkpoint.py。

```mermaid
sequenceDiagram
    Agent-->>Worker: needs_input、field、options
    Worker->>业务库: 保存回复与新 revision
    浏览器->>API: 读取选项并提交 resume
    API->>业务库: 检查状态、revision 和选项
    alt 已变化
    API-->>浏览器: 409 刷新
    else 有效
    API->>业务库: 更新 answers，清空回复并排队
    Worker->>业务库: 重新领取同一 ID
    Worker->>Agent: 携带答案继续，检查可用断点
    end
```

### F09 陌生表格分析

对应实现见 tables.explore、table_agent.plan。

```mermaid
sequenceDiagram
    浏览器->>API: POST tables 执行 profile
    API-->>浏览器: 字段目录
    opt 单维自然语言计划
    浏览器->>API: POST tables/plan
    API->>规划器: 本地解析或经授权调用托管模型
    规划器-->>API: 结构化 Plan
    API-->>浏览器: 经字段校验的计划
    end
    浏览器->>API: 文件及 adaptive 选项
    API->>自适应图: route 选择任务
    自适应图-->>API: 报告与 trace
    API-->>浏览器: 同一 HTTP 请求返回
```

### F10 特征工程和模型竞争

对应实现见 adaptive.py、competition.py、rank_stack.py。

```mermaid
sequenceDiagram
    自适应图->>切分器: 按时间、实体或记录划分
    切分器-->>自适应图: 训练、验证、测试索引
    自适应图->>特征器: 训练分区确定特征
    特征器-->>自适应图: 矩阵、派生项和跳过项
    自适应图->>竞争器: 训练基础候选
    opt 启用扩展
    竞争器->>扩展模块: 折内重建与排序或堆叠
    扩展模块-->>竞争器: 有效候选与跳过原因
    end
    竞争器-->>自适应图: 验证集选择结果
    自适应图->>自适应图: 留出测试复核
```

### F11 约束决策与帕累托前沿

对应实现见 decision.py、frontier.py。

```mermaid
sequenceDiagram
    竞争器->>校准器: 传入折外标签与分数
    校准器-->>竞争器: 有效映射
    竞争器->>前沿: 验证标签与候选分数
    前沿->>前沿: 计算各触达前缀的最大命中
    前沿->>前沿: 按召回容忍度选净值最高点
    前沿-->>竞争器: 锁定方案和触达比例
    竞争器->>分配器: 按测试规模换算名额
    分配器-->>竞争器: 测试掩码与复核依据
```

### F12 事件流、断线与追赶

对应实现见 api.stream、src/frontend/src/app.js。

```mermaid
sequenceDiagram
    浏览器->>API: GET events 携带 Last-Event-ID
    loop 等待输入或终态之前
    Worker->>业务库: 追加事件
    API->>业务库: 查询 seq 大于游标的事件
    API-->>浏览器: id、event、data 或保活
    end
    API-->>浏览器: settled
    浏览器->>API: GET runs/{rid}
    API-->>浏览器: 最新状态与回复
```

### F13 报告保存、证据与导出

对应实现见 reporting.py、api.export、download。

```mermaid
sequenceDiagram
    浏览器->>API: 读取 rows、claims 和 comparison
    浏览器->>API: POST reports 保存报告
    API->>业务库: 写入报告
    浏览器->>API: POST exports 提交原结果 ID
    API->>业务库: 检查状态、格式与确认并建单
    Worker->>文件区: 生成导出文件
    Worker->>业务库: 提交导出状态
    浏览器->>API: GET files/{导出任务ID}
    API->>文件区: 校验文件存在
    API-->>浏览器: 文件响应
```

### F14 中断与重试

对应实现见 worker.claim、api.retry、checkpoint.py。

```mermaid
sequenceDiagram
    Worker->>业务库: 扫描过期租约并标记 interrupted
    浏览器->>API: POST retry
    alt decision
    API-->>浏览器: 409 重新规划预算
    else 可重试状态
    API->>业务库: 新建携带 retry_of 的运行
    API-->>浏览器: 新运行 ID
    Worker->>业务库: 领取新任务
    Worker->>检查点: 对适用调查比对恢复签名
    检查点-->>Worker: 可恢复数据或无匹配
    Worker->>业务库: 新租约下提交
    end
```


## 13. 安全、权限与数据流向现状

|边界|代码可见控制|适用范围|
|---|---|---|
|浏览器到 API|Host 限 127.0.0.1、localhost、testserver，Origin 的 netloc 须与 Host 匹配，拒绝 cross-site|检查请求头，未见独立账号登录或租户授权|
|API 会话|应用实例生成两份随机值，Cookie 加 CSRF，响应设置 no-store、DENY、nosniff 和 no-referrer|浏览器访问凭据与分析 session_id 含义不同|
|模型出站|问数检查 allow_hosted、密钥、客户号相关词、@、连续至少五位数字、sk- 等|检查问题文本，不保证历史和工具结果中所有信息均已去标识|
|表格规划|排除特定角色、敏感模式检查，系统提示要求把字段名当数据，JSON 计划再校验|对单维聚合规划有效，不能视为全局提示注入检测器|
|执行工具|注册表、Pydantic、受限 SQL、引用和范围核验|未发现模型任意 shell 执行入口或独立内容审核服务|
|本地持久化|源文件、数据库、导出、恢复文件分别存放，导出校验结果状态和确认|材料未证明文件加密、备份保留期限、分租户密钥或外发审计|

**外发清单**　托管问数初始消息可能含问题、审核示例、历史卡片、澄清答案、可用日期范围、父轮部分口径与实验标识，后续还会附带工具观察。托管表格规划传递问题及过滤后的字段目录。数据是否获准传给指定服务、供应商留存策略和适用合规制度待确认。本次编写过程未发起真实模型评测。

## 14. 部署、配置、观测与评测

### 14.1 本机运行拓扑

```mermaid
flowchart TB
 U[本机浏览器] -->|127.0.0.1 端口 8765| A[FastAPI]
 A --> D[(默认 SQLite)]
 A --> X[交互任务线程]
 A --> B[批处理线程]
 X --> D
 B --> D
 X --> V[本地工作目录]
 B --> V
```

在项目根目录启动 `start.cmd` 或运行 `.venv/Scripts/python.exe run.py`。默认使用根目录 config.ini 和 .datapilot 工作目录。依赖见 [requirements.lock](../../requirements.lock) 和 [package-lock.json](../../package-lock.json)。

### 14.2 运行诊断

|现象|先查|进一步定位|
|---|---|---|
|工作台不可用|/health/live 与静态资源|live 只确认进程响应，检查 Vue 资源及访问来源|
|服务已启动但任务一直 queued|/health/ready 的数据库、目录可写与模型可用字段|ready 执行 SELECT 1，不能证明各通道有消费者|
|运行长时间无变化|rid 对应 status、expires、最新 seq|确认 worker 心跳、数据库阻塞及是否等待澄清|
|断线后重复显示|客户端最后消费的 seq|按 rid 与 seq 去重，settled 后读取状态|
|重试没有恢复原调查|retry_of、模型、父轮、版本和检查点目录|确认签名匹配与工作目录可读|
|导出已成功却下载失败|下载所用的任务 ID、回复格式、exports 文件|检查导出目录与清理记录|

`worker.process` 记录运行 ID、异常类别和耗时。正常耗时日志级别为 INFO，默认 WARNING 时可能不可见。`run.py` 关闭 Uvicorn 访问日志。trace_id 当前等于 run_id。可从运行事件和工具轨迹重建应用过程，未发现完整的分布式追踪、告警规则和线上 SLO 记录。

### 14.3 成本、评测与版本

`autonomous.py` 读取调用次数及供应商返回的输入、输出 token 元数据。上下文预算、轮次限制、超时和并发分别限制不同资源。若供应商不返回用量，无法仅凭本地估计得出实际费用。未发现完整价格表、用户级 RPM、日配额、按费用熔断或灰度分流。`evaluation/eda_ab` 下的离线对照不能证明线上存在 A/B 分桶。

模型标识来自配置，提示与工具协议随源文件演进。真实服务的模型快照、CI/CD 触发条件、部署回滚、水平扩容效果、备份与恢复演练均待确认。附录 I 记录本次实际执行的测试范围。

## 15. 风险与改进建议

以下为评审建议，优先级按影响范围划分，均不代表已实现或已发生事故。

|优先级|依据与风险|建议改造|验收证据|
|---|---|---|---|
|P0 多用户部署前|实例共享浏览器令牌，session_id 不能证明资源所有权|增加身份、资源归属和统一授权，对任务、历史、文件和知识逐项校验|两个不同用户互访结果、事件、下载全部被拒|
|P0 托管处理真实数据前|文本模式与字段过滤难以覆盖自由文本、示例和工具观察|建立逐字段外发白名单、脱敏与明确授权记录|合成敏感数据覆盖首轮、历史、工具和恢复路径，核对实际出站载荷|
|P0 业务决策前|启发式特征过滤无法证明预测时点可用性，模拟净值依赖成本假设|登记特征可用时间、目标窗口和正类，冻结独立时间外测试|给出跨期召回、触达、净值及成本敏感性，单列干预增量证据|
|P1 计算隔离|通用深度分析直接占用请求执行资源|对大表和嵌套折外计算引入有界任务、取消与进度|并发压测记录排队、P95、峰值内存和取消后资源释放|
|P1 多实例|实例令牌、共享文件、数据库租约存在不同失效边界|验证跨实例会话、共享检查点与导出原子提交|切换 API 实例、终止 worker 后复测，旧租约不能覆盖新结果|
|P1 恢复与治理|库表创建、文件清理和备份的生命周期不同|引入模式迁移、保留期限、数据库与文件一致性备份|空环境恢复并核对历史、证据、集合和文件摘要|
|P1 可观测性|日志和应用轨迹无法直接给出全局成本和服务等级|聚合排队、执行、修复、模型耗时、费用和失败类别|按版本和任务定位一次失败，核对供应商账单|
|P2 策略演进|工具和提示变化可能影响决策路径|保存提示版本、工具 schema 摘要、模型快照、固定评测集|同题回放对比工具正确率、核验通过率、耗时和费用|

---

## 附录 A · 源码职责与证据定位

以下链接以项目根目录为基准。行号和摘要对应编写时的文件，代码变化后优先搜索函数名。摘要取 SHA-256 前 12 位，便于判断文件是否发生变化。


| 源文件 | 入口或主要定义 | 摘要 |
| --- | --- | --- |
| [run.py](../../run.py) | main L11 | cdfb34a7db10 |
| [src/backend/__init__.py](../../src/backend/__init__.py) | 包初始化或常量 | 7ec43336eb2e |
| [src/backend/modeling/adaptive.py](../../src/backend/modeling/adaptive.py) | AutoOptions L30、State L46、Insufficient L50、require L54、route L59、partition L136、engineer L165、preprocessor L265、importance L281、supervise L296、cluster L491、run L556 | 1c4c8350779c |
| [src/backend/agents/agent.py](../../src/backend/agents/agent.py) | check L14、verify L19、State L125、analyze L139、conclusion L344 | 361688449ea9 |
| [src/backend/analysis/analytics.py](../../src/backend/analysis/analytics.py) | fmt L16、pct L24、metrics L28、serialize L41、guard L45、Query L59、display L162、attribution L207、decompose L220、diagnose L245、retention L300 | 8950a3b6353e |
| [src/backend/api.py](../../src/backend/api.py) | Body L35、Version L39、EnsemblePlan L43、Ask L47、Choice L55、Confirm L60、Score L64、Export L70、create_app L79 | e87212fc64fb |
| [src/backend/agents/autonomous.py](../../src/backend/agents/autonomous.py) | Action L31、Measure L35、CohortMeasure L39、Breakdown L47、Contributors L53、Recall L61、SchemaLink L69、Scope L75、RunSQL L85、AskUser L92、Unsupported L99、Review L105、Finish L122、llm L154、preview L167、Investigation L187、Loop L547、investigate L553 | 33fec349f933 |
| [src/backend/datasets/blend.py](../../src/backend/datasets/blend.py) | Measure L19、Join L25、Recipe L36、keys L46、aggregate L51、blend L86、catalog L191、prepare L202 | 8e1cf87ea20c |
| [src/backend/modeling/business.py](../../src/backend/modeling/business.py) | histories L10、proposals L46 | e9283bc7af34 |
| [src/backend/agents/checkpoint.py](../../src/backend/agents/checkpoint.py) | path_for L12、discard L16、signature L20、freeze L33、restore L48、session L69 | 00e3bceb2b3a |
| [src/backend/modeling/competition.py](../../src/backend/modeling/competition.py) | folds L20、estimator L48、Predictor L104、compete L138 | 0afd65620fee |
| [src/backend/config.py](../../src/backend/config.py) | api_key L11、Settings L25 | 2ccc22d3ecc5 |
| [src/backend/agents/context.py](../../src/backend/agents/context.py) | encode L28、cost L32、card L37、ancestors L52、validate_cohort L74、changes L120、pack L135、fit L163 | 63cfd4e0fcb4 |
| [src/backend/modeling/decision.py](../../src/backend/modeling/decision.py) | capacity L14、choose L18、utility L27、fit_threshold L35、value L55、summary L68、Policy L87、finish L98 | 919132c40f00 |
| [src/backend/analysis/discovery.py](../../src/backend/analysis/discovery.py) | Options L16、suggest L55、prepare L94、partition L126、features L160、splits L224、evaluate L234、ranked L259、combinations L272、Flow L296、discover L300 | 3c652cb43385 |
| [src/backend/reports/export.py](../../src/backend/reports/export.py) | safe L10、public_rows L16、generate L24 | 75c5fe5a18df |
| [src/backend/analysis/facts.py](../../src/backend/analysis/facts.py) | recalculate L34、cell_facts L92、sentences L205、audit L213、repair L236、bind L249、validate L273 | fcd90a9878bf |
| [src/backend/modeling/frontier.py](../../src/backend/modeling/frontier.py) | diagnostics L10、calibrators L23、ranking L36、pareto L40、allocate L72、optimize L81 | dc045b83f29f |
| [src/backend/analysis/grain.py](../../src/backend/analysis/grain.py) | Shape L10、validate_grain L16 | 2d7656010319 |
| [src/backend/datasets/ingest.py](../../src/backend/datasets/ingest.py) | read_csv L42、string L62、preview_headers L71、columns L104、parse L123、inspect_file L165、ingest L178、read_book L229、publish L424 | 6bb182992f96 |
| [src/backend/analysis/insights.py](../../src/backend/analysis/insights.py) | Research L17、CompareModels L28、experiment L38、compare_rows L57、series L91、pair_stats L110、paired L135、research L153、run L222 | ea4b73e0168c |
| [src/backend/agents/memory.py](../../src/backend/agents/memory.py) | Entry L17、entries L24、register L36、tokens L81、rank L86、resolve L145 | 0828eeac6c0e |
| [src/backend/ml/__init__.py](../../src/backend/ml/__init__.py) | read_history L15、outcomes L33、profile L60、snapshot L106、save L144 | 154f9f17e67a |
| [src/backend/ml/__main__.py](../../src/backend/ml/__main__.py) | main L11 | 5d2c2f46b913 |
| [src/backend/ml/audit.py](../../src/backend/ml/audit.py) | audit L9 | 0b91d891b201 |
| [src/backend/ml/budget.py](../../src/backend/ml/budget.py) | allocate L10、strategies L84、metrics L108、compare L125、choose L137 | fba5c363e348 |
| [src/backend/ml/catalog.py](../../src/backend/ml/catalog.py) | FeatureSpec L7、describe L73 | e953de6d8cdf |
| [src/backend/ml/decision_tools.py](../../src/backend/ml/decision_tools.py) | review L17、predict L87、optimize L126、explore L163 | 35ba6b7e9834 |
| [src/backend/ml/decisions.py](../../src/backend/ml/decisions.py) | Input L22、Plan L27、Ref L42、Approval L46、Export L50、own L56、artifact L63、parse L73、draft L144、checked L248、execute L265、persist L324、router L336 | 7b89150f3526 |
| [src/backend/ml/diagnostics.py](../../src/backend/ml/diagnostics.py) | explain L19、summarize L52、diagnostics L98 | 737b283e8ec7 |
| [src/backend/ml/ensemble.py](../../src/backend/ml/ensemble.py) | aligned L15、roll L29、blend L98 | 425efcd43799 |
| [src/backend/ml/recipes.py](../../src/backend/ml/recipes.py) | bg L11、compute L49 | fa54ab247a19 |
| [src/backend/ml/training.py](../../src/backend/ml/training.py) | calendar L22、summarize_window L36、train L58 | de123ebd7dee |
| [src/backend/agents/planning.py](../../src/backend/agents/planning.py) | Delta L47、Clarify L68、month_start L74、month_end L79、parse_dates L83、local_delta L130、model_delta L230、plan L282 | acef4bb70eb1 |
| [src/backend/modeling/rank_stack.py](../../src/backend/modeling/rank_stack.py) | RankModel L25、matrix L79、Stack L89、extend L99 | 36da81b067ea |
| [src/backend/reports/reporting.py](../../src/backend/reports/reporting.py) | ReportView L17、thread L31、check_turn L100、differences L110、router L155 | 6016e17ba615 |
| [src/backend/modeling/repurchase.py](../../src/backend/modeling/repurchase.py) | transactions L43、features L54、labels L87、fit_pipeline L97、rank L130、metrics L142、file_hash L162、schedule L167、evaluate L182、forecast L325、budget L345 | cfda03dcdfdf |
| [src/backend/analysis/sql_lab.py](../../src/backend/analysis/sql_lab.py) | Rejected L49、Repairable L53、link L57、snapshot L84、validate L156、summary_fields L234、authorize L252、execute L315 | bac6ed23adde |
| [src/backend/store.py](../../src/backend/store.py) | uid L31、digest L35、pk L41、Store L145 | 6bbc9546a8c1 |
| [src/backend/agents/table_agent.py](../../src/backend/agents/table_agent.py) | FieldInfo L16、Question L21、Plan L27、local L51、hosted_plan L111、plan L140、query L157 | a30bb5ce4db8 |
| [src/backend/datasets/tables.py](../../src/backend/datasets/tables.py) | rows L21、frame L36、numeric L64、dates L69、describe L73、analyze L114、explore L121 | b6d392d047dd |
| [src/backend/uci.py](../../src/backend/uci.py) | install L20 | d5efc850411f |
| [src/backend/worker.py](../../src/backend/worker.py) | Stopped L16、Conflict L20、event L24、create L33、transition L69、claim L104、process L154、work L302、start L314 | beea490bc065 |
| [src/backend/workspace.py](../../src/backend/workspace.py) | history L21、monthly_totals L51、values L69、overview L78、router L128 | 734bff4864da |

## 附录 B · 13 个原生工具与输入契约


来自 autonomous.TOOLS 及各类的 JSON Schema。必填性按字段定义读取。跨字段条件与引用校验由执行代码进一步约束。


### Measure · src.backend.agents.autonomous L35


查询标准指标、排名或全店留存。comparison 为 mom 环比、yoy 同比、off 关闭。diagnose 只计算两期净额分解。cohort=exclude 配 limit 且无既有名单时排除基期销售额前 N 家。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| metrics | 数组 net_sales / gross_sales / cancel_amount / aov / orders / customers / units 或 null | 默认 null | — |
| dimension | period / country / customer / sku / month / week / day / invoice 或 null | 默认 null | — |
| start | string 或 null | 默认 null | — |
| end | string 或 null | 默认 null | — |
| country | string 或 null | 默认 null | — |
| exclude_country | string 或 null | 默认 null | — |
| whole_order | boolean 或 null | 默认 null | — |
| sku | string 或 null | 默认 null | — |
| customer | string 或 null | 默认 null | — |
| limit | integer 或 null | 默认 null | — |
| comparison | mom / yoy / off 或 null | 默认 null | — |
| operation | query / diagnose / retention 或 null | 默认 null | — |
| cohort | clear / same / exclude / top 或 null | 默认 null | — |
| clarify | metric / date / unsupported 或 null | 默认 null | — |

### CohortMeasure · src.backend.agents.autonomous L39


固定本轮客户排名结果中的名单，按原范围重新统计或排除这组客户。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| ref | integer | 必填 | minimum=1 |
| exclude | boolean | 默认 false | — |
| dimension | period / month / week / day / country / sku | 默认 "period" | — |

### Breakdown · src.backend.agents.autonomous L47


对已查询的两期净销售汇总，分解销售、取消、订单量和客单价影响。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| ref | integer | 必填 | minimum=1 |

### Contributors · src.backend.agents.autonomous L53


找出两期汇总中按绝对变化排序的前三项贡献，核对其余项与总额。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| ref | integer | 必填 | minimum=1 |
| dimension | sku / country / buyer_type | 必填 | — |
| metric | gross_sales / cancel_amount / orders | 必填 | — |

### SchemaLink · src.backend.agents.autonomous L69


按业务词、表名或字段名检索可用视图、粒度和关联键。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| terms | string | 必填 | maxLength=300，minLength=1 |

### Recall · src.backend.agents.autonomous L61


按历史编号读取本分支限定行的脱敏指标，不能跨分支。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| history_ref | integer | 必填 | minimum=1 |
| offset | integer | 默认 0 | minimum=0 |
| limit | integer | 默认 4 | maximum=4，minimum=1 |

### RunSQL · src.backend.agents.autonomous L85


在受限分析视图上执行一条只读聚合 SQL。错误时保持范围不变并根据反馈修正一次。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| sql | string | 必填 | maxLength=6000，minLength=1 |
| scope | Scope | 可选 | — |

### Research · src.backend.analysis.insights L17


对指定日期和市场执行分析。trend 趋势和同星期异常，segments 按订单数分群，basket 商品配对，paired 对相邻等长期间的客户净额做配对重采样。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| method | trend / segments / basket / paired | 必填 | — |
| start | string | 必填 | — |
| end | string | 必填 | — |
| country | string 或 null | 默认 null | — |
| minimum | integer | 默认 3 | maximum=10000，minimum=2 |

### CompareModels · src.backend.analysis.insights L28


比较全店历史复购回测，L1 逻辑回归、X1 XGBoost、G1 LightGBM。预算变更只需给 budget。不得用于子集或未来预测。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| window | string 或 null | 默认 null | — |
| model | X1 / G1 / L1 或 null | 默认 null | — |
| compare | X1 / G1 / L1 或 null | 默认 null | — |
| budget | 10 / 20 / 30 或 null | 默认 null | — |

### Review · src.backend.agents.autonomous L105


登记可核查的调查目标或依据，禁止填写推理过程和身份信息。每个已检验判断必须引用本轮结果。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| topic | 变化前提 / 销售与退款 / 市场贡献 / 商品贡献 / 客群变化 / 趋势异常 / 复购策略 / 数据覆盖 | 必填 | — |
| state | 待查 / 支持 / 反驳 / 证据不足 | 必填 | — |
| refs | 数组 integer | 可选 | maxItems=4 |

### AskUser · src.backend.agents.autonomous L92


关键口径缺失时提出简短问题和备选项。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| question | string | 必填 | maxLength=120，minLength=1 |
| options | 数组 string | 必填 | maxItems=5，minItems=2 |

### Unsupported · src.backend.agents.autonomous L99


交易数据不足以回答时停止。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| missing | string | 必填 | maxLength=100，minLength=1 |

### Finish · src.backend.agents.autonomous L122


选择作为最终报告的一个已成功结果，列出需要同时展示的补充结果编号。


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| ref | integer | 必填 | minimum=1 |
| supporting | 数组 integer | 可选 | maxItems=5 |
| draft | string 或 null | 默认 null | — |

### 嵌套类型 Scope


| 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- |
| start | string 或 null | 默认 null | — |
| end | string 或 null | 默认 null | — |
| country | string 或 null | 默认 null | — |
| sku | string 或 null | 默认 null | — |
| cohort | same / exclude / clear 或 null | 默认 null | — |

## 附录 C · Prompt 与反馈协议

|位置|输入|输出约束|
|---|---|---|
|autonomous.PROMPT|固定角色、指标口径与时间约定|单个工具动作，避免披露隐式推理|
|investigate 初始 HumanMessage|问题、reviewed_examples、history、answers、first、last、parent、experiment、saved、filtered|上下文按预算裁剪|
|decide 与 act|调用 ID、结构化参数、剩余预算、上次错误|返回配对工具观察或格式反馈|
|待修复 SQL|原范围、错误、可用结构|下一动作必须为 RunSQL|
|Finish|ref、supporting、可选 draft|按证据验证首行事实|
|table_agent.hosted_plan|字段目录和问题|单维度 JSON 计划，无法表达时拒绝|

## 附录 D · 图节点与状态字段

|图|状态字段|写入和消费|
|---|---|---|
|agent.State|parent、plan、clarify|resolve 与 plan 写入。存在 clarify 则从 plan 提前结束|
|agent.State|groups、rows、source、selected|执行与下钻共享的查询数据、来源和选择|
|agent.State|next_tool、diagnosis|observe 决定是否执行 drill，drill 返回 observe|
|agent.State|usage、result|记录执行统计和核验结果|
|autonomous|round、done、bundle|decide 与 act 交替，配合 Investigation 保存和恢复|
|adaptive.State|stage|plan 与 build 决定下一节点，实际矩阵和报告由本次调用闭包持有|

## 附录 E · HTTP 接口清单与请求字段

使用临时 SQLite、demo 模式和 embedded=False 构造应用并读取 OpenAPI。这里记录注册的请求方法，未逐一执行接口。状态列仅列 OpenAPI 声明，运行时中间件和异常处理见第 10 章。星号表示必填。


| 方法 | 路径 | 参数位置与名称 | Body 类型 | 声明状态 |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/ml/plans` | — | application/json Plan | 200, 422 |
| POST | `/api/v1/ml/plans/{pid}/confirm` | path pid* | application/json Approval | 200, 422 |
| POST | `/api/v1/ml/plans/{pid}/runs` | path pid* | application/json Ref | 202, 422 |
| GET | `/api/v1/ml/decisions` | query session_id* | — | 200, 422 |
| GET | `/api/v1/ml/decisions/{rid}` | path rid*, query session_id* | — | 200, 422 |
| POST | `/api/v1/ml/decisions/{rid}/export` | path rid* | application/json src__backend__ml__decisions__Export | 200, 422 |
| GET | `/api/v1/imports/{version}/overview` | path version*, query months | — | 200, 422 |
| GET | `/api/v1/sessions` | — | — | 200 |
| POST | `/api/v1/sessions` | — | application/json Version | 201, 422 |
| POST | `/api/v1/tables/blend` | — | multipart/form-data Body_prepare_api_v1_tables_blend_post | 200, 422 |
| POST | `/api/v1/tables/plan` | — | application/json Question | 200, 422 |
| POST | `/api/v1/tables` | — | multipart/form-data Body_explore_api_v1_tables_post | 200, 422 |
| GET | `/api/v1/library/{v}` | path v* | — | 200, 422 |
| POST | `/api/v1/library/{v}` | path v* | application/json Entry | 200, 422 |
| DELETE | `/api/v1/library/{v}/{ref}` | path v*, path ref* | — | 200, 422 |
| GET | `/api/v1/results/{rid}/comparison` | path rid*, query baseline*, query cursor | — | 200, 422 |
| GET | `/api/v1/reports` | query version_id* | — | 200, 422 |
| POST | `/api/v1/reports` | — | application/json ReportView | 201, 422 |
| DELETE | `/api/v1/reports/{ident}` | path ident* | — | 200, 422 |
| GET | `/` | — | — | 200 |
| GET | `/assets/{file}` | path file* | — | 200, 422 |
| GET | `/health/live` | — | — | 200 |
| GET | `/health/ready` | — | — | 200 |
| GET | `/api/v1/bootstrap` | — | — | 200 |
| POST | `/api/v1/imports/preview` | — | multipart/form-data Body_preview_upload_api_v1_imports_preview_post | 200, 422 |
| GET | `/api/v1/imports` | — | — | 200 |
| POST | `/api/v1/imports` | — | multipart/form-data Body_upload_api_v1_imports_post | 202, 422 |
| GET | `/api/v1/imports/{v}` | path v* | — | 200, 422 |
| POST | `/api/v1/imports/{v}/publish` | path v* | application/json Confirm | 201, 422 |
| GET | `/api/v1/sessions/{sid}/turns` | path sid* | — | 200, 422 |
| DELETE | `/api/v1/sessions/{sid}` | path sid*, query confirm | — | 200, 422 |
| POST | `/api/v1/runs` | header idempotency-key | application/json Ask | 202, 422 |
| GET | `/api/v1/runs/{rid}` | path rid* | — | 200, 422 |
| POST | `/api/v1/runs/{rid}/cancel` | path rid* | — | 200, 422 |
| POST | `/api/v1/runs/{rid}/resume` | path rid* | application/json Choice | 202, 422 |
| POST | `/api/v1/runs/{rid}/retry` | path rid* | — | 202, 422 |
| GET | `/api/v1/runs/{rid}/events` | path rid*, header last-event-id | — | 200, 422 |
| GET | `/api/v1/results/{rid}/rows` | path rid*, query cursor, query limit | — | 200, 422 |
| GET | `/api/v1/claims/{rid}` | path rid*, query row | — | 200, 422 |
| GET | `/api/v1/results/{rid}/members` | path rid*, query origin, query offset, query reveal | — | 200, 422 |
| GET | `/api/v1/results/{rid}/customers/{customer}` | path rid*, path customer* | — | 200, 422 |
| POST | `/api/v1/experiments` | header idempotency-key | application/json Version | 202, 422 |
| GET | `/api/v1/experiments` | query version_id* | — | 200, 422 |
| GET | `/api/v1/experiments/{rid}/diagnostics` | path rid*, query version_id*, query window* | — | 200, 422 |
| POST | `/api/v1/ml/ensemble` | header idempotency-key* | application/json EnsemblePlan | 202, 422 |
| GET | `/api/v1/ml/ensemble` | query version_id* | — | 200, 422 |
| GET | `/api/v1/ml/ensemble/{rid}` | path rid*, query version_id* | — | 200, 422 |
| GET | `/api/v1/ml/latest` | query version_id* | — | 200, 422 |
| GET | `/api/v1/experiments/{rid}` | path rid* | — | 200, 422 |
| POST | `/api/v1/scores` | — | application/json Score | 202, 422 |
| GET | `/api/v1/scores/{rid}/budget` | path rid*, query b, query model, query window, query compare, query reveal | — | 200, 422 |
| POST | `/api/v1/exports` | — | application/json src__backend__api__Export | 202, 422 |
| GET | `/api/v1/files/{rid}` | path rid* | — | 200, 422 |

### 请求体与表格内嵌 JSON


Body_ 前缀为框架生成的表单模型。AutoOptions、Options 和 Recipe 来自应用源类，用于表单内的序列化参数。


| 类型 | 字段 | 类型或枚举 | 要求 | 约束 |
| --- | --- | --- | --- | --- |
| Approval | session_id | string | 必填 | maxLength=64，minLength=1 |
| Approval | plan_hash | string | 必填 | — |
| Approval | confirmed | True | 必填 | — |
| Ask | analysis | Research 或 CompareModels 或 null | 可选 | — |
| Ask | session_id | string | 必填 | — |
| Ask | parent_turn_id | string 或 null | 可选 | — |
| Ask | question | string | 必填 | maxLength=1500，minLength=1 |
| Ask | allow_hosted | boolean | 默认 false | — |
| AutoOptions | roles | 数组 标识 / 类别 / 数值 / 金额 / 忽略 / 空列 / 时间 | 必填 | maxItems=128 |
| AutoOptions | target | integer | 默认 -1 | minimum=-1 |
| AutoOptions | positive | string | 默认 "" | maxLength=256 |
| AutoOptions | time | integer | 默认 -1 | minimum=-1 |
| AutoOptions | entity | integer | 默认 -1 | minimum=-1 |
| AutoOptions | objective | default / recall / profit / accuracy / rmse / pareto | 默认 "default" | — |
| AutoOptions | tolerance | number | 默认 1 | maximum=100，minimum=0 |
| AutoOptions | budget | number | 默认 20 | exclusiveMinimum=0，maximum=100 |
| AutoOptions | reward | number | 默认 10 | exclusiveMinimum=0，maximum=100000000.0 |
| AutoOptions | cost | number | 默认 3 | maximum=100000000.0，minimum=0 |
| AutoOptions | miss | number | 默认 0 | maximum=100000000.0，minimum=0 |
| AutoOptions | strategy | off / rank / stack / both | 默认 "off" | — |
| AutoOptions | rank_group | integer | 默认 -1 | minimum=-1 |
| AutoOptions | deep | boolean | 默认 false | — |
| AutoOptions | history | integer | 默认 -1 | — |
| AutoOptions | task | auto / classification / regression / cluster / stats | 默认 "auto" | — |
| Body_explore_api_v1_tables_post | file | string | 必填 | — |
| Body_explore_api_v1_tables_post | metric | integer | 默认 -1 | — |
| Body_explore_api_v1_tables_post | group | integer | 默认 -1 | — |
| Body_explore_api_v1_tables_post | op | string | 默认 "profile" | — |
| Body_explore_api_v1_tables_post | period | string | 默认 "category" | — |
| Body_explore_api_v1_tables_post | options | string | 默认 "{}" | — |
| Body_prepare_api_v1_tables_blend_post | files | 数组 string | 必填 | — |
| Body_prepare_api_v1_tables_blend_post | recipe | string | 默认 "" | — |
| Body_preview_upload_api_v1_imports_preview_post | file | string | 必填 | — |
| Body_upload_api_v1_imports_post | file | string | 必填 | — |
| Body_upload_api_v1_imports_post | mapping | string | 默认 "{}" | — |
| Choice | revision | integer | 必填 | — |
| Choice | choice | string | 必填 | — |
| CompareModels | window | string 或 null | 可选 | — |
| CompareModels | model | X1 / G1 / L1 或 null | 可选 | — |
| CompareModels | compare | X1 / G1 / L1 或 null | 可选 | — |
| CompareModels | budget | 10 / 20 / 30 或 null | 可选 | — |
| Confirm | source_hash | string | 必填 | — |
| EnsemblePlan | version_id | string | 必填 | — |
| EnsemblePlan | confirmed | True | 必填 | — |
| Entry | kind | 定义 / 案例 / 纠错 / 模板 | 必填 | — |
| Entry | term | string | 必填 | maxLength=60，minLength=2 |
| Entry | content | string | 必填 | maxLength=180，minLength=2 |
| Entry | confirmed | True | 必填 | — |
| FieldInfo | name | string | 必填 | maxLength=256，minLength=1 |
| FieldInfo | role | 数值 / 金额 / 标识 / 类别 / 时间 / 忽略 / 空列 | 必填 | — |
| HTTPValidationError | detail | 数组 ValidationError | 可选 | — |
| Join | table | integer | 必填 | minimum=0 |
| Join | cutoff | string | 默认 "" | — |
| Join | event_time | string | 默认 "" | — |
| Join | left | 数组 string | 必填 | maxItems=3，minItems=1 |
| Join | right | 数组 string | 必填 | maxItems=3，minItems=1 |
| Join | mode | lookup / aggregate | 默认 "lookup" | — |
| Join | measures | 数组 Measure | 可选 | maxItems=32 |
| Measure | column | string | 必填 | — |
| Measure | op | sum / mean / min / max / nunique / first / earliest / latest | 必填 | — |
| Options | roles | 数组 标识 / 类别 / 数值 / 金额 / 忽略 / 空列 / 时间 | 必填 | maxItems=128 |
| Options | target | integer | 默认 -1 | minimum=-1 |
| Options | positive | string | 默认 "" | maxLength=256 |
| Options | time | integer | 默认 -1 | minimum=-1 |
| Options | entity | integer | 默认 -1 | minimum=-1 |
| Plan | session_id | string | 必填 | maxLength=64，minLength=1 |
| Plan | question | string | 必填 | maxLength=500，minLength=1 |
| Plan | mode | history / forecast 或 null | 可选 | — |
| Plan | budget | 10 / 20 / 30 或 null | 可选 | — |
| Plan | loss | 0 / 0.25 / 0.5 或 null | 可选 | — |
| Plan | target | number 或 null | 可选 | — |
| Plan | day | string 或 null | 可选 | — |
| Plan | parent | string 或 null | 可选 | — |
| Plan | scope | all / filtered | 默认 "all" | — |
| Plan | agree90 | boolean | 默认 false | — |
| Plan | strict | boolean | 默认 false | — |
| Plan | rounds | 0 / 1 / 2 | 默认 0 | — |
| Plan | retrain | boolean | 默认 false | — |
| Question | fields | 数组 FieldInfo | 必填 | maxItems=128，minItems=1 |
| Question | question | string | 必填 | maxLength=500，minLength=1 |
| Question | hosted | boolean | 默认 false | — |
| Recipe | main | integer | 必填 | minimum=0 |
| Recipe | calendar | string | 默认 "" | — |
| Recipe | bucket | day / week / month | 默认 "day" | — |
| Recipe | joins | 数组 Join | 可选 | maxItems=7 |
| Recipe | grain | 数组 string | 可选 | maxItems=3 |
| Recipe | measures | 数组 Measure | 可选 | maxItems=32 |
| Ref | session_id | string | 必填 | maxLength=64，minLength=1 |
| Ref | plan_hash | string | 必填 | — |
| ReportView | title | string | 必填 | maxLength=120，minLength=1 |
| ReportView | turn | string | 必填 | — |
| ReportView | baseline | string 或 null | 可选 | — |
| ReportView | chart | 瀑布图 / 柱状图 / 折线图 / 留存矩阵 /  | 默认 "" | — |
| ReportView | panel | 图表 / 明细 / 结果对比 / 核验与 SQL / 执行过程 | 必填 | — |
| ReportView | metric | string | 默认 "" | maxLength=128 |
| ReportView | offset | integer | 默认 0 | minimum=0.0 |
| ReportView | row | integer | 默认 0 | minimum=0.0 |
| ReportView | baseline_evidence | boolean | 默认 false | — |
| ReportView | comparison_offset | integer | 默认 0 | minimum=0.0 |
| Research | method | trend / segments / basket / paired | 必填 | — |
| Research | start | string | 必填 | — |
| Research | end | string | 必填 | — |
| Research | country | string 或 null | 可选 | — |
| Research | minimum | integer | 默认 3 | maximum=10000.0，minimum=2.0 |
| Score | experiment_id | string | 必填 | — |
| Score | model | L0 / L1 / X0 / X1 / G0 / G1 | 必填 | — |
| Score | cutoff | string | 必填 | pattern=^\d{4}-\d{2}-\d{2}$ |
| ValidationError | loc | 数组 string 或 integer | 必填 | — |
| ValidationError | msg | string | 必填 | — |
| ValidationError | type | string | 必填 | — |
| ValidationError | input | 对象 | 可选 | — |
| ValidationError | ctx | object | 可选 | — |
| Version | version_id | string | 必填 | — |
| src__backend__api__Export | result_id | string | 必填 | — |
| src__backend__api__Export | format | xlsx / csv / html | 必填 | — |
| src__backend__api__Export | confirmed | boolean | 默认 false | — |
| src__backend__api__Export | model | string 或 null | 可选 | — |
| src__backend__api__Export | window | string 或 null | 可选 | — |
| src__backend__api__Export | budget | 10 / 20 / 30 | 默认 20 | — |
| src__backend__ml__decisions__Export | session_id | string | 必填 | maxLength=64，minLength=1 |
| src__backend__ml__decisions__Export | purpose | string | 必填 | maxLength=120，minLength=2 |
| src__backend__ml__decisions__Export | confirmed | True | 必填 | — |
| src__backend__ml__decisions__Export | list_hash | string | 必填 | — |

## 附录 F · 数据库字段字典


读取 store.meta 的通用类型。具体数据库的 DDL 可能不同。PK 表示主键成员，列级唯一标志与复合主键分别列示。


### knowledge_v04


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| id | VARCHAR(64) | 否 | PK |
| v | VARCHAR(64) | 是 | — |
| kind | VARCHAR(64) | 是 | — |
| term | VARCHAR(100) | 是 | — |
| content | VARCHAR(240) | 是 | — |
| created | FLOAT | 是 | — |
| active | INTEGER | 是 | — |

索引 `ix_knowledge_v04_v`（v）

### da_ml_plan


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| id | VARCHAR(64) | 否 | PK |
| sid | VARCHAR(64) | 是 | — |
| body | JSON | 是 | — |
| checksum | VARCHAR(64) | 是 | — |
| approved | FLOAT | 是 | — |
| created | FLOAT | 是 | — |

索引 `ix_da_ml_plan_sid`（sid）

### da_ml_private


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| id | VARCHAR(64) | 否 | PK |
| sid | VARCHAR(64) | 是 | — |
| body | TEXT | 是 | — |
| checksum | VARCHAR(64) | 是 | — |
| exports | JSON | 是 | — |

索引 `ix_da_ml_private_sid`（sid）

### da_dataset


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| id | VARCHAR(64) | 否 | PK |
| name | VARCHAR(240) | 是 | — |
| state | VARCHAR(64) | 是 | — |
| summary | JSON | 是 | — |
| created | FLOAT | 是 | — |

### da_line


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| v | VARCHAR(64) | 否 | PK |
| sheet | INTEGER | 否 | PK |
| pos | INTEGER | 否 | PK |
| invoice | VARCHAR(96) | 是 | — |
| sku | VARCHAR(100) | 是 | — |
| title | TEXT | 是 | — |
| customer | VARCHAR(96) | 是 | — |
| country | VARCHAR(128) | 是 | — |
| day | VARCHAR(10) | 是 | — |
| stamp | VARCHAR(32) | 是 | — |
| qty | BIGINT | 是 | — |
| price | BIGINT | 是 | — |
| kind | VARCHAR(8) | 是 | — |
| amount | BIGINT | 是 | — |

索引 `da_buyer`（v, customer, day）

索引 `da_day_country`（v, day, country）

索引 `da_order`（v, invoice）

索引 `da_product`（v, sku, day）

### da_session


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| id | VARCHAR(64) | 否 | PK |
| v | VARCHAR(64) | 是 | — |
| created | FLOAT | 是 | — |

### da_run


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| id | VARCHAR(64) | 否 | PK |
| sid | VARCHAR(64) | 是 | — |
| v | VARCHAR(64) | 是 | — |
| parent | VARCHAR(64) | 是 | — |
| task | VARCHAR(64) | 是 | — |
| lane | VARCHAR(64) | 是 | — |
| status | VARCHAR(64) | 是 | — |
| revision | INTEGER | 是 | — |
| payload | JSON | 是 | — |
| reply | JSON | 是 | — |
| error | TEXT | 是 | — |
| created | FLOAT | 是 | — |
| lease | VARCHAR(64) | 是 | — |
| expires | FLOAT | 是 | — |
| idem | VARCHAR(64) | 是 | UNIQUE |
| fingerprint | VARCHAR(64) | 是 | — |

索引 `ix_da_run_sid`（sid）

### da_event


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| rid | VARCHAR(64) | 否 | PK |
| seq | INTEGER | 否 | PK |
| name | VARCHAR(64) | 是 | — |
| info | JSON | 是 | — |
| at | FLOAT | 是 | — |

### da_result


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| id | VARCHAR(64) | 否 | PK |
| rid | VARCHAR(64) | 是 | — |
| sid | VARCHAR(64) | 是 | — |
| v | VARCHAR(64) | 是 | — |
| body | TEXT | 是 | — |
| checksum | VARCHAR(64) | 是 | — |

索引 `ix_da_result_rid`（rid）

索引 `ix_da_result_sid`（sid）

### da_report


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| id | VARCHAR(64) | 否 | PK |
| v | VARCHAR(64) | 是 | — |
| sid | VARCHAR(64) | 是 | — |
| title | VARCHAR(120) | 是 | — |
| view | JSON | 是 | — |
| created | FLOAT | 是 | — |

索引 `ix_da_report_sid`（sid）

索引 `ix_da_report_v`（v）

### da_member


| 列 | 逻辑类型 | 允许空值 | 键 |
| --- | --- | --- | --- |
| cid | VARCHAR(64) | 否 | PK |
| customer | VARCHAR(96) | 否 | PK |

## 附录 G · 异常与恢复矩阵

|故障|记录位置|可恢复动作|不可假定|
|---|---|---|---|
|问题或表单非法|HTTP 422|按字段修正后重提|必定有 run_id|
|模型调用格式不合规|动作轨迹与轮次|预算内按反馈重选|存在无限次重试|
|RunSQL 列名错误|pending、repairs|同范围单次纠正|可换口径取得成功|
|关键条件含混|needs_input 与 reply|同 ID、最新 revision 恢复|settled 代表业务完成|
|结论未通过核验|facts.audit 与运行错误|检查原始单元格和规范事实|文字流畅即可通过|
|样本不足|adaptive trace|检查统计降级结果|已有可用预测模型|
|租约过期|interrupted 与事件序号|允许时新建 retry|原任务自行排队|
|用户取消|cancelled|确认需要后再建任务|外部请求立即停止计费|
|导出文件丢失|下载 410|核对文件卷，源结果有效时重新导出|仅凭运行记录可还原原文件|

## 附录 H · 配置来源

|键或设置|默认或优先级|生效范围|
|---|---|---|
|DATAPILOT_HOME|默认配置文件同级 .datapilot|SQLite、上传、检查点与导出|
|database.external_enabled|统一切换本地和外部存储|默认 false|
|mysql / postgresql|统一启用，分别负责业务和分析|独立专用库|
|database.filename|仅取 basename，默认 datapilot.db|SQLite|
|DATAPILOT_MODEL_MODE|覆盖 app.mode，模板为 hosted|demo 或 hosted|
|llm.model、dashscope_base_url、api_key_env|配置指定，密钥由环境提供|兼容模型客户端|
|turn_timeout、tool_timeout|默认 45、12 秒|问数和工具时间控制，不等同于表格训练上限|
|history_message_limit|默认 10|分支历史|
|DATAPILOT_CONTEXT_BUDGET|覆盖 context_budget，默认 24576，下限 2048|上下文估算|
|max_parallel|默认 4，下限 1|非 SQLite 的交互线程|
|logger.level|默认 WARNING|进程日志|

## 附录 I · 测试与离线效果证据

本次通过以下命令运行两个测试文件。结果为 **15 通过、1 跳过**。测试使用离线协议模拟，`test_published_uci` 受 DATAPILOT_TEST_UCI 与已发布数据条件限制，本次未执行该项。没有据此推断完整回归、真实供应商、浏览器交互均已通过。

```powershell
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider tests/test_agent_tools.py tests/test_rank_stack.py
```

|关注点|可继续核查的材料|
|---|---|
|规划、工具纠错和粒度|规划测试、工具协议、粒度检查|
|上传、陌生表格和工作台|导入预览、表格计划、报告|
|特征工程与候选竞争|自适应分析、模型竞争|
|业务策略|阈值、校准与前沿、排序和堆叠测试|

**历史实验材料的解释**　排序与堆叠预实验 使用 UCI Online Shoppers 12,330 条完整访问，训练 7,479、验证 2,404、测试 2,447，测试正类 397。基线触达 489 条、命中 186 条。报告记录没有锁定方案同时达到召回下降不超过 1 个百分点、成本降低 5%–10% 和目标净值提升。另一份前沿复核记录触达减少 10、命中减少 4、模拟净值减少 10。两份材料均为历史回放，本次没有重跑这些实验。

预实验中的暂缓接入建议与后来的 工作台说明 属于不同阶段。现有代码允许用户显式启用扩展，默认 off。功能可调用与业务效果达标需要分别验收。

## 附录 J · 关键结论与证据映射

|要核验的结论|源码位置|观察点|
|---|---|---|
|授权与本轮执行方式|[api.py](../../src/backend/api.py) ask、[agent.py](../../src/backend/agents/agent.py) _run|allow_hosted、analysis、cfg.mode|
|工具可用集合与终止预算|[autonomous.py](../../src/backend/agents/autonomous.py) TOOLS、investigate|pending、round、Finish|
|分支历史与案例检索不同|[context.py](../../src/backend/agents/context.py)、[memory.py](../../src/backend/agents/memory.py)|parent 链、版本与有效条目|
|核验与事实重建|[facts.py](../../src/backend/analysis/facts.py) audit、repair、bind|首行事实和证据摘要|
|执行权与状态恢复|[worker.py](../../src/backend/worker.py)、[checkpoint.py](../../src/backend/agents/checkpoint.py)|lease、revision、retry_of|
|陌生表格任务选择|[adaptive.py](../../src/backend/modeling/adaptive.py) route、partition、engineer|目标、角色、时间、实体、训练索引|
|成本与召回约束|[decision.py](../../src/backend/modeling/decision.py)、[frontier.py](../../src/backend/modeling/frontier.py)|capacity、utility、pareto、allocate|
|报告与原始结果分离|[reporting.py](../../src/backend/reports/reporting.py) ReportView、thread、differences|turn、baseline、chart、panel、row 与分页游标|

## 附录 K · 术语表

|术语|项目含义|
|---|---|
|v / sid / rid|数据版本、分析会话、运行标识|
|turn / parent_turn_id|一次问数及其继承来源|
|ref / history_ref|本轮分析证据编号与历史轮次编号，两个命名空间独立|
|scope / cohort|统计范围与冻结客户名单|
|revision / lease / seq|并发修改版本、执行权凭证、单次运行事件序号|
|SSE|服务器向客户端单向推送事件的 HTTP 流|
|OOF|折外预测，某条样本由未使用该条进行训练的模型评分|
|Ranking / Stacking|学习相对次序的候选与使用多模型折外分数的二层学习|
|ECE / Brier|按概率分箱的加权校准误差与概率预测均方误差|
|帕累托前沿|此处指不同触达规模下保留的非支配命中方案|

## 待确认问题

1. 当前交付范围是单机个人工作台、内网共享还是多租户服务？这决定资源授权、会话和审计的验收基线。
2. 哪些业务字段、历史信息和观察结果允许外发？托管服务实际模型版本、区域与数据留存约定是什么？
3. 真实决策场景的预测时点、观察窗口、活动批次、触达成本和漏失成本如何确定？是否有独立时间外测试集或干预对照？
4. 实际部署的并发量、最大表格规模、响应目标、可接受的数据丢失窗口和恢复时间分别是多少？
5. 哪个发布版本、镜像和数据库结构是本次交接的正式基线？已有外部监控、发布流水线和备份制度是否属于本仓库之外的系统？

## 建议补充证据

- 发布提交号、镜像摘要、脱敏配置快照、数据库迁移记录及部署拓扑。
- 经授权的脱敏调用样本，覆盖正常问数、SQL 修复、澄清恢复、超时与失败重试，保留事件序号和实际用量。
- 固定数据版本、字段可用时间清单、样本切分摘要、模型参数、锁定策略和独立测试报告。
- 权限隔离测试、上传与导出留存记录、备份恢复演练、压力测试和告警样例。无需提供真实密钥或客户明细。
