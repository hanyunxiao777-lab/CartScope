# CartScope 双模式持久化与迁移

## 启动

在项目根目录 config.ini 的 [database] 中只改一个开关，保存后重启 API 和独立 worker。start.cmd 和 python run.py 保持原用法。模型模式独立配置。

~~~ini
[database]
external_enabled = false
filename = datapilot.db
~~~

| external_enabled | 业务存储 | Agent 存储 | 工作目录 |
|---|---|---|---|
| false（默认） | SQLite | 共用同一 SQLite 引擎 | 默认 .datapilot |
| true | MySQL | PostgreSQL | 工作目录下 external/工作区ID |

开关只选择存储，**不会自动复制、合并或同步历史**。两种模式的数据分别保留。外部模式下，SQL 分析快照和 LangGraph 工作文件仍可使用本机临时 SQLite 文件，系统表不会写回本地 SQLite。

外部模式需要准备两个空白专用库，允许建表、建索引及读写。MySQL 建议使用 utf8mb4_bin 排序规则，保留大小写不同的客户编号。按 [配置模板](../../config.example.ini) 填写两个连接。密码放入 password_env 指定的环境变量，默认 DATAPILOT_MYSQL_PASSWORD 和 DATAPILOT_POSTGRESQL_PASSWORD。禁止指向只用于读取的生产数据源。旧版单库 MySQL 或 PostgreSQL 不能直接作为分库目标。

[配置解析](../../src/backend/config.py) 和 [存储路由](../../src/backend/store.py) 在启动时检查连接与工作区。两库使用相同的工作区 ID 和 ready-v1 状态。连接失败、版本错配、只接上一半或迁移中断均应先恢复原配对，应用不会自动改写另一种存储。GET /health/ready 的 database 表示分析库，business_database 表示业务库。

## 数据归属

| 数据 | 外部模式归属 | 原因 |
|---|---|---|
| da_dataset、da_line、da_member | MySQL | 数据版本、交易和客户名单可在同一库筛选、聚合 |
| 上传原件、标准化表、可复用派生表和特征快照 | MySQL 的 da_source_files | 保留源数据和列类型，支持重新计算 |
| da_session、da_table_session、da_run、da_event | PostgreSQL | 会话、任务状态、执行事件共同恢复 |
| da_result、da_report、da_table_library、knowledge_v04 | PostgreSQL | 结论、图表、引用与业务知识共同管理 |
| da_ml_plan、da_ml_private、da_table_checkpoints、da_branches | PostgreSQL | 训练计划、私有结果、断点与分支可追溯 |
| 模型、不可重建的导出和报告附件 | PostgreSQL 的 da_artifacts | 按运行 ID 和相对路径关联 |
| 待发布结果 da_publication | PostgreSQL | 记录跨库发布和删除操作 |
| da_business_version、da_control_version | 各库各一张 | 配对和迁移状态 |

SQLite 模式包含上述全部表。销售明细存关系表，通用上传表和显式保存的派生表按文件保存。未保存的临时 DataFrame 仍通过结果与变换步骤重放。特征及标签 CSV 归业务库，模型及回测报告归分析库。

[文件存储](../../src/backend/assets.py) 以工作区相对路径为键，按 1 MiB 分块保存至 da_source_files 和 da_artifacts。缺失时按需恢复，并校验 SHA-256。相同路径重写不会叠加副本，不同路径相同内容仍会占用空间。训练结束后保存模型，图断点在会话退出时归档。进程硬中断可能丢失尚未归档的最新步骤。未确认归档前保留原工作目录。

## 任务一致性

本地模式在一个事务中保存结果与客户名单。外部模式下，[worker](../../src/backend/worker.py) 先在 PostgreSQL 写入待发布结果，将任务设为 publishing。后台线程锁定待处理记录，以任务 ID 替换 MySQL 名单并核对全部客户编号，然后在 PostgreSQL 发布结果、更新状态、清除待办。中断后可重复执行。删除会话时同样通过待办清理名单。

两库之间没有分布式事务。文件写入和会话登记分步提交，异常时可能残留未引用文件。数据库停机时不要手工标记任务成功，恢复连接后检查待办和 /health/ready。

## 旧文件补录和双向迁移

先停止接单，等待运行中、排队和 publishing 任务完成，再停服务和独立 worker。备份源库和完整工作目录。清除旧的 DATAPILOT_DATABASE_URL、DATAPILOT_DB 环境覆盖。用项目 Python 环境在根目录执行下列命令。

1. 仅升级旧 SQLite 时，保持开关关闭，运行 `python -m src.backend.migrate archive`。命令检查表格版本，补录 uploads、models、exports、ml/snapshots、uci、checkpoints 中受支持的文件。已归档路径会跳过。先确认目录中没有无关文件。
2. 从本地迁到双库时，保持开关关闭，配置好两个目标，执行 `python -m src.backend.migrate to-external`。该命令包含补录步骤。只有成功退出后再打开开关并重启。
3. 从双库回迁时，保持开关开启，执行 `python -m src.backend.migrate to-sqlite --filename restored.db`。成功后关闭开关并把 filename 改为 restored.db。不能覆盖现有文件。
4. 重启后核对就绪接口、历史会话、报告、上传表和模型。验收完成前不要删除源库。两边都产生新记录时不能直接合并。

[迁移程序](../../src/backend/migrate.py) 要求目标业务和分析表为空，按表分批复制，比较行数及逐行摘要的无序校验和。迁移中目标标记为 copying，校验完成后恢复 ready-v1。失败时保留源配置，修复原因并换空目标重试。程序不为源库加全局停写锁。

## 备份与验证范围

SQLite 使用在线备份 API，或停服后备份整个工作目录。外部模式暂停写入并排空待办，同一时间窗口备份两个库，保留配对标记。配置和密码环境变量需单独保管。
