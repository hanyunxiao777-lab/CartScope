# CartScope 配置与文件保存说明

应用显示名称已更新。沿用 `.datapilot/`、`datapilot.db` 和 `DATAPILOT_*` 环境变量，已有配置、会话和数据库无需迁移。

## 先找到生效的文件

在项目根目录双击 `start.cmd`。首次启动若缺少 `config.ini`，脚本会复制 [config.example.ini](../config.example.ini)。以后只改自己的 `config.ini`，保存后重启。直接运行 `python run.py` 需要先准备好该文件。程序不自动加载 .env。

已有配置请合并缺少的字段，避免重复同名段，也不要整份覆盖，否则可能换到新的空数据库。模型、数据库和工作目录由 [Settings.load](../src/backend/config.py) 解析。

## 应用与数据库

`[app]` 管理模型模式、工作目录、分析预算与超时。默认配置为 hosted，模型调用仍需按任务授权。DATAPILOT_MODEL_MODE 可以覆盖 mode。本机模型通过表格会话单独选择。

```ini
[app]
mode = hosted
data_dir = .datapilot

[database]
type = sqlite
filename = datapilot.db
```

运行时访问 [本机状态页](http://127.0.0.1:8765/health/ready) 查看 database 和 model。二者互相独立。hosted 可以搭配 SQLite。

## 配置模型和 API

默认模型示例适用于当前项目的 DeepSeek 调用方式。模型名按你的服务实际提供的名称填写。

```ini
[llm]
model = deepseek-flash
base_url = https://api.deepseek.com
api_key_env = DEEPSEEK_API_KEY
```

- api_key_env 填环境变量名。密钥只设在本机环境变量中。进程环境优先，Windows 下还会读取当前用户的环境变量。旧字段 dashscope_base_url 仍可用，base_url 非空时优先。
- 在 [app] 中用 mode = demo 启动本地规则，或 mode = hosted 使用配置模型。DATAPILOT_MODEL_MODE 优先。表格分析还要求本轮授权，demo 也可按次授权。授权后模型会接收问题、字段和必要的摘要。
- 其他托管服务需要兼容当前的工具调用和请求参数。只换地址不能保证兼容。前端的本机选择仅用于表格会话。

### 本地部署模型

先在本机启动提供 OpenAI 兼容接口的推理服务。CartScope 负责连接，不会下载权重或启动推理服务。可将下段追加到没有该段的 config.ini。

```ini
[local_llm]
model = qwen3.5-9b-mtp
base_url = http://127.0.0.1:8089/v1
thinking = true
api_key_env =
```

在表格对话中选择「本机模型」，授权本轮使用模型。需要自定义 Python 计算时再授权代码执行。SDK 继续使用 `local_9b=True` 和 `allow_model=True`。本机端口与工作台默认端口 8765 相互独立。

- 不填本段时沿用上面的默认值。本机入口只接受 127.0.0.1、localhost 或 [::1]。如本地服务要求认证，单独填写本机密钥环境变量名，留空时发送占位值 local-only。
- 对名称以 qwen 开头的模型，thinking 控制 chat_template_kwargs.enable_thinking。其他本机模型由推理服务控制思考行为。开启时使用流式调用并计量思考时间。请确认服务支持流式工具调用。
- 本机分析的规划时间下限为 150 秒，单次工具请求超时下限为 45 秒。Python 执行限制见[本机沙箱](../src/backend/tools/local_sandbox.py)。

## 案例库

在工作台侧栏打开「案例库」。填写标题与脱敏方法，保存后即可跨数据集检索。推荐写出适用条件、分析步骤、判断标准及不适用场景，优先把方法写在前 400 字。用「试检索」先检查问题能否召回方法。

示例标题为「复购率下降排查」。方法可写「按首次购买月份和获客渠道分组，限定相同的 30 天观察窗口。比较各组复购率和渠道占比，区分渠道结构变化与组内变化。缺少客户标识时不能判断复购。」

- product_search.enabled 默认 true。按标题和正文的相邻双字符重合度检索，标题权重为正文的两倍。top_k 默认 5，取值 1 至 10。关闭后停用共享案例召回，原有按数据版本保存的术语和纠错仍独立工作。
- milvus.enabled 默认 false。要启用混合检索，请先提供 Milvus REST v2 地址、已有库名和专用集合名。默认地址 http://127.0.0.1:19530，库 default，集合 datapilot_cases_v1。若启用鉴权，在进程环境中设置 DATAPILOT_MILVUS_TOKEN。请勿复用原商品集合。
- embedding 默认使用 DashScope 兼容接口的 text-embedding-v4，维度 1024。设置进程环境变量 DASHSCOPE_API_KEY。也可换成支持 /embeddings 和 dimensions 的兼容端点。更换模型、维度或索引参数时换新集合，再同步。旧集合需单独管理。
- 重启后手动点击「同步向量索引」。该操作会将所有有效案例的标题和正文发送给向量模型，可能产生费用。Milvus 仅存带工作区编号的 ID 和向量。新案例在同步前只参与本地召回。索引默认 IVF_FLAT，nlist 为 8，nprobe 为 4。可选 FLAT。使用 COSINE，min_score 默认 0.55，仅用于向量候选，两路按倒数排名融合。
- 试检索和已授权在线分析会在有可用索引时向嵌入服务发送问题。本机模型对话只走本地案例检索。离线工作流重放不引入新案例。服务异常退回本地匹配。原文在 da_cases，随 SQLite 或 PostgreSQL 持久化。分库迁移后需重新同步索引。
- 删除后立即停止引用，下一次同步清理当前集合的待删向量。历史报告和已发送的模型请求不会随之删除。案例仅为方法参考，不能证明当前数据的结论。通用问题缺少业务关键词时可能无匹配。
- API 使用 /api/v1/cases 列出或新增，DELETE /api/v1/cases/{id} 删除，POST /api/v1/cases/search 试检索，POST /api/v1/cases/index 同步。沿用工作台会话和 CSRF 保护。后端见 [case_rag.py](../src/backend/agents/case_rag.py)。

## 运行环境变量

| 变量 | 用途 |
| --- | --- |
| DATAPILOT_HOME | 指定工作数据目录，默认项目下的 `.datapilot` |
| DATAPILOT_MODEL_MODE | 覆盖模型模式 demo 或 hosted |
| DATAPILOT_CONTEXT_BUDGET | 覆盖上下文预算，最小值 2048 |
| DATAPILOT_DATABASE_URL | 仅本地模式支持 SQLite URL。会覆盖 filename，执行迁移前须取消设置 |
| DATAPILOT_DB | 旧单库兼容检查，仅接受 sqlite，建议留空 |

数据库开关仍由 config.ini 管理。外部数据库登录名、实际库名和模型供应商密钥变量不会随项目目录重命名。旧启动脚本中的环境变量前缀应同步改为 DATAPILOT_。

## 修改数据库和数据目录

只改 [database] 下的 external_enabled，保存后重启。默认 false，在本机使用 .datapilot/datapilot.db。DATAPILOT_HOME 优先于 app.data_dir，database.filename 只填文件名。

| external_enabled | 业务数据 | Agent 和分析结果 |
|---|---|---|
| false | SQLite | 同一 SQLite 文件 |
| true | MySQL | PostgreSQL |

启用前在两个专用空库配置 host、port、user、database，将密码填入 password_env 指定的环境变量。默认名称为 DATAPILOT_MYSQL_PASSWORD 和 DATAPILOT_POSTGRESQL_PASSWORD。服务启动时自动建表，任一连接失败均不会切回本地。外部模式仍需要工作目录用于临时文件和可重建缓存。

原有 database.type、分库 enabled 和外部 DATAPILOT_DATABASE_URL、DATAPILOT_DB 选择方式已退出使用。旧单库外部选择会报错。本地仍兼容 SQLite URL 覆盖，迁移前须清除覆盖。默认目录和文件已统一为 `.datapilot/datapilot.db`。升级旧安装前请先停服、备份并迁移原库和工作文件，避免误建空库。

**切换开关不会搬迁历史。** 先看[双模式持久化与迁移](reference/storage.md)，按源库模式完成旧文件补录和迁移。

## SQLite 的职责

- da_dataset 和 da_line 保存导入的零售数据版本与交易明细，用于查询和复购建模。
- da_session、da_table_session、da_member 记录分析会话、表格画像和客户集合。
- da_run、da_event、da_table_checkpoints 支持任务排队、执行追踪和表格分析恢复。
- da_result、da_report、da_table_library、da_branches 保存结果、报告视图和数据分支关系。
- da_ml_plan、da_ml_private 保存实验计划与内部结果。knowledge_v04 存储业务术语。

## 文件和报告在哪里

新上传文件、派生表、特征快照、训练产物、已关闭的图断点与导出会分块入库。升级前已有文件先执行 archive 补录。下表相对于工作数据目录。部分目录在首次使用功能时才创建。

| 位置 | 保存内容 | 维护说明 |
| --- | --- | --- |
| database.filename 指定的文件或外部数据库 | 会话、任务、事件、分析结果和已保存报告 | 结果与报告分别见 da_result、da_report。保存报告不一定生成独立文件 |
| uploads/ | 导入的工作簿和上传的表格 | 后续分析、重放可能仍引用源文件 |
| exports/ | 服务端生成的导出文件 | 浏览器下载副本保存在浏览器指定的位置 |
| models/ | 训练产物、模型文件和回测报告 | 按运行编号组织，与数据库记录一起保留 |
| ml/snapshots/ | 离线特征快照 | 复现历史实验时需要 |
| checkpoints/ | 分析断点 | 未完成任务可能依赖这些文件 |
| analysis/ | SQL 分析快照 | 与工作数据分开生成，可能包含业务数据 |
| uci/ | 示例数据与发布清单 | 仅使用 UCI 功能时需要 |

表结构见 [store.py](../src/backend/store.py)，上传、下载和会话管理见 [api.py](../src/backend/api.py)。项目根目录的 .cache/ 包含运行库和本机临时文件，tests/results/ 仅存两份测试结果。

**备份与恢复**：先停止服务和独立 worker，复制完整工作数据目录，包括存在的 SQLite 辅助文件，再单独保存私人配置。外部数据库需另外备份。恢复时先还原目录与数据库，确认连接、路径和模型配置后再启动。自定义工作目录建议放在仓库外，避免误提交。

## Harness

在 config.ini 的 `[harness]` 中设置单轮上限。修改后重启。未指定的键使用 src/backend/agents/harness.py 中 Limits 的默认值。

| 配置 | 默认 | 用途 |
|---|---:|---|
| plans / tools | 18 / 36 | 表格规划请求和工具调用分别计数，批量调用逐项扣减 |
| corrections / report | 4 / 2 | 纠错额外请求额度和探索报告生成上限 |
| python_calls | 0 | 共享工具额度，正数则额外限制实际 Python 执行次数，仍需授权 |
| repeat_limit | 3 | 相同调用的重复限制 |
| sql_steps / exploration_plans | 8 / 10 | SQL 非终止步骤和深度探索规划次数 |
| experiment_repairs / invalid_experiments | 2 / 2 | 实验规划参数修复和无效实验额度，训练本身另受实验预算限制 |

这些设置不会延长模型超时、绕过沙箱或开放测试集。候选特征由模型根据数据与验证证据选择，模型也可另提假设或停止。超时不会触发按字段名自动补做的对照实验。
