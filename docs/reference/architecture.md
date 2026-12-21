# CartScope 后端架构与接口

[文档目录](../README.md) · [Agent 运行原理](agent.md) · [机器学习流程](modeling.md) · [持久化与迁移](storage.md)

CartScope 在本机提供 Web 工作台。默认启动方式为 `python run.py`，同一进程提供静态页面、API 和后台任务执行服务。浏览器提交任务后先取得运行编号，再按编号读取进度和结果。关闭页面不会自动取消任务。

## 模块分工

| 模块 | 职责 |
| --- | --- |
| [启动入口](../../run.py) | 读取配置，启动一体化服务或独立工作进程 |
| [HTTP 接口](../../src/backend/api.py) | 检查访问来源、会话和写请求，注册业务路由 |
| [任务执行器](../../src/backend/worker.py) | 领取任务、更新执行状态、写入结果和失败说明 |
| [交易分析](../../src/backend/agents/agent.py) | 解析交易口径，执行查询，核验计算依据 |
| [通用表格分析](../../src/backend/tools/table_tools.py) | 组织表格处理、统计、建模及报告提交 |
| [执行控制](../../src/backend/agents/harness.py) | 检查工具权限和执行预算，管理委派、交还和异常恢复 |
| [存储](../../src/backend/store.py) | 定义表结构、数据库路由和结果读写 |

## 请求流程

```mermaid
sequenceDiagram
    participant UI as 工作台
    participant API as FastAPI
    participant DB as 任务与结果库
    participant W as 后台执行器
    participant A as 分析 Agent
    UI->>API: 提交会话编号、问题和授权范围
    API->>DB: 新建任务
    API-->>UI: 202 · run_id
    W->>DB: 领取任务并取得执行租约
    W->>A: 传入问题和数据版本
    loop 规划与执行
        A-->>W: 工具调用、结果引用、核验状态
        W->>DB: 记录事件并续租
    end
    alt 分析完成或部分完成
        W->>DB: 写入报告和核验结果
    else 缺少用户信息
        W->>DB: 保存待确认问题
    else 执行失败
        W->>DB: 写入失败说明和建议操作
    end
    UI->>API: 按 run_id 读取状态
    API-->>UI: 返回结果编号、待确认问题或失败说明
```

已发布的订单数据和临时上传的表格使用不同的会话接口。交易会话绑定数据版本，支持查看交易明细和 SQL。表格会话记录文件概况、数据变换和结果引用，支持机器学习和多表分析。两类会话均通过 `POST /runs` 提交问题。

## 常用接口

下表中的路径以 `/api/v1` 为前缀。首次请求工作台首页时获取会话 Cookie。调用 `GET /bootstrap` 读取 `csrf`，写请求在 `X-CSRF-Token` 请求头中携带该值。程序调用可使用 [Python SDK](../../src/backend/sdk.py)。

| 方法与路径 | 用途 |
| --- | --- |
| `POST /sessions` | 用已发布的交易版本创建会话 |
| `POST /tables/sessions` | 上传表格并建立会话 |
| `POST /runs` | 提交分析任务，返回运行编号 |
| `GET /runs/{rid}/events` | 通过 SSE 获取执行事件 |
| `GET /runs/{rid}` | 查询任务状态和响应内容 |
| `POST /runs/{rid}/cancel` | 请求取消运行 |
| `POST /runs/{rid}/resume` | 提交澄清选项和当前修订号 |
| `POST /runs/{rid}/retry` | 重新提交可重试的任务，产生新编号 |
| `GET /sessions/{sid}/turns` | 查询交易会话历史 |
| `GET /results/{rid}/rows` | 分页读取交易分析结果 |
| `GET /claims/{rid}` | 获取交易结论的核验依据 |
| `GET /tables/sessions/{sid}` | 查询表格概况及历史轮次 |
| `GET /tables/sessions/{sid}/results/{rid}` | 读取表格报告、图表及分析记录 |

## 执行状态与交付

| 状态 | 工作台行为 |
| --- | --- |
| `queued`、`running` | 等待后台处理，显示执行进度 |
| `needs_input` | 显示待确认问题，收到用户选择后继续 |
| `publishing` | 等待外部存储完成名单和结果的发布 |
| `succeeded` | 读取报告。表格报告还需检查 `verification.partial` |
| `empty` | 查询完成，当前条件下没有结果 |
| `failed`、`interrupted`、`cancelled` | 展示分析任务的 `failure_report`，保留原任务状态 |

表格报告的 `main` 为主结果编号，从 1 开始，指向 `records` 中的记录。图表用 `ref` 标明来源。部分完成时，`verification.issues` 说明目标、未完成原因及下一步建议。工具运行成功只表示程序执行完成，报告仍需检查目标覆盖、数据范围和证据。

后台通过租约和修订号防止过期进程覆盖其他任务状态。执行进程失去租约后，后续领取任务时会将过期任务标为中断。重新运行会产生新的任务记录。存在可用断点时可恢复相应实验，不保证所有步骤均能跳过。

## 数据与权限

默认模式将会话、任务和分析结果写入 SQLite。外部模式将业务数据写入 MySQL，将任务、会话和分析结果写入 PostgreSQL。切换前请阅读[迁移说明](storage.md)。

工作台面向本机单用户。服务检查访问来源、会话 Cookie 和写请求令牌。远程模型需要本轮授权，Python 计算另行授权。请在上传前处理敏感字段，并核对[模型与存储配置](../configuration.md)。

## 运行检查

- `GET /health/live` 检查进程是否响应，`GET /health/ready` 检查服务就绪状态。
- 页面停止更新时，先按运行编号查询任务状态。若仍在运行，可重新打开会话，不必重复提交。
- 报告缺少图表或结论时，先检查目标核验记录和引用的数据版本，再判断是否需要补充计算。
- 若重启后看不到历史数据，检查 `DATAPILOT_HOME`、`[app].data_dir` 和数据库开关。
