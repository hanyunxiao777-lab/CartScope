![CartScope 电商数据分析助手](docs/images/cartscope-banner.svg)

# CartScope

[界面预览](#界面预览) · [快速开始](#快速开始) · [下载电商数据](#下载电商数据) · [Agent 架构](#agent-架构) · [文档导航](#文档导航)

CartScope 是一个可以在本机运行的电商数据分析助手。导入订单后，你可以直接查看销售趋势和客户留存，也可以用自然语言提出问题，让 Agent 查询数据、处理表格或比较预测模型。报告保留了图表背后的明细和计算依据。

## 界面预览

以下截图使用 UCI Online Retail II 的真实交易数据。点击图片可查看大图。

### 经营概览

净销售额、销售总额和取消金额分开显示。结合月度走势和地区排名，可以先判断哪些变化值得细看。

[![经营概览中的销售指标、月度趋势和地区排名](docs/images/retail-dashboard.png)](docs/images/retail-dashboard.png)

| 分析对话 | 销售对比报告 |
| --- | --- |
| [![选择数据和模型，输入分析问题](docs/images/retail-chat.png)](docs/images/retail-chat.png) | [![两个月的净销售额对比](docs/images/retail-report.png)](docs/images/retail-report.png) |
| 选好数据和模型，在同一会话里继续提问。 | 在图表、明细和 SQL 之间切换，核对数字。 |

### 客户留存

每行代表同一个月首次下单的客户。沿着一行往右读，可以看到这批客户在后续各月的回购比例。

[![按首购月份分组的客户留存热力图](docs/images/retail-retention.png)](docs/images/retail-retention.png)

## 快速开始

准备一台 Windows x64 电脑，安装 Python 3.12 和 Node.js 22 或 24（含 npm）。首次启动需要联网安装依赖。默认使用本机 SQLite，无需另装数据库。

### 1. 获取源码

[下载 ZIP](https://github.com/hanyunxiao777-lab/CartScope/archive/refs/heads/main.zip) 并解压，打开能看到 `start.cmd` 的目录。使用 Git 也可以在 PowerShell 中运行以下命令。

```powershell
git clone https://github.com/hanyunxiao777-lab/CartScope.git
cd CartScope
```

### 2. 启动工作台

双击 **`start.cmd`**，或在项目目录打开 PowerShell 运行以下命令。

```powershell
.\start.cmd
```

脚本会创建虚拟环境、安装依赖，并在缺少配置时生成 `config.ini`。浏览器会自动打开[本地工作台](http://127.0.0.1:8765)。使用期间保持命令窗口开启，按 `Ctrl+C` 停止服务。

<details>
<summary>手动安装与启动</summary>

```powershell
if (!(Test-Path config.ini)) { Copy-Item config.example.ini config.ini }
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd --prefix src/frontend ci --omit=dev --ignore-scripts
.\.venv\Scripts\python.exe run.py --open-browser
```

</details>

### 3. 载入数据

- **有订单明细**  进入「数据管理」，上传文件，核对字段后发布。在顶部选择已发布的版本，打开「经营概览」。
- **有普通表格**  在「分析对话」中添加 CSV 或 XLSX 文件，直接围绕表格提问。
- **手头没有数据**  按下方的[下载步骤](#下载电商数据)导入公开订单。查看经营概览无需模型密钥。

### 4. 接入模型进行分析

在「运行分析」旁打开模型菜单，选择「添加或管理 API」。填写服务地址（Base URL）、模型 ID 和 API Key，选择支持工具调用的 OpenAI 兼容模型。使用本地模型时，填写本机服务地址即可按服务要求配置密钥。

选中模型，输入问题，检查授权范围后运行分析。完成后打开「分析报告」查看结果。远程服务会接收问题、字段、筛选条件和汇总摘要等信息，Python 计算需单独授权。详见[模型与存储配置](docs/configuration.md)。

### 下载电商数据

首次启动完成后，按 `Ctrl+C` 停止服务。在项目目录的 PowerShell 中运行以下命令，下载、校验并发布 UCI Online Retail II 订单。

```powershell
.\.venv\Scripts\python.exe -m src.backend.uci --publish
```

导入完成后再次运行 `.\start.cmd`，在工作台顶部选中 **UCI Online Retail II**，打开「经营概览」即可看到销售趋势。百万行订单的首次导入需要一些时间，请等命令执行完毕。

## Agent 架构

CartScope 由一个调度 Agent 和七类专业 Agent 协作完成分析。调度 Agent 可以直接调用工具，也可以把子任务交给某个专业角色。一次委派会指定目标、可用的结果编号和执行步数。专业角色根据工具反馈决定继续执行，或提前交回控制权。

![调度 Agent 在会话上下文和共享工作区的支持下委派任务，建模分支根据验证结果调整实验](docs/images/agent-flow.svg)

| 设计 | 如何工作 |
| --- | --- |
| [上下文管理](docs/reference/agent.md#上下文管理) | 追问时沿当前会话分支读取历史。上下文空间有限，较早的结果先压缩成摘要，需要明细时再按引用读取。 |
| [多 Agent 协作](docs/reference/agent.md#执行控制) | 共享工作区记录结果编号、表格版本和来源。不同角色可以沿用同一份计算结果，交接时只需传递摘要和引用。 |
| [自主实验](docs/reference/modeling.md#特征工程) | 规划器参考验证指标、已测组合和剩余预算，决定调整特征、换模型或停止。没有更好方案时可以保留基线。 |
| [错误处理](docs/reference/agent.md#sql-自纠错) | 可修复的 SQL 错误在预算内有一次改写机会。权限或安全检查未通过时，执行器直接拒绝该查询。 |

## 文档导航

| 你想了解什么 | 推荐阅读 |
| --- | --- |
| 如何导入订单，区分销售额、取消金额和净销售额？ | [订单分析指南](docs/retail.md) |
| 如何连接模型，在哪里查看本地文件？ | [模型与存储配置](docs/configuration.md) |
| 报告里的数字是怎么算出来的？ | [查看和核对报告](docs/retail.md#查看和核对报告) |
| Agent 如何规划任务、管理上下文和修正 SQL？ | [Agent 运行原理](docs/reference/agent.md) |
| 复购预测如何选择特征、比较模型和回测？ | [机器学习流程](docs/reference/modeling.md) |
| 一次分析请求经过哪些后端模块？ | [系统架构与接口](docs/reference/architecture.md) |
| 如何用真实订单复现测试结果？ | [全链路测试说明](docs/verification.md) |

[全部文档](docs/README.md) · [项目结构](docs/structure.md) · [数据库迁移](docs/reference/storage.md)

## 许可与署名

代码使用 [MIT](LICENSE)。截图数据来自 Chen, D. (2012). [Online Retail II](https://doi.org/10.24432/C5CG6D). UCI Machine Learning Repository，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。截图展示清洗和汇总后的结果。[全链路测试与数据说明](docs/verification.md)
